"""Grove's unified agent harness.

A turn is one planner call that writes a guide, then one native tool loop that
runs until the model replies in plain text. Tutoring, documents, external
tools and memory all share this loop; the memory chat only adds one system
prompt. Python validates every tool call, and memory changes stay staged until
the learner clicks Apply.
"""
import ast
import json
import re
import socket
import threading
import time
from collections import deque
from pathlib import Path

import jsonschema
from referencing import Registry
from PySide6.QtCore import QObject, Property, Signal, Slot

from desktop import books
from desktop.provider_errors import sanitize

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
PAGE_LIMIT = 4
STEP_LIMIT = 24
RESULT_CHARS = 16000
THOUGHT_CHARS = 3000
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[A-Za-z_][\w-]*')

QUOTE_END = re.compile(r"(?<!\\)(?:\\\\)*'")  # a quote after an even number of backslashes


# in JSON that already fails to parse, a backslash JSON cannot read (\solution) or one starting a LaTeX
# command (\textbf, \frac) rather than a tab or form feed; doubling keeps it as written
BAD_ESCAPE = re.compile(r'(?<!\\)((?:\\\\)*)\\(?![\\"/n]|u[0-9a-fA-F]{4}|[bfrt](?![A-Za-z]))')


def loose_json(text):
    """Parse JS-style call arguments: bare keys and single-quoted raw strings (backslashes kept as written).
    A quote inside such a string may be an apostrophe, so each possible end is tried until the rest parses."""
    def gap(i):
        while i < len(text) and text[i].isspace():
            i += 1
        return i

    tries = iter(range(2000))  # caps the search, so a broken call fails fast instead of freezing the app

    def value(i, key=False):  # yields every (value, next index) reading of text at i
        i = gap(i)
        if text[i:i + 1] in ("{", "["):
            yield from items(i + 1, "}" if text[i] == "{" else "]")
        elif text[i:i + 1] == "'":
            for m in QUOTE_END.finditer(text, i + 1):  # a key ends at its first quote; a value may end at any quote before , ] or }
                j = m.end() - 1
                if text[gap(j + 1):gap(j + 1) + 1] in (":" if key else ",]}"):
                    if next(tries, None) is None:
                        return
                    yield text[i + 1:j].replace("\\'", "'"), j + 1
                if key:
                    return
        elif m := TOKEN.match(text, i):
            try:
                yield json.loads(m[0]), m.end()
            except ValueError:
                if key and m[0][0] != '"':
                    yield m[0], m.end()

    def items(i, close):
        keyed = close == "}"
        if text[gap(i):gap(i) + 1] == close:
            yield ({} if keyed else []), gap(i) + 1
            return
        for k, after in (value(i, key=True) if keyed else [(None, i)]):
            if keyed and not (isinstance(k, str) and text[gap(after):gap(after) + 1] == ":"):
                continue
            for v, j in value(gap(after) + 1 if keyed else after):
                sep, j = text[gap(j):gap(j) + 1], gap(j) + 1
                rest = items(j, close) if sep == "," else [({} if keyed else [], j)] if sep == close else []
                for r, end in rest:
                    yield ({k: v, **r} if keyed else [v, *r]), end

    return next((v for v, end in value(0) if gap(end) == len(text)), None)


MODES = {
    "normal": ("normal.txt", "Normal: the agent answers the request directly."),
    "teach": ("teach.txt", "Teach: the agent explains with its own worked example and leaves the "
                           "learner's exercise for them to try."),
    "guide": ("guide.txt", "Guide: the agent asks one guiding question and never gives the learner's answer."),
    "memory": ("normal.txt", "Memory chat: the agent reads and edits saved notes; changes wait for Apply."),
}
INTENSITY = {
    "strict": "Strict: ask for intuition or justification without naming the next step. "
              "Offer rule recall when stuck; give the rule when requested.",
    "balanced": "Balanced: point to one relevant definition or relationship if needed.",
    "supportive": "Supportive: break down a prerequisite or offer a small analogous task.",
}


def prompt(name):
    return (PROMPTS / name).read_text(encoding="utf-8").strip()


