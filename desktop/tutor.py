"""Course-memory routing for tutoring chats.

Per-chat opt-in preflight: before a tutor answer, a bounded tutorroute worker
consults course records (never the pinned preference branch), then the harness
passes structured session context to the ordinary streaming tutor worker. Active
records are per stable chat index, shared across modes and invalidated whenever
memory changes. A learner-supplied missing rule can be captured through an
independent staged organizer restricted to new course notes; nothing is ever
committed without explicit approval and a successful database write.
"""
import json
import time
import re
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

ROUTE_TIMEOUT_MS = 480_000
# mechanical reading pipeline: coverage questions on a shelf document bypass
# the agentic step loop entirely — the batches are a for-loop, so the harness
# drives them and the model only ever writes notes. Every failure mode of the
# agentic loop (ready-spam, navigation confusion, parse failures) was a
# decision failure; there are no decisions here.
PIPELINE_BATCH_VISION = 12   # pages per batch with images (~1170 tok each)
PIPELINE_BATCH_TEXT = 20     # extraction-only pages are far cheaper
PIPELINE_CONTEXT_HEADROOM = 5000   # compress when this close to the window
PIPELINE_DEFAULT_WINDOW = 24576    # local vllm max-model-len; conservative for cloud  # thinking-on steps measure in minutes, not seconds — generation alone hit 119s of the old 120s budget
# thinking continuity (item B): the model's own step thinking is carried inside
# one request only — never provider-specific blocks, always plain text
THINKING_CARRY_STEPS = 12     # every step of the turn contributes (12 is the step cap)
THINKING_CARRY_CHARS = 1500   # per-step cap, tail kept (the conclusion lives there)
THINKING_CARRY_TOTAL = 12000  # combined cap; 12 steps × their tails fit in practice
THINKING_INTERRUPT_CHARS = 2000  # interrupted thinking cap, used once


def _is_context_overflow(error):
    """Provider context-overflow shapes across Ollama/OpenAI-compatible/Gemini/
    OpenRouter/Cloudflare/Anthropic — small tested table, no summarising."""
    low = (error or "").lower()
    shapes = ("context length", "maximum context", "too many tokens", "context window",
              "exceeds the context", "context overflow", "num_ctx", "reduce the length",
              "maximum number of tokens", "prompt is too long", "exceeds the limit",
              "context_length_exceeded", "request too large", "input is too long")
    return any(shape in low for shape in shapes)


ROUTE_OPEN_ROUNDS = 4
ROUTE_OPEN_PER_ROUND = 4

from desktop.memory import SCOPE_NODES
from desktop.qtutil import delete_later



_CODE = re.compile(r'(?<!\w)([^\W\d_]{2,})[\s\-\u2010-\u2015]*([0-9]+)(?!\w)', re.UNICODE)


def _codes(text):
    return set(_CODE.findall(text.casefold()))


def _leading_code(title):
    """The normalized (letters, digits) course code a title STARTS with, or None.
    'MICA-17 Convention' -> ('mica', '17'); 'MICA-170 x' -> ('mica', '170');
    'Readings for MICA-17' -> None (the code is not the title's own identity)."""
    match = _CODE.match((title or "").casefold())
    return (match.group(1), match.group(2)) if match else None


_FOLLOWUP = re.compile(r'\b(try again|retry|check (?:your )?memory|in your memory|search again)\b', re.I)

_FILLER = {
    # generic request/grammar words plus domain-generic nouns that never
    # discriminate one record from another (analysis, procedure, skill…)
    "question", "analysis", "procedure", "skill", "exercise", "report", "reading",
    "teach", "learn", "explain", "the", "a", "an", "of", "for", "in", "on", "to", "and",
    "me", "my", "your", "you", "please", "what", "how", "why", "when", "where", "who",
    "is", "are", "was", "were", "do", "does", "did", "can", "could", "should", "would",
    "will", "shall", "may", "might", "must", "with", "without", "about", "into", "over",
    "under", "again", "try", "check", "search", "look", "find", "show", "tell", "give",
    "make", "use", "using", "solve", "it", "its", "this", "that", "these", "those",
    "there", "their", "they", "them", "we", "us", "our", "have", "has", "had", "be",
    "been", "being", "not", "no", "yes", "if", "then", "than", "as", "at", "by", "so",
    "or", "but", "i", "help", "need", "want", "know", "think", "get", "got", "supposed",
    "solving", "auditing", "method", "step", "steps",
}


def _tokens(text):
    """Unicode word tokens, casefolded, with light singular normalization and
    nodal/nodes/node unified — no stemming beyond that."""
    out = []
    for word in re.findall(r"[^\W\d_]+(?:\d+)?|\d+", (text or "").casefold()):
        if word in ("nodal", "nodes", "node"):
            out.append("node")
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss") and word not in _FILLER:
            out.append(word[:-1])
        else:
            out.append(word)
    return out


def _significant(tokens):
    return [t for t in tokens if len(t) >= 3 and t not in _FILLER]


MEMORY_OPEN = "<memory_request>"
MEMORY_CLOSE = "</memory_request>"

_RAW_OPEN = re.compile(r'<raw name="([^"]+)">')


def _strip_one_newline(text):
    # verbatim content minus one leading and one trailing newline
    if text.startswith("\n"):
        text = text[1:]
    if text.endswith("\n"):
        text = text[:-1]
    return text


def _raw_blocks(trailing):
    """Parse trailing <raw name="X">...</raw> blocks after the step JSON object.
    Returns (blocks, ok): ok is False when the trailing text is neither blank
    nor well-formed raw blocks. A single block's content may itself contain
    '<raw' text — its closing tag is the LAST one; multiple differently named
    blocks are accepted only when nothing nested makes them ambiguous."""
    if not trailing.strip():
        return {}, True
    openings = list(_RAW_OPEN.finditer(trailing))
    if not openings or trailing[:openings[0].start()].strip():
        return {}, False
    if len(openings) == 1:
        opening = openings[0]
        close = trailing.rfind("</raw>")
        if close < opening.end():
            return {}, False
        if trailing[close + len("</raw>"):].strip():
            return {}, False
        return {opening.group(1): _strip_one_newline(trailing[opening.end():close])}, True
    blocks = {}
    pos = 0
    for opening in openings:
        if opening.start() != pos:
            return {}, False  # gaps or reordering make the sequence ambiguous
        endtag = trailing.find("</raw>", opening.end())
        if endtag < 0:
            return {}, False
        content = trailing[opening.end():endtag]
        name = opening.group(1)
        if "<raw" in content or name in blocks:
            return {}, False  # nested openings or duplicate names are ambiguous
        blocks[name] = _strip_one_newline(content)
        pos = endtag + len("</raw>")
    if trailing[pos:].strip():
        return {}, False
    return blocks, True


# --- tolerant native tool-call forms ---------------------------------------
# Small models sometimes emit their native tool-call syntax instead of the
# JSON action the instructions ask for: wrapped forms like
# <|tool_call>call:latex.create_pdf{code: "..."}<tool_call|> or
# <tool_call>{"name": ...}</tool_call>, bare call:name{...} lines, or plain
# JSON shapes such as {"name": .., "arguments": ..}. These helpers convert
# what they can into the normal {"action":"call", ...} shape; conversion
# never bypasses validation, approval or execution.

_NATIVE_WRAPPERS = (("<|tool_call>", "<tool_call|>"), ("<tool_call>", "</tool_call>"))


def looks_like_native_call(text):
    """True when a reply carries a native tool-call wrapper or a bare
    call:NAME line — used to pick the corrective note, never to execute."""
    body = (text or "").strip()
    if "<|tool_call" in body or "<tool_call>" in body or "<call:" in body:
        return True
    return re.match(r"call:[A-Za-z0-9_.-]+\s*\{", body) is not None


def _read_native_args(body):
    """Forgiving reader for native argument bodies: unquoted keys, values as
    quoted strings that may span lines with backslashes kept verbatim (a
    closing quote only counts when what follows it is a comma, a brace or the
    end), or bare number/bool/null tokens. Returns a dict or None."""
    args = {}
    pos, n = 0, len(body)

    def skip(p):
        while p < n and body[p] in " \t\r\n,":
            p += 1
        return p

    pos = skip(pos)
    while pos < n:
        if body[pos] == "}":
            break
        if body[pos] in "\"'":
            quote = body[pos]
            end = body.find(quote, pos + 1)
            if end < 0:
                return None
            key = body[pos + 1:end]
            pos = end + 1
        else:
            match = re.match(r"[A-Za-z_][A-Za-z0-9_]*", body[pos:])
            if not match:
                return None
            key = match.group(0)
            pos += len(key)
        pos = skip(pos)
        if pos >= n or body[pos] != ":":
            return None
        pos = skip(pos + 1)
        if pos < n and body[pos] in "\"'":
            quote = body[pos]
            pos += 1
            start = pos
            scan = start
            value = None
            while scan < n:
                at = body.find(quote, scan)
                if at < 0:
                    return None
                look = at + 1
                while look < n and body[look] in " \t\r\n":
                    look += 1
                if look >= n or body[look] in ",}":
                    value = body[start:at]
                    pos = at + 1
                    break
                scan = at + 1
            if value is None:
                return None
            args[key] = value
        else:
            match = re.match(r"[^,}\s]+", body[pos:])
            if not match:
                return None
            token = match.group(0)
            pos += len(token)
            if token in ("true", "false"):
                args[key] = token == "true"
            elif token == "null":
                args[key] = None
            else:
                try:
                    args[key] = int(token)
                except ValueError:
                    try:
                        args[key] = float(token)
                    except ValueError:
                        args[key] = token
        pos = skip(pos)
    return args


def _read_native_attrs(body, pos=0):
    """Forgiving attribute reader for <call:NAME attr="value" ...> forms:
    double-quoted values may span lines with raw backslashes — a closing
    quote only counts when followed by whitespace plus another attribute, by
    '>' or '/>', or by the end. Returns (args, endpos, self_closed) or
    (None, pos, False)."""
    args = {}
    n = len(body)
    while pos < n:
        while pos < n and body[pos] in " \t\r\n":
            pos += 1
        if pos >= n:
            return None, pos, False
        if body.startswith("/>", pos):
            return args, pos + 2, True
        if body[pos] == ">":
            return args, pos + 1, False
        match = re.match(r"[A-Za-z_][A-Za-z0-9_]*", body[pos:])
        if not match:
            return None, pos, False
        key = match.group(0)
        pos += len(key)
        while pos < n and body[pos] in " \t\r\n":
            pos += 1
        if pos >= n or body[pos] != "=":
            return None, pos, False
        pos += 1
        while pos < n and body[pos] in " \t\r\n":
            pos += 1
        if pos >= n or body[pos] not in "\"'":
            return None, pos, False
        quote = body[pos]
        pos += 1
        start = pos
        scan = pos
        value = None
        while scan < n:
            at = body.find(quote, scan)
            if at < 0:
                return None, pos, False
            look = at + 1
            probe = look
            while probe < n and body[probe] in " \t\r\n":
                probe += 1
            closes = (probe >= n or body[probe] == ">" or body.startswith("/>", probe)
                      or re.match(r"[A-Za-z_][A-Za-z0-9_]*\s*=", body[probe:]) is not None)
            if closes:
                value = body[start:at]
                pos = at + 1
                break
            scan = at + 1
        if value is None:
            return None, pos, False
        args[key] = value
    return None, pos, False


def _resolve_tool_name(name, tools):
    names = [entry.get("name") for entry in tools or [] if isinstance(entry.get("name"), str)]
    if name in names:
        return name
    matches = [n for n in names if n.split(".")[-1] == name or n.endswith("." + name)]
    if len(matches) == 1:
        return matches[0]
    return name  # unresolved: validation reports the unknown tool honestly


def _map_native_arguments(schema, arguments):
    """When the schema has exactly one required string argument and the model
    used a wrong key for it (code/latex/content/text or any single non-schema
    string key), rename it. Anything else is left for honest validation."""
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    strings = [k for k in required
               if isinstance(properties.get(k), dict) and properties[k].get("type") == "string"]
    missing = [k for k in strings if k not in arguments]
    if not missing:
        return arguments
    # the document argument of real tools is the long-text one — pick it by
    # name when several required strings exist (title + source), otherwise
    # fall back to a lone required string
    preferred = [k for k in missing if k in ("source", "content", "text", "body", "document", "latex", "markdown")]
    if len(preferred) == 1:
        target = preferred[0]
    elif len(strings) == 1:
        target = missing[0] if len(missing) == 1 else ""
    else:
        return arguments
    if not target:
        return arguments
    candidates = [k for k in ("code", "latex", "content", "text", "body", "document")
                  if k in arguments and isinstance(arguments[k], str)]
    if not candidates:
        extra = [k for k, v in arguments.items() if isinstance(v, str) and k not in properties]
        if len(extra) == 1:
            candidates = extra
    if len(candidates) != 1:
        return arguments
    mapped = dict(arguments)
    mapped[target] = mapped.pop(candidates[0])
    return mapped


def _build_native_call(name, arguments, tools):
    resolved = _resolve_tool_name(name, tools)
    schema = {}
    for entry in tools or []:
        if entry.get("name") == resolved:
            schema = entry.get("input_schema") or {}
            break
    arguments = _map_native_arguments(schema, dict(arguments))
    return {"action": "call", "tool": resolved, "arguments": arguments}


def _normalize_call_shape(parsed, tools):
    """JSON shapes models produce without the action wrapper:
    {"name": .., "arguments": ..}, {"tool_call": {...}}, {"tool": .., ...}."""
    if not isinstance(parsed, dict):
        return None
    inner = parsed
    if isinstance(inner.get("tool_call"), dict):
        inner = inner["tool_call"]
    name = inner.get("name") or inner.get("tool")
    if not isinstance(name, str) or not name:
        return None
    arguments = inner.get("arguments")
    if arguments is None:
        arguments = inner.get("parameters", inner.get("args"))
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return None
    return _build_native_call(name, arguments, tools)


def convert_native_call(text, tools):
    """Convert a native-form tool call to the normal action shape, or None.
    Only single calls are converted; anything extra around them is dropped
    deliberately — validation still decides whether the call may run."""
    body = (text or "").strip()
    inner = ""
    for opener, closer in _NATIVE_WRAPPERS:
        if opener in body:
            seg = body.split(opener, 1)[1]
            inner = seg.split(closer, 1)[0] if closer in seg else seg
            break
    if not inner:
        inner = body
    inner = inner.strip()
    xmlish = re.match(r"<call:([A-Za-z0-9_.-]+)", inner)
    if xmlish:
        args, endpos, self_closed = _read_native_attrs(inner, xmlish.end())
        if args is None:
            return None
        if not self_closed:
            # a paired form carries its body until </call>; the arguments are
            # the attributes either way and any inner text is dropped
            close = inner.find("</call>", endpos)
            if close < 0 and not inner[endpos:].strip().startswith("<"):
                pass  # unterminated but the attributes parsed — still usable
        return _build_native_call(xmlish.group(1), args, tools)
    match = re.match(r"call:([A-Za-z0-9_.-]+)\s*\{", inner)
    if match:
        start = match.end() - 1
        endpos = inner.rfind("}")
        if endpos <= start:
            return None
        args = _read_native_args(inner[start + 1:endpos])
        if args is None:
            return None
        return _build_native_call(match.group(1), args, tools)
    if inner.startswith("{"):
        try:
            parsed = json.JSONDecoder().raw_decode(inner)[0]
        except (ValueError, RecursionError):
            endpos = inner.rfind("}")
            if endpos <= 0:
                return None
            args = _read_native_args(inner[1:endpos])
            if args is None or "name" not in args:
                return None
            name = args.pop("name")
            arguments = args.get("arguments") if isinstance(args.get("arguments"), dict) else {
                k: v for k, v in args.items() if k != "arguments"}
            return _build_native_call(str(name), arguments, tools)
        return _normalize_call_shape(parsed, tools)
    return None


def _strip_callxml(out):
    """Drop one <call:NAME ...> segment per pass: either self-closing (ends at
    the first '/>' outside quotes) or paired (ends at '</call>', or the end)."""
    start = out.find("<call:")
    if start < 0:
        return out, False
    pos = start + len("<call:")
    in_quote = ""
    end = -1
    selfclose = -1
    while pos < len(out):
        ch = out[pos]
        if in_quote:
            if ch == in_quote:
                in_quote = ""
        elif ch in "\"'":
            in_quote = ch
        elif out.startswith("/>", pos):
            selfclose = pos + 2
            break
        elif ch == ">":
            close = out.find("</call>", pos)
            end = len(out) if close < 0 else close + len("</call>")
            break
        pos += 1
    if selfclose >= 0:
        end = selfclose
    if end < 0:
        end = len(out)
    return out[:start] + out[end:], True


def strip_native_wrappers(text):
    """Remove native tool-call wrapper segments from final-answer text; what
    remains is the visible reply (possibly empty)."""
    out = text or ""
    changed = True
    while changed:
        changed = False
        for opener, closer in _NATIVE_WRAPPERS:
            start = out.find(opener)
            if start < 0:
                continue
            end = out.find(closer, start)
            end = len(out) if end < 0 else end + len(closer)
            out = out[:start] + out[end:]
            changed = True
        out, stripped_xml = _strip_callxml(out)
        changed = changed or stripped_xml
    return out.strip()



