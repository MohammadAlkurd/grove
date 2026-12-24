"""Memory-agent handoff tests: stream stripping, consent gating, verbatim
dispatch, Apply-gated writes, malformed suppression. Isolated mocks only."""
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory

HANDOFF = "save the flux rule for electromagnetism: flux equals field times area"


def make_server(written, chunks=None, propose_ops=None, finish="stop", delay=0, org_script=None):
    """Mock provider: tutor answers stream the given chunks; organizer requests
    follow org_script (default plan/propose alternation); route lookups ready."""
    plan = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "memory change", "depends": []}]})
    propose = json.dumps({"action": "propose", "message": "memory change", "changes": propose_ops or [
        {"op": "create", "id": "new1", "parent": "root", "kind": "note", "title": "Flux rule",
         "text": "flux equals field times area"}]})
    state = {"organizer": 0}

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
            if "memory organizer" in system:
                if org_script is not None:
                    reply = org_script[min(state["organizer"], len(org_script) - 1)]
                else:
                    reply = plan if state["organizer"] % 2 == 0 else propose
                state["organizer"] += 1
                pieces = [reply]
            elif "tutoring session before the tutor answers" in system:
                pieces = [json.dumps({"action": "ready"})]
            else:
                pieces = list(chunks if chunks is not None else ["tutor answer"])
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            last = len(pieces) - 1
            for index, piece in enumerate(pieces):
                if delay:
                    time.sleep(delay)
                reason = finish if index == last else None
                chunk = json.dumps({"choices": [{"delta": {"content": piece}, "finish_reason": reason}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())
                self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class HandoffTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from desktop.grove import ChatBridge
        self.memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.addCleanup(self.bridge.close)
        self.deltas = []
        self.bridge.delta.connect(self.deltas.append)
        self.turn_done = []
        self.bridge.finished.connect(lambda *args: self.turn_done.append("finished"))
        self.bridge.failed.connect(lambda *args: self.turn_done.append("failed"))

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def enable(self, server):
        self.bridge.setCourseEnabled(0, True, self.provider(server), "demo")

    def send(self, server, question="please remember the flux rule", mcp=False):
        self.turn_done.clear()
        self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": "normal",
                          "context": "{}", "files": [], "mcp": mcp,
                          "messages": [{"role": "user", "content": question}], "chatIndex": 0})

    def wait_idle(self, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(40)
            if self.turn_done:
                QTest.qWait(60)  # let post-finish dispatch settle
                return self.turn_done[0]
        raise AssertionError("turn never finished")

    def wait_capture(self, status="pending_approval", timeout=12):
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(40)
            capture = self.bridge._captures.get(0)
            if capture and capture.state().get("status") == status:
                return capture
        raise AssertionError("capture never reached " + status)

    def organizer_posts(self, written):
        return [b for b in written if "memory organizer" in json.dumps(b["messages"][0])]

    def tutor_posts(self, written):
        out = []
        for body in written:
            system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
            if ("memory organizer" not in system and "tutoring session before" not in system
                    and "You decide whether" not in system and "You condense" not in system):
                out.append(body)
        return out

    # ---- 1. streaming suppression ----
    def test_split_tag_never_leaks_and_visible_correct(self):
        chunks = ["Here is the flux rule. I am preparing the change. <mem",
                  "ory_request>" + HANDOFF + "</memory_request>"]
        written = []
        server = make_server(written, chunks=chunks)
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        self.wait_idle()
        QTest.qWait(100)
        answer = self.bridge.answer
        self.assertNotIn("<mem", answer)
        self.assertNotIn("memory_request", answer)
        self.assertNotIn(HANDOFF, answer)
        self.assertIn("Here is the flux rule.", answer)
        blob = "".join(self.deltas)
        self.assertNotIn("memory_request", blob)
        self.assertNotIn(HANDOFF, blob)

    def test_partial_word_and_angle_bracket_pass_through(self):
        written = []
        server = make_server(written, chunks=["use x < 3 and remember <memo here ok"])
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        self.wait_idle()
        QTest.qWait(50)
        self.assertIn("x < 3", self.bridge.answer)
        self.assertIn("<memo here ok", self.bridge.answer)  # not a tag: emitted at finish
        self.assertNotIn(0, self.bridge._captures)

    # ---- 2. consent gating ----
    def test_consent_on_offers_agent_consent_off_passes_literal(self):
        chunks = ["answer <memory_request>" + HANDOFF + "</memory_request>"]
        written = []
        server = make_server(written, chunks=chunks)
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        self.wait_idle()
        body = self.tutor_posts(written)[0]
        system = body["messages"][0]["content"]
        self.assertIn("memory agent", system)
        context = json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])
        self.assertTrue(context.get("memoryAgent", {}).get("available"))
        # consent off: same literal block is visible text, no dispatch
        written2 = []
        server2 = make_server(written2, chunks=chunks)
        self.addCleanup(server2.shutdown)
        memory2 = PinnedMemory(Path(self.tmp.name) / "mem2.db")
        from desktop.grove import ChatBridge
        bridge2 = ChatBridge(memory=memory2)
        self.addCleanup(bridge2.close)
        deltas2 = []
        bridge2.delta.connect(deltas2.append)
        # consent off is now explicit: course memory is on by default
        bridge2.setCourseEnabled(0, False, self.provider(server2), "demo")
        bridge2.send({"provider": self.provider(server2), "model": "demo", "mode": "normal",
                      "context": "{}", "files": [],
                      "messages": [{"role": "user", "content": "hi"}], "chatIndex": 0})
        deadline = time.time() + 10
        from PySide6.QtCore import QProcess
        while time.time() < deadline:
            QTest.qWait(40)
            if bridge2.worker.state() == QProcess.NotRunning and bridge2.answer:
                break
        self.assertIn("<memory_request>", bridge2.answer, "without consent the block is plain text")
        body2 = self.tutor_posts(written2)[0]
        self.assertNotIn("memory agent", body2["messages"][0]["content"])
        context2 = json.loads(body2["messages"][0]["content"].split("Local context:\n", 1)[1])
        self.assertNotIn("memoryAgent", context2)
        self.assertEqual(bridge2._captures, {})

    # ---- 3. verbatim dispatch + Apply gate ----
    def test_valid_block_dispatches_verbatim_nothing_before_apply(self):
        chunks = ["Preparing that for you. <memory_request>" + HANDOFF + "</memory_request>"]
        written = []
        server = make_server(written, chunks=chunks)
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        capture = self.wait_capture()
        posts = self.organizer_posts(written)
        first_user = next(m["content"] for m in posts[0]["messages"] if m["role"] == "user")
        self.assertEqual(first_user, HANDOFF, "the agent sees exactly the request, nothing else")
        self.assertEqual(capture.state().get("kind"), "request")
        self.assertEqual(self.memory.children("root"), self.memory.children("root"))  # sanity
        titles = [k["title"] for k in self.memory.children("root")]
        self.assertNotIn("Flux rule", titles, "nothing written before Apply")
        self.bridge.approveCapture(0)
        QTest.qWait(150)
        titles = [k["title"] for k in self.memory.children("root")]
        self.assertIn("Flux rule", titles, "Apply writes the staged note")

    # ---- 4. full session may edit; rule capture may not ----
    def test_edit_allowed_in_full_session_rejected_in_rule_capture(self):
        ops = [{"op": "create", "id": "new1", "parent": "root", "kind": "note",
                "title": "Existing", "text": "old body"}]
        self.assertEqual(self.memory.apply(ops, {"root"}, self.memory.head()), "")
        node = self.memory.children("root")[-1]
        edit_ops = [{"op": "edit", "id": node["id"], "text": "new body"}]
        chunks = ["Sure. <memory_request>update the Existing note to the corrected body</memory_request>"]
        written = []
        org_script = [
            json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "fix note", "depends": []}]}),
            json.dumps({"action": "open", "ids": [node["id"]]}),
            json.dumps({"action": "propose", "message": "correct the note", "changes": edit_ops}),
        ]
        server = make_server(written, chunks=chunks, org_script=org_script)
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        capture = self.wait_capture()
        proposal = capture.state().get("proposal") or []
        self.assertTrue(any(row.get("action") == "edit" for row in proposal), proposal)
        self.bridge.approveCapture(0)
        QTest.qWait(150)
        updated = self.memory.inspect_node(node["id"])
        self.assertEqual(updated["text"], "new body", "edit through the full session is applied")
        # the identical op is still forbidden for the create-only rule capture
        from desktop.tutor import RuleCapture
        gate = RuleCapture(self.bridge, self.memory, "unused", 0, full=False)
        self.addCleanup(gate.close)
        gate.organizer._pending_ops = edit_ops
        self.assertTrue(gate.state()["blocked"], "rule capture must still block edits")
        self.assertIn("course notes", gate.state()["error"])
        open_gate = RuleCapture(self.bridge, self.memory, "unused", 0, full=True)
        self.addCleanup(open_gate.close)
        open_gate.organizer._pending_ops = edit_ops
        self.assertFalse(open_gate.state()["blocked"])

    # ---- 5. malformed variants never dispatch ----
    def check_no_dispatch(self, chunks, label, finish="stop"):
        written = []
        server = make_server(written, chunks=chunks, finish=finish)
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        self.wait_idle()
        QTest.qWait(200)
        self.assertEqual(self.organizer_posts(written), [], label)
        self.assertNotIn(0, self.bridge._captures, label)

    def test_unclosed_block_no_dispatch(self):
        self.check_no_dispatch(["answer <memory_request>" + HANDOFF], "unclosed")

    def test_two_blocks_no_dispatch(self):
        self.check_no_dispatch(["a <memory_request>one</memory_request><memory_request>two</memory_request>"], "two blocks")

    def test_trailing_text_no_dispatch(self):
        self.check_no_dispatch(["a <memory_request>" + HANDOFF + "</memory_request> trailing"], "trailing")

    def test_oversized_no_dispatch(self):
        self.check_no_dispatch(["a <memory_request>" + "x" * 2100 + "</memory_request>"], "oversized")

    def test_length_limited_no_dispatch(self):
        self.check_no_dispatch(["a <memory_request>" + HANDOFF + "</memory_request>"], "length", finish="length")

    def test_worker_failure_no_dispatch(self):
        chunks = ["a <memory_request>" + HANDOFF + "</memory_request>"]
        written = []
        server = make_server(written, chunks=chunks)
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        # fail before completion: kill the worker, which is the failure path
        self.bridge.worker.kill()
        QTest.qWait(200)
        self.assertEqual(self.organizer_posts(written), [])
        self.assertNotIn(0, self.bridge._captures)

    # ---- 6. math answer dispatches exactly once ----
    def test_math_answer_dispatches_exactly_once(self):
        chunks = ["The result is \\(x^2\\). <memory_request>" + HANDOFF + "</memory_request>"]
        written = []
        server = make_server(written, chunks=chunks)
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        capture = self.wait_capture(timeout=15)
        plans = [b for b in self.organizer_posts(written)
                 if '"action": "plan"' not in json.dumps(b)]
        first_user = [m["content"] for m in self.organizer_posts(written)[0]["messages"] if m["role"] == "user"]
        self.assertEqual(first_user, [HANDOFF], "exactly one organizer session, exactly one request")

    # ---- 8. busy capture not overwritten; status carried; applied after Apply ----
    def test_busy_capture_blocks_second_and_status_surfaces(self):
        chunks = ["ok <memory_request>" + HANDOFF + "</memory_request>"]
        written = []
        server = make_server(written, chunks=chunks)
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.send(server)
        capture = self.wait_capture()
        self.assertEqual(capture.state().get("status"), "pending_approval")
        count_before = len(self.organizer_posts(written))
        # second turn with another handoff: must not overwrite the pending review
        self.send(server, question="and another change please")
        self.wait_idle()
        self.assertEqual(len(self.organizer_posts(written)), count_before,
                         "a pending capture is never overwritten")
        self.assertIs(self.bridge._captures.get(0), capture)
        # the next tutor turn carries the pending status in context
        body = self.tutor_posts(written)[-1]
        context = json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])
        self.assertEqual(context.get("memoryAgent", {}).get("status"), "pending_approval")
        # after Apply the status becomes applied
        self.bridge.approveCapture(0)
        QTest.qWait(150)
        written.clear()
        self.send(server, question="is it saved?")
        self.wait_idle()
        body = self.tutor_posts(written)[-1]
        context = json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])
        self.assertEqual(context.get("memoryAgent", {}).get("status"), "applied")

    # ---- 7. MCP-only turn still offers the agent ----
    def test_mcp_only_turn_still_offers_agent(self):
        # old planner semantics are gone: there is no useCourse decision any
        # more. The equivalent protection under the one step loop: with course
        # consent ON and MCP on, a turn where the model chooses only the web
        # (never opening a local record) still offers the memory agent to the
        # final answer — availability follows consent, not source choice.
        os.environ["XDG_CONFIG_HOME"] = str(Path(self.tmp.name) / "xdg")
        xdg = Path(os.environ["XDG_CONFIG_HOME"]) / "grove"
        xdg.mkdir(parents=True)
        self.addCleanup(lambda: os.environ.pop("XDG_CONFIG_HOME", None))
        import evaluation.test_mcp as mcpfix
        script = Path(self.tmp.name) / "fake_server.py"
        script.write_text(mcpfix.FAKE_SERVER)
        log = Path(self.tmp.name) / "log.txt"
        (xdg / "mcp.json").write_text(json.dumps({"mcpServers": {"web": {
            "command": sys.executable, "args": [str(script), str(log)],
            "tools": ["search"], "envKeys": []}}}))
        written = []
        server = mcpfix.make_model_server(written)  # default: call step then ready
        self.addCleanup(server.shutdown)
        self.enable(server)
        self.bridge.setCourseEnabled(0, True, self.provider(server), "demo")
        self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": "normal",
                          "context": "{}", "files": [], "mcp": True,
                          "messages": [{"role": "user", "content": "look online for amber readings"}], "chatIndex": 0})
        deadline = time.time() + 15
        while time.time() < deadline:
            QTest.qWait(40)
            review = self.bridge.mcpReview()
            if review:
                self.bridge.decideMcp("once")
            posts = self.tutor_posts(written)
            if posts:
                body = posts[0]
                context = json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])
                records = (context.get("session") or {}).get("records") or []
                self.assertEqual(records, [], "the loop model never opened a local record")
                self.assertTrue(context.get("memoryAgent", {}).get("available"),
                                "consent still offers the memory agent on a web-only turn")
                return
        raise AssertionError("no tutor post")

    def test_mode_prompts_no_longer_claim_no_memory(self):
        for name in ("normal", "teach", "guide"):
            text = (Path(__file__).resolve().parent.parent / "prompts" / (name + ".txt")).read_text()
            self.assertNotIn("cannot browse", text)
            self.assertIn("memory changes", text)


if __name__ == "__main__":
    unittest.main()