def tool(name, description, schema, run):
    """run(arguments, done) calls done(text) exactly once, now or later."""
    return {"name": name, "description": description, "input_schema": schema, "run": run}


def signature(spec):
    schema = spec["input_schema"]
    required = schema.get("required", [])
    return ", ".join(f"{key}: {value.get('type', 'any') if isinstance(value, dict) else 'any'}"
                     + ("" if key in required else "?")
                     for key, value in schema.get("properties", {}).items())


def wire_name(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(name))[:64]


def document_tools(documents):
    """documents: [{"id", "title", "pages", "path"}]. Paths never reach the model."""
    by_id = {doc["id"]: doc for doc in documents}

    def run(args, done):
        doc = by_id.get(args["document"])
        if doc is None:
            return done("Unknown document id. Use an id from the document list.", failed=True)
        count = doc["pages"] or 1
        first = max(1, args["first_page"])
        last = min(max(first, args.get("last_page") or first), count)
        if first > count:
            return done(f"{doc['title']} has only {count} pages.", failed=True)
        end = min(last, first + PAGE_LIMIT - 1)
        parts = []
        for page in range(first, end + 1):
            try:
                info = books.read_page(doc["path"], page)
                parts.append(f"[Page {page}] (printed page {info['label']})\n"
                             + (info["text"] or "(no extractable text)"))
            except books.BookError as error:
                parts.append(f"[Page {page}] could not be read: {error}")
        note = f"{doc['title']}: pages {first}-{end} of {count}."
        if end < last:
            note += (f" Only {PAGE_LIMIT} pages per call: read pages {end + 1}-{min(last, end + PAGE_LIMIT)} "
                     f"next and continue until page {last}.")
        done(note + "\n\n" + "\n\n".join(parts))

    if not documents:
        return []
    schema = {"type": "object", "properties": {
        "document": {"type": "string", "enum": list(by_id)},
        "first_page": {"type": "integer", "minimum": 1},
        "last_page": {"type": "integer", "minimum": 1}}, "required": ["document", "first_page"]}
    return [tool("read_document", f"Read physical pages of a listed document, at most {PAGE_LIMIT} per call. "
                 "Call again for the next pages.", schema, run)]


class MemoryTools:
    """Read and stage memory changes. memory.prepare validates every operation;
    stage() only shows the review card, and only Apply writes."""

    def __init__(self, memory, stage):
        self.memory, self.stage = memory, stage
        self.opened = set()
        self.head = memory.head()

    def read(self, args, done):
        found = []
        for node_id in args["ids"][:6]:
            node = self.memory.inspect_node(node_id)
            if node is None:
                found.append({"id": node_id, "error": "not found"})
            else:
                self.opened.add(node_id)
                found.append(node)
        done(json.dumps(found, ensure_ascii=False), failed=all("error" in node for node in found))

    def change(self, args, done):
        result = self.memory.prepare(args["changes"], self.opened, self.head)
        if "error" in result:
            return done("Rejected; nothing was staged. " + result["error"], failed=True)
        self.stage(list(args["changes"]), set(self.opened), result["head"], result["review"],
                   str(args.get("summary", ""))[:400])
        done("Staged for review. Nothing is saved until the learner clicks Apply.")

    def tools(self):
        change = {"type": "object", "properties": {
            "op": {"type": "string", "enum": ["create", "edit", "link", "unlink", "pin"],
                   "description": "edit: give a new title, new text, or both"},
            "id": {"type": "string"},
            "parent": {"type": "string", "description": "create: where to put it; link/unlink: the record to link under"},
            "target": {"type": "string", "description": "link/unlink/pin: the record being linked"},
            "kind": {"type": "string", "enum": ["folder", "note", "skill"]}, "title": {"type": "string"},
            "text": {"type": "string"}, "scope": {"type": "string", "enum": ["all", "normal", "teach", "guide"]}},
            "required": ["op"]}
        return [
            tool("memory_read", "Open saved memory records by id. 'root' lists the top level; "
                 "'pinned' lists response preferences. Each record lists the records under it (children) "
                 "and the ones it is under (parents).",
                 {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "string"},
                                                           "minItems": 1, "maxItems": 6}},
                  "required": ["ids"]}, self.read),
            tool("memory_change", "Stage changes to saved memory for the learner to Apply or Discard. "
                 "Open every record you change first; link and unlink may use any id a memory_read result showed.",
                 {"type": "object", "properties": {"changes": {"type": "array", "items": change,
                                                               "minItems": 1, "maxItems": 8},
                                                   "summary": {"type": "string"}},
                  "required": ["changes"]}, self.change),
        ]


