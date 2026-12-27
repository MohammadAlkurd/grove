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

try:
    from evaluation.isotest import isolate_env
except ImportError:
    from isotest import isolate_env

from desktop.memory import PinnedMemory


def make_server(script, written):
    """script: list of reply strings, one per POST. written collects request bodies."""

    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "demo"}, {"id": "other-model"}]}).encode())

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(length).decode())
            written.append(body)
            index = min(len(written) - 1, len(script) - 1)
            reply = script[index]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def make_streaming_server(events_list, written, delay=0.0, status=200, status_body=""):
    """events_list: list of SSE chunk dicts to stream per POST (final call reused).
    delay: seconds to wait before the final chunk."""

    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [
                {"id": "demo", "supported_reasoning_efforts": ["low", "medium", "high"]},
            ]}).encode())

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(length).decode())
            written.append(body)
            if status != 200:
                self.send_response(status)
                self.end_headers()
                self.wfile.write(status_body.encode())
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = events_list[min(len(written) - 1, len(events_list) - 1)]
            for index, delta in enumerate(chunks):
                if delay and index == len(chunks) - 1:
                    time.sleep(delay)
                chunk = json.dumps({"choices": [{"delta": delta[0], "finish_reason": delta[1]}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())
                self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def sse(content="", reasoning="", finish=None):
    delta = {}
    if content:
        delta["content"] = content
    if reasoning:
        delta["reasoning_content"] = reasoning
    return (delta, finish)


class OrganizerTest(unittest.TestCase):
    def setUp(self):
        isolate_env(self)

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_bridge(self, directory):
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(directory) / "memory.db")
        return ChatBridge(memory=memory, legacy_organizer=True), memory

    def wait_idle(self, organizer, timeout=10):
        from PySide6.QtTest import QTest
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(30)
            if not organizer.state["busy"]:
                return
        raise AssertionError("organizer never became idle")

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}


    def test_validation_rejections(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = PinnedMemory(Path(directory) / "memory.db")
            memory.save("all", "", "x")
            # build a node for link/cycle tests through a valid batch
            ops = [{"op": "create", "id": "new1", "parent": "skills", "kind": "folder", "title": "A", "text": ""}]
            head = memory.head()
            self.assertEqual(memory.apply(ops, {"root", "skills"}, head), "")
            folder = memory.children("skills")[0]["id"]
            opened = {"root", "skills", folder}
            # cycle: create note under folder, then link the folder under its own descendant
            ops2 = [{"op": "create", "id": "new1", "parent": folder, "kind": "note", "title": "B", "text": ""}]
            self.assertEqual(memory.apply(ops2, {"root", folder}, memory.head()), "")
            note = memory.children(folder)[0]["id"]
            bad = memory.prepare([{"op": "link", "parent": note, "target": folder}], {"root", folder, note}, memory.head())
            self.assertIn("cycle", bad["error"])
            # duplicate link
            dup = memory.prepare([
                {"op": "link", "parent": "root", "target": folder},
                {"op": "link", "parent": "root", "target": folder},
            ], {"root", folder}, memory.head())
            self.assertIn("duplicate", dup["error"])
            # last-parent unlink refused
            orphan = memory.prepare([{"op": "unlink", "parent": "skills", "target": folder}], opened, memory.head())
            self.assertIn("only parent", orphan["error"])
            # inventing ids refused
            inv = memory.prepare([{"op": "edit", "id": "does-not-exist", "text": "y"}], opened, memory.head())
            self.assertIn("opened", inv["error"])
            # empty change refused
            empty = memory.prepare([{"op": "pin", "scope": "all", "text": "x"}], {"root", "pin:all"}, memory.head())
            self.assertIn("not change", empty["error"])
            # stale head refused at apply
            stale = memory.apply(ops, {"root", "skills"}, "wrong-head", model="demo")
            self.assertIn("changed since", stale)

    def test_structural_ops_link_unlink(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = PinnedMemory(Path(directory) / "memory.db")
            ops = [
                {"op": "create", "id": "new1", "parent": "skills", "kind": "folder", "title": "A", "text": ""},
                {"op": "create", "id": "new2", "parent": "skills", "kind": "note", "title": "B", "text": "content b"},
            ]
            head = memory.head()
            self.assertEqual(memory.apply(ops, {"root", "skills"}, head), "")
            children = {c["title"]: c["id"] for c in memory.children("skills")}
            a, b = children["A"], children["B"]
            # link B also under A
            link = [{"op": "link", "parent": a, "target": b}]
            prep = memory.prepare(link, {"root", a, b}, memory.head())
            self.assertNotIn("error", prep)
            self.assertEqual(memory.apply(link, {"root", a, b}, memory.head()), "")
            self.assertEqual(len(memory.children(a)), 1)
            # unlink the secondary parent keeps the node (still under skills)
            unlink = [{"op": "unlink", "parent": a, "target": b}]
            prep = memory.prepare(unlink, {"root", a, b, "skills"}, memory.head())
            self.assertNotIn("error", prep)
            self.assertEqual(memory.apply(unlink, {"root", a, b, "skills"}, memory.head()), "")
            self.assertEqual(memory.children(a), [])
            self.assertTrue(any(c["id"] == b for c in memory.children("skills")))
            # undo the unlink revision restores the link with the same edge id
            top = memory.history()[0]
            self.assertEqual(memory.undo(top["id"]), "")
            self.assertEqual(len(memory.children(a)), 1)
            # undo the link revision chain stays consistent; graph map only has reachable nodes
            gm = memory.graph_map()
            ids = {n["id"] for n in gm["nodes"]}
            self.assertIn(b, ids)
            self.assertIn(a, ids)


    def context_of(self, body):
        return json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])

    def prompt_of(self, body):
        return body["messages"][0]["content"].split("Local context:\n", 1)[0]


    def test_canonical_edit_validation_rejections(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = PinnedMemory(Path(directory) / "memory.db")
            self.assertEqual(memory.save("all", "", "existing-all"), "")
            opened_all = {"root", "pinned", "pin:all", "skills"}
            head = memory.head()

            # unopened pin destination is still rejected after canonicalization
            bad = memory.prepare([{"op": "edit", "id": "pin:all", "text": "new"}],
                                 {"root", "pinned", "skills"}, head)
            self.assertIn("error", bad)
            # note: organizer canonicalizes before prepare, so test through the adapter
            from desktop.organizer import _canonical_change
            canonical = _canonical_change({"op": "edit", "id": "pin:all", "text": "new"})
            self.assertEqual(canonical, {"op": "pin", "scope": "all", "text": "new"})
            bad = memory.prepare([canonical], {"root", "pinned", "skills"}, head)
            self.assertIn("error", bad)
            self.assertIn("not opened", bad["error"])
            self.assertIn("Open pin:all", bad["error"])
            bad = memory.prepare([canonical], {"root"}, head)
            self.assertIn("Open pinned, then pin:all", bad["error"])
            self.assertEqual(memory.head(), head)

            # overlimit: 9 changes rejected regardless of canonicalization
            many = [{"op": "edit", "id": "pin:all", "text": "new"}] * 5 + [
                {"op": "create", "id": "n%d" % i, "parent": "skills", "kind": "note", "title": "T%d" % i, "text": "x"}
                for i in range(4)]
            self.assertEqual(len(many), 9)
            bad = memory.prepare([_canonical_change(c) for c in many], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("between 1 and 8", bad["error"])

            # duplicate pin+edit to the same scope collide after canonicalization
            dupe = [
                {"op": "pin", "scope": "all", "text": "new"},
                {"op": "edit", "id": "pin:all", "text": "other"},
            ]
            bad = memory.prepare([_canonical_change(c) for c in dupe], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("same node twice", bad["error"])

            # ambiguous extra fields are not transformed and hit the scope-specific edit error
            ambiguous = {"op": "edit", "id": "pin:all", "text": "new", "scope": "all"}
            self.assertEqual(_canonical_change(ambiguous), ambiguous)
            bad = memory.prepare([ambiguous], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("Use the pin operation", bad["error"])

            # blank edit text is not transformed either
            blank = {"op": "edit", "id": "pin:all", "text": "   "}
            self.assertEqual(_canonical_change(blank), blank)
            bad = memory.prepare([blank], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("Use the pin operation", bad["error"])

            # built-in folders keep the generic protection
            bad = memory.prepare([{"op": "edit", "id": "skills", "text": "rewrite"}], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("Built-in memory nodes cannot be edited", bad["error"])
            self.assertNotIn("Use the pin operation", bad["error"])

            # nothing was written by any of the rejected previews
            self.assertEqual(memory.note("all"), "existing-all")
            self.assertEqual(memory.children("skills"), [])

    def test_prompt_example_lines_are_valid_json(self):
        root = Path(__file__).resolve().parent.parent / "prompts"
        for name in ("organizer.txt", "organizer_final.txt", "organizer_changes.txt"):
            for line in (root / name).read_text().splitlines():
                line = line.strip()
                if line.startswith("{"):
                    json.loads(line)  # raises if any example is not parseable JSON


if __name__ == "__main__":
    unittest.main()


class ResetRaceTest(unittest.TestCase):
    def setUp(self):
        isolate_env(self)

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_reset_immediately_after_send_clears_everything(self):
        from PySide6.QtTest import QTest
        from desktop.grove import ChatBridge
        with tempfile.TemporaryDirectory() as directory:
            memory = PinnedMemory(Path(directory) / "memory.db")
            bridge = ChatBridge(memory=memory, legacy_organizer=True)
            organizer = bridge.organizer
            written = []
            script = [json.dumps({"action": "say", "message": "late reply"})]
            server = make_server(script, written)
            try:
                provider = {"api": "openai", "port": server.server_port}
                organizer.send(provider, "demo", "remember that I like metric units")
                # reset before the event loop ever pumps the worker process
                organizer.reset()
                QTest.qWait(200)
                QTest.qWait(200)
                state = organizer.state
                self.assertEqual(state["messages"], [])
                self.assertEqual(state["proposal"], [])
                self.assertFalse(state["busy"])
                # no mutation reached the store
                self.assertEqual(memory.note("all"), "")
            finally:
                server.shutdown()
                bridge.close()


class ThinkingStreamTest(unittest.TestCase):
    def setUp(self):
        isolate_env(self)

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make(self, directory):
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(directory) / "memory.db")
        return ChatBridge(memory=memory, legacy_organizer=True), memory

    def pump(self, ms=30):
        from PySide6.QtTest import QTest
        QTest.qWait(ms)

    def wait_idle(self, organizer, timeout=10):
        from PySide6.QtTest import QTest
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(30)
            if not organizer.state["busy"]:
                return
        raise AssertionError("organizer never became idle")


    def test_close_stops_pending_timeout_and_releases_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, _ = self.make(directory)
            organizer = bridge.organizer
            server = make_streaming_server([[]], [], delay=1)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            organizer.send({"api": "openai", "port": server.server_port}, "demo", "slow request")
            self.assertTrue(organizer._timer.isActive())
            organizer.close()
            self.pump()
            self.assertFalse(organizer._timer.isActive())
            self.assertIsNone(organizer._process)
            self.assertFalse(organizer.state["busy"])
            bridge.close()

    def test_timeout_late_reply_ignored_and_reset_clears(self):
        import desktop.organizer as org_module
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make(directory)
            organizer = bridge.organizer
            written = []
            answer = json.dumps({"action": "say", "message": "too late"})
            chunks = [[sse(content=answer, finish="stop")]]
            server = make_streaming_server(chunks, written, delay=2.5)
            original = org_module.TIMEOUT_MS
            org_module.TIMEOUT_MS = 400
            try:
                provider = {"api": "openai", "port": server.server_port}
                organizer.send(provider, "demo", "slow request")
                self.wait_idle(organizer, timeout=6)
                state = organizer.state
                self.assertIn("timed out", state["error"])
                self.assertIn("Nothing was saved", state["error"])
                # no assistant reply appended from the late completion
                QTest.qWait(2600)
                state = organizer.state
                self.assertFalse(any(m["role"] == "assistant" for m in state["messages"]))
                self.assertIn("timed out", state["error"])
                self.assertEqual(memory.note("all"), "")
                # reset clears everything including any retained thinking
                organizer.reset()
                self.assertEqual(organizer.liveThinking, "")
                self.assertEqual(organizer.phase, "")
            finally:
                org_module.TIMEOUT_MS = original
                server.shutdown()
                bridge.close()

    def test_error_sanitization_http_closed_and_connection(self):
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make(directory)
            organizer = bridge.organizer
            # HTTP 503 with a sensitive-looking body must not leak into the error
            written = []
            server = make_streaming_server([[]], written, status=503,
                                           status_body='{"error":"secret-token-xyz detail"}')
            try:
                provider = {"api": "openai", "port": server.server_port}
                organizer.send(provider, "demo", "pin something")
                self.wait_idle(organizer)
                error = organizer.state["error"]
                self.assertTrue(error)
                self.assertIn("503", error)
                self.assertNotIn("secret-token-xyz", error)
                self.assertNotIn("stderr", error.lower())
            finally:
                server.shutdown()
            organizer.reset()
            # closed stream: 200 but no chunks at all (missing done)
            written2 = []
            server2 = make_streaming_server([[sse(content="", finish=None)]], written2)
            try:
                # emulate abrupt close: server sends one empty non-final chunk then ends
                provider = {"api": "openai", "port": server2.server_port}
                organizer.send(provider, "demo", "pin something else")
                self.wait_idle(organizer)
                self.assertIn("interrupted", organizer.state["error"])
            finally:
                server2.shutdown()
            organizer.reset()
            # connection refused: no server on this port
            import socket
            probe = socket.socket()
            probe.bind(("127.0.0.1", 0))
            dead_port = probe.getsockname()[1]
            probe.close()
            organizer.send({"api": "openai", "port": dead_port}, "demo", "once more")
            self.wait_idle(organizer)
            error = organizer.state["error"]
            self.assertTrue(error)
            self.assertNotIn("os error", error)
            self.assertNotIn("Errno", error)
            # Edit-request worthy failures keep working state clean
            self.assertFalse(organizer.state["busy"])
            bridge.close()