def scope_from_question(question):
    """Explicit numeric scope in the request: 'first 10 pages', 'pages 5-15'.
    Returns (start, end) or None when the request is unscoped."""
    qlow = question.lower()
    m = re.search(r"first\s+(\d+)\s+(?:pages?|slides?)", qlow)
    if m:
        return (1, int(m.group(1)))
    m = re.search(r"pages?\s+(\d+)\s*(?:-|–|to)\s*(\d+)", qlow)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    return None


def scope_end_from_question(question):
    scope = scope_from_question(question)
    return scope[1] if scope else None


def coverage_intent(question):
    """The request asks for a whole document/chapter — 'summarise chapter 4',
    'explain the document'. Conservative: targeted lookups ('what does it say
    about multiplexers') must not match, or the reading plan would commit the
    turn to coverage the user never asked for."""
    qlow = question.lower()
    verb = re.search(r"(summar|review|overview|walk.?through|cover\b|explain|teach|key (ideas|points|concepts)|main (ideas|points|concepts))", qlow)
    whole = re.search(r"(chapter|document|book|slides?|pdf|pages?|whole|entire)", qlow)
    partial = re.search(r"(section|about|part of|only|just the)", qlow)
    return bool(verb and whole and not partial)


def reading_plan_sync(state, question):
    """Harness-kept reading plan. For a coverage request on a shelf document
    the batch plan is mechanical (batches of 6 up to the target), so the
    harness seeds it and reconciles every status against ground truth — the
    pages actually presented. The model cannot drop these items or mark them
    done falsely; its own non-reading tasks pass through untouched. What the
    model sees in yourTasks is therefore fact, and the first incomplete item
    IS the next action — the plan does the double-checking so the model only
    executes."""
    if not coverage_intent(question):
        return
    shelf = state.get("shelf") or []
    docs = [(str(i["id"]), int(i["count"])) for i in shelf
            if i.get("id") and i.get("count") and int(i["count"]) > 6]
    if not docs:
        return
    presented = state.get("presented_pages") or set()
    started = [d for d in docs if any(i == d[0] for (i, _) in presented)]
    if started:
        book_id, total = started[0]
    elif len(docs) == 1:
        book_id, total = docs[0]
    else:
        return  # several unread candidates — wait until the model picks one
    scope = scope_from_question(question)
    target = min(scope[1], total) if scope else total
    start = max(1, scope[0]) if scope else 1
    batches = []
    while start <= target:
        stop = min(start + 5, target)
        batches.append((start, stop))
        start = stop + 1
    if len(batches) < 2:
        return
    batch_labels = {"read pages %d-%d" % (s, e) for (s, e) in batches}
    own = [t for t in (state.get("tasks") or [])
           if t.get("task", "").strip().lower() not in batch_labels
           and not re.match(r"read pages?\s*\d+", t.get("task", "").strip().lower())]
    plan = []
    first_open = True
    for (s, e) in batches:
        have = all((book_id, p) in presented for p in range(s, e + 1))
        if have:
            status = "done"
        elif first_open:
            status = "doing"
            first_open = False
        else:
            status = "pending"
        plan.append({"task": "Read pages %d-%d" % (s, e), "status": status})
    plan.extend(own[:4])
    state["tasks"] = plan[:8]


class NativeCallStripper:
    """Incremental stream filter dropping native tool-call wrappers from the
    final answer as it streams, so raw model syntax never reaches the bubble.
    Same holdback approach as MemoryRequestFilter: a suffix that could still
    become an opener is held until more text arrives."""

    OPENERS = tuple(op for op, _cl in _NATIVE_WRAPPERS) + ("<call:",)
    CLOSERS = tuple(cl for _op, cl in _NATIVE_WRAPPERS)
    # a <call:NAME .../> segment may end self-closed; paired forms end at
    # </call>. Quote-blindness inside attribute values is accepted, same as
    # the other wrappers.
    XML_CLOSERS = ("/>", "</call>")

    def __init__(self):
        self.pending = ""
        self.suppressing = False
        self.stripped = False
        self.xml = False

    def _opener_at(self, text):
        for opener in self.OPENERS:
            at = text.find(opener)
            if at >= 0:
                return at, opener
        return -1, ""

    def feed(self, text):
        if not text:
            return ""
        self.pending += text
        visible = []
        while self.pending:
            if self.suppressing:
                closers = self.XML_CLOSERS if self.xml else self.CLOSERS
                closer = min((c for c in closers if c in self.pending),
                             key=lambda c: self.pending.find(c), default=None)
                if closer is None:
                    if len(self.pending) > 65536:
                        self.pending = ""  # unterminated junk: stop buffering forever
                        self.suppressing = False
                        self.xml = False
                    break
                self.pending = self.pending.split(closer, 1)[1]
                self.suppressing = False
                self.xml = False
                continue
            at, opener = -1, ""
            positions = [(self.pending.find(op), op) for op in self.OPENERS if self.pending.find(op) >= 0]
            if positions:
                at, opener = min(positions)
                visible.append(self.pending[:at])
                self.pending = self.pending[at + len(opener):]
                self.suppressing = True
                self.xml = opener == "<call:"
                self.stripped = True
                continue
            hold = 0
            longest = max(len(op) for op in self.OPENERS)
            tail = self.pending[-longest:]
            for k in range(min(longest - 1, len(self.pending)), 0, -1):
                suffix = self.pending[len(self.pending) - k:]
                if any(op.startswith(suffix) for op in self.OPENERS):
                    hold = k
                    break
            emit = len(self.pending) - hold
            if emit:
                visible.append(self.pending[:emit])
                self.pending = self.pending[emit:]
            break
        return "".join(visible)

    def finish(self):
        """End of stream: anything still pending while NOT suppressing is
        visible text; a dangling suppressed tail stays dropped."""
        tail = "" if self.suppressing else self.pending
        self.pending = ""
        return tail, self.stripped


class StepJsonFilter:
    """Incremental stream filter for the final answer: small models sometimes
    answer with a step-protocol JSON object ({"action":"ready",...}) instead of
    prose, because the lookup phase saturated the context with that shape.
    While the reply could still become such an object the text is held back;
    once confirmed it is suppressed wholesale and the user-facing text trapped
    inside is recovered at finish. A reply that diverges from the shape is
    ordinary prose and flushes through, a few tokens late at most."""

    TEMPLATE = '{"action"'

    def __init__(self):
        self.pending = ""
        self.state = "undecided"  # undecided | passthrough | suppressing

    def _head_state(self, buf):
        s = buf.lstrip()
        if s.startswith("`"):
            # lenient skip of a partial or complete opening fence — analysis
            # only, the buffered text itself is never modified
            rest = s.lstrip("`")
            low = rest.lower()
            if not rest:
                return "prefix"  # only backticks so far
            if low.isalpha() and "json".startswith(low):
                return "prefix"  # inside the fence language word
            if low.startswith("json"):
                rest = rest[4:]
            s = rest.lstrip()
            if not s:
                return "prefix"  # fence complete, nothing after it yet
        compact = re.sub(r"\s+", "", s)
        if compact.startswith(self.TEMPLATE):
            return "match"
        if len(compact) < len(self.TEMPLATE) and self.TEMPLATE.startswith(compact):
            return "prefix"
        return "no"

    def feed(self, text):
        if not text:
            return ""
        if self.state == "passthrough":
            return text
        if self.state == "suppressing":
            self.pending += text
            return ""
        self.pending += text
        head = self._head_state(self.pending)
        if head == "match":
            self.state = "suppressing"
            return ""
        if head == "prefix":
            return ""
        self.state = "passthrough"
        out, self.pending = self.pending, ""
        return out

    def finish(self):
        """End of stream. Returns (visible_tail, trapped_text): trapped_text is
        the user-facing string recovered from inside a confirmed step object,
        or None when no object was suppressed."""
        pending, state = self.pending, self.state
        self.pending = ""
        self.state = "passthrough"
        if state != "suppressing":
            return pending, None
        text = pending.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"```\s*$", "", text)
        recovered = None
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                for key in ("answer", "text", "reason"):
                    value = obj.get(key)
                    if isinstance(value, str) and value.strip():
                        recovered = value.strip()
                        break
        except ValueError:
            m = re.search(r'"(?:answer|text|reason)"\s*:\s*"((?:[^"\\]|\\.)*)', text)
            if m:
                try:
                    recovered = json.loads('"' + m.group(1) + '"').strip() or None
                except ValueError:
                    recovered = None
        return "", recovered


def shelf_catalog(items):
    """Model-facing shelf catalog: every item always listed (never dropped),
    outline capped per item — full caps when few items, one-line summaries
    when many — so the whole catalog stays inside a fixed budget."""
    entries = []
    many = len(items) > 8
    outline_cap = 2 if many else 12
    for item in items:
        outline = item.get("outline") or []
        if many:
            summary = "; ".join(str(o.get("title", ""))[:40] for o in outline[:3] if isinstance(o, dict))[:160]
            entry = {"id": item["id"], "title": item["title"], "pages": item["count"],
                     "type": item.get("kind") or "pdf"}
            if summary:
                entry["outline"] = summary
        else:
            # consecutive duplicate titles are extraction noise (slide decks
            # repeat the deck title on every page) — collapse them or the
            # outline is pure token cost with zero navigation value
            deduped = []
            for o in outline:
                if not isinstance(o, dict):
                    continue
                title = str(o.get("title", ""))
                if deduped and deduped[-1]["title"] == title:
                    continue
                deduped.append({"title": title, "page": o.get("page", 1)})
                if len(deduped) >= outline_cap:
                    break
            entry = {"id": item["id"], "title": item["title"], "pages": item["count"],
                     "type": item.get("kind") or "pdf",
                     "outline": deduped}
        entries.append(entry)
    # budget guard: outline entries shrink further if the catalog is still huge
    while len(json.dumps(entries, ensure_ascii=False)) > 3000 and any(
            isinstance(e.get("outline"), list) and len(e["outline"]) > 2 for e in entries):
        for entry in entries:
            if isinstance(entry.get("outline"), list) and len(entry["outline"]) > 2:
                entry["outline"] = entry["outline"][:max(2, len(entry["outline"]) - 4)]
    return entries


def _repair_json_escapes(text):
    """Small models writing math notes emit LaTeX inside JSON strings —
    \\oplus, \\times, \\} — and \\o is not a valid JSON escape, so strict
    decoding rejects genuinely correct work (measured: gemma-27b died twice
    on this in one turn and the whole task failed). The repair is not a
    guess: an invalid escape sequence has exactly one sensible reading, a
    literal backslash. Valid escapes (\\n \\t \\" \\\\ \\uXXXX ...) are
    untouched; only lone/invalid backslashes double up."""
    return re.sub(r'\\(?![\\"/bfnrt]|u[0-9a-fA-F]{4})', r'\\\\', text)



def _transcription_cache_file(doc_path):
    import hashlib
    cache_dir = Path.home() / ".local" / "share" / "grove" / "transcriptions"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    key = hashlib.sha256(str(doc_path).encode("utf-8")).hexdigest()[:16]
    return cache_dir / (key + ".json")