def mcp_tools(flow, note_file, note_images, notes_open):
    """Discovered MCP tools. McpFlow keeps the approval card and execution.
    Once private notes are open every call goes through the approval card."""
    out = []
    for spec in flow.tools_context():
        name = spec["name"]

        def run(args, done, name=name):
            def finished(result):
                if result.get("files"):
                    for info in result["files"]:
                        note_file(info)
                    return done("Created " + ", ".join(f"{f['name']} ({f.get('pages') or '?'} pages)"
                                                       for f in result["files"])
                                + ". The learner sees a download card.")
                if result.get("declined"):
                    return done("The learner declined this call. Do not retry it.", failed=True)
                if result.get("error"):
                    return done("Failed: " + str(result["error"]), failed=True)
                images = result.get("images") or []
                note_images(images)
                shown = "; ".join(i.get("title") or i.get("source") or "picture" for i in images)
                done(result.get("text") or (f"Fetched {shown}. The learner sees it below your answer."
                                            if images else "No result."), images)
            flow.execute(name, args, "", finished, notes_open=notes_open())

        out.append(tool(wire_name(name), spec.get("description", "")[:1000], spec["input_schema"], run))
    return out


def loose_value(text):
    """A raw call value: JSON when it is a number, list, object or literal, else the text itself."""
    if re.fullmatch(r"\s*(?:[\[{].*|-?\d[\d.eE+-]*|true|false|null)\s*", text, re.S):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


# what may stand between a tool's name and its arguments: quotes, tags, "arguments":, [ARGS], an index
CALL_GAP = re.compile(r'(?:"(?:arguments|parameters|args|input)"\s*:|\s|["\'>:,=]|\d+(?=<)'
                      r'|<[^<>\n]{0,40}>\w{0,8}|\[\w+\])*')
# <parameter=k>v</parameter>, <parameter name="k">v</parameter>, <arg_key>k</arg_key><arg_value>v</arg_value>
CALL_PAIR = re.compile(r'<(?:parameter=([\w.-]+)|parameter name="([\w.-]+)"|arg_key>\s*([\w.-]+)\s*</arg_key>\s*'
                       r'<arg_value)>\n?(.*?)\n?</(?:parameter|arg_value)>', re.S)
CALL_END = re.compile(r"</(?:tool_call|function|invoke)>")


def call_pairs(text, pos):
    """The key/value tags from pos up to the closing tag between two of them, which ends the call."""
    pairs = []
    for pair in CALL_PAIR.finditer(text, pos):
        if CALL_END.search(text, pos, pair.start()):
            break
        pairs.append(pair.groups())
        pos = pair.end()
    return pairs


