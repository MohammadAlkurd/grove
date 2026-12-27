"""Interpret one learner turn. The result is a request, never a tool call or a grant."""
import json
import re
from dataclasses import dataclass

from desktop.memory import SCOPE_NODES


_PIN_ACTIONS = ("add", "replace", "reset", "clear", "uncertain")
_PIN_TARGETS = (*SCOPE_NODES, "current")
_CHOICES = {
    "records": ("none", "write", "cancel"),
    "noteLookup": ("none", "read"),
    "web": ("none", "search"),
    "document": ("none", "read", "whole"),
}


@dataclass(frozen=True)
class Intent:
    scopes: tuple[str, ...] = ()
    records: str = "none"
    web: bool = False
    read: bool = False
    ranges: tuple[tuple[int, int], ...] = ()
    clarification: str = ""
    delivery: str = "none"
    whole_document: bool = False
    pin_actions: tuple[tuple[str, str], ...] = ()
    record_request: str = ""
    services: tuple[str, ...] = ()
    note_lookup: bool = False
    preference_from_history: bool = False

    @property
    def needs_tools(self):
        return self.web or self.delivery != "none" or bool(self.services)

    @property
    def roles(self):
        """Each field assigns its own job. A second role prediction could disagree."""
        jobs = []
        if self.read:
            jobs.append("document reader")
        if self.note_lookup:
            jobs.append("memory reader")
        if self.web:
            jobs.append("web researcher")
        if self.services:
            jobs.append("service operator")
        if self.delivery != "none":
            jobs.append("PDF writer")
        if self.writable:
            jobs.append("memory editor")
        return tuple(jobs) or ("tutor",)

    @property
    def writable(self):
        return (self.records != "cancel" and not self.clarification
                and bool(self.scopes or self.records == "write"))


# Hide literal data on the disposable classification copy. Downstream actions
# and the tutor get the original, including exact URLs, typos and quotations.
_LITERAL = re.compile(
    r"(?P<url>https?://\S+)|(?P<file>\b[\w-]+\.pdf\b)|"
    r"(?P<data>[\x60][^\x60]*[\x60]|“[^”]*”|‘[^’]*’|\"[^\"]*\"|"
    r"(?<!\w)'(?:[^']|'(?=\w))*'(?!\w)|\b[\w-]+\.[a-zA-Z_][\w.-]*\b)", re.I)


def classification_text(question):
    def mask(match):
        return {"url": "[URL]", "file": "[PDF file]", "data": "[quoted data]"}[match.lastgroup]

    return _LITERAL.sub(mask, question)


def _record_excerpt(question, start, end):
    # Restore literal data only for complete placeholders inside the selection.
    offset = 0
    original_start, original_end = start, end
    for match in _LITERAL.finditer(question):
        left = match.start() - offset
        if left >= end:
            break
        right = left + len(classification_text(match[0]))
        if left < start < right or left < end < right:
            raise ValueError("Include complete placeholders in recordRequests.")
        delta = len(match[0]) - (right - left)
        offset += delta
        if right <= start:
            original_start += delta
        original_end += delta
    return question[original_start:original_end]


def _record_instructions(question, excerpts):
    """Restore separate source spans in learner order, excluding the file request."""
    masked = classification_text(question)
    instructions = []
    previous_end = 0
    for excerpt in excerpts:
        if not excerpt.strip():
            raise ValueError("Copy each separate record instruction as a nonempty string.")
        excerpt = excerpt.strip()
        start = masked.find(excerpt)
        if start < previous_end or masked.count(excerpt) != 1 or excerpt == masked.strip():
            raise ValueError("Copy only distinct record instructions verbatim in the original order.")
        previous_end = start + len(excerpt)
        instructions.append(_record_excerpt(question, start, previous_end))
    return "\n".join(instructions)


# Standard physical references are parsed mechanically. For unfamiliar labels
# let the model select a literal span. Never give it a free numeric field.
_NUMBER_SPAN = re.compile(
    r"(?<![\w.])(\d{1,7})(?:\s*(?:[-–—]|to|through)\s*(?:[^\W\d_]+\.?\s+)?(\d{1,7}))?(?!\w)",
    re.I)


def _schema(choices, services, has_history):
    fields = {key: {"type": "string", "enum": list(values)} for key, values in choices.items()}
    if services:
        fields["services"] = {"type": "array", "items": {"type": "string", "enum": list(services)}}
    if "delivery" in choices:
        fields["recordRequests"] = {"type": "array", "items": {"type": "string"}}
    preference = {
        "scope": {"type": "string", "enum": list(_PIN_TARGETS)},
        "action": {"type": "string", "enum": list(_PIN_ACTIONS)},
    }
    if has_history:
        preference["source"] = {"type": "string", "enum": ["latest", "exchange"]}
    fields["preferences"] = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": preference,
            "required": list(preference),
            "additionalProperties": False,
        },
    }
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def _page_spans(prompt):
    """Only offer literal numeric spans that could refer to physical pages."""
    spans = {}
    for match in _NUMBER_SPAN.finditer(prompt):
        if re.search(r"\b(?:chapter|section)\s+$", prompt[:match.start()], re.I):
            continue
        spans[match[0]] = (int(match[1]), int(match[2] or match[1]))
        if len(spans) > 16:
            return {}
    return spans


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate fields.")
    return fields


