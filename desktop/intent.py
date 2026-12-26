"""Interpret one learner turn. The result is a request, never a tool call or a grant."""
import json
import re
from dataclasses import dataclass

from desktop.memory import SCOPE_NODES


_CHOICES = {
    "preference": ("none", *SCOPE_NODES, "current", "multiple", "uncertain"),
    "records": ("none", "write", "read", "cancel"),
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


# Standard physical references are parsed mechanically. For unfamiliar labels
# let the model select a literal span. Never give it a free numeric field.
_NUMBER_SPAN = re.compile(
    r"(?<![\w.])(\d{1,7})(?:\s*(?:[-–—]|to|through)\s*(?:[^\W\d_]+\.?\s+)?(\d{1,7}))?(?!\w)",
    re.I)


def _schema(choices):
    fields = {key: {"type": "string", "enum": list(values)} for key, values in choices.items()}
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


def _parse(reply, choices, mode, scopes, ranges, spans):
    text = reply.strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", text, re.I | re.S)
    try:
        data = json.loads(fenced[1] if fenced else text, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise ValueError("Return one JSON object, with no explanation.") from None
    if not isinstance(data, dict) or data.keys() != choices.keys():
        raise ValueError("Include exactly these fields: " + ", ".join(choices))
    for key, values in choices.items():
        if data[key] not in values:
            raise ValueError(f"Use one of these choices for {key}: {json.dumps(values)}.")

    target = data["preference"]
    if target == "current":
        target = mode
    clarification = ""
    if target == "uncertain":
        clarification = "Which preference would you like to change, and for which mode?"
    if target in ("none", "uncertain"):
        scopes = ()
    elif target == "multiple":
        if len(scopes) < 2:
            raise ValueError("Use multiple only for several explicitly named preference targets.")
    elif target not in SCOPE_NODES:
        raise ValueError("Choose a supported preference target.")
    else:
        scopes = (target,)

    document = data["document"]
    read = document != "none"
    if document in spans:
        ranges = (spans[document],)
    return Intent(scopes=scopes, records=data["records"], web=data["web"] == "search",
                  read=read, ranges=tuple(ranges) if read else (), clarification=clarification,
                  delivery=data.get("delivery", "none"), whole_document=document == "whole")


class IntentResolver:
    """One interpretation per turn, including any re-entry from a native tool call."""

    def __init__(self):
        self.result = None

    def resolve(self, question, mode, ask, done, *, pdf_creator=False):
        from desktop.tutor import _page_ranges, preference_scopes

        if self.result is not None:
            done(self.result, "")
            return
        prompt = classification_text(question)
        ranges = _page_ranges(prompt)
        scopes = preference_scopes(prompt)
        choices = dict(_CHOICES)
        if pdf_creator:
            choices["delivery"] = ("none", "file", "file_and_chat")
        # The model decides whether the user asked for a lasting change.
        # If the pin labels are explicit, offer only valid destinations.
        if scopes:
            target = "multiple" if len(scopes) > 1 else scopes[0]
            choices["preference"] = ("none", target, "uncertain")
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
        if len(scopes) > 1:
            prompt += ("\n\n[Grove: Named scopes: " + ", ".join(scopes)
                       + ". If asked to edit these preferences, choose multiple. "
                       "If no persistent change was requested, choose none.]")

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
                    result = _parse(reply, choices, mode, scopes, ranges, spans)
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
            ask(message, complete, _schema(choices) if structured else None)

        if not prompt.strip():
            finish(Intent())
            return
        classify()