def named_call(text, tools):
    """The first offered tool's name followed by its arguments, whatever markup the model wrapped them in:
    JSON, <parameter> or <arg_key> tags, or name(key=value)."""
    text = re.sub(r"^\s*(?:<think>.*?</think>|<\|channel>.*?<channel\|>)", "", text, flags=re.S)
    names = "|".join(map(re.escape, sorted(tools, key=len, reverse=True)))
    for m in re.finditer(rf"(?<![\w.-])(?:functions\.)?({names})(?![\w-])", text) if names else ():
        name, start = m[1], CALL_GAP.match(text, m.end()).end()
        args = None
        if text.startswith("{", start):
            for body in (text[start:], BAD_ESCAPE.sub(r"\1\\\\", text[start:])):
                try:
                    args = json.JSONDecoder().raw_decode(body)[0]
                    break
                except ValueError:
                    pass
            else:
                body = re.sub(r'<\|"\|>(.*?)<\|"\|>', lambda v: json.dumps(v[1], ensure_ascii=False), text[start:], flags=re.S)
                args = loose_json(body[:body.rfind("}") + 1])
        elif text.startswith("(", start) and ")" in text[start:]:
            try:
                node = ast.parse("f" + text[start:text.rindex(")") + 1], mode="eval").body
                node = node.elts[0] if isinstance(node, ast.Tuple) else node
                args = isinstance(node, ast.Call) and {k.arg: ast.literal_eval(k.value) for k in node.keywords} or None
            except (SyntaxError, ValueError):
                pass
        elif pairs := call_pairs(text, m.end()):
            props = ((tools.get(name) or {}).get("input_schema") or {}).get("properties") or {}
            args = {}
            for a, b, c, value in pairs:
                key = a or b or c
                string = isinstance(props.get(key), dict) and props[key].get("type") == "string"
                args[key] = value if string else loose_value(value)
        if isinstance(args, dict):
            return {"name": name, "arguments": args}
    return None