def load_transcriptions(doc_path):
    """Vision-model transcription is a durable asset: the document is immutable,
    so a faithful text rendering of each page never needs regenerating. First
    read pays the vision cost once; every later turn — and every follow-up
    question — runs on cheap text. Keyed by mtime+size; stale entries drop."""
    path = _transcription_cache_file(doc_path)
    if path is None:
        return {}, None
    try:
        stat = Path(doc_path).stat()
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("mtime_ns") == stat.st_mtime_ns and data.get("size") == stat.st_size:
            return {int(k): v for k, v in (data.get("pages") or {}).items()}, (stat.st_mtime_ns, stat.st_size)
    except Exception:
        pass
    try:
        stat = Path(doc_path).stat()
        return {}, (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return {}, None


def save_transcriptions(doc_path, key, pages):
    path = _transcription_cache_file(doc_path)
    if path is None or key is None or not pages:
        return
    try:
        existing = {}
        if path.exists():
            old_data = json.loads(path.read_text(encoding="utf-8"))
            if old_data.get("mtime_ns") == key[0] and old_data.get("size") == key[1]:
                existing = {int(k): v for k, v in (old_data.get("pages") or {}).items()}
        existing.update(pages)
        payload = {"path": str(doc_path), "mtime_ns": key[0], "size": key[1],
                   "pages": {str(k): v for k, v in existing.items()}}
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass



_window_cache = {}

def probe_context_window(provider):
    """The batch budget depends on the server's window, which is a deployment
    choice, not a model constant — measured: the local server dropped from
    24576 to 16384 between sessions and oversized batches failed every read.
    OpenAI-shaped servers report max_model_len in /models; anything unreachable
    or unparseable falls back conservative (local) or generous-but-capped
    (cloud — gemma-4 on cloudflare really serves 128k)."""
    key = json.dumps({k: provider.get(k) for k in ("api", "port", "host", "baseUrl", "name")}, sort_keys=True)
    if key in _window_cache:
        return _window_cache[key]
    window = 0
    try:
        import urllib.request
        port = provider.get("port")
        host = provider.get("host") or "127.0.0.1"
        if port:
            url = "http://{}:{}/v1/models".format(host, port)
            req = urllib.request.Request(url)
            token = provider.get("token") or provider.get("apiKey") or ""
            if token:
                req.add_header("Authorization", "Bearer " + str(token))
            with urllib.request.urlopen(req, timeout=4) as response:
                data = json.loads(response.read().decode("utf-8"))
            for entry in data.get("data") or []:
                length = entry.get("max_model_len")
                if isinstance(length, int) and length > 0:
                    window = length
                    break
    except Exception:
        window = 0
    if not window:
        local = bool(provider.get("port")) or "localhost" in str(provider.get("baseUrl") or "") or "127.0.0.1" in str(provider.get("baseUrl") or "")
        window = 16384 if local else 65536
    _window_cache[key] = window
    return window



def parse_step_reply(reply, tools=None):
    """One JSON object, optionally fenced, optionally followed by raw blocks.
    Native tool-call forms are converted to the normal call action when
    `tools` (the discovered tool context list) is given. Returns
    (parsed, raws, error) where error is "", "bad_escape" (invalid
    backslash escapes only) or "unparseable"."""
    text = (reply or "").strip()
    # small models emit a stray closing fence after the object with no opening
    # one — markdown habit, not content. A terminal fence line is noise either
    # way (raw blocks end with </raw>, never with a bare fence).
    if text.startswith("```"):
        newline = text.find("\n")
        if newline >= 0:
            inner = text[newline + 1:]
            close = inner.find("\n```")
            if close >= 0:
                text = (inner[:close] + inner[close + 4:]).strip()
    # small models emit a stray closing fence after the object with no opening
    # one — markdown habit, not content. A terminal fence line is noise either
    # way (raw blocks end with </raw>, never with a bare fence). Runs after the
    # paired-fence strip so a well-formed fence survives intact.
    text = re.sub(r"\n?```\s*$", "", text).strip()
    if not text.startswith("{"):
        converted = convert_native_call(text, tools)
        if converted is not None:
            return converted, {}, ""
        return None, {}, "unparseable"
    try:
        parsed, endpos = json.JSONDecoder().raw_decode(text)
    except (ValueError, RecursionError) as error:
        message = str(error).lower()
        if "escape" in message:
            repaired = _repair_json_escapes(text)
            if repaired != text:
                try:
                    parsed, endpos = json.JSONDecoder().raw_decode(repaired)
                except (ValueError, RecursionError):
                    converted = convert_native_call(text, tools)
                    if converted is not None:
                        return converted, {}, ""
                    return None, {}, "bad_escape"
            else:
                converted = convert_native_call(text, tools)
                if converted is not None:
                    return converted, {}, ""
                return None, {}, "bad_escape"
        else:
            return None, {}, "unparseable"
    if not isinstance(parsed, dict):
        return None, {}, "unparseable"
    raws, ok = _raw_blocks(text[endpos:])
    if not ok:
        # Cline's parser-tolerance lesson, measured in the wire captures: small
        # models emit a valid first action then aspirational noise — a second
        # JSON object ("ready" after "page"), commentary, markdown. The first
        # object is genuinely correct work; rejecting it discards the read and
        # confuses the model (it then skips ahead, leaving gaps). Accept the
        # first object and drop noise that contains no raw-block content; a
        # mangled <raw> block still fails because real content is at stake.
        trailing = text[endpos:]
        if "<raw" in trailing:
            return None, {}, "unparseable"
        raws = {}
    if "action" not in parsed:
        converted = _normalize_call_shape(parsed, tools)
        if converted is not None:
            return converted, raws, ""
    return parsed, raws, ""



def _close_invocation(invocation):
    """Stamp the elapsed milliseconds once — the ~20 call sites all did this
    arithmetic inline."""
    invocation["ms"] = int((time.monotonic() - invocation.get("t0", time.monotonic())) * 1000)
    invocation["running"] = False


class MemoryRequestFilter:
    """Incremental stripper for the tutor's memory-agent handoff block.

    feed(text) returns only visible text: a suffix that could still become the
    opening tag is held back (the tag may be split across streamed chunks), and
    everything from the opening tag onward is suppressed. finish() validates
    exactly one closed, nonempty, bounded block with only whitespace after it
    and returns (tail, request): tail is held-back text that never became a
    tag and must still be emitted, request is the validated instruction or
    None. `malformed` is True when a block was started but failed validation."""

    def __init__(self, enabled):
        self.enabled = bool(enabled)
        self.pending = ""
        self.suppressing = False
        self.collected = ""
        self.malformed = False

    def feed(self, text):
        if not self.enabled or not text:
            return text if not self.enabled else ""
        self.pending += text
        visible = []
        while self.pending:
            if self.suppressing:
                self.collected += self.pending
                self.pending = ""
                break
            index = self.pending.find(MEMORY_OPEN)
            if index >= 0:
                visible.append(self.pending[:index])
                self.pending = self.pending[index + len(MEMORY_OPEN):]
                self.suppressing = True
                continue
            # no complete opening tag: hold back the longest suffix that is a
            # proper prefix of it — everything before that is safe to show
            hold = 0
            for k in range(min(len(MEMORY_OPEN) - 1, len(self.pending)), 0, -1):
                if self.pending.endswith(MEMORY_OPEN[:k]):
                    hold = k
                    break
            emit = len(self.pending) - hold
            if emit:
                visible.append(self.pending[:emit])
                self.pending = self.pending[emit:]
            break
        return "".join(visible)

    def finish(self):
        if not self.enabled:
            return "", None
        if not self.suppressing:
            tail = self.pending
            self.pending = ""
            return tail, None
        body = self.collected
        closing = body.find(MEMORY_CLOSE)
        content = body[:closing] if closing >= 0 else ""
        rest = body[closing + len(MEMORY_CLOSE):] if closing >= 0 else body
        request = None
        if (closing >= 0 and not rest.strip()
                and MEMORY_OPEN not in content and MEMORY_CLOSE not in content):
            candidate = content.strip()
            if 0 < len(candidate) <= 2000:
                request = candidate
        if request is None:
            self.malformed = True  # a block existed but was not a valid handoff
        return "", request


def _sanitize(error, cloud):
    low = error.lower()
    status = re.search(r"http status:?\s*(\d{3})", low) or re.search(r"cloud provider returned http (\d{3})", low)
    if status:
        return "The provider returned HTTP " + status.group(1) + "."
    if "connection refused" in low or "failed to connect" in low:
        return "Could not reach the provider."
    if "timed out" in low or "timeout" in low:
        return "The provider did not respond in time."
    if cloud:
        return "The cloud provider request failed."
    return "The provider request failed."


def _visible_node(node):
    """Copy of an inspected node with the pinned preference branch removed from
    its child listing: course routing never reveals even pin titles."""
    if not node:
        return node
    visible = dict(node)
    visible["children"] = [c for c in node.get("children", [])
                           if c["id"] != "pinned" and not c["id"].startswith("pin:")]
    return visible


def _filter_node(node, foreign):
    """Copy with foreign (unrelated coded-branch) children removed from the
    listing: the router cannot even see their titles after a topic shift."""
    if not node or not foreign:
        return node
    visible = dict(node)
    visible["children"] = [c for c in node.get("children", []) if c["id"] not in foreign]
    return visible


def course_ops_allowed(ops):
    """The missing-rule capture path may only ever add new course content:
    create operations for notes or folders (optionally nested). No pins,
    edits, links or unlinks, ever."""
    if not isinstance(ops, list) or not ops:
        return False
    for op in ops:
        if not isinstance(op, dict) or op.get("op") != "create":
            return False
        if op.get("kind") not in ("note", "folder"):
            return False
    return True


class CourseChat:
    def __init__(self):
        self.enabled = False
        self.explicit_off = False  # learner turned it off for this chat: survives model switches
        self.consent_key = ""
        self.records = {}       # id -> opened node (active course records, sans root)
        self.selected = {}
        self.selection_note = ""
        self.head = ""          # memory revision the records were captured at
        self.misses = []        # [{"rule", "revision", "inspected"}] revision-scoped evidence
        self.lesson = []
        self.step = 0
        self.observations = []
        self.questions = []
        self.supplied_rules = []  # verbatim learner-supplied rules in use
        self.capture_status = ""  # last capture lifecycle status, survives capture removal
        self.route_error = ""     # last visible preflight failure
        self.invocations = []     # per-dispatch inspectable activity for the UI
        self.suggestion = ""      # verbatim learner-typed formula/convention offered for saving


class CourseMemory(QObject):
    changed = Signal()

    def __init__(self, bridge, memory, worker_path):
        super().__init__(bridge)
        self._bridge = bridge
        self._memory = memory
        self._worker = worker_path
        self._chats = {}
        self._routes = {}  # index -> live route state

    # ---- per-chat state ----
    def chat(self, index):
        return self._chats.setdefault(index, CourseChat())

    def drop(self, index):
        self._chats.pop(index, None)
        route = self._routes.pop(index, None)
        if route and route.get("process") and route["process"].state() != QProcess.NotRunning:
            route["process"].kill()

    def remap(self, indices):
        """Drop state for deleted/invalid indexes after chat list mutation."""
        valid = set(indices)
        for index in list(self._chats):
            if index not in valid:
                self.drop(index)

    def set_enabled(self, index, enabled, key):
        chat = self.chat(index)
        if chat.consent_key != key:
            # provider/model change resets consent-derived state entirely:
            # records, misses, observations, questions, lesson, rules, statuses —
            # but an explicit off is the learner's choice, not consent-derived
            explicit = chat.explicit_off
            chat.__init__()
            chat.explicit_off = explicit
            if index in self._routes:
                # an in-flight route under the old key never completes into the
                # new consent context
                state = self._routes.get(index)
                done = state.get("done") if state else None
                self.cancel(index)
                if done:
                    done({}, "The provider or model changed during lookup.")
        chat.consent_key = key
        chat.enabled = bool(enabled)
        self.changed.emit()

    def is_routing(self, index):
        return index in self._routes

    def enabled(self, index, key):
        chat = self._chats.get(index)
        return bool(chat and chat.enabled and chat.consent_key == key)

    def invalidate(self):
        """Memory revision: active records and revision-scoped misses are stale.
        In-flight preflights are reading a superseded graph: cancel the machinery
        but still complete the waiting caller exactly once, so no chat is stuck."""
        for chat in self._chats.values():
            chat.records = {}
            chat.selected = {}
            chat.selection_note = ""
            chat.head = ""
            chat.misses = []
            chat.suggestion = ""
        for index in list(self._routes):
            state = self._routes.get(index)
            done = state.get("done") if state else None
            evidence = {}
            if state and state.get("ext_records"):
                evidence["externalRecords"] = list(state["ext_records"])
            elif state and state.get("mcp") and state.get("mcp_note"):
                evidence["mcpUnavailable"] = state["mcp_note"][:200]
            self.cancel(index)
            if done:
                done(evidence, "Memory changed during lookup.")
        self.changed.emit()

    # ---- routing ----
    def _key_for(self, provider, model):
        injected = self._bridge._provider(dict(provider))
        return json.dumps([injected.get("api"), injected.get("port"), injected.get("cloud"),
                           injected.get("account_id", ""), model]), injected

    def _visible_ids(self, opened):
        visible = set()
        for node in opened.values():
            for child in node["children"]:
                if child["id"] == "pinned" or child["id"].startswith("pin:"):
                    continue  # course routing never enters the preference branch
                visible.add(child["id"])
        return visible

    def _registry(self, state):
        """Bounded read-only tool surface for the preflight: the only tool is a
        visibility-checked open that can never reach the pinned branch."""
        from desktop.tools import Tool, ToolRegistry

        def opened_ids():
            return set(state["opened"])

        def visible_ids():
            visible = set()
            for node in state["opened"].values():
                for child in node["children"]:
                    visible.add(child["id"])
            return visible

        def available(context=None):
            return bool(visible_ids() - opened_ids()) and state["rounds"] < ROUTE_OPEN_ROUNDS

        def do_open(args, context=None):
            foreign = state.get("foreign") or set()
            visible = visible_ids() - foreign
            fresh = []
            targets = []
            candidates = state.get("candidate_ids") or set()
            parent_of = state.get("parent_of") or {}
            for node_id in dict.fromkeys(args["ids"]):
                if node_id in state["opened"]:
                    continue
                if node_id in visible:
                    fresh.append(node_id)
                elif state.get("mcp") and node_id in candidates and node_id not in foreign:
                    # a matched or cached candidate the model chose directly:
                    # its unopened non-pinned ancestors open in the same round —
                    # only the requested ids count toward the per-round limit
                    chain = []
                    cursor = parent_of.get(node_id)
                    blocked = False
                    while cursor and cursor != "root" and cursor not in state["opened"]:
                        if cursor == "pinned" or cursor.startswith("pin:") or cursor in foreign:
                            blocked = True
                            break
                        chain.append(cursor)
                        cursor = parent_of.get(cursor)
                    if blocked:
                        return {"error": "A requested id is not visible."}
                    fresh.append(node_id)
                    for ancestor in reversed(chain):
                        if ancestor not in targets:
                            targets.append(ancestor)
                else:
                    return {"error": "A requested id is not visible."}
                if node_id not in targets:
                    targets.append(node_id)
            if not fresh:
                return {"error": "Those records are already open."}
            if len(fresh) > ROUTE_OPEN_PER_ROUND:
                return {"error": "Too many ids requested at once."}
            state["rounds"] += 1
            titles = []
            for node_id in targets:
                node = self._memory.inspect_node(node_id) if self._memory else None
                if node is None:
                    return {"error": "A requested id is not visible."}
                state["opened"][node_id] = _filter_node(_visible_node(node), foreign)
                titles.append(node["title"])
            return {"opened": titles}

        schema = {"type": "object", "required": ["ids"], "properties": {
            "ids": {"type": "array", "minItems": 1, "maxItems": ROUTE_OPEN_PER_ROUND,
                    "items": {"type": "string", "maxLength": 120}}}}
        return ToolRegistry([Tool(
            name="open", description="Read 1-4 fresh visible course records.",
            input_schema=schema, roles=frozenset({"tutor"}),
            effect="read", approval=False, retryable=False, result_type="json",
            available=available, execute=do_open)])

    def _topic_lookup(self, question, messages):
        """Deterministic LOCAL lookup over the graph map — titles/edges/content
        never leave the machine. Returns {"targets", "foreign", "matched"}:
        targets are shallow-first ids (with the ancestors needed to reach them),
        foreign is the set of unrelated coded-branch ids to hide from routing
        when the learner explicitly changed subject, matched are the directly
        matched record ids (strongest first) for topicMatches and fallback."""
        empty = {"targets": [], "foreign": set(), "matched": []}
        if not self._memory:
            return empty
        graph = self._memory.graph_map()
        nodes = {n["id"]: n for n in graph["nodes"]}

        def pinnedish(node_id):
            return node_id == "pinned" or node_id.startswith("pin:")

        children = {}
        for edge in graph["edges"]:
            if pinnedish(edge["parent"]) or pinnedish(edge["child"]):
                continue
            children.setdefault(edge["parent"], []).append(edge["child"])
        depth = {"root": 0}
        parent_of = {}
        queue = ["root"]
        while queue:
            current = queue.pop(0)
            for child in children.get(current, []):
                if child not in depth:
                    depth[child] = depth[current] + 1
                    parent_of[child] = current
                    queue.append(child)

        # code letters/digits are identifiers, not topics: "MICA-17" in the
        # question must not fuzzy-match every MICA-* branch, and a coded title's
        # own code tokens are not its subject either
        graph_codes = set()
        for node_id in depth:
            node = nodes.get(node_id)
            if node:
                lead = _leading_code(node["title"])
                if lead:
                    graph_codes.add(lead)
        codes = {pair for pair in _codes(question or "") if pair in graph_codes}
        code_tokens = {part for pair in codes for part in pair}
        q_tokens = set(_significant(_tokens(question))) - code_tokens

        def descendants(node_id):
            out = set()
            stack = [node_id]
            while stack:
                for child in children.get(stack.pop(), []):
                    if child not in out:
                        out.add(child)
                        stack.append(child)
            return out

        # ---- topic matches by title, strongest overlap first ----
        scored = []
        for node_id in depth:
            if node_id == "root":
                continue
            node = nodes.get(node_id)
            if not node:
                continue
            leading = _leading_code(node["title"])
            own_code = set(leading) if leading else set()
            title_tokens = set(_significant(_tokens(node["title"]))) - own_code
            overlap = q_tokens & title_tokens
            if overlap:
                scored.append((len(overlap), len(overlap) / max(1, len(title_tokens)), node_id))
        # content lookup only when titles mean nothing — bounded and local
        if not scored and q_tokens:
            scanned = 0
            for node_id in sorted(depth, key=lambda n: depth[n]):
                if node_id == "root" or scanned >= 150:
                    continue
                node = nodes.get(node_id)
                if not node or node.get("kind") not in ("note", "skill"):
                    continue
                scanned += 1
                full = self._memory.inspect_node(node_id)
                if not full:
                    continue
                body_tokens = set(_significant(_tokens(full.get("text", ""))))
                overlap = q_tokens & body_tokens
                if len(overlap) >= 2:
                    scored.append((len(overlap), len(overlap) / 20.0, node_id))
        scored.sort(key=lambda row: (-row[0], -row[1], depth.get(row[2], 99)))
        topic_matches = [node_id for _, _, node_id in scored[:4]]

        # ---- explicit codes in the question always win; inherited codes only
        # when this question carries no fresh topic or code of its own ----
        # (codes are already the graph-filtered set extracted above; re-reading
        # them unfiltered here would resurrect 'solve 17' as a phantom code)
        if not codes and not topic_matches and messages and _FOLLOWUP.search(question or ""):
            # explicit retry/memory follow-ups inherit the most recent course
            # code the LEARNER typed — never one the assistant invented
            for message in reversed(messages):
                if message.get("role") != "user":
                    continue
                codes = {pair for pair in _codes(str(message.get("content", "")))
                         if pair in graph_codes}
                if codes:
                    break

        code_matches = []
        for node_id in depth:
            if node_id == "root":
                continue
            node = nodes.get(node_id)
            if node and codes and _leading_code(node["title"]) in codes:
                code_matches.append(node_id)
        targets = list(dict.fromkeys(topic_matches + code_matches))
        for node_id in code_matches:
            if nodes.get(node_id, {}).get("kind") != "folder":
                continue
            for child in children.get(node_id, []):
                # directly contained reference notes of a matched course folder,
                # even when simply titled 'Convention' — never unrelated siblings
                if nodes.get(child, {}).get("kind") == "note" and child not in targets:
                    targets.append(child)

        # ---- foreign coded branches: explicit topic shift without their code
        # means their material (cached or not) stays out of this route ----
        foreign = set()
        if topic_matches and not codes:
            topic_set = set(topic_matches)
            for node_id in depth:
                if node_id == "root":
                    continue
                node = nodes.get(node_id)
                if not node or not _CODE.search((node["title"] or "").casefold()):
                    continue
                subtree = {node_id} | descendants(node_id)
                if subtree & topic_set:
                    continue  # the branch itself holds a topic match
                foreign |= subtree

        # ancestors required to reach the targets travel with them, shallow-first
        with_ancestors = list(targets)
        for node_id in targets:
            cursor = parent_of.get(node_id)
            while cursor and cursor != "root" and cursor not in with_ancestors:
                with_ancestors.append(cursor)
                cursor = parent_of.get(cursor)
        with_ancestors.sort(key=lambda n: depth.get(n, 99))
        matched = [n for n in topic_matches + code_matches if n in set(with_ancestors)]
        return {"targets": with_ancestors, "foreign": foreign, "matched": matched}

    def _course_targets(self, question, messages):
        return self._topic_lookup(question, messages)["targets"]

    def _preopen_courses(self, state):
        """Open ancestors and targets of deterministic course matches through the
        same registry the model uses: visibility-checked, 1-4 fresh ids per round,
        sharing the 4-round total budget. One level per round, parents first."""
        targets = state.get("course_targets") or []
        if not targets or not self._memory:
            return
        needed = set(targets)  # ancestors already included by _course_targets
        while True:
            if state["rounds"] >= ROUTE_OPEN_ROUNDS:
                return
            visible = set()
            for node in state["opened"].values():
                for child in node["children"]:
                    visible.add(child["id"])
            batch = sorted((visible & needed) - set(state["opened"]))
            if not batch:
                return
            ok, result = state["registry"].call("open", {"ids": batch[:ROUTE_OPEN_PER_ROUND]}, "tutor")
            if not ok or (isinstance(result, dict) and result.get("error")):
                return  # budget exhausted or visibility race: keep whatever opened

    def route(self, index, provider, model, question, done, messages=None, think=None, images=None,
              vision="unknown",
              course=True, mcp=False, flow=None, invocations=None, mode="normal", shelf=None,
              injected_call=None, keep_thinking=True, interrupted_thinking=""):
        """One bounded step loop per tutor turn. done(session: dict, error: str) —
        empty session with a nonempty error when the loop itself failed; never
        misrepresents a failed lookup as an empty match.

        course=False means MCP-only: no graph read at all — no root, matches,
        books, misses, lesson or canStage — on an ephemeral chat that never
        persists into real course state. mcp=True means the model picks sources
        itself: no deterministic preopening, matched records are listed as
        id/title/kind candidates and opened on demand."""
        chat = self.chat(index) if course else CourseChat()
        if course:
            chat.suggestion = ""  # a suggestion belongs to exactly one turn
        key, injected = self._key_for(provider, model)
        if injected.get("cloud") and not injected.get("token"):
            done({}, "Connect the cloud provider before using course memory.")
            return
        # An attached diagram can introduce a new subject even for "solve this".
        lookup = self._topic_lookup(question, None if images else messages) if course else {"targets": [], "foreign": set(), "matched": []}
        foreign = lookup["foreign"]
        opened = {}
        if course and self._memory:
            root = self._memory.inspect_node("root")
            if root:
                opened["root"] = _filter_node(_visible_node(root), foreign)
        # reuse active records verbatim when they were captured at the current
        # revision — but only when the model is NOT choosing sources itself:
        # with MCP on, cached records are listed as candidates and their text
        # enters the context only once actually opened this turn
        head = self._memory.head() if self._memory else ""
        cached_reused = set()
        if course and not mcp and chat.head and chat.head == head and chat.records:
            for node_id, node in chat.records.items():
                if node_id != "root" and node_id not in foreign:
                    opened[node_id] = _filter_node(node, foreign)
                    cached_reused.add(node_id)
        # course shelf: per-chat temporary material, listed like book records
        # but labeled Shelf. Ids are shelf-local; paths never reach the model.
        shelf_items = []
        for entry in (shelf or []):
            if not isinstance(entry, dict):
                continue
            path = str(entry.get("path") or "")
            sid = str(entry.get("id") or "")
            if not path or not sid:
                continue
            shelf_items.append({"id": sid, "path": path,
                                "title": str(entry.get("title") or "Shelf item")[:120],
                                "count": int(entry.get("count") or 0),
                                "kind": "text" if entry.get("kind") == "text" else "pdf",
                                "outline": entry.get("outline") or []})

        state = {"shelf": shelf_items,
            "process": None, "timer": None, "opened": opened, "rounds": 0,
            "injected_call": injected_call if isinstance(injected_call, dict) else None,
            "keep_thinking": bool(keep_thinking),
            "interrupted_thinking": str(interrupted_thinking or "")[:THINKING_INTERRUPT_CHARS],
            "question": question, "provider": dict(provider), "model": model,
            "key": key, "generation": 0, "events": [], "done": done,
            "miss_count_at_start": len(chat.misses), "think": think,
            "course": bool(course), "mcp": bool(mcp), "flow": flow,
            "steps": [], "ext_records": [], "ext_counter": 0,
            "calls_used": 0, "declined_tools": set(), "call_history": [],
            "stage": None, "stage_rejections": 0, "model_calls": 0,
            "mcp_note": "", "chat": chat, "mode": mode or "normal",
            "files": [], "last_tool_error": None, "length_retries": 0,
            "images": [], "vision": "no" if vision == "no" else "yes",
        }
        # every model dispatch is one inspectable invocation; thinking is shown
        # only when the provider returns it, never invented and never sent back
        if invocations is not None:
            activity = invocations
        else:
            chat.invocations = []
            activity = chat.invocations
        state["activity"] = activity
        reused = sorted(n["title"] for i, n in opened.items() if i != "root")
        if reused:
            activity.append({"label": "Reused notes", "running": False, "thinking": "",
                             "kind": "harness",
                             "summary": "Reused unchanged records: " + ", ".join(reused[:6]),
                             "error": ""})
        self._routes[index] = state
        timer = QTimer(self)
        timer.setSingleShot(True)
        state["timer"] = timer

        def step_note(text):
            # every note is tied to the step that produced it, so the history
            # reads as numbered action → outcome pairs, not an anonymous log
            current = state.get("invocation") or {}
            label = current.get("label") or ("Step " + str(state.get("model_calls", 0)))
            state["steps"].append((str(label) + ": " + str(text))[:240])
            state["steps"] = state["steps"][-24:]
            # conversational replay: everything the harness produces in answer
            # to the model's action becomes the next Observation message —
            # the proven ReAct shape (smolagents) instead of a state blob the
            # model was never trained to read
            state.setdefault("pending_observation", []).append(str(text))

        state["step_note"] = step_note

        def finish(session, error="", decision=None):
            if self._routes.get(index) is not state:
                return  # superseded, cancelled or invalidated while in flight
            self._routes.pop(index, None)
            state["generation"] += 1  # invalidate every pending closure
            timer.stop()
            timer.deleteLater()
            state["timer"] = None
            proc = state.get("process")
            if proc:
                state["process"] = None
                if proc.state() != QProcess.NotRunning:
                    proc.kill()
                proc.deleteLater()
            # whatever was genuinely consulted at this revision survives even a
            # failed or malformed lookup: the active set never falls back to
            # stale content, but deterministic finds are not thrown away either
            head_now = self._memory.head() if self._memory else ""
            consulted = {i: n for i, n in state["opened"].items() if i != "root"}
            # Keep inspected candidates in the router cache, not in the tutor prompt.
            keep = (decision or {}).get("keep")
            explicit = isinstance(keep, list) and all(isinstance(i, str) for i in keep)
            if not explicit:
                keep = state.get("course_targets", []) if not error else []
                # with MCP on the deterministic fallback applies only among
                # records actually opened this turn
                if mcp:
                    keep = [i for i in keep if i in consulted]
            chat.selected = {i: consulted[i] for i in keep if i in consulted}
            # the router sometimes keeps only foreign ids it cannot actually have
            # opened, or navigation folders instead of the content record: fall
            # back to the best locally matched note/skill when one exists. An
            # explicit empty keep:[] stays empty — "nothing relevant" is a valid
            # answer — and noncoded content selections are always respected.
            fallback_used = False
            if explicit and keep:
                content = {i: n for i, n in chat.selected.items() if n.get("kind") in ("note", "skill")}
                if not content:
                    best = next((i for i in (state.get("matched") or [])
                                 if i in consulted and consulted[i].get("kind") in ("note", "skill")), None)
                    if best:
                        chat.selected = {best: consulted[best]}
                        fallback_used = True
            if session and not error:
                session["records"] = chat.selected
            # textbook pages read this turn accompany the answer only when the
            # book itself is selected: 'pages' in ready picks physical numbers,
            # omitted means everything read for that book, explicit [] none
            reads = state.get("book_pages") or []
            ready_valid = bool(decision) and (decision or {}).get("action") == "ready"
            shelf_ids = {item["id"] for item in state.get("shelf") or []}
            # memory books must be kept in the ready selection to pass pages on;
            # shelf items are the learner's own picks for this chat, so their
            # reads always accompany the answer — including several in one turn
            read_books = {r["id"] for r in reads}
            book_selected = any(b in chat.selected or b in shelf_ids for b in read_books)
            if (session and not error and ready_valid and not state.get("book_pages_blocked")
                    and reads and book_selected):
                requested = (decision or {}).get("pages") if decision else None
                if isinstance(requested, list) and not requested:
                    chosen = []
                elif isinstance(requested, list) and all(
                        isinstance(x, int) and not isinstance(x, bool) for x in requested):
                    wanted = set(requested)
                    chosen = [r for r in reads if r["page"] in wanted]
                elif decision and "pages" in decision:
                    chosen = []  # malformed pages field passes nothing
                else:
                    # omitted: the pages the model judged worth keeping — or,
                    # when it never judged, everything read for the book
                    kept = state.get("kept_pages") or set()
                    chosen = [r for r in reads if (r["id"], r["page"]) in kept] or list(reads)
                # image budget: vLLM rejects more than 8 images per prompt and
                # each page is ~1.2k tokens — the answer composes from the notes
                # anyway, the images are verification detail. Most recent reads
                # first: in sequential reading they are where the question ended.
                if len(chosen) > 4:
                    chosen = chosen[-4:]
                pages = [{"title": r["title"], "page": r["page"], "label": r["label"],
                          "text": r["text"]} for r in chosen]
                if pages:
                    session["bookPages"] = pages
                    pngs = [r["png"] for r in chosen if r.get("png")]
                    if pngs:
                        session["bookImages"] = pngs
            # external evidence gathered this turn always reaches the answer —
            # even when a LATER step fails, is interrupted or times out: what was
            # genuinely kept is never silently discarded. Unlike records, pages
            # and staged memory changes it carries no stale-graph risk.
            if state["ext_records"]:
                session["externalRecords"] = list(state["ext_records"])
            if session and state.get("notebook"):
                # the step loop's written notes: the distilled content the final
                # answer is composed from once page images are gone
                session["stepNotes"] = list(state["notebook"])
            if mcp and not state["ext_records"] and state.get("mcp_note"):
                session["mcpUnavailable"] = state["mcp_note"][:200]
            if session and mcp and flow is not None and flow.discovered:
                # the final answer must know what it can do: names and one-line
                # purposes only, never schemas — otherwise it denies abilities
                # that exist whenever the step loop did not use them
                available = []
                for entry in flow.tools_context():
                    name = str(entry.get("name", ""))
                    if not name or name in state["declined_tools"]:
                        continue
                    purpose = str(entry.get("purpose") or entry.get("description") or "")
                    available.append({"name": name, "purpose": purpose.strip()[:140]})
                if available:
                    session["externalToolsAvailable"] = available
            # a memory change staged by the loop travels to the answer turn,
            # where the bridge places it as a DirectChange for review
            if session and not error and state.get("stage"):
                session["directChange"] = dict(state["stage"])
            # created files travel with paths in session state only — the
            # final answer's context carries names/pages, never paths
            if session and state.get("files"):
                session["files"] = [dict(f) for f in state["files"]]
            reason = (decision or {}).get("reason")
            if fallback_used:
                chat.selection_note = "Router selection did not cover the topic; using the best local match."
            else:
                chat.selection_note = (reason.strip()[:240] if explicit and isinstance(reason, str)
                                       else "Router selection" if explicit else "No selection returned; exact course matches only.")
            skipped = [n["title"] for i, n in consulted.items() if i not in chat.selected]
            if skipped:
                chat.selection_note += "\nNot sent: " + ", ".join(skipped)
            if consulted and head_now and course:
                chat.records = dict(consulted)
                chat.head = head_now
            if error:
                chat.route_error = error
            else:
                chat.route_error = ""
            current = state.get("invocation")
            if current and current.get("running"):
                current["running"] = False
                if error and not current.get("error"):
                    current["error"] = error
                    current["summary"] = "Step failed"
            if current and not error and decision is not None:
                selected_titles = [n["title"] for n in chat.selected.values()]
                if fallback_used:
                    summary = "Best local match: " + ", ".join(selected_titles[:6])
                elif selected_titles:
                    summary = "Selected " + ", ".join(selected_titles[:6])
                else:
                    summary = "Selected nothing as relevant"
                note_reason = reason.strip()[:120] if explicit and isinstance(reason, str) and reason.strip() else ""
                if note_reason and not fallback_used:
                    summary += " — " + note_reason
                if skipped:
                    summary += " · not sent: " + ", ".join(skipped[:4])
                current["summary"] = "Chose ready — " + summary
            if session and not error and state.get("keep_thinking"):
                # the final answer hears the last step's capped thinking — the
                # conclusion of the lookup, never the whole stream
                step_rows = [row for row in activity
                             if str(row.get("label", "")).startswith("Step ") and row.get("thinking")]
                if step_rows:
                    session["lastThinking"] = step_rows[-1]["thinking"][-THINKING_CARRY_CHARS:]
            self.changed.emit()
            done(session, error)

        state["finish"] = finish

        def notes_open():
            return bool([i for i in state["opened"] if i != "root"]) or bool(state.get("book_pages"))

        def can_stage():
            if not course or not self._memory:
                return False
            if state.get("stage") or state.get("stage_rejections", 0) >= 2:
                return False
            capture = self._bridge._captures.get(index)
            if capture is not None and capture.state().get("status") in ("requested", "planning", "pending_approval"):
                return False
            return True

        def external_tools():
            if not mcp or flow is None or not flow.discovered or state["calls_used"] >= 5:
                return []
            described = flow.tools_context()
            return [t for t in described if t.get("name") not in state["declined_tools"]]

        def dispatch():
            if self._routes.get(index) is not state:
                return
            if state["model_calls"] >= 18:
                # hard cap: finish with whatever was gathered this turn
                step_note("Step limit reached; finishing with what was gathered.")
                finish({"records": dict(state["opened"]), "lookupExhausted": True})
                return
            opened_now = state["opened"]
            visible = set()
            for node in opened_now.values():
                for child in node["children"]:
                    visible.add(child["id"])
            visible -= state.get("foreign") or set()
            fresh = sorted(visible - set(opened_now))
            can_read = bool(fresh) and state["rounds"] < ROUTE_OPEN_ROUNDS
            context = {
                "course": bool(course),
                "opened": list(opened_now.values()),
                "question": question,
                "tutorMode": state["mode"],
            }
            if state.get("files"):
                context["files"] = [{"name": f["name"], "pages": f.get("pages")}
                                    for f in state["files"]]
            if state.get("last_tool_error"):
                context["lastToolError"] = dict(state["last_tool_error"])
            # the harness budget: what this loop can still do this turn, so the
            # model plans within real limits instead of discovering them one
            # rejection at a time
            reads_so_far = state.get("book_pages") or []
            context["limits"] = {
                "stepsLeft": max(0, 18 - state.get("model_calls", 0)),
                "externalCallsLeft": max(0, 5 - state.get("calls_used", 0)),
                "pagesLeft": max(0, 48 - len(reads_so_far)),
                "notes": "One page call reads a batch of at most 6 pages, image included. "
                         "Pages you do not keep drop out after you see them — write what "
                         "matters in your notes before moving on. When steps run out the "
                         "turn ends with what was gathered. If the request is about a "
                         "whole document, a ready before all its pages are read is "
                         "rejected — check your coverage before choosing ready.",
            }
            if course:
                if chat.misses:
                    context["missingRule"] = chat.misses[-1]["rule"]
                    context["misses"] = [{"rule": m["rule"], "inspected": m["inspected"]}
                                         for m in chat.misses]
                if chat.observations:
                    context["observations"] = list(chat.observations[-6:])
                if chat.questions:
                    context["questions"] = list(chat.questions[-4:])
                if chat.supplied_rules:
                    context["suppliedRules"] = list(chat.supplied_rules[-4:])
                if chat.lesson:
                    context["lesson"] = list(chat.lesson)
                    context["step"] = chat.step or 1
                # candidates are id/title/kind only: the model decides what to
                # open; text enters context solely through the open action
                candidates = []
                nodes_by_id = {n["id"]: n for n in opened_now.values()}
                titles = {}
                if self._memory:
                    for cand in state.get("matched") or []:
                        node = self._memory.inspect_node(cand)
                        if node:
                            titles[cand] = (node["title"], node.get("kind", ""))
                for cand in state.get("matched") or []:
                    if cand in opened_now:
                        node = nodes_by_id.get(cand) or {}
                        title, kind = node.get("title", ""), node.get("kind", "")
                    else:
                        title, kind = titles.get(cand, ("", ""))
                    if title:
                        candidates.append({"id": cand, "title": title, "kind": kind})
                # cached records from earlier turns are candidates too when the
                # model picks sources — their text stays out until opened
                if mcp and chat.records and chat.head == head:
                    for cand, node in chat.records.items():
                        if cand == "root" or cand in foreign or cand in opened_now:
                            continue
                        if cand not in [c["id"] for c in candidates]:
                            candidates.append({"id": cand, "title": node["title"], "kind": node.get("kind", "")})
                if candidates:
                    context["topicMatches"] = candidates
                # linked textbooks are reference material local to this machine:
                # only ids/titles/start pages — never file paths — reach the model
                books = []
                if self._memory:
                    for node_id, node in opened_now.items():
                        if node_id == "root":
                            continue
                        ref = self._memory.book_ref(node_id)
                        if ref:
                            books.append({"id": node_id, "title": node["title"], "start": ref["start"]})
                shelf_now = [item for item in state.get("shelf") or []]
                if shelf_now:
                    # the catalog lists EVERY item on every dispatch of the turn
                    context["shelf"] = shelf_catalog(shelf_now)
                if books or shelf_now:
                    if books:
                        context["books"] = books
                    reads_so_far = state.get("book_pages") or []
                    if len(reads_so_far) >= 30:
                        context["bookInstructions"] = (
                            "The textbook page reading limit is reached. Do not request more pages; "
                            "finish your selection now with ready, keeping the book id and the pages you need.")
                    else:
                        instructions = (
                            'Read a relevant textbook via {"action":"page","id":"<book id>","page":N,"reason":"..."} '
                            '— page may be a range "12-14" or a list "12,13,14", at most 6 per call. '
                            "Every read is the page image. Seen batches leave the context: write what matters "
                            'in "notes" before moving on. Pages are physical positions; numbers printed on them '
                            "are content, not addresses. Before saying you cannot see something, read the page. "
                            "On ready keep the book id and include pages:[numbers] you need.")
                        if shelf_now:
                            instructions += (
                                " Items under shelf are course material the learner placed for this chat only: "
                                "temporary, gone when the chat ends. Read them with the same page action using the shelf id. "
                                "When the question is about course material on the shelf, read the relevant "
                                "page(s) first via the page action using the shelf id. "
                                "Several books may be on the shelf; read from whichever are relevant, "
                                "including more than one when the question compares or combines them. "
                                "The learner can also send specific pages themselves, so do not read what they already sent.")
                        context["bookInstructions"] = instructions
            if state.get("overflow_retried"):
                pass  # thinking deliberately dropped on the overflow retry pass
            context["vision"] = state.get("vision") or "yes"
            tools = external_tools()
            if tools:
                context["externalTools"] = tools
                # capability kinds drive which tool-instruction sections the
                # worker appends — a tool the learner does not have must not
                # occupy the prompt. Detection uses server and tool names plus
                # the description, all lowercased.
                haystack = " ".join(
                    str(t.get("name", "")) + " " + str(t.get("description", ""))
                    for t in tools if isinstance(t, dict)).lower()
                kinds = []
                if "find_images" in haystack or "fetch_image" in haystack:
                    kinds.append("images")
                if "search" in haystack or "look up online" in haystack:
                    kinds.append("search")
                if "pdf" in haystack or "document" in haystack or "latex" in haystack:
                    kinds.append("pdf")
                if kinds:
                    context["toolKinds"] = kinds
            if state["ext_records"]:
                context["externalRecords"] = list(state["ext_records"])
            if state["images"]:
                # visible marks what the model itself can see: pngs are attached
                # only when the catalog says this model accepts images
                can_see = state.get("vision") == "yes"
                context["images"] = [{"id": img["id"], "title": img.get("title", ""),
                                      "description": img.get("description", ""),
                                      "source": img.get("source", ""), "visible": can_see}
                                     for img in state["images"]]
            if can_stage():
                context["canStage"] = True
            if course:
                registry_tools = state["registry"].describe("tutor")
                if can_read and registry_tools:
                    context["availableToOpen"] = fresh
                    context["tools"] = registry_tools
                elif registry_tools:
                    context["tools"] = registry_tools
            # ---- conversational ReAct wire (pattern proven in smolagents) ----
            # The step loop is a real multi-turn conversation, the shape every
            # instruct model is actually trained on: the task is a user message,
            # the model's own replies replay as assistant messages, and every
            # harness outcome — pages read, errors, corrections — is an
            # Observation user message. No state blob inside the system prompt.
            #
            # Flush the just-completed step into the replay first: its verbatim
            # output plus the observation produced since.
            if state.get("pending_output") is not None:
                obs_parts = list(state.get("pending_observation") or [])
                reads_now = state.get("book_pages") or []
                presented = state.setdefault("presented_pages", set())
                kept = state.setdefault("kept_pages", set())
                can_see_pages = state.get("vision") == "yes"
                fresh_reads = [r for r in reads_now if (r["id"], r["page"]) not in presented]
                obs_images = []
                excerpts = []
                for read in fresh_reads:
                    if read.get("png") and can_see_pages:
                        # an imaged page IS the page — the extraction alongside
                        # it only creates a second conflicting reality
                        excerpts.append("[Textbook page {} of {} — image attached]".format(
                            read["page"], read["title"]))
                        obs_images.append({"key": (read["id"], read["page"]), "png": read["png"]})
                    elif read.get("png"):
                        excerpts.append("[Textbook page {} (label {}) of {} — text extraction, layout and diagrams may be missing]\n{}".format(
                            read["page"], read["label"], read["title"], read["text"]))
                    else:
                        excerpts.append("[Textbook page {} (label {}) of {}]\n{}".format(
                            read["page"], read["label"], read["title"], read["text"]))
                obs_parts.extend(excerpts)
                if fresh_reads:
                    state["inflight_pages"] = {(r["id"], r["page"]) for r in fresh_reads}
                entry = {
                    "output": state["pending_output"],
                    "observation": "\n\n".join(p for p in obs_parts if str(p).strip()) or "Done.",
                    "images": obs_images,
                }
                # image dropout: a page is visible only while fresh or explicitly
                # kept — the notes the model wrote are its lasting record
                if obs_images:
                    for old_entry in state.setdefault("replay", []):
                        if old_entry.get("images"):
                            old_entry["images"] = [im for im in old_entry["images"] if tuple(im["key"]) in kept]
                state.setdefault("replay", []).append(entry)
                state["pending_output"] = None
                state["pending_observation"] = []
                # condensation (OpenHands pattern): once an observation is two
                # or more exchanges old, its excerpt bodies are dead weight —
                # the model's own notes in its own replies are the content
                # record. Compress them to their first line; the ack of what
                # happened is all the navigation history needs. Measured:
                # deep in a 30-page turn the replay + images + thinking hit
                # the 24k window and generation died mid-thought (fin=length).
                replay = state.get("replay") or []
                for old_entry in replay[:-4]:
                    obs = old_entry.get("observation") or ""
                    if len(obs) > 200:
                        first = obs.split("\n", 1)[0][:160]
                        old_entry["observation"] = first

            # the task message is built once per turn: the question plus the
            # reference data the actions need — shelf ids, titles, page counts
            if state.get("task_message") is None:
                ref = []
                for item in (state.get("shelf") or []):
                    line = "- shelf id {}: \"{}\" — {} pages".format(
                        item.get("id"), str(item.get("title") or "")[:80], item.get("count") or item.get("pages") or "?")
                    outline = item.get("outline") or []
                    if outline:
                        line += "\n  outline: " + "; ".join(
                            "{} (p{})".format(str(o.get("title",""))[:50], o.get("page"))
                            for o in outline[:8] if isinstance(o, dict))
                    ref.append(line)
                if state.get("files"):
                    for f in state["files"]:
                        ref.append("- attached file: {} ({} pages)".format(f.get("name"), f.get("pages") or "?"))
                task_text = "New task:\n" + question
                if ref:
                    task_text += "\n\nReference data — course material and files available this turn:\n" + "\n".join(ref)
                state["task_message"] = task_text

            wire_messages = [{"role": "user", "content": state["task_message"]}]
            if images:
                wire_messages[-1]["images"] = list(images)
            if messages:
                # recent successful exchanges for follow-ups: roles and plain
                # content only — never thinking, images or errored turns
                wire_messages = list(messages) + wire_messages
            for entry in state.get("replay") or []:
                if entry.get("type") == "plan_exchange":
                    wire_messages.append({"role": "assistant", "content": entry["plan"]})
                    wire_messages.append({"role": "user", "content": "Now proceed and carry out this plan."})
                    continue
                if not str(entry.get("output") or "").strip():
                    continue  # a cut-off or empty step carries nothing — pairing it would also orphan the observation
                wire_messages.append({"role": "assistant", "content": entry["output"]})
                obs_msg = {"role": "user", "content": "Observation:\n" + entry["observation"]}
                pngs = [im["png"] for im in (entry.get("images") or [])]
                if pngs:
                    obs_msg["images"] = pngs
                wire_messages.append(obs_msg)
            if state["images"] and state.get("vision") == "yes":
                # fetched pictures stay attached to the latest exchange
                wire_messages[-1]["images"] = list(wire_messages[-1].get("images") or []) + [img["data"] for img in state["images"]]
            if can_read and fresh:
                # memory-record ids are standing reference data: they ride the
                # latest message, compact, never embedded in the system prompt
                latest = dict(wire_messages[-1])
                latest["content"] = str(latest.get("content", "")) + "\n\nMemory records you can open now: " + ", ".join(fresh[:12])
                wire_messages = list(wire_messages[:-1]) + [latest]
            turn = {
                "provider": injected,
                "model": model,
                "mode": "tutorroute",
                "context": json.dumps(context, ensure_ascii=False),
                "messages": wire_messages,
            }
            # steps are protocol decisions and thinking is forced off for them,
            # measured end-to-end on qwen3-vl-thinking: reasoning-on steps never
            # produced a correct decision the deterministic checks didn't force
            # anyway, but the unbounded ramble repeatedly ate the whole generation
            # budget — cut-off steps, empty replies, even an empty final answer.
            # The visibility need is served better by the captured raw action
            # (invocation detail: exact notes/tasks/plan per step). The user's
            # think setting still governs the final answer.
            turn["think"] = state.get("think")
            if can_read:
                turn["read"] = True
            # dedicated planning step (smolagents pattern): a document turn
            # begins with facts-survey + high-level plan in a separate call
            # whose only job is orientation. The plan joins the conversation
            # as the model's own words — the commitment device the step loop
            # then executes batch by batch.
            if (not state.get("plan_done") and not state.get("planning_now")
                    and state.get("shelf") and not state.get("replay")):
                state["planning_now"] = True
                process = QProcess(self)
                state["process"] = process
                state["events"] = []
                state["generation"] += 1
                generation = state["generation"]
                invocation = {"label": "Planning", "running": True,
                              "t0": time.monotonic(), "kind": "step",
                              "thinking": "", "summary": "Surveying facts and planning…", "error": ""}
                activity.append(invocation)
                state["invocation"] = invocation
                self.changed.emit()
                plan_turn = {
                    "provider": injected,
                    "model": model,
                    "mode": "tutorplan",
                    "context": json.dumps(context, ensure_ascii=False),
                    "messages": [{"role": "user", "content": state["task_message"] or ("New task:\n" + question)}],
                    "think": state.get("think"),
                }

                def plan_drain():
                    if generation != state["generation"] or state.get("process") is not process:
                        return
                    while process.canReadLine():
                        line = bytes(process.readLine()).decode("utf-8", errors="replace")
                        try:
                            event = json.loads(line)
                        except ValueError:
                            event = {"invalid": True}
                        state["events"].append(event)
                        piece = event.get("thinking") if isinstance(event, dict) else None
                        if isinstance(piece, str) and piece:
                            room = 65536 - len(invocation["thinking"])
                            if room > 0:
                                invocation["thinking"] += piece[:room]

                def plan_complete():
                    plan_drain()
                    if generation != state["generation"] or state.get("process") is not process:
                        delete_later(process)
                        return
                    state["process"] = None
                    timer.stop()
                    events = state["events"]
                    delete_later(process)
                    text = "".join(e.get("text", "") for e in events if isinstance(e.get("text"), str)).strip()
                    state["planning_now"] = False
                    state["plan_done"] = True  # exactly once per turn, success or not
                    invocation["running"] = False
                    _close_invocation(invocation)
                    if text:
                        # smolagents framing: the plan replays as the model's own
                        # assistant message, so the step loop treats it as its
                        # own commitment rather than an instruction from above
                        cut = text.split("<end_plan>")[0].strip()
                        plan_text = ("Here are the facts I know and the plan of action that I will follow "
                                     "to solve the task:\n```\n" + cut + "\n```")
                        state.setdefault("replay", []).insert(0, {"type": "plan_exchange", "plan": plan_text})
                        invocation["summary"] = "Plan written"
                    else:
                        invocation["summary"] = "Planning produced nothing — continuing without one"
                    self.changed.emit()
                    dispatch()

                process.finished.connect(plan_complete)
                process.errorOccurred.connect(lambda error: plan_complete() if error == QProcess.FailedToStart else None)
                process.readyReadStandardOutput.connect(plan_drain)
                timer.start(ROUTE_TIMEOUT_MS)
                process.start(str(self._worker), [])
                process.write(json.dumps(plan_turn, ensure_ascii=False).encode("utf-8"))
                process.closeWriteChannel()
                return
            fabricated = None
            pending_call = state.get("injected_call")
            if pending_call is not None:
                state["injected_call"] = None  # exactly once per route pass
                state["model_calls"] += 1
                invocation = {"label": "Step " + str(state["model_calls"]), "running": True,
                              "t0": time.monotonic(), "kind": "step",
                              "thinking": "", "summary": "Acting on the reply's converted tool call…", "error": ""}
                activity.append(invocation)
                state["invocation"] = invocation
                self.changed.emit()
                fabricated = [{"text": json.dumps(pending_call, ensure_ascii=False), "done": True}]
                # handle_step is defined further down dispatch(); the actual
                # invocation happens right where the worker would be wired
            else:
                process = QProcess(self)
                state["process"] = process
                state["events"] = []
                state["generation"] += 1
                generation = state["generation"]
                state["model_calls"] += 1
                invocation = {"label": "Step " + str(state["model_calls"]), "running": True,
                              "t0": time.monotonic(), "kind": "step",
                              "thinking": "", "summary": "Choosing the next step…", "error": ""}
                activity.append(invocation)
                state["invocation"] = invocation
                self.changed.emit()

            def drain():
                if generation != state["generation"] or state.get("process") is not process:
                    return
                state["thinking_appended"] = False
                while process.canReadLine():
                    line = bytes(process.readLine()).decode("utf-8", errors="replace")
                    try:
                        event = json.loads(line)
                    except ValueError:
                        event = {"invalid": True}
                    state["events"].append(event)
                    # provider thinking is display-only: capped per invocation,
                    # never replayed to the model, the database or history
                    piece = event.get("thinking") if isinstance(event, dict) else None
                    if isinstance(piece, str) and piece:
                        room = 65536 - len(invocation["thinking"])
                        if room > 0:
                            invocation["thinking"] += piece[:room]
                            state["thinking_appended"] = True
                if state.get("thinking_appended"):
                    self.changed.emit()

            def handle_step(events, invocation):
                # shared step-reply handling: the worker path reaches it through
                # complete(), an injected call (a converted native call from the
                # final answer) directly — identical parsing, validation,
                # approval and execution either way
                if not events or not events[-1].get("done") or any(e.get("invalid") for e in events):
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["error"] = "The step loop was interrupted."
                    invocation["summary"] = "Step interrupted"
                    finish({}, "The course lookup was interrupted.")
                    return
                reply = "".join(e.get("text", "") for e in events if isinstance(e.get("text"), str)).strip()
                state["pending_output"] = reply  # verbatim — replayed as the assistant's own message
                step_tools = flow.tools_context() if flow and flow.discovered else []
                parsed, raws, parse_error = parse_step_reply(reply, tools=step_tools)
                length_cut = events[-1].get("done_reason") == "length"
                if parse_error == "bad_escape":
                    # the model broke backslashes inside a JSON string — never
                    # guess at the intended text: ask for the raw-block form
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["summary"] = "Step reply had invalid JSON escapes"
                    step_note("Invalid JSON; put long text in a <raw> block")
                    self.changed.emit()
                    dispatch()
                    return
                if length_cut and parse_error and state.get("length_retries", 0) < 1:
                    state["length_retries"] = state.get("length_retries", 0) + 1
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["summary"] = "Step reply was cut off"
                    step_note("Your reply was cut off; make it shorter")
                    self.changed.emit()
                    dispatch()
                    return
                if (parse_error or not isinstance(parsed, dict)) and state.get("parse_retries", 0) < 1:
                    # small models fumble the object once in a while, especially right
                    # after a tool error — one corrective nudge is cheap and usually
                    # enough; beyond that the reply pattern is hopeless and we finish
                    state["parse_retries"] = state.get("parse_retries", 0) + 1
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["summary"] = "Step reply was not a valid action"
                    # the raw reply is the debugging evidence — without it a
                    # fumbled step is a black box in the UI
                    invocation["detail"] = "Model reply (capped):\n" + reply[:600]
                    if looks_like_native_call(reply):
                        step_note('Use the JSON action format shown in the instructions: {"action":"call","tool":"exact tool name","arguments":{...},"reason":"..."} — argument names exactly as in the tool schema, long text in a <raw name="..."> block after the object. Do not use native tool-call syntax.')
                    else:
                        step_note("Your reply was not a valid step. Reply with ONLY the JSON object for one action, nothing before or after it. Long text goes in a <raw> block after the object.")
                    self.changed.emit()
                    dispatch()
                    return
                if parse_error or not isinstance(parsed, dict):
                    # an unroutable reply is a lookup failure — but deterministic
                    # course matches were opened locally before the model ran, so
                    # the tutor still receives them and the error stays visible
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["error"] = "The step loop returned an unusable reply."
                    invocation["summary"] = "Unusable step reply"
                    records = {i: n for i, n in opened_now.items() if i != "root"}
                    session = {"records": records, "lookupExhausted": True}
                    finish(session)
                    chat.route_error = "The course lookup returned an unusable reply."
                    self.changed.emit()
                    return  # finish already emitted for the busy-state clear
                state["parse_retries"] = 0  # the budget covers consecutive fumbles only
                # the raw action object is the ground truth of the decision —
                # notes, tasks and plan included — keep it inspectable per step
                if not invocation.get("detail"):
                    invocation["detail"] = reply[:1200]
                # a valid reply means the model consumed what this step showed
                # it — only now do the inflight pages count as presented
                inflight = state.pop("inflight_pages", None) or set()
                if inflight:
                    state.setdefault("presented_pages", set()).update(inflight)
                action = parsed.get("action")
                # every action may carry two handoff fields:
                #   "plan": one sentence to itself about what to do next
                #   "keepPages": pages worth keeping in context (image and all);
                #   a read page the model never keeps drops out of the context
                handoff = parsed.get("plan")
                if isinstance(handoff, str) and handoff.strip():
                    state["plan"] = handoff.strip()[:500]
                # "tasks" is the model's own written task list: full replacement
                # each time it appears. Validated and capped — it is orientation
                # for the model, never executable state, so bad entries are
                # dropped silently rather than corrected.
                tasks = parsed.get("tasks")
                if isinstance(tasks, list):
                    clean = []
                    for entry in tasks[:8]:
                        if not isinstance(entry, dict):
                            continue
                        label = str(entry.get("task", "")).strip()[:120]
                        status = str(entry.get("status", "")).strip().lower()
                        if label and status in ("pending", "doing", "done"):
                            clean.append({"task": label, "status": status})
                    if clean:
                        state["tasks"] = clean
                # "notes" is the model's own written record of what it saw —
                # the artifact that survives when page images drop out. It
                # accumulates across the turn: read batch, write notes, move on.
                written = parsed.get("notes")
                if isinstance(written, str) and written.strip():
                    # blind-notes poison: with no page ever presented and none
                    # visible in this dispatch, content notes are necessarily
                    # invention — and invented notes anchor every later step in
                    # a false reality (measured: hallucinated chapter titles
                    # self-reinforce into wrong summaries). Strip them and say
                    # so; the corrective note teaches the protocol better than
                    # any instruction does.
                    presented_so_far = state.get("presented_pages") or set()
                    if not presented_so_far and not inflight and not [i for i in (state.get("opened") or {}) if i != "root"]:
                        step_note("Notes ignored: nothing was visible yet — write notes only about pages and results you can actually see.")
                    else:
                        notebook = state.setdefault("notebook", [])
                        notebook.append(str(written.strip())[:1500])
                        while sum(len(n) for n in notebook) > 8000 and len(notebook) > 1:
                            notebook.pop(0)
                reads_now = state.get("book_pages") or []
                keep = parsed.get("keepPages")
                if isinstance(keep, list) and reads_now:
                    kept = state.setdefault("kept_pages", set())
                    wanted_keys = set()
                    for entry in keep:
                        if isinstance(entry, (int, float)) and not isinstance(entry, bool):
                            wanted_keys.update((r["id"], r["page"]) for r in reads_now if r["page"] == int(entry))
                        elif isinstance(entry, dict):
                            wanted_keys.update((r["id"], r["page"]) for r in reads_now
                                               if r["page"] == entry.get("page") and r["id"] == entry.get("id"))
                    kept.update(wanted_keys)
                step_reason = parsed.get("reason")
                reason_text = step_reason.strip()[:120] if isinstance(step_reason, str) and step_reason.strip() else ""
                if action == "open":
                    ids = parsed.get("ids")
                    if not course:
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Tried to open records with no course memory in this turn"
                        step_note("Open rejected: course memory is not part of this turn.")
                        dispatch()
                        return
                    if not can_read:
                        # nothing fresh remains: opening again cannot help. With MCP
                        # on the turn is not over — the model may still call tools or
                        # answer — so this becomes a step note and the loop continues.
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Tried reading again after browsing ended"
                        if mcp:
                            step_note("Open rejected: browsing is exhausted for this turn.")
                            dispatch()
                        else:
                            finish({"records": dict(opened_now), "lookupExhausted": True})
                        return
                    ok, result = state["registry"].call("open", {"ids": ids}, "tutor")
                    if not ok or (isinstance(result, dict) and result.get("error")):
                        # repeated or invalid opens end browsing instead of looping —
                        # except with MCP on, where the model gets the rejection as a
                        # step note and picks something else (the 10-step cap bounds it)
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Browsing ended without new records" if not mcp else "Open rejected"
                        detail = result.get("error") if isinstance(result, dict) else ""
                        if mcp:
                            step_note(("Open rejected: " + detail[:120]) if detail else
                                      "Open rejected: already open or not visible.")
                            self.changed.emit()
                            dispatch()
                        else:
                            finish({"records": dict(opened_now), "lookupExhausted": True})
                        return
                    opened_titles = result.get("opened") if isinstance(result, dict) else []
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["summary"] = ("Chose open — opened " + ", ".join(opened_titles[:6])) if opened_titles else "Chose open"
                    if reason_text:
                        invocation["summary"] += " — " + reason_text
                    step_note("Opened " + ", ".join(opened_titles[:6]) + ".")
                    self.changed.emit()
                    dispatch()
                    return
                if action == "page":
                    # bounded textbook reading: at most 6 page reads per batch,
                    # one active book, each physical page at most once; invalid
                    # or repeated requests end browsing instead of looping
                    from desktop import books as bookmod
                    book_id = parsed.get("id")
                    requested = parsed.get("page", parsed.get("pages"))
                    wanted = bookmod.parse_pages(requested)
                    mapped = {}
                    if self._memory:
                        for node_id, node in opened_now.items():
                            if node_id == "root":
                                continue
                            ref = self._memory.book_ref(node_id)
                            if ref:
                                mapped[node_id] = (node, ref)
                    reads = state.setdefault("book_pages", [])
                    seen = state.setdefault("pages_seen", set())
                    shelf_hit = next((item for item in state.get("shelf") or []
                                      if isinstance(book_id, str) and item["id"] == book_id), None)
                    # pages are always read as image + text. One call reads a
                    # batch of at most 6; the turn budget is 48 pages, so a whole
                    # document can be covered batch by batch — the images cost
                    # context only until the model has written its notes on them
                    shelf_count = len(state.get("shelf") or [])
                    known_id = isinstance(book_id, str) and (book_id in mapped or shelf_hit is not None)
                    fresh = [p for p in wanted if (book_id, p) not in seen] if known_id else []
                    room = min(6, 48 - len(reads))
                    if shelf_hit is not None:
                        book_rule = True
                    else:
                        book_rule = (not state.get("active_book") or state.get("active_book") == book_id)
                    valid = known_id and bool(fresh) and room > 0 and book_rule
                    error_note = ""
                    if not valid:
                        known = sorted(set(mapped) | {i["id"] for i in state.get("shelf") or []})
                        if not known_id:
                            error_note = "Unknown id " + repr(book_id)[:40] + "; use exactly one of: " + ", ".join(known)[:200]
                        elif not wanted:
                            error_note = 'page must be like 12, "12-14" or "12,13,14", got ' + repr(requested)[:20]
                        elif not fresh:
                            visible = sorted(p for (_, p) in seen)
                            listed = ", ".join(map(str, visible[:24]))
                            nxt = (max(visible) + 1) if visible else 1
                            if state.get("vision") == "yes":
                                # image-mode pages drop out after viewing: the
                                # re-requested pages are NOT in context — the
                                # notes are their only record. Repeating a batch
                                # just re-burns the turn's page budget.
                                error_note = ("Pages " + listed + " were already read this turn — your notes above are their record. ")
                            else:
                                error_note = ("Pages " + listed + " are already visible above — use them. ")
                            if visible:
                                error_note += "Next unread: page {}. Read it or finish with ready.".format(nxt)
                        elif room <= 0:
                            error_note = "Page reading limit reached; answer with what you have"
                        else:
                            error_note = "Another book is already open this turn"
                    got = []
                    # every page reaches the model as a rendered image plus its
                    # extracted text. Text books are always text only.
                    def read_with_visual(path, physical, visual):
                        # text-only models get no use from a rendered png they
                        # can never see — skipping it also makes the read count
                        # as text-mode, so it stays in context all turn
                        if (not visual or bookmod._is_text_book(path)
                                or state.get("vision") != "yes"):
                            return bookmod.read_page(path, physical, visual=False)
                        return bookmod.read_page(path, physical, visual=True)

                    if valid:
                        if shelf_hit is not None:
                            node, path = {"title": shelf_hit["title"]}, shelf_hit["path"]
                            stale = False
                        else:
                            node, ref = mapped[book_id]
                            path = ref["path"]
                            stale = not bookmod.unchanged(path, {"mtime_ns": ref["mtime_ns"], "size": ref["size"]})
                        if stale:
                            error_note = "The textbook file changed since it was linked."
                        else:
                            # pages past the limit or the end of the book are dropped
                            for number in fresh[:room]:
                                try:
                                    got.append(read_with_visual(path, number, True))
                                except bookmod.BookError as error:
                                    error_note = str(error)[:160]
                                    break
                    if not got:
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["error"] = error_note or "Invalid or repeated textbook page request."
                        note = "Textbook page request rejected" + (": " + error_note[:100] if error_note else "") + "."
                        if mcp:
                            # the loop continues: a later valid ready may still select
                            # pages genuinely read earlier, so nothing is blocked
                            invocation["summary"] = "Textbook page request rejected"
                            step_note(note)
                            self.changed.emit()
                            dispatch()
                        else:
                            invocation["summary"] = "Textbook reading ended"
                            step_note(note)
                            # an invalid or repeated request must never silently
                            # deliver pages through the deterministic fallback
                            state["book_pages_blocked"] = True
                            finish({"records": dict(opened_now), "lookupExhausted": True})
                        return
                    if book_id in mapped:
                        state["active_book"] = book_id  # single-active rule is memory-book-only
                        node = mapped[book_id][0]
                    # shelf hits already set node above; memory refs use the mapped node
                    for read in got:
                        seen.add((book_id, read["page"]))
                        reads.append({"id": book_id, "title": node["title"], "page": read["page"],
                                      "label": read["label"], "text": read["text"],
                                      "png": read.get("png", "")})
                    numbers = ", ".join(str(read["page"]) for read in got)
                    invocation["running"] = False
                    _close_invocation(invocation)
                    summary = "Read {} p.{}".format(node["title"][:40], numbers)
                    if reason_text:
                        summary += " — " + reason_text
                    invocation["summary"] = summary
                    skipped = [str(p) for p in fresh if p not in {read["page"] for read in got}]
                    # coverage is the orientation a small model cannot maintain
                    # by itself: without an explicit running count it reads one
                    # or two batches, feels finished and answers from a fraction
                    # of the document. Stated deterministically at every read.
                    doc_total = next((read.get("count") for read in got if read.get("count")), None)
                    covered = len({p for (bid, p) in seen if bid == book_id})
                    coverage = ""
                    if doc_total:
                        coverage = " Coverage: {} of {} pages of this document read.".format(covered, doc_total)
                        if covered < doc_total:
                            coverage += " Next unread: page {}.".format(
                                min((p for p in range(1, doc_total + 1) if (book_id, p) not in seen), default=doc_total))
                    step_note("Read {} page {}.".format(node["title"][:40], numbers)
                              + coverage
                              + (" Not read (limit or outside the book): " + ", ".join(skipped[:10]) + "."
                                 if skipped else ""))
                    self.changed.emit()
                    dispatch()
                    return
                if action == "call":
                    tool = parsed.get("tool")
                    arguments = parsed.get("arguments")
                    if raws and isinstance(arguments, dict):
                        arguments = dict(arguments)
                    elif raws and arguments is None:
                        arguments = {}
                    if raws and isinstance(arguments, dict):
                        # <raw name="X"> blocks exist because models break
                        # backslashes inside long JSON strings: X must be a
                        # string property of the tool's schema and absent from
                        # the JSON arguments; content is verbatim. Anything
                        # else fails as an invalid call, never as a guess.
                        schema0 = {}
                        for entry in (flow.tools_context() if flow and flow.discovered else []):
                            if entry.get("name") == tool:
                                schema0 = entry.get("input_schema") or {}
                                break
                        properties = schema0.get("properties") or {}
                        bad = ""
                        for raw_name, content in raws.items():
                            shape = properties.get(raw_name)
                            if not isinstance(shape, dict) or shape.get("type") != "string":
                                bad = "raw block '%s' is not a string argument of this tool" % raw_name
                                break
                            if raw_name in arguments:
                                bad = "raw block '%s' duplicates an argument" % raw_name
                                break
                            arguments[raw_name] = content
                        if bad:
                            state["calls_used"] += 1
                            invocation["running"] = False
                            _close_invocation(invocation)
                            invocation["summary"] = "Chose call — invalid: " + bad[:120]
                            step_note("External call rejected: " + bad[:160])
                            dispatch()
                            return
                    if state["calls_used"] >= 5:
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Chose call — rejected: the external call budget is used up"
                        step_note("External call rejected: the 5-call budget is used up.")
                        dispatch()
                        return
                    described = {t["name"]: t for t in (flow.tools_context() if flow and flow.discovered else [])}
                    problem = ""
                    if not isinstance(tool, str) or not tool:
                        problem = "missing tool name"
                    elif tool in state["declined_tools"]:
                        problem = "the learner declined this tool"
                    elif tool not in described:
                        problem = "unknown tool"
                    elif not isinstance(arguments, dict):
                        problem = "arguments must be an object"
                    else:
                        from desktop.tools import _check_arguments
                        schema = (described.get(tool) or {}).get("input_schema") or {"type": "object", "properties": {}}
                        problem = _check_arguments(schema, arguments)
                    if problem:
                        state["calls_used"] += 1  # invalid attempts count toward the budget
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Chose call — invalid: " + problem[:120]
                        note = "External call rejected: " + problem[:160]
                        missing = problem.split(".")[-1] if problem.startswith("missing argument: arguments.") else ""
                        missing_shape = (schema.get("properties") or {}).get(missing) if missing else None
                        if missing and isinstance(missing_shape, dict) and missing_shape.get("type") == "string":
                            note += (' Supply it in a <raw name="' + missing + '"> block after the JSON '
                                     'object: the opening tag on the next line, then the complete text '
                                     'exactly as it should be sent, then </raw>.')
                        step_note(note)
                        dispatch()
                        return
                    signature = tool + "\n" + json.dumps(arguments, sort_keys=True, ensure_ascii=False)
                    if signature in state["call_history"]:
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Chose call — rejected: identical call already ran"
                        step_note("External call rejected: identical tool and arguments already ran.")
                        dispatch()
                        return
                    state["call_history"].append(signature)
                    state["calls_used"] += 1
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["summary"] = "Chose call " + tool + (" — " + reason_text if reason_text else "")
                    step_note("Calling " + tool + ".")
                    # the route timeout must not run while waiting for approval
                    # or the tool itself — it restarts with the next dispatch
                    timer.stop()

                    def execute_done(outcome):
                        if self._routes.get(index) is not state:
                            return
                        record = outcome.get("record")
                        error = outcome.get("error") or ""
                        fetched = outcome.get("images") or []
                        if fetched:
                            room = 6 - len(state["images"])  # at most 6 pictures per turn
                            notes = []
                            for image in fetched[:max(0, room)]:
                                state["images"].append(image)
                                image_id = "img" + str(len(state["images"]))
                                image["id"] = image_id
                                title = str(image.get("title", ""))[:40]
                                notes.append(image_id + (" '" + title + "'" if title else ""))
                            if notes:
                                step_note((outcome.get("tool") or tool) + ": fetched " + ", ".join(notes) + ".")
                            state["last_tool_error"] = None
                        if outcome.get("declined"):
                            state["declined_tools"].add(outcome["declined"])
                            step_note(outcome["declined"] + ": declined by the learner.")
                            state["mcp_note"] = "Lookup declined by the user."
                        elif outcome.get("records"):
                            # created documents: one factual record per file,
                            # paths held separately — never in any prompt,
                            # record text, step or history
                            for rec in outcome["records"]:
                                state["ext_counter"] += 1
                                rec = dict(rec)
                                rec["id"] = "mcp:%s#%d" % (rec.get("tool") or outcome.get("tool") or "tool", state["ext_counter"])
                                state["ext_records"].append(rec)
                            for info in outcome.get("files") or []:
                                info = dict(info)
                                # tool output dirs are not a storage location: the
                                # file moves into the chat's temporary session area
                                # and lives there until the learner saves or
                                # discards it — never in the Library by default
                                try:
                                    from desktop import sessionfiles
                                    moved = sessionfiles.store_file(
                                        "chat-" + str(index), str(info.get("path", "")),
                                        str(info.get("name", ""))[:100] or None)
                                    info["path"] = str(moved)
                                    info["temporary"] = True
                                except (OSError, ValueError):
                                    pass
                                state["files"].append(dict(info))
                                # the file card appears live, before the answer —
                                # and survives the answer being stopped
                                if hasattr(self._bridge, "noteFile"):
                                    self._bridge.noteFile(info)
                            names = ", ".join(str(f.get("name", ""))[:40] for f in outcome.get("files") or [])
                            step_note((outcome.get("tool") or "tool") + ": created " + names + ".")
                            state["last_tool_error"] = None
                        elif record is not None:
                            state["ext_counter"] += 1
                            record = dict(record)
                            record["id"] = "mcp:%s#%d" % (record.get("tool") or outcome.get("tool") or "tool", state["ext_counter"])
                            state["ext_records"].append(record)
                            step_note((record.get("tool") or "tool") + ": kept '" + str(record.get("title", ""))[:60] + "'.")
                            state["last_tool_error"] = None
                        elif error:
                            short = error[:120]
                            if "no useful evidence" in error:
                                step_note((outcome.get("tool") or "tool") + ": nothing useful.")
                            else:
                                step_note((outcome.get("tool") or "tool") + ": failed — " + short)
                            state["mcp_note"] = error[:200]
                            state["last_tool_error"] = {"tool": outcome.get("tool") or tool,
                                                        "message": error[:1200]}
                        dispatch()

                    # local tools (the built-in latex server, determined by
                    # comparing configured command/args to our own paths) are
                    # exempt from the ask-again-when-notes-open rule: nothing
                    # leaves the machine. Always-allow is still required.
                    local_tool = bool(flow and flow.is_local_tool(tool))
                    flow.execute(tool, arguments, step_reason or "", execute_done,
                                 notes_open=notes_open() and not local_tool)
                    return
                if action == "memory":
                    changes = parsed.get("changes")
                    problem = ""
                    ops = []
                    if not can_stage():
                        problem = "memory staging is not available now"
                    elif not isinstance(changes, list) or not 1 <= len(changes) <= 3:
                        problem = "changes must be a list of 1-3 operations"
                    elif not all(isinstance(c, dict) for c in changes):
                        problem = "each change must be an object"
                    else:
                        for change in changes:
                            if change.get("op") not in ("create", "edit", "link", "unlink"):
                                problem = "only create, edit, link and unlink are allowed"
                                break
                        ops = [dict(c) for c in changes]
                    prepared = None
                    if not problem:
                        opened_ids = set(state["opened"])
                        head_now = self._memory.head() if self._memory else ""
                        prepared = self._memory.prepare(ops, opened_ids, head_now)
                        if prepared.get("error"):
                            problem = prepared["error"]
                    if problem:
                        state["stage_rejections"] = state.get("stage_rejections", 0) + 1
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Chose memory — rejected: " + problem[:120]
                        step_note("Memory change rejected: " + problem[:160])
                        dispatch()
                        return
                    state["stage"] = {"ops": ops, "opened": sorted(set(state["opened"])),
                                      "head": prepared["head"], "review": prepared["review"],
                                      "reason": reason_text or "Memory change"}
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["summary"] = "Chose memory — staged, waiting for the learner's review"
                    step_note("Memory change staged, waiting for the learner's review.")
                    dispatch()
                    return
                if action == "ready":
                    # coverage reality check: a contiguous read front starting at
                    # page 1 that stops short of the document end is the signature
                    # of the premature-summary failure — the outline on page 1
                    # makes the model feel it knows the whole document. The harness
                    # knows the real numbers; put them in front of the model once.
                    # Re-choosing ready passes: targeted questions legitimately
                    # finish early, so this is a checkpoint, never a wall.
                    if True:
                        presented = state.get("presented_pages") or set()
                        lengths = {}
                        for item in (state.get("shelf") or []):
                            if item.get("id") and item.get("count"):
                                lengths[str(item["id"])] = (int(item["count"]), str(item.get("title") or "the document")[:60])
                        # explicit scope in the request overrides the
                        # whole-document assumption: "summarise the first 10
                        # pages" is DONE at page 10, and rejecting that ready
                        # would be a false positive that misdirects the model
                        # into reading pages it was never asked about. Numeric
                        # scopes only — "up to the multiplexer section" is not
                        # machine-checkable and falls back to whole-document.
                        scope_end = scope_end_from_question(question)
                        fronts = []
                        for book_id, (total, title) in lengths.items():
                            pages = sorted(p for (i, p) in presented if i == book_id)
                            if len(pages) < 2:
                                continue  # a lone page is a targeted lookup, never coverage
                            front = 0
                            for p in pages:
                                if p == front + 1:
                                    front = p
                                else:
                                    break
                            target = min(scope_end, total) if scope_end else total
                            if front >= 2 and front < target:
                                fronts.append((title, front, target))
                        # strikes per coverage level: a re-ready at the SAME
                        # front with no new reading in between is usually the
                        # model pattern-matching its way out of work — measured:
                        # it re-readies immediately after one rejection and the
                        # turn ends half-read. Two rejections per front before
                        # the escape opens: a genuinely answered targeted
                        # question pays two fast steps, an exploiter mostly
                        # complies instead. A front that advanced and readies
                        # again is the same premature pattern one batch later.
                        strikes = state.get("coverage_strikes") or {}
                        fronts = [f for f in fronts if strikes.get(f[1], 0) < 2]
                        if fronts:
                            title, front, total = fronts[0]
                            strikes[front] = strikes.get(front, 0) + 1
                            state["coverage_strikes"] = strikes
                            invocation["running"] = False
                            _close_invocation(invocation)
                            invocation["summary"] = "Chose ready — only %d of %d pages read" % (front, total)
                            nxt = min(front + 4, total)
                            step_note("You have read only pages 1-%d of %d in %s. If the task is about the whole document, it is NOT done: continue with pages %d-%s now. If the question is truly answered already, choose ready again." % (
                                front, total, title, front + 1, nxt))
                            self.changed.emit()
                            dispatch()
                            return
                    # the model's own task list is a commitment device: ready
                    # with unfinished tasks is a contradiction — reject it like
                    # any other invalid step instead of letting the turn end
                    # half-done (measured: whole-document reads stopped after
                    # one batch because "ready" pattern-matches once any notes
                    # exist, roadmap pages included)
                    open_tasks = [t for t in (state.get("tasks") or [])
                                  if t.get("status") in ("pending", "doing")]
                    # harness-kept reading tasks reconcile against ground truth,
                    # so an open one is never a false positive: the work is
                    # genuinely not done. No escape for those — the plan in the
                    # model's own context says what comes next, and a ready that
                    # contradicts it is always wrong. Model-owned tasks keep the
                    # one-correction escape: they are the model's to redefine.
                    reading_open = [t for t in open_tasks
                                    if re.match(r"read pages?\s*\d+", t["task"].lower())]
                    if open_tasks and (reading_open or not state.get("tasks_finished_once")):
                        if not reading_open:
                            state["tasks_finished_once"] = True  # one correction, then trust it
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Chose ready — own task list still unfinished"
                        names = "; ".join(t["task"][:60] for t in open_tasks[:3])
                        step_note("Not ready: your plan is unfinished (" + names +
                                  "). The next item is your next action — do it now." +
                                  ("" if reading_open else " Or rewrite the list dropping what truly cannot be done, with a reason in your plan."))
                        self.changed.emit()
                        dispatch()
                        return
                    # chosen pictures: known ids only, first three kept — when
                    # pictures were fetched but the key is missing, one nudge
                    chosen_images = []
                    if state["images"]:
                        known = {img["id"]: img for img in state["images"]}
                        raw_choice = parsed.get("images")
                        if raw_choice is None and not state.get("images_nudged"):
                            state["images_nudged"] = True
                            invocation["running"] = False
                            _close_invocation(invocation)
                            invocation["summary"] = "Chose ready — image choice missing, asked once"
                            step_note('Choose which images to show with "images" on ready, or [].')
                            dispatch()
                            return
                        if isinstance(raw_choice, list):
                            for image_id in raw_choice:
                                if isinstance(image_id, str) and image_id in known:
                                    chosen_images.append(known[image_id])
                                if len(chosen_images) >= 3:
                                    break
                    state["chosen_images"] = chosen_images
                    records = {i: n for i, n in opened_now.items() if i != "root"}
                    # active records are the freshly consulted ones, captured at
                    # this revision — reused without re-reading until memory moves
                    if course:
                        chat.records = dict(records)
                        chat.head = self._memory.head() if self._memory else ""
                    session = {"records": records}
                    missing = parsed.get("missing")
                    if isinstance(missing, str) and missing.strip() and course:
                        session["missing"] = missing.strip()[:200]
                        head_now = self._memory.head() if self._memory else ""
                        known = {m["rule"] for m in chat.misses}
                        if session["missing"] not in known:
                            chat.misses.append({"rule": session["missing"], "revision": head_now,
                                                "inspected": sorted(opened_now)})
                    for field in ("observation", "question"):
                        value = parsed.get(field)
                        if isinstance(value, str) and value.strip() and course:
                            session[field] = value.strip()[:400]
                            if field == "observation":
                                chat.observations.append(session[field])
                                chat.observations = chat.observations[-6:]
                            else:
                                chat.questions.append(session[field])
                                chat.questions = chat.questions[-4:]
                    lesson = parsed.get("lesson")
                    if course and isinstance(lesson, list) and all(isinstance(x, str) for x in lesson):
                        if lesson != chat.lesson:
                            chat.lesson = lesson[:8]
                            chat.step = 1
                        step = parsed.get("step")
                        if isinstance(step, int) and 1 <= step <= max(1, len(chat.lesson)):
                            chat.step = step
                        session["lesson"] = list(chat.lesson)
                        session["step"] = chat.step or 1
                    elif course and chat.lesson:
                        session["lesson"] = list(chat.lesson)
                        session["step"] = chat.step or 1
                    rule = parsed.get("rule")
                    if isinstance(rule, str) and rule.strip() and course:
                        session["rule"] = rule.strip()[:1200]
                    # an explicitly directed learner-typed formula/convention can
                    # be offered for saving even without a prior miss — but only
                    # exact verbatim text they typed, never document contents,
                    # guesses or model inventions
                    suggest = parsed.get("suggestRule")
                    if (course and isinstance(suggest, str) and suggest.strip() and not session.get("rule")
                            and not parsed.get("assume")):
                        candidate_text = suggest.strip()
                        typed = (question or "").split("\n\nAttached text:")[0]
                        if 0 < len(candidate_text) <= 1200 and candidate_text in typed:
                            session["suggestion"] = candidate_text
                    if parsed.get("assume") is True:
                        session["assume"] = True
                    unavailable = parsed.get("unavailable")
                    if (isinstance(unavailable, str) and unavailable.strip()
                            and len(unavailable.strip()) <= 80):
                        # ignored when real output exists this turn: a kept
                        # external record or a created file means the capability
                        # demonstrably was available after all
                        if not state["ext_records"] and not state["files"]:
                            # tools connected but never tried: nudge once — earlier
                            # replies claiming missing tools bias the model otherwise
                            if (external_tools() and state["calls_used"] == 0
                                    and not state["declined_tools"]
                                    and not state.get("unavailable_nudged")):
                                state["unavailable_nudged"] = True
                                names = ", ".join(t.get("name", "") for t in external_tools()
                                                  if t.get("name"))[:300]
                                invocation["running"] = False
                                _close_invocation(invocation)
                                invocation["summary"] = "Chose ready — tools available, asked to reconsider"
                                step_note("Connected tools: " + names +
                                          ". Use one if it fits the request; otherwise return ready.")
                                dispatch()
                                return
                            session["unavailableRequest"] = unavailable.strip()
                    if state.get("chosen_images"):
                        session["images"] = [{"id": img["id"], "title": img.get("title", ""),
                                              "description": img.get("description", ""),
                                              "source": img.get("source", ""),
                                              "credit": img.get("credit") or {},
                                              "data": img["data"],
                                              "visible": state.get("vision") == "yes"}
                                             for img in state["chosen_images"]]
                    session["missCountAtStart"] = state["miss_count_at_start"]
                    if chat.misses and course:
                        session["inspected"] = list(chat.misses[-1]["inspected"])
                    # prior session evidence accompanies the final tutoring turn
                    if course and chat.observations:
                        session["observations"] = list(chat.observations[-6:])
                    if course and chat.questions:
                        session["questions"] = list(chat.questions[-4:])
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["summary"] = "Chose ready" + (" — " + reason_text if reason_text else "")
                    finish(session, decision=parsed)
                    return
                invocation["running"] = False
                _close_invocation(invocation)
                invocation["summary"] = "Finished lookup"
                finish({"records": dict(opened_now)})

            def complete():
                drain()
                if generation != state["generation"] or state.get("process") is not process:
                    delete_later(process)
                    return
                state["process"] = None
                timer.stop()
                events = state["events"]
                failed_start = process.error() == QProcess.FailedToStart
                exit_code = process.exitCode()
                stderr = bytes(process.readAllStandardError()).decode(errors="replace")
                delete_later(process)
                if failed_start or exit_code != 0:
                    failure = _sanitize(stderr, bool(injected.get("cloud")))
                    if (_is_context_overflow(stderr) and state.get("keep_thinking")
                            and not state.get("overflow_retried")
                            and (state.get("interrupted_thinking") or any(
                                str(r.get("label", "")).startswith("Step ") and r.get("thinking")
                                for r in activity))):
                        # the carried thinking may be what tipped the context over:
                        # drop it and retry this same step once — never summarising
                        state["overflow_retried"] = True
                        state["keep_thinking"] = False
                        state["interrupted_thinking"] = ""
                        invocation["running"] = False
                        _close_invocation(invocation)
                        invocation["summary"] = "Step failed"
                        invocation["error"] = failure
                        step_note("Context was full; retried without earlier thinking")
                        self.changed.emit()
                        dispatch()
                        return
                    if _is_context_overflow(stderr) and state.get("overflow_retried"):
                        failure = "Context limit reached. Start a new chat or shorten the request."
                    invocation["running"] = False
                    _close_invocation(invocation)
                    invocation["error"] = failure
                    invocation["summary"] = "Step failed"
                    finish({}, failure)
                    return
                handle_step(events, invocation)

            if fabricated is not None:
                handle_step(fabricated, invocation)
                return
            process.finished.connect(complete)
            process.errorOccurred.connect(lambda error: complete() if error == QProcess.FailedToStart else None)
            process.readyReadStandardOutput.connect(drain)
            timer.start(ROUTE_TIMEOUT_MS)
            process.start(str(self._worker), [])
            process.write(json.dumps(turn, ensure_ascii=False).encode("utf-8"))
            process.closeWriteChannel()

        def on_timeout():
            if self._routes.get(index) is state:
                finish({}, "The course lookup timed out.")

        if flow is not None:
            def guard_haystack():
                parts = [question]
                for message in (messages or []):
                    if message.get("role") == "user":
                        parts.append(str(message.get("content", ""))[:1200])
                for rec in state.get("ext_records") or []:
                    parts.append(str(rec.get("title", "")))
                    parts.append(str(rec.get("text", "")))
                    for url in rec.get("sources") or []:
                        parts.append(str(url))
                return "\n".join(parts)
            flow.guard_haystack = guard_haystack

        timer.timeout.connect(on_timeout)
        state["registry"] = self._registry(state)
        self.changed.emit()  # strip shows the loop is busy

        # ── mechanical reading pipeline ──────────────────────────────────
        # Coverage questions on a single shelf document: the reading order is
        # trivially mechanical, so the harness drives it and the model only
        # writes notes — free text, no JSON, no navigation, no decisions.
        # When the estimated context approaches the window minus headroom the
        # notes fold into a running digest (rolling compression, one model
        # call) and reading continues; the finish path is the ordinary answer
        # composition, which receives the notes as stepNotes.
        def pipe_candidate():
            if not coverage_intent(question):
                return None
            docs = [i for i in (state.get("shelf") or [])
                    if i.get("count") and i.get("path") and int(i.get("count") or 0) > 2]
            if len(docs) != 1:
                return None  # zero or several documents — judgment needed, agentic loop keeps those
            return docs[0]

        def pipe_estimate_tokens(exchanges, extra_images, extra_text):
            # crude but conservative: 4 chars per text token, ~1170 per page
            # image at the server's pixel budget. Only a trigger threshold —
            # never a correctness condition.
            chars = sum(len(e.get("output", "")) + len(e.get("prompt", "")) for e in exchanges) + len(extra_text)
            return chars // 4 + extra_images * 1170 + 1200  # system+question overhead

        def pipe_fire():
            pipe = state["pipe"]
            if self._routes.get(index) is not state:
                return
            batches = pipe["batches"]
            if pipe["idx"] >= len(batches):
                # all batches transcribed — assemble the corpus for the answer
                pipe_assemble()
                return
            start, stop = batches[pipe["idx"]]
            doc = pipe["doc"]
            from desktop import books as bookmod
            visual = state.get("vision") == "yes" and not bookmod._is_text_book(doc["path"])
            pages = []
            for number in range(start, stop + 1):
                try:
                    pages.append(bookmod.read_page(doc["path"], number, visual=visual))
                except Exception:
                    break
            if not pages:
                finish({"records": dict(state["opened"]), "lookupExhausted": True})
                return
            # cached batch: this document was transcribed before — the vision
            # cost was paid once, this turn runs on cheap text. Zero-model-call
            # cache hit: inject the transcription as the exchange directly.
            pipe = state["pipe"]
            batch_key = "b{}-{}".format(start, stop)
            cache = pipe.get("cache") or {}
            if batch_key in cache:
                invocation = {"label": "Reading pages {}-{}".format(start, stop), "running": False,
                              "t0": time.monotonic(), "kind": "step",
                              "thinking": "", "summary": "Pages {}-{} — transcription cached from an earlier read".format(start, stop), "error": ""}
                invocation["ms"] = 0
                activity.append(invocation)
                pipe.setdefault("transcriptions", {})[batch_key] = cache[batch_key]
                self.changed.emit()
                pipe["idx"] += 1
                pipe_fire()
                return
            # every transcription batch is an independent, question-free call:
            # pages do not depend on each other, the transcript must be reusable
            # across different questions (it is cached), and replaying earlier
            # batches would only inflate the context toward a compression the
            # reading phase does not need at all
            prompt_text = ("Transcribe pages " + str(pages[0]["page"]) + "-" + str(pages[-1]["page"]) +
                           " of this document now — everything, page by page.")
            pipe_fire_read(prompt_text, pages, visual)

        def pipe_fire_read(prompt_text, pages, visual):
            pipe = state["pipe"]
            start, stop = pipe["batches"][pipe["idx"]]
            invocation = {"label": "Reading pages {}-{}".format(start, stop), "running": True,
                          "t0": time.monotonic(), "kind": "step",
                          "thinking": "", "summary": "Reading pages {}-{} of {}".format(start, stop, pipe["doc"].get("title", "")[:40]), "error": ""}
            activity.append(invocation)
            self.changed.emit()
            user_msg = {"role": "user", "content": prompt_text}
            if visual:
                pngs = [p["png"] for p in pages if p.get("png")]
                if pngs:
                    user_msg["images"] = pngs
            else:
                # text mode: extraction rides in the message itself
                user_msg["content"] = prompt_text + "\n\n" + "\n\n".join(
                    "[Page {}]\n{}".format(p["page"], p.get("text", "")[:1800]) for p in pages)
            pipe_model_call([user_msg], invocation, lambda text, err="": pipe_read_done(text, err))

        def pipe_read_done(text, error=""):
            pipe = state["pipe"]
            notes = text.strip()
            if notes:
                batch = pipe["batches"][pipe["idx"]]
                key = "b{}-{}".format(batch[0], batch[1])
                pipe.setdefault("transcriptions", {})[key] = notes
                pipe.setdefault("cache", {})[key] = notes
                save_transcriptions(pipe["doc"]["path"], pipe.get("cache_key"), {key: notes})
            elif error:
                # a provider error is never silently retried: 400s are
                # deterministic, 429s demand backoff — both are surfaced on
                # the invocation and the turn answers with what was gathered
                pipe_assemble()
                return
            elif pipe.get("retry_idx") != pipe["idx"]:
                # one empty retry — a blank transcription with NO error is
                # almost always a transient truncation; skipping loses pages
                pipe["retry_idx"] = pipe["idx"]
                pipe_fire()
                return
            pipe["idx"] += 1
            pipe_fire()

        def pipe_assemble():
            # reading is done (or stopped at a provider error) — the corpus is
            # everything transcribed, in page order. It reaches the answer
            # composition as the stepNotes: full text when it fits the window,
            # a rolling digest when it does not — exactly the handoff the
            # answer path already understands.
            pipe = state["pipe"]
            keys = ["b{}-{}".format(b[0], b[1]) for b in pipe["batches"]]
            parts = [pipe.get("transcriptions", {}).get(k, "") for k in keys]
            corpus = "\n\n".join(p for p in parts if p)
            if not corpus.strip():
                finish({"records": dict(state["opened"]), "lookupExhausted": True})
                return
            window = probe_context_window(state.get("provider") or {})
            # the answer call carries system+conversation+question besides the
            # corpus, and its generation (thinking included) needs room — the
            # corpus may take at most half the window before it must compress
            budget_chars = max(4000, (window // 2) * 4)
            if len(corpus) <= budget_chars:
                state["notebook"] = [corpus]
                finish({"records": dict(state["opened"]), "lookupExhausted": True})
                return
            pipe["corpus_parts"] = [p for p in parts if p]
            pipe["digest"] = ""
            pipe_compress_roll(0, budget_chars)

        def pipe_compress_roll(part_idx, budget_chars):
            # rolling compression, the user's design: digest + next section fold
            # into a new digest, one mechanical call at a time. Question-aware —
            # compression is per-question work (only the raw transcription is
            # cached), so relevance weighting is legitimate here.
            pipe = state["pipe"]
            parts = pipe["corpus_parts"]
            if part_idx >= len(parts):
                state["notebook"] = [pipe["digest"]]
                finish({"records": dict(state["opened"]), "lookupExhausted": True})
                return
            invocation = {"label": "Compressing transcript", "running": True,
                          "t0": time.monotonic(), "kind": "step",
                          "thinking": "", "summary": "Folding section {} of {} into the running digest…".format(part_idx + 1, len(parts)), "error": ""}
            activity.append(invocation)
            self.changed.emit()
            if pipe["digest"]:
                prompt_text = ("Here is your running digest of the document so far:\n\n" + pipe["digest"] +
                               "\n\nHere is the transcription of the next section:\n\n" + parts[part_idx] +
                               "\n\nFold them into one updated digest. Keep everything needed to answer: " + question[:200] +
                               " — and keep every equation, definition and circuit description that carries meaning. Be as compact as possible without losing substance.")
            else:
                prompt_text = ("Compress this document section into a dense digest. Keep everything needed to answer: " + question[:200] +
                               " — and keep every equation, definition and circuit description that carries meaning. Be as compact as possible without losing substance.\n\n" + parts[part_idx])
            pipe_model_call([{"role": "user", "content": prompt_text}], invocation,
                            lambda text, err="": pipe_folded(text, part_idx, budget_chars), mode="tutorcompress")

        def pipe_folded(text, part_idx, budget_chars):
            pipe = state["pipe"]
            if text.strip():
                pipe["digest"] = text.strip()
            # a failed or empty fold keeps the prior digest and the section is
            # lost — same data-loss posture as a failed read: continue with
            # what exists rather than die mid-turn
            pipe_compress_roll(part_idx + 1, budget_chars)

        def pipe_model_call(messages, invocation, on_complete, mode="tutorread"):
            # every call owns its process and its event list LOCALLY — shared
            # state corruption under overlap was the first pipeline bug:
            # completions no-op'd against the process guard and the turn hung
            process = QProcess(self)
            state["process"] = process
            events_local = []
            state["generation"] += 1
            generation = state["generation"]
            state["model_calls"] += 1
            timer = state["timer"]
            completed = {"done": False}

            turn = {
                "provider": injected,
                "model": model,
                "mode": mode,
                "context": "{}",
                "messages": messages,
            }
            # transcription and compression are perception/extraction work, not
            # reasoning — measured A/B on qwen3vl-4b-thinking: identical output
            # quality, 24.5s vs 263s for two pages (11,899 of 13,549 generated
            # tokens were pure rumination). Thinking stays on only where it
            # earns its cost: the final answer synthesis, which runs on the
            # ordinary composition path with the session setting.
            turn["think"] = False

            def drain():
                while process.canReadLine():
                    line = bytes(process.readLine()).decode("utf-8", errors="replace")
                    try:
                        event = json.loads(line)
                    except ValueError:
                        event = {"invalid": True}
                    events_local.append(event)
                    piece = event.get("thinking") if isinstance(event, dict) else None
                    if isinstance(piece, str) and piece:
                        room = 65536 - len(invocation["thinking"])
                        if room > 0:
                            invocation["thinking"] += piece[:room]
                            self.changed.emit()

            def complete():
                if completed["done"]:
                    return
                completed["done"] = True
                drain()
                if generation != state["generation"]:
                    delete_later(process)
                    return
                if state.get("process") is process:
                    state["process"] = None
                timer.stop()
                delete_later(process)
                invocation["running"] = False
                _close_invocation(invocation)
                text = "".join(e.get("text", "") for e in events_local if isinstance(e.get("text"), str))
                # provider errors are not empty replies — a 400 will fail
                # forever, a 429 demands backoff not repetition. Surface the
                # real error and let the caller decide; blind immediate retry
                # of these is what turned a payload rejection into a
                # rate-limiting cascade on cloudflare (measured, Dec 2025)
                err_text = ""
                for e in events_local:
                    if isinstance(e, dict) and e.get("error"):
                        err_text = str(e["error"])[:200]
                        if not err_text or err_text in ("{}", "null"):
                            err_text = str(e.get("message") or e)[:200]
                        break
                if err_text and not text.strip():
                    invocation["summary"] = "Provider error"
                    invocation["error"] = err_text
                else:
                    invocation["summary"] = (invocation.get("label", "") + " — done") if text.strip() else "Empty reply"
                invocation["detail"] = text[:2000]
                self.changed.emit()
                on_complete(text, err_text)

            process.finished.connect(complete)
            process.errorOccurred.connect(lambda error: complete() if error == QProcess.FailedToStart else None)
            process.readyReadStandardOutput.connect(drain)
            timer.start(ROUTE_TIMEOUT_MS)
            process.start(str(self._worker), [])
            process.write(json.dumps(turn, ensure_ascii=False).encode("utf-8"))
            process.closeWriteChannel()

        def begin():
            if self._routes.get(index) is not state:
                return
            pipe_doc = pipe_candidate()
            if pipe_doc is not None:
                scope = scope_from_question(question)
                total = int(pipe_doc.get("count") or 0)
                pstart = max(1, scope[0]) if scope else 1
                ptarget = min(scope[1], total) if scope else total
                window = probe_context_window(state.get("provider") or {})
                if state.get("vision") == "yes":
                    # transcription calls are independent and thinking-free
                    # (measured 10x cheaper, same quality) — the only reserves
                    # are the system prompt and the transcription output
                    # itself, ~700 tokens per page and scaling with the batch
                    budget = max(1170, window - PIPELINE_CONTEXT_HEADROOM - 2500)
                    size = max(3, min(30, budget // 1170))
                    prov = state.get("provider") or {}
                    is_local = bool(prov.get("port")) or "127.0.0.1" in str(prov.get("baseUrl") or "") or "localhost" in str(prov.get("baseUrl") or "")
                    if not is_local:
                        # cloud vision endpoints cap images per request well
                        # below what their token windows allow — measured on
                        # cloudflare gemma: 10-image batches rejected instantly,
                        # 6-image accepted
                        size = min(size, 6)
                else:
                    size = PIPELINE_BATCH_TEXT
                batches = []
                while pstart <= ptarget:
                    stop = min(pstart + size - 1, ptarget)
                    batches.append((pstart, stop))
                    pstart = stop + 1
                if batches:
                    cached_pages, cache_key = load_transcriptions(pipe_doc["path"])
                    state["pipe"] = {"doc": pipe_doc, "batches": batches, "idx": 0, "exchanges": [],
                                     "cache": cached_pages, "cache_key": cache_key}
                    activity.append({"label": "Reading pipeline", "running": False, "thinking": "",
                                     "kind": "harness",
                                     "summary": "Coverage request — reading {} pages mechanically in {} batches".format(
                                         batches[-1][1] - batches[0][0] + 1, len(batches)),
                                     "error": ""})
                    self.changed.emit()
                    pipe_fire()
                    return
            if course:
                # deterministic named-course lookup first — but ONLY when the model
                # is not picking sources itself: with MCP on, matches are listed as
                # candidates and the model decides what to open
                state["course_targets"] = lookup["targets"]
                state["matched"] = lookup["matched"]
                state["foreign"] = foreign
                candidate_ids = set(lookup["matched"])
                if mcp and chat.records and chat.head == head:
                    candidate_ids |= {i for i in chat.records if i != "root"}
                state["candidate_ids"] = candidate_ids
                if mcp and self._memory:
                    parent_of = {}
                    for edge in self._memory.graph_map()["edges"]:
                        parent_of.setdefault(edge["child"], edge["parent"])
                    state["parent_of"] = parent_of
                if not mcp:
                    rounds_before = state["rounds"]
                    self._preopen_courses(state)
                    if state["rounds"] > rounds_before or lookup["matched"]:
                        opened_matches = [n["title"] for i, n in state["opened"].items()
                                          if i in set(lookup["matched"])]
                        if opened_matches:
                            activity.append({"label": "Found in notes", "running": False, "thinking": "",
                             "kind": "harness",
                                             "summary": "Deterministic lookup opened: " + ", ".join(opened_matches[:6]),
                                             "error": ""})
                self.changed.emit()
            dispatch()

        if mcp and flow is not None:
            flow_turn = {"provider": injected, "model": model, "think": think,
                         "messages": (list(messages or []) + [{"role": "user", "content": question}])}

            def discovered(_flow):
                if self._routes.get(index) is not state:
                    return
                if not flow.discovered:
                    state["mcp_note"] = flow.discovery_error or "MCP discovery failed."
                    step_note("MCP discovery failed: no external tools this turn.")
                begin()

            flow.discover(flow_turn, activity, discovered)
        else:
            begin()

    def cancel(self, index):
        state = self._routes.pop(index, None)
        if state:
            state["generation"] += 1  # invalidate every pending closure
            timer = state.get("timer")
            if timer:
                timer.stop()
                timer.deleteLater()
                state["timer"] = None
            proc = state.get("process")
            if proc:
                state["process"] = None
                if proc.state() != QProcess.NotRunning:
                    proc.kill()
                proc.deleteLater()

    def close(self):
        for index in list(self._routes):
            self.cancel(index)


class RuleCapture(QObject):
    """One independent staged organizer per chat capturing a learner-supplied
    rule. Receives only the rule text — never the chat. Approval is gated on
    course_ops_allowed and applies only through the ordinary atomic path."""

    changed = Signal()

    def __init__(self, bridge, memory, worker_path, index, full=False):
        super().__init__(bridge)
        from desktop.organizer import Organizer
        self.index = index
        self.status = "requested"
        self.full = bool(full)  # full memory-agent session vs create-only rule capture
        self.request_text = ""

        def filter_ops(changes):
            if course_ops_allowed(changes):
                return ""
            return ("Only new course notes or folders can be created here. "
                    "Do not propose pins, edits, links or unlinks.")
        self.organizer = Organizer(bridge, memory, worker_path, staged=True,
                                   ops_filter=None if self.full else filter_ops,
                                   exclude_pins=not self.full)
        self.organizer.changed.connect(self._watch)
        self.organizer.progressChanged.connect(self.changed.emit)

    def _status(self):
        state = self.organizer.state
        if self.status in ("applied", "discarded", "failed"):
            return self.status
        if state["error"] and not state["busy"] and not state["paused"]:
            return "failed"
        if state["proposal"]:
            return "pending_approval"
        if state["busy"]:
            return "planning"
        if state.get("paused"):
            return "failed"
        # terminal idle without a proposal after the session ended is a failure,
        # never a fresh-looking request state
        if self.status not in ("requested",):
            return "failed"
        return self.status

    def _watch(self):
        self.status = self._status()
        self.changed.emit()

    def send(self, provider, model, missing, rule, think=None):
        if self.full:
            # the tutor's handoff goes to the agent verbatim — self-contained
            # by protocol, never chat text
            request = str(rule).strip()[:4000]
        else:
            request = ("Store this learner-supplied course rule as reference knowledge for "
                       + missing + ": " + rule)
        self.request_text = request
        kwargs = {"think": think} if think is not None else {}
        self.organizer.send(dict(provider), model, request, **kwargs)

    def state(self):
        st = self.organizer.state
        ops_allowed = True if self.full else (
            course_ops_allowed(self.organizer._pending_ops or []) if self.organizer._pending_ops else True)
        return {
            "busy": st["busy"],
            "error": st["error"] if ops_allowed or not self.organizer._pending_ops else
                     "The capture tried to change existing memory. Only new course notes are allowed here.",
            "proposal": st["proposal"] if ops_allowed else [],
            "blocked": bool(self.organizer._pending_ops) and not ops_allowed,
            "tasks": st["tasks"],
            "status": self._status(),
            "invocations": [dict(entry) for entry in self.organizer._invocations],
            "kind": "request" if self.full else "rule",
            "request": self.request_text if self.full else "",
        }

    def approve(self):
        ops = self.organizer._pending_ops
        if not ops or (not self.full and not course_ops_allowed(ops)):
            self.status = "failed"
            self.changed.emit()
            return "Only new course notes can be applied here."
        self.organizer.approve()
        if self.organizer.state["error"]:
            self.status = "failed"
            self.changed.emit()
            return self.organizer.state["error"]
        self.status = "applied"
        self.changed.emit()
        return ""

    def discard(self):
        self.organizer.discard()
        self.status = "discarded"
        self.changed.emit()

    def close(self):
        self.organizer.close()


class DirectChange(QObject):
    """A memory change the step loop staged itself this turn: fully validated
    through memory.prepare inside the loop, no model calls here at all. Same
    review interface as RuleCapture — approval re-validates and applies through
    the ordinary atomic path with the stored head guard."""

    changed = Signal()

    def __init__(self, bridge, memory, index, ops, opened, head, review, reason):
        super().__init__(bridge)
        self._bridge = bridge
        self._memory = memory
        self.index = index
        self.status = "pending_approval"
        self._ops = [dict(op) for op in ops]
        self._opened = set(opened)
        self._head = head
        self._review = [dict(row) for row in review]
        self.request_text = str(reason or "")[:400]

    def state(self):
        return {
            "busy": False,
            "error": "",
            "proposal": [dict(row) for row in self._review],
            "blocked": False,
            "tasks": [],
            "status": self.status,
            "invocations": [],
            "kind": "direct",
            "request": self.request_text,
        }

    def approve(self):
        if self.status != "pending_approval" or not self._memory:
            self.status = "failed"
            self.changed.emit()
            return "This change is no longer waiting for review."
        error = self._memory.apply(list(self._ops), set(self._opened), self._head)
        if error:
            self.status = "failed"
            self.changed.emit()
            return error
        self.status = "applied"
        self._bridge.memoryChanged.emit()
        self.changed.emit()
        return ""

    def discard(self):
        self.status = "discarded"
        self.changed.emit()

    def close(self):
        self.setParent(None)
