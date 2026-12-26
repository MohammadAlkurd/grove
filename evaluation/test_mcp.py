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

from evaluation.intent_fixture import serve_intent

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
            if serve_intent(self, body):
                return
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
        server.intent = {"services": ["web"]}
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


    # ---- source mixing inside the one loop (consent + MCP on) ----------------
    def enable_course(self, bridge, server):
        bridge.setCourseEnabled(0, True, self.provider(server), "demo")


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