def parse_call(text, tools):
    body = re.sub(r"^<\|channel>.*?<channel\|>|^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.S).strip()
    # Native call syntax leaked as text, e.g. <|tool_call>call:NAME{key: 'v'}<tool_call|> or call:NAME(key='v')
    native = re.fullmatch(r"(?:<\|?tool_call\|?>)?\s*call:([\w.-]+)\s*(\{.*\}|\(.*\))\s*(?:<\|?/?tool_call\|?>)?",
                          body, re.S)
    if native:
        raw = re.sub(r'<\|"\|>(.*?)<\|"\|>', lambda m: json.dumps(m[1], ensure_ascii=False), native[2], flags=re.S)
        if raw.startswith("("):
            try:
                node = ast.parse("f" + raw, mode="eval").body
                return {"name": native[1], "arguments": {k.arg: ast.literal_eval(k.value) for k in node.keywords}}
            except (SyntaxError, ValueError):
                return None
        data = {"tool": native[1], "arguments": loose_json(raw)}
    else:
        try:
            data = json.loads(body)
        except ValueError:
            try:
                data = json.loads(BAD_ESCAPE.sub(r"\1\\\\", body))
            except ValueError:
                return None
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    name = isinstance(data, dict) and (data.get("tool") or data.get("name"))
    if isinstance(name, str) and name in tools and isinstance(data.get("arguments", {}), dict):
        return {"name": name, "arguments": data.get("arguments") or {}}
    return None


class Call(QObject):
    """One worker call on a background thread. `ready` fires when events are
    waiting in `events`; `ended` fires once with "" or the error text."""
    ready = Signal()
    ended = Signal(str)

    def __init__(self, parent, query, models=False):
        super().__init__(parent)
        self.query, self.models, self.events = query, models, deque()
        self.stopped, self._sockets = False, []

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.stopped = True
        for sock in self._sockets:
            self._close(sock)

    def _hold(self, sock):
        self._sockets.append(sock)
        if self.stopped:
            self._close(sock)

    @staticmethod
    def _close(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _emit(self, signal, *args):
        try:
            signal.emit(*args)
        except RuntimeError:  # the receiver was deleted after a stop
            self.stop()

    def _run(self):
        def push(event):
            self.events.append(event)
            if len(self.events) == 1:  # a single wakeup drains every queued event
                self._emit(self.ready)
        from desktop import worker  # on first use, so Grove starts without loading http.client
        try:
            error = worker.run(self.query, push, self._hold, self.models)
        except Exception as unexpected:  # ended must always fire, or the chat stays busy
            error = f"{type(unexpected).__name__}: {unexpected}"
        self._emit(self.ended, error)


class Agent(QObject):
    """One planner call, then model -> tool -> model until a plain-text reply."""
    delta = Signal(str)
    reset = Signal()
    thinking = Signal(str)
    changed = Signal()
    finished = Signal("QVariantMap")
    failed = Signal(str)

    def __init__(self, parent, turn, tools, *, mode="normal", extra="", context="", steps=None):
        super().__init__(parent)
        self.turn, self.mode = turn, mode
        self.tools = {t["name"]: t for t in tools}
        self.extra, self.context = extra, context
        self.empty = 0
        self.native = bool(turn.get("nativeTools")) and turn["provider"].get("api") != "anthropic"
        self.steps = steps if steps is not None else []
        self.transcript, self.guide, self.thought, self.used = [], "", "", set()
        self.next = [str(g) for g in turn.get("nextGuides") or []]  # guides for later parts of the request
        self.call, self.stopped, self.count = None, False, 0
        self.last_failure = None  # (call, error, warned) of the previous call if it failed

    def start(self):
        if self.turn.get("guide"):  # a later part of the request: the planner already wrote its guide
            self.guide = str(self.turn["guide"])[:4000]
            self.steps.append({"label": "Plan", "kind": "step", "running": False, "thinking": "", "error": "",
                               "ms": 0, "summary": self.guide[:600]})
            return self._step()
        catalog = "\n".join(f"- {t['name']}: {t['description'][:200]}" for t in self.tools.values())
        system = "\n\n".join(filter(None, [prompt("planner.txt"), "Mode: " + MODES[self.mode][1],
                                           "Tools the agent can use:\n" + (catalog or "- none"), self.context]))
        self._call(system, [], "Plan", self._planned, stream=False)

    def stop(self):
        self.stopped = True
        if self.call is not None:
            self.call.stop()

    def _planned(self, entry, text, event):
        guides = [g.strip()[:4000] for g in re.split(r"^\s*---+\s*$", text, flags=re.M) if g.strip()] or [""]
        if self.mode == "memory":
            guides = ["\n\n".join(guides)]
        self.guide, self.next = guides[0], guides[1:4]
        request = re.search(r"^\s*Request:\s*(.+)$", self.guide, re.M)
        if self.next and request:  # the learner's message asks for every part; this agent sees only its own
            later = "; ".join(m[1] for g in self.next if (m := re.search(r"^\s*Request:\s*(.+)$", g, re.M)))
            last = self.turn["messages"][-1]
            self.turn["messages"][-1] = dict(last, content=f"{last['content']}\n\n(Do only this part now: {request[1]}"
                                                           + (f". Left for later parts, after your reply: {later})" if later else ")"))
        entry["summary"] = (self.guide[:600] or "No guide") + (f" (+{len(self.next)} later parts)" if self.next else "")
        self._step()

    def _system(self, final):
        base = prompt(MODES[self.mode][0])
        if self.mode == "guide":
            base += "\n" + INTENSITY.get(self.turn.get("intensity"), INTENSITY["balanced"])
        parts = [base, prompt("agent.txt"), self.extra, self.context]
        if self.guide:
            parts.append("Planner guide for this task (written before any tool ran):\n" + self.guide)
        if self.next:
            parts.append("Your part is only the guide above. After your reply, other agents do these later parts; "
                         "do not do them yourself:\n" + "\n---\n".join(self.next)[:1500])
        if self.thought.strip():
            parts.append("Your own thinking earlier in this task. Continue from it instead of starting over:\n"
                         + self.thought[-THOUGHT_CHARS:])
        if final:
            parts.append("The tool budget is used up. Answer now from the results you have and say what is missing.")
        elif self.tools:
            parts.append("Tools and their exact argument names:\n" + "\n".join(
                f"- {name}({signature(t)}): {t['description'][:300]}" for name, t in self.tools.items()))
            if not self.native:
                parts.append("To call a tool, reply with only this JSON object and nothing else: "
                             '{"tool": "<name>", "arguments": {...}}')
        return "\n\n".join(filter(None, parts))

    def _step(self):
        if self.stopped:
            return
        self.count += 1
        final = self.count > STEP_LIMIT
        self._call(self._system(final), [] if final or not self.native else list(self.tools.values()),
                   f"Step {self.count}", self._stepped, stream=True)

    def _call(self, system, tools, label, on_done, stream):
        entry = {"label": label, "running": True, "kind": "step", "thinking": "", "summary": "Thinking…",
                 "error": "", "t0": time.monotonic()}
        self.steps.append(entry)
        self.changed.emit()
        messages = [{k: m[k] for k in ("role", "content", "images") if k in m} for m in self.turn["messages"]]
        if label != "Plan":
            messages += self.transcript
        wire = {"provider": self.turn["provider"], "model": self.turn["model"], "mode": "agent", "context": "{}",
                "system": system, "messages": messages, "vision": str(self.turn.get("vision") or "unknown"), "native_tools": bool(tools),
                "tools": [{k: t[k] for k in ("name", "description", "input_schema")} for t in tools]}
        if self.turn.get("think") is not None:
            wire["think"] = self.turn["think"]
        state = {"text": "", "sent": 0, "hold": None, "event": None}
        call = self.call = Call(self, wire)
        call.ready.connect(lambda: self._read(call, entry, state, stream))
        call.ended.connect(lambda error: self._done(call, entry, state, on_done, error))
        call.start()

    def _read(self, call, entry, state, stream):
        while call.events:
            event = call.events.popleft()
            if event.get("thinking"):
                entry["thinking"] += event["thinking"]
                self.thinking.emit(event["thinking"])
            state["text"] += event.get("text") or ""
            if stream and state["hold"] is None and state["text"].strip():
                # a reply that opens like JSON may be a text-form tool call: hold it
                state["hold"] = state["text"].lstrip()[0] in "{[`<"
            if stream and state["hold"] is False and len(state["text"]) > state["sent"]:
                self.delta.emit(state["text"][state["sent"]:])
                state["sent"] = len(state["text"])
            if event.get("done"):
                state["event"] = event
        self.changed.emit()

    def _done(self, call, entry, state, on_done, error):
        self._read(call, entry, state, False)
        call.deleteLater()
        if self.call is call:
            self.call = None
        entry["running"] = False
        entry["ms"] = int((time.monotonic() - entry.pop("t0")) * 1000)
        if self.stopped:
            return
        if state["event"] is None:
            entry["error"] = entry["summary"] = sanitize(error or "worker failed",
                                                         bool(self.turn["provider"].get("cloud")))
            self.changed.emit()
            return self.failed.emit(entry["error"])
        on_done(entry, state["text"], state)

    def _stepped(self, entry, text, state):
        self.thought += entry["thinking"]
        call = state["event"].get("tool_call") or self._text_call(text)
        if call is None or not self.tools:
            if not text.strip():
                self.empty += 1
                if self.empty > 4:
                    entry["error"] = entry["summary"] = "Empty reply"
                    return self.failed.emit("The model returned an empty reply.")
                entry["summary"] = "Empty reply; retrying with JSON tool calls"
                self.native = False
                self.transcript.append({"role": "user", "content": "(Your last reply was empty. Call the next tool "
                                        "or write the final answer.)"})
                return self._step()
            if len(text) > state["sent"]:
                self.delta.emit(text[state["sent"]:])
            entry["summary"] = "Answered"
            self.changed.emit()
            return self.finished.emit({**state["event"], "nextGuides": self.next})
        if state["sent"]:
            self.reset.emit()  # prose before a tool call is not the answer
        self._run_tool(entry, text if state["event"].get("tool_call") else "", call)

    def _text_call(self, text):
        """A tool call written as text: the whole reply, a ```json block inside it, or a {"tool": ...} ending it."""
        blocks = [text] + re.findall(r"```(?:json)?\s*(.*?)```", text, re.S)
        blocks += re.findall(r'(\{\s*"tool".*\})\s*$', text, re.S)
        return next((call for block in blocks if (call := parse_call(block, tools=self.tools))),
                    None) or named_call(text, self.tools)

    def _run_tool(self, entry, text, call):
        name, args = call.get("name"), call.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except ValueError:
                pass
        plain = json.loads(json.dumps(args, default=str, skipkeys=True))  # keys become strings, so they sort
        key = json.dumps([name, plain], sort_keys=True)
        repeat = self.last_failure if self.last_failure and self.last_failure[0] == key else None
        if repeat and repeat[2]:
            entry["error"] = entry["summary"] = f"{name} repeated after failing"
            return self.failed.emit(f"The model kept repeating a {name} call that failed: {repeat[1][:300]}")
        call_id = f"call_{len(self.transcript)}"
        if self.native:
            self.transcript.append({"role": "assistant", "content": text,
                                    "tool_calls": [{"id": call_id, "name": name, "arguments": args}]})
        else:
            self.transcript.append({"role": "assistant", "content": json.dumps({"tool": name, "arguments": args})})
        brief = next((v for v in (args or {}).values() if isinstance(v, (str, int)) and len(str(v)) <= 60), "") \
            if isinstance(args, dict) else ""
        entry["summary"] = f"{name}({brief})"
        self.used.add(name)
        self.changed.emit()
        finished = []

        def done(result, images=(), failed=False):
            if finished or self.stopped:
                return
            finished.append(True)
            result = str(result)[:RESULT_CHARS]
            self.last_failure = (key, repeat[1] if repeat else result, bool(repeat)) if failed or repeat else None
            entry["summary"] += " → " + result.splitlines()[0][:120] if result else ""
            if self.native:
                self.transcript.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": result})
            else:
                self.transcript.append({"role": "user", "content": f"[Result of {name}]\n{result}"})
            if images and self.turn.get("vision") == "yes":  # vision models look at what they fetched
                self.transcript.append({"role": "user", "content": f"[Picture from {name}]",
                                        "images": [i["data"] for i in images if i.get("data")]})
            self.changed.emit()
            self._step()

        if repeat:
            return done("This call is the same as your last one, which failed. Change the arguments or do "
                        f"something else. Sending it again ends the turn. The error was: {repeat[1]}", failed=True)
        spec = self.tools.get(name)
        if spec is None:
            return done(f"Unknown tool {name}. Available: {', '.join(self.tools)}.", failed=True)
        try:  # an empty registry: schema $refs never trigger network fetches
            validator = jsonschema.Draft202012Validator(spec["input_schema"], registry=Registry())
            problem = next(validator.iter_errors(args), None)
        except Exception:
            return done(f"{name} has a tool schema Grove cannot check.", failed=True)
        if problem:
            where = "/".join(map(str, problem.absolute_path))
            return done(f"Invalid arguments: {where + ': ' if where else ''}{problem.message}. "
                        f"Call {name}({signature(spec)}).", failed=True)
        try:
            spec["run"](args, done)
        except Exception as error:  # a tool bug must not hang the turn
            done(f"The tool failed: {type(error).__name__}.", failed=True)


class StagedChange(QObject):
    """A memory change waiting on the chat's review card."""
    changed = Signal()

    def __init__(self, parent, memory, ops, opened, head, review, reason):
        super().__init__(parent)
        self.memory, self.ops, self.opened, self.head = memory, ops, opened, head
        self.review, self.reason, self.status = review, reason, "pending_approval"

    def state(self):
        return {"busy": False, "error": "", "proposal": list(self.review), "blocked": False, "tasks": [],
                "status": self.status, "invocations": [], "kind": "direct", "request": self.reason}

    def approve(self):
        error = self.memory.apply(list(self.ops), set(self.opened), self.head) if self.status == "pending_approval" \
            else "This change is no longer waiting for review."
        self.status = "failed" if error else "applied"
        if not error:
            self.parent().memoryChanged.emit()
        self.changed.emit()
        return error

    def discard(self):
        self.status = "discarded"
        self.changed.emit()

    def close(self):
        self.setParent(None)


class MemoryChat(QObject):
    """The Memory tab: the same Agent with the memory prompt and memory tools."""
    changed = Signal()
    progressChanged = Signal()

    def __init__(self, bridge, memory):
        super().__init__(bridge)
        self._bridge, self._memory = bridge, memory
        self._messages, self._steps, self._agent, self._staged = [], [], None, None
        self._error, self._session_cloud = "", ""

    @Property("QVariantMap", notify=changed)
    def state(self):
        return {"messages": [dict(m) for m in self._messages], "busy": self._agent is not None,
                "proposal": list(self._staged[3]) if self._staged else [], "error": self._error}

    @Property(str, notify=progressChanged)
    def liveThinking(self):
        return self._steps[-1]["thinking"] if self._steps else ""

    @Property("QVariantList", notify=progressChanged)
    def invocations(self):
        return [dict(step) for step in self._steps]

    def _emit(self):
        self.progressChanged.emit()
        self.changed.emit()

    @Slot("QVariantMap", str, str)
    @Slot("QVariantMap", str, str, "QVariant")
    @Slot("QVariantMap", str, str, "QVariant", bool)
    def send(self, provider, model, request, think=None, native_tools=False):
        request = str(request).strip()
        if not request or self._agent is not None or not self._memory:
            return
        provider = self._bridge._provider(dict(provider))
        self._session_cloud = provider.get("cloud") or ""
        history = [{"role": m["role"], "content": m["text"]} for m in self._messages
                   if m["role"] in ("user", "assistant") and m["text"]][-12:]
        self._messages.append({"role": "user", "text": request, "trace": []})
        reply = {"role": "assistant", "text": "", "trace": [], "invocations": []}
        self._messages.append(reply)
        self._steps, self._error = [], ""
        turn = {"provider": provider, "model": str(model), "think": think, "nativeTools": bool(native_tools),
                "messages": history + [{"role": "user", "content": request}]}
        tools = MemoryTools(self._memory, lambda *staged: setattr(self, "_staged", staged)).tools()
        agent = self._agent = Agent(self, turn, tools, mode="memory",
                                    extra=prompt("agent_memory.txt"), steps=self._steps)

        def text(piece):
            reply["text"] += piece
            self._emit()

        def end(error=""):
            if self._agent is not agent:
                return
            self._agent, self._error = None, error
            reply["invocations"] = [dict(step) for step in self._steps]
            self._emit()

        agent.delta.connect(text)
        agent.reset.connect(lambda: (reply.update(text=""), self._emit()))
        agent.changed.connect(self.progressChanged)
        agent.finished.connect(lambda _event: end())
        agent.failed.connect(end)
        agent.start()
        self._emit()

    @Slot()
    def pause(self):
        self.stop()

    def stop(self):
        if self._agent is not None:
            agent, self._agent = self._agent, None
            agent.stop()
            self._messages[-1]["invocations"] = [dict(step) for step in self._steps]
            self._messages.append({"role": "status", "text": "Stopped.", "trace": []})
            self._emit()

    @Slot()
    def reset(self):
        self.stop()
        self._messages, self._steps, self._staged, self._error = [], [], None, ""
        self._emit()

    @Slot()
    def reviewStudySkills(self):
        from desktop.skills import STUDY_SKILLS
        if self._agent is not None or not self._memory:
            return
        folder = self._memory.inspect_node("skills") or {"children": []}
        existing = {child["title"].casefold() for child in folder["children"]}
        changes = [{"op": "create", "parent": "skills", "kind": "skill", "id": f"new{number}",
                    "title": title, "text": text}
                   for number, (title, text) in enumerate(STUDY_SKILLS.items(), 1)
                   if title.casefold() not in existing]
        head = self._memory.head()
        preview = self._memory.prepare(changes, ["skills"], head) if changes else {}
        if preview.get("review"):
            self._staged = (changes, {"skills"}, head, preview["review"], "Study skills")
        self._error = preview.get("error", "")
        note = "Apply to add the study skills." if preview.get("review") else "All study skills already exist."
        self._messages.append({"role": "status", "text": note, "trace": []})
        self._emit()

    @Slot()
    def approve(self):
        if not self._staged or self._agent is not None:
            return
        ops, opened, head, _review, _summary = self._staged
        self._staged = None
        self._error = self._memory.apply(list(ops), set(opened), head) or ""
        if not self._error:
            self._messages.append({"role": "status", "text": "Memory changes applied.", "trace": []})
            self._bridge.memoryChanged.emit()
        self._emit()

    @Slot()
    def discard(self):
        if self._staged:
            self._messages.append({"role": "status", "text": "Proposal discarded.", "trace": []})
        self._staged = None
        self._emit()

    def close(self):
        if self._agent is not None:
            self._agent.stop()
            self._agent = None
