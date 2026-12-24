"""MCP step-loop tests: isolated fake MCP stdio server + mock model only.
No live services; config under a temporary XDG_CONFIG_HOME.

The fixed pipeline (plan -> route) is gone: one step loop now decides each
action. These tests script the loop's step replies and keep protecting what
the old planner tests protected: nothing runs before approval, allowlisting,
schema sanitization, evidence validation, binding, cancellation and decline."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from desktop.memory import PinnedMemory

FAKE_SERVER = '''
import json
import sys

def send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()

log = sys.argv[1] if len(sys.argv) > 1 else "/dev/null"

def note(what):
    with open(log, "a") as handle:
        handle.write(what + "\\n")

TOOLS = [
    {"name": "search", "description": "Search the web", "inputSchema": {
        "type": "object", "title": "Search args", "$schema": "http://json-schema.org/draft-07",
        "additionalProperties": False,
        "properties": {"query": {"type": "string", "default": ""}},
        "required": ["query"]}},
    {"name": "hidden", "description": "not allowlisted", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "fancy", "description": "unsupported schema sibling", "inputSchema": {
        "type": "object", "properties": {"x": {"type": "string", "oneOf": []}}}},
]

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except ValueError:
        continue
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        note("initialize")
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "0.1"}}})
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        note("tools/list")
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = req.get("params", {})
        name = params.get("name", "")
        args = params.get("arguments", {})
        note("tools/call " + name + " " + json.dumps(args, sort_keys=True))
        if name == "search":
            query = args.get("query", "")
            text = ("Results for '%s': Amber readings are 23,15,19. "
                    "Source: https://example.com/amber-readings" % query)
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": text}], "isError": False}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "unknown tool"}], "isError": True}})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}})
'''

STEP_CALL = json.dumps({"action": "call", "tool": "web.search",
                        "arguments": {"query": "amber readings"}, "reason": "Need current external data."})
STEP_READY = json.dumps({"action": "ready"})
SUMMARY_KEEP = json.dumps({"keep": True, "title": "Amber readings overview",
                           "text": "Amber readings are 23,15,19 per the search result.",
                           "sources": ["https://example.com/amber-readings"]})
SUMMARY_DROP = json.dumps({"keep": False})
SUMMARY_BAD_URL = json.dumps({"keep": True, "title": "Invented",
                              "text": "Amber readings are 23,15,19.",
                              "sources": ["https://invented.example.com/not-in-result"]})


def make_model_server(written, steps=None, summary=SUMMARY_KEEP):
    """Mock chat completions server. Step-loop posts pop scripted replies;
    when the script runs out the loop model says ready. Tests may reseed
    server.steps between turns."""

    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            written.append(body)
            system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
            if "You condense one external tool result" in system:
                reply = self.server.summary
            elif "tutoring session before the tutor answers" in system:
                reply = self.server.steps.pop(0) if self.server.steps else STEP_READY
            else:
                reply = "tutor answer"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    server.steps = list(steps) if steps is not None else [STEP_CALL]
    server.summary = summary
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class McpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.xdg = root / "config"
        (self.xdg / "grove").mkdir(parents=True)
        self.log = root / "mcp-log.txt"
        self.server_script = root / "fake_server.py"
        self.server_script.write_text(FAKE_SERVER)
        self._old_xdg = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.xdg)
        self.addCleanup(self._restore_xdg)
        self.write_config()

    def _restore_xdg(self):
        if self._old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._old_xdg

    def write_config(self, command=None):
        command = command or sys.executable
        config = {"mcpServers": {"web": {
            "command": command,
            "args": [str(self.server_script), str(self.log)],
            "tools": ["search", "fancy"], "envKeys": []}}}
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps(config))

    def make_env(self):
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        return ChatBridge(memory=memory), memory

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def log_lines(self):
        try:
            return self.log.read_text().splitlines()
        except OSError:
            return []

    def tutor_posts(self, written):
        out = []
        for body in written:
            system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
            if ("You condense" not in system
                    and "tutoring session before the tutor answers" not in system
                    and "memory organizer" not in system):
                out.append(body)
        return out

    def wait(self, predicate, label, timeout=15):
        from PySide6.QtTest import QTest
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(40)
            value = predicate()
            if value:
                return value
        raise AssertionError("timed out: " + label)

    def send_question(self, bridge, server, question="what are the amber readings?", model="demo"):
        # course memory defaults ON now: tests opt out unless they opted in
        # explicitly (enable_course) before calling this
        if not bridge._course.chat(0).consent_key:
            bridge.setCourseEnabled(0, False, self.provider(server), model)
        bridge.send({"provider": self.provider(server), "model": model, "mode": "normal",
                     "context": "{}", "files": [], "mcp": True,
                     "messages": [{"role": "user", "content": question}], "chatIndex": 0})

    def wait_answer(self, written, count=1):
        return self.wait(lambda: self.tutor_posts(written) if len(self.tutor_posts(written)) >= count else None,
                         "tutor answer post")

    def step_posts(self, written):
        return [b for b in written if "tutoring session before the tutor answers"
                in json.dumps(b["messages"][0])]

    def context_of(self, body):
        return json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])

    def seed_course_note(self, memory):
        ops = [{"op": "create", "id": "new1", "parent": "root", "kind": "note",
                "title": "Amber course convention", "text": "amber course reference body"}]
        self.assertEqual(memory.apply(ops, {"root"}, memory.head()), "")
        return memory.children("root")[-1]["id"]  # real id, not the proposal temp id

    # ---- tests ---------------------------------------------------------------
    def test_discovery_allowlist_isolation(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        review = self.wait(lambda: bridge.mcpReview() or None, "review pending")
        self.assertEqual(review["tool"], "web.search")
        # the step loop context exposes only allowlisted tools, schemas sanitized
        first = self.step_posts(written)[0]
        context = self.context_of(first)
        names = [t["name"] for t in context["externalTools"]]
        self.assertEqual(names, ["web.search"])  # hidden tool never leaves the allowlist
        schema = context["externalTools"][0]["input_schema"]
        self.assertNotIn("$schema", json.dumps(schema))
        self.assertNotIn("additionalProperties", json.dumps(schema))
        self.assertIn("query", schema["properties"])
        # discovery happened exactly once for the turn
        self.assertIn("initialize", self.log_lines())
        bridge.decideMcp("skip")
        self.wait_answer(written)

    def test_no_call_before_approval_or_on_decline(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        calls_before = [l for l in self.log_lines() if l.startswith("tools/call")]
        self.assertEqual(calls_before, [])  # nothing ran before approval
        bridge.decideMcp("skip")
        self.wait_answer(written)
        self.assertEqual([l for l in self.log_lines() if l.startswith("tools/call")], [])
        # no external records in the tutor turn
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertNotIn("externalRecords", context)

    def test_success_validated_url_reaches_answer(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.decideMcp("once")
        self.wait_answer(written)
        calls = [l for l in self.log_lines() if l.startswith("tools/call")]
        self.assertEqual(len(calls), 1)
        self.assertIn("amber readings", calls[0])
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        records = context.get("externalRecords") or []
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["kind"], "external")
        self.assertEqual(record["sources"], ["https://example.com/amber-readings"])
        self.assertEqual(record["tool"], "web.search")
        # never persisted as memory
        self.assertEqual(memory.history(), [])
        # invocation trail shows the discovery, the approved call and the summary
        labels = [e["label"] for e in bridge.turnInvocations()]
        for expected in ("Checked tools", "Read results", "Answer"):
            self.assertIn(expected, labels)
        self.assertTrue(any(l.startswith("Used ") for l in labels))
        self.assertTrue(any(l.startswith("Step") for l in labels))

    def test_invented_url_rejected(self):
        written = []
        server = make_model_server(written, summary=SUMMARY_BAD_URL)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.decideMcp("once")
        self.wait_answer(written)
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        records = context.get("externalRecords") or []
        self.assertEqual(records[0]["sources"], [])  # invented citation dropped

    def test_keep_false_drops(self):
        written = []
        server = make_model_server(written, summary=SUMMARY_DROP)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.decideMcp("once")
        self.wait_answer(written)
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertNotIn("externalRecords", context)

    def test_stale_approval_ignored(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.decideMcp("once")
        self.wait_answer(written)
        calls = len([l for l in self.log_lines() if l.startswith("tools/call")])
        bridge.decideMcp("once")  # stale: flow finished, must be a no-op
        bridge.decideMcp("always")
        from PySide6.QtTest import QTest
        QTest.qWait(300)
        self.assertEqual(len([l for l in self.log_lines() if l.startswith("tools/call")]), calls)

    def test_failure_sanitized_answer_continues(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        self.write_config(command="/nonexistent/mcp-server-binary")
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        self.wait_answer(written)
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertNotIn("externalRecords", context)
        self.assertIn("mcpUnavailable", context)  # explicit flag prevents false claims
        for entry in bridge.turnInvocations():
            self.assertNotIn("nonexistent", entry.get("error", "") + entry.get("thinking", ""))

    def test_always_allow_repeats_and_reset(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        # first turn: explicit always-allow
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.decideMcp("always")
        self.wait_answer(written)
        # second turn: same tool auto-approved — no review ever surfaces
        # (MCP-only turn: no saved notes are open, so auto-approval is allowed)
        written.clear()
        server.steps[:] = [STEP_CALL]
        self.send_question(bridge, server, question="amber readings again?")
        self.wait_answer(written)
        self.assertEqual(bridge.mcpReview(), {})
        calls = [l for l in self.log_lines() if l.startswith("tools/call")]
        self.assertEqual(len(calls), 2)
        # config change invalidates the fingerprint: asks again
        self.write_config()
        config = json.loads((self.xdg / "grove" / "mcp.json").read_text())
        config["mcpServers"]["web"]["args"] = [str(self.server_script), str(self.log), "changed"]
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps(config))
        written.clear()
        server.steps[:] = [STEP_CALL]
        self.send_question(bridge, server, question="amber readings once more?")
        self.wait(lambda: bridge.mcpReview() or None, "review after config change")
        bridge.decideMcp("always")
        self.wait_answer(written)
        # reset clears persisted approvals: asks again even with unchanged config
        bridge.resetMcpAlways()
        written.clear()
        server.steps[:] = [STEP_CALL]
        self.send_question(bridge, server, question="and again?")
        self.wait(lambda: bridge.mcpReview() or None, "review after reset")
        bridge.decideMcp("once")
        self.wait_answer(written)

    def test_config_change_while_review_pending_blocks_call(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        # config changes AFTER approval context was discovered but before the
        # user answers: the binding must fail closed, never execute
        config = json.loads((self.xdg / "grove" / "mcp.json").read_text())
        config["mcpServers"]["web"]["args"] = [str(self.server_script), str(self.log), "changed"]
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps(config))
        bridge.decideMcp("once")
        self.wait_answer(written)
        self.assertEqual([l for l in self.log_lines() if l.startswith("tools/call")], [])
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertNotIn("externalRecords", context)
        self.assertIn("mcpUnavailable", context)

    def test_unsupported_sibling_supported_search_still_works(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        review = self.wait(lambda: bridge.mcpReview() or None, "review pending")
        self.assertEqual(review["tool"], "web.search")
        first = self.step_posts(written)[0]
        context = self.context_of(first)
        names = [t["name"] for t in context["externalTools"]]
        self.assertEqual(names, ["web.search"])  # fancy omitted individually, search survives
        bridge.decideMcp("once")
        self.wait_answer(written)
        self.assertEqual(len([l for l in self.log_lines() if l.startswith("tools/call")]), 1)

    def test_malformed_sources_no_record_visible_flag(self):
        malformed = json.dumps({"keep": True, "title": "Amber", "text": "readings are 23",
                                "sources": 42})
        written = []
        server = make_model_server(written, summary=malformed)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.decideMcp("once")
        self.wait_answer(written)
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertNotIn("externalRecords", context)
        self.assertIn("malformed", context.get("mcpUnavailable", "").lower())
        summaries = [e for e in bridge.turnInvocations() if e["label"] == "Read results"]
        self.assertTrue(summaries and summaries[-1].get("error"), "malformed summary not a visible failure")

    def test_neither_source_when_model_answers_immediately(self):
        # the loop model says ready at once: no calls, no opens, nothing supplied
        written = []
        server = make_model_server(written, steps=[STEP_READY])
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.send_question(bridge, server, question="just answer directly please")
        self.wait_answer(written)
        self.assertEqual([l for l in self.log_lines() if l.startswith("tools/call")], [])
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertNotIn("externalRecords", context)
        self.assertNotIn("mcpUnavailable", context,
                         "never attempting a tool is not an availability failure")

    # ---- source mixing inside the one loop (consent + MCP on) ----------------
    def enable_course(self, bridge, server):
        bridge.setCourseEnabled(0, True, self.provider(server), "demo")

    def test_decline_removes_tool_no_silent_substitute(self):
        # protects what 'explicit search must not fall back to course retrieval'
        # protected: a decline never turns into a hidden external call, and no
        # course record text is silently supplied either — nothing was opened
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.seed_course_note(memory)
        self.enable_course(bridge, server)
        self.send_question(bridge, server, question="search the web for amber readings")
        self.wait(lambda: bridge.mcpReview() or None, "approval comes first")
        self.assertEqual([l for l in self.log_lines() if l.startswith("tools/call")], [])
        bridge.decideMcp("skip")
        self.wait_answer(written)
        self.assertEqual([l for l in self.log_lines() if l.startswith("tools/call")], [])
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertNotIn("externalRecords", context)
        records = (context.get("session") or {}).get("records") or []
        self.assertEqual(records, [], "nothing was opened, so no local text is supplied")
        # the declined tool is gone from the very next step context
        steps = self.step_posts(written)
        if len(steps) > 1:
            tools = (self.context_of(steps[1]).get("externalTools") or [])
            self.assertNotIn("web.search", [t["name"] for t in tools])

    def test_web_only_step_path_has_externalRecords_no_local_records(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        self.seed_course_note(memory)
        self.enable_course(bridge, server)
        self.send_question(bridge, server, question="look online for amber readings")
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.decideMcp("once")
        self.wait_answer(written)
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertIn("externalRecords", context)
        records = (context.get("session") or {}).get("records") or []
        self.assertEqual(records, [], "the model opened nothing local this turn")

    def test_mixed_web_and_local_both_reach_answer_chronological(self):
        note_id = None
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        note_id = self.seed_course_note(memory)
        self.enable_course(bridge, server)
        open_step = json.dumps({"action": "open", "ids": [note_id], "reason": "check the course note"})
        server.steps[:] = [STEP_CALL, open_step]
        self.send_question(bridge, server, question="compare my course amber convention with online data")
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.decideMcp("once")
        self.wait_answer(written)
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertIn("externalRecords", context, "external evidence must survive the merge")
        records = (context.get("session") or {}).get("records") or []
        self.assertIn(note_id, {r["id"] for r in records}, "opened local record must reach the answer")
        # ordering: step posts and the summary all precede the tutor post
        kinds = []
        for body2 in written:
            system = next((m["content"] for m in body2["messages"] if m["role"] == "system"), "")
            if "You condense" in system:
                kinds.append("summary")
            elif "tutoring session before" in system:
                kinds.append("step")
            elif "memory organizer" not in system:
                kinds.append("tutor")
        self.assertEqual(kinds[-1], "tutor")
        self.assertIn("summary", kinds)
        self.assertGreaterEqual(kinds.count("step"), 2)
        # invocations are chronological, no duplicated dispatch labels
        labels = [e["label"] for e in bridge.turnInvocations()]
        used = next(l for l in labels if l.startswith("Used "))
        self.assertLess(labels.index(used), labels.index("Read results"))
        self.assertLess(labels.index("Read results"), labels.index("Answer"))
        self.assertEqual(len(labels), len(set(labels)),
                         "no invocation label may appear twice in one turn: %r" % (labels,))

    def test_stop_during_review_never_starts_answer(self):
        written = []
        server = make_model_server(written)
        self.addCleanup(server.shutdown)
        bridge, memory = self.make_env()
        self.addCleanup(bridge.close)
        errors = []
        bridge.failed.connect(lambda message: errors.append(message))
        self.send_question(bridge, server)
        self.wait(lambda: bridge.mcpReview() or None, "review pending")
        bridge.stop()
        from PySide6.QtTest import QTest
        QTest.qWait(400)
        self.assertIn("Stopped.", errors)
        self.assertEqual(self.tutor_posts(written), [])
        # a stale approval after the stop is ignored entirely
        bridge.decideMcp("once")
        QTest.qWait(300)
        self.assertEqual([l for l in self.log_lines() if l.startswith("tools/call")], [])



class NoDefaultToolsTest(unittest.TestCase):
    """A fresh configuration must contain no servers at all: the PDF creator
    (and every other preset) is added only when the user clicks it."""

    def test_fresh_xdg_has_no_servers_no_latex_no_tools(self):
        import os as _os
        import tempfile as _tf
        from pathlib import Path as _P
        with _tf.TemporaryDirectory() as directory:
            root = _P(directory)
            old = dict(_os.environ)
            _os.environ["XDG_CONFIG_HOME"] = str(root / "config")
            _os.environ["XDG_DATA_HOME"] = str(root / "data")
            _os.environ["HOME"] = str(root / "home")
            try:
                from desktop import mcp_config
                data, error = mcp_config.read_config()
                self.assertEqual(error, "")
                self.assertEqual(data["mcpServers"], {}, "fresh config must not pre-add servers")
                self.assertEqual(mcp_config.local_servers(data), set(), "latex must not auto-add")
                self.assertFalse(mcp_config.config_path().exists(),
                                 "no mcp.json may be materialized by reading")
            finally:
                _os.environ.clear()
                _os.environ.update(old)

    def test_latex_only_appears_after_explicit_preset_add(self):
        import os as _os
        import tempfile as _tf
        from pathlib import Path as _P
        with _tf.TemporaryDirectory() as directory:
            root = _P(directory)
            old = dict(_os.environ)
            _os.environ["XDG_CONFIG_HOME"] = str(root / "config")
            try:
                from desktop import mcp_config
                data, _ = mcp_config.read_config()
                data["mcpServers"]["latex"] = dict(mcp_config.PRESETS["latex"]["server"])
                mcp_config.write_config(data)
                reread, _ = mcp_config.read_config()
                self.assertEqual(mcp_config.local_servers(reread), {"latex"})
            finally:
                _os.environ.clear()
                _os.environ.update(old)

if __name__ == "__main__":
    unittest.main()