def _pin_actions(items, mode, fields):
    if not isinstance(items, list) or len(items) > len(SCOPE_NODES):
        raise ValueError("Return preferences as an array with at most one change per scope.")
    actions = {}
    for item in items:
        if not isinstance(item, dict) or item.keys() != fields.keys():
            raise ValueError("Each preference needs exactly these fields: " + ", ".join(fields))
        for key, field in fields.items():
            if item[key] not in field["enum"]:
                raise ValueError(f"Use one of these choices for {key}: {json.dumps(field['enum'])}.")
        scope = item["scope"]
        if scope == "current":
            scope = mode
        if scope in actions:
            raise ValueError(
                f"Scope {scope} appears twice. Describe its final change in one action. "
                "A reset already includes the new defaults. Keep other requested scopes."
            )
        if scope not in SCOPE_NODES:
            raise ValueError("Choose a single action per valid preference scope.")
        actions[scope] = item["action"]
    return actions


def _parse(reply, choices, mode, ranges, spans, question, schema):
    text = reply.strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", text, re.I | re.S)
    try:
        data = json.loads(fenced[1] if fenced else text, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise ValueError("Return one JSON object, with no explanation.") from None
    fields = schema["required"]
    if not isinstance(data, dict) or data.keys() != set(fields):
        raise ValueError("Include exactly these fields: " + ", ".join(fields))
    for key, values in choices.items():
        if data[key] not in values:
            raise ValueError(f"Use one of these choices for {key}: {json.dumps(values)}.")

    preference_fields = schema["properties"]["preferences"]["items"]["properties"]
    actions = _pin_actions(data["preferences"], mode, preference_fields)
    services = data.get("services", [])
    if not isinstance(services, list) or any(
            name not in schema["properties"]["services"]["items"]["enum"] for name in services):
        raise ValueError("Choose only listed services, or return an empty array.")
    clarification = ""
    if "uncertain" in actions.values():
        clarification = "Which preference would you like to change, and for which mode?"
        actions.clear()

    document = data["document"]
    read = document != "none"
    if document in spans:
        ranges = (spans[document],)
    record_request = ""
    if "delivery" in choices:
        # Excerpts only disambiguate a separate write during an export. A
        # copied question in this field cannot authorize or block a lookup.
        excerpts = data["recordRequests"]
        if not isinstance(excerpts, list) or not all(isinstance(s, str) for s in excerpts):
            raise ValueError("Use an array of strings for recordRequests.")
        if data["records"] == "write" and data["delivery"] != "none":
            record_request = _record_instructions(question, excerpts)
    return Intent(scopes=tuple(actions), pin_actions=tuple(actions.items()),
                  preference_from_history=any(item.get("source") == "exchange" for item in data["preferences"]),
                  record_request=record_request, services=tuple(dict.fromkeys(services)),
                  note_lookup=data["noteLookup"] == "read",
                  records=data["records"], web=data["web"] == "search",
                  read=read, ranges=tuple(ranges) if read else (), clarification=clarification,
                  delivery=data.get("delivery", "none"), whole_document=document == "whole")


class IntentResolver:
    """One interpretation per turn, including any re-entry from a native tool call."""

    def __init__(self):
        self.result = None

    def resolve(self, question, mode, ask, done, *, pdf_creator=False, services=(), has_history=False):
        from desktop.tutor import _page_ranges

        if self.result is not None:
            done(self.result, "")
            return
        prompt = classification_text(question)
        ranges = _page_ranges(prompt)
        choices = dict(_CHOICES)
        if pdf_creator:
            choices["delivery"] = ("none", "file", "file_and_chat")
        spans = {} if ranges else _page_spans(prompt)
        if spans:
            # One choice prevents contradictory decisions (e.g. "no document"
            # alongside a page number copied from an arithmetic exercise).
            choices["document"] = (*choices["document"], *spans)
            prompt += ('\n\n[Grove: For a physical page selection, set document to the requested '
                       'page span itself. For ordinary problems, document is "none".]')
        elif ranges:
            prompt += ('\n\n[Grove: Physical page references detected. Choose document "read" '
                       'if the learner wants to use those pages.]')

        schema = _schema(choices, services, has_history)

        def finish(intent):
            self.result = intent
            done(intent, "")

        def classify(correction="", *, structured=True):
            def complete(reply, error):
                if error:
                    # Some compatible endpoints reject structured output. A real
                    # outage, rate limit or context error belongs to the provider.
                    unsupported = re.search(r"HTTP (?:400|422)|response_format|json_schema|structured output",
                                            error, re.I)
                    if not correction and unsupported and not re.search(r"HTTP (?:429|5\d\d)|context limit", error, re.I):
                        classify("Return the JSON object directly.", structured=False)
                    else:
                        done(None, error)
                    return
                try:
                    result = _parse(reply, choices, mode, ranges, spans, question, schema)
                except ValueError as exc:
                    if not correction:
                        classify(str(exc))
                        return
                    finish(Intent(clarification="I couldn't determine the requested actions. "
                                                "Could you rephrase what you want me to do?"))
                    return
                finish(result)

            message = prompt
            if correction:
                message += "\n\n[Grove: " + correction + "]"
            ask(message, complete, schema if structured else None)

        if not prompt.strip():
            finish(Intent())
            return
        classify()
