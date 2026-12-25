"""Staged organizer harness tests: mandatory planning, batched execution with
cumulative staging, bounded retry/replan/pause, corrections and atomic approval.
All fixtures are isolated temporary databases and mock servers."""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from evaluation.isotest import isolate_env
except ImportError:
    from isotest import isolate_env

from desktop.memory import PinnedMemory


def make_server(script, written):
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
            reply = script[min(len(written) - 1, len(script) - 1)]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


PLAN2 = json.dumps({"action": "plan", "tasks": [
    {"id": "T1", "title": "Create course folder", "depends": []},
    {"id": "T2", "title": "Add reference note", "depends": ["T1"]}]})
PROP1 = json.dumps({"action": "propose", "message": "folder", "changes": [
    {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "Vela-9", "text": ""}]})
PROP2 = json.dumps({"action": "propose", "message": "note", "changes": [
    {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Reference", "text": "flicker"}]})
BADPROP = json.dumps({"action": "propose", "message": "bad", "changes": [
    {"op": "create", "id": "new2", "parent": "never-opened", "kind": "note", "title": "X", "text": "y"}]})


class StagedTest(unittest.TestCase):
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
        return ChatBridge(memory=memory), memory  # production default: staged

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

    def context_of(self, body):
        return json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])


    def system_of(self, body):
        return next((m["content"] for m in body["messages"] if m["role"] == "system"), "")

    def drive(self, script, requests=("go",), memory_setup=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        bridge, memory = self.make_bridge(directory.name)
        organizer = bridge.organizer
        written = []
        server = make_server(list(script), written)
        self.addCleanup(server.shutdown)
        self.addCleanup(bridge.close)
        self._server = server
        if memory_setup:
            memory_setup(memory)
        for request in requests:
            organizer.send(self.provider(server), "demo", request)
            self.wait_idle(organizer)
        return organizer, memory, written

    def test_plan_execute_atomic_cycle(self):
        organizer, memory, written = self.drive([PLAN2, PROP1, PROP2])
        self.assertEqual(len(written), 3)
        state = organizer.state
        self.assertEqual(state["error"], "")
        self.assertEqual([t["status"] for t in state["tasks"]], ["done", "done"])
        self.assertEqual(len(state["proposal"]), 2)
        # modes: first call plans, execution calls use the execute prompt
        self.assertIn("Plan before any change", written[0]["messages"][0]["content"])
        self.assertIn("Work only on the current tasks", written[1]["messages"][0]["content"])
        # original request present in every call including the last
        for body in written:
            self.assertEqual(self.context_of(body).get("original"), "go")
        # nothing committed before Apply
        self.assertEqual(memory.children("root")[-1]["title"], "Skills")
        self.assertEqual(memory.history(), [])
        organizer.approve()
        titles = [c["title"] for c in memory.children("root")]
        self.assertIn("Vela-9", titles)
        self.assertEqual(len(memory.history()), 1)  # single atomic revision
        folder = next(c for c in memory.children("root") if c["title"] == "Vela-9")
        self.assertEqual(memory.children(folder["id"])[0]["title"], "Reference")

    def test_invocations_all_closed_after_completion(self):
        organizer, memory, written = self.drive([PLAN2, PROP1, PROP2])
        entries = organizer.invocations
        labels = [entry["label"] for entry in entries]
        # one entry per actual dispatch, plan and execute phases both represented
        self.assertEqual(len(labels), 3)
        self.assertTrue(any(label.startswith("Plan") for label in labels))
        self.assertTrue(any(label.startswith("Execute") for label in labels))
        # nothing is left running once the session goes idle
        self.assertFalse(any(entry["running"] for entry in entries),
                         [entry["label"] for entry in entries if entry["running"]])
        # intermediate entries were closed with a truthful summary, not blank
        for entry in entries:
            self.assertTrue(entry["summary"], entry["label"])
        # the pause slot is genuinely exposed to QML (not swallowed by a helper)
        from PySide6.QtCore import QMetaMethod
        meta = organizer.metaObject()
        methods = [bytes(meta.method(i).name()).decode() for i in range(meta.methodCount())]
        self.assertIn("pause", methods)

    def test_mandatory_plan_enforced(self):
        organizer, memory, written = self.drive([
            json.dumps({"action": "propose", "message": "x", "changes": [
                {"op": "create", "id": "new1", "parent": "root", "kind": "note", "title": "T", "text": "x"}]}),
            json.dumps({"action": "say", "message": "cannot yet"}),
        ])
        self.assertEqual(memory.history(), [])
        self.assertEqual(organizer.state["proposal"], [])
        feedback = self.context_of(written[1]).get("lastResult", {})
        self.assertIn("error", feedback)

    def test_fail_second_task_retry_replan_pause_retains_first(self):
        # T1 stages fine; T2 keeps failing validation: targeted retry, bounded
        # replan, then pause — with T1's progress retained and nothing committed
        script = [PLAN2, PROP1, BADPROP, BADPROP,
                  json.dumps({"action": "plan", "tasks": [
                      {"id": "T1", "title": "Create course folder", "depends": []},
                      {"id": "T2", "title": "Add reference note", "depends": ["T1"]}]}),
                  BADPROP, BADPROP]
        organizer, memory, written = self.drive(script)
        state = organizer.state
        self.assertTrue(state["paused"], "expected paused harness")
        self.assertIn("nothing is saved", state["error"].lower().replace("nothing is saved", "nothing is saved"))
        # T1 retained as done with its staged change, never committed
        tasks = {t["id"]: t for t in state["tasks"]}
        self.assertEqual(tasks["T1"]["status"], "done")
        self.assertEqual(memory.history(), [])
        self.assertEqual(state["proposal"], [])

    def test_pause_resume_with_typed_correction(self):
        script = [PLAN2, PROP1, BADPROP, BADPROP,
                  json.dumps({"action": "plan", "tasks": [
                      {"id": "T1", "title": "Create course folder", "depends": []},
                      {"id": "T2", "title": "Add reference note", "depends": ["T1"]}]}),
                  BADPROP, BADPROP,
                  # after resume: complete T2 validly
                  PROP2]
        organizer, memory, written = self.drive(script, requests=("go", "use the skills folder instead"))
        state = organizer.state
        # the correction appears in context while original is retained
        correction_contexts = [self.context_of(b) for b in written if "corrections" in self.context_of(b)]
        self.assertTrue(correction_contexts)
        self.assertEqual(correction_contexts[0]["corrections"], ["use the skills folder instead"])
        for ctx in correction_contexts:
            self.assertEqual(ctx["original"], "go")

    def test_temp_id_dependencies_across_tasks(self):
        # T2's note parents new1 created in T1: validated cumulatively, applied atomically
        organizer, memory, written = self.drive([PLAN2, PROP1, PROP2])
        organizer.approve()
        folder = next(c for c in memory.children("root") if c["title"] == "Vela-9")
        self.assertEqual(memory.children(folder["id"])[0]["title"], "Reference")

    def test_invalid_plan_rejected_no_empty_duplicate(self):
        dupe = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "a", "depends": []},
            {"id": "T1", "title": "b", "depends": []}]})
        good = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "a", "depends": []}]})
        prop = json.dumps({"action": "propose", "message": "done", "changes": [
            {"op": "create", "id": "new1", "parent": "root", "kind": "note", "title": "T", "text": "x"}]})
        organizer, memory, written = self.drive([dupe, good, prop])
        # invalid plan fed back, recovered on retry
        ctx = self.context_of(written[1])
        self.assertIn("lastResult", ctx)
        self.assertEqual(organizer.state["error"], "")
        self.assertEqual(len(organizer.state["proposal"]), 1)


    def test_apply_then_undo_and_schema_availability(self):
        organizer, memory, written = self.drive([PLAN2, PROP1, PROP2])
        from PySide6.QtTest import QTest
        # tool definitions are present in every staged context and phase-gated:
        # plan tools only in the planning round, propose only during execution
        first = self.context_of(written[0])
        names = [t["name"] for t in first["tools"]]
        self.assertIn("plan", names)
        self.assertNotIn("propose", names)
        execution = self.context_of(written[1])
        names = [t["name"] for t in execution["tools"]]
        self.assertIn("propose", names)
        self.assertIn("open", names)  # fresh visible ids remain
        for tool in execution["tools"]:
            self.assertIn("input_schema", tool)
            self.assertNotIn("execute", tool)
        # nothing written before the single atomic Apply
        self.assertEqual(memory.history(), [])
        organizer.approve()  # returns None; success is observable in state and history
        QTest.qWait(100)
        self.assertEqual(organizer.state["error"], "")
        entries = memory.history()
        self.assertEqual(len(entries), 1)
        revision_id = entries[0]["id"]
        # non-destructive undo of the approved structural batch (latest revision)
        self.assertEqual(memory.undo(revision_id), "")
        titles = [c["title"] for c in memory.children("root")]
        self.assertNotIn("Vela-9", titles)
        self.assertEqual(len(memory.history()), 2)  # undo is itself a revision


    def test_correction_forces_replan_phase(self):
        # pause the ladder, correct, and the very next dispatch must be a PLANNING
        # turn even though execution was underway
        script = [PLAN2, PROP1, BADPROP, BADPROP,
                  json.dumps({"action": "plan", "tasks": [
                      {"id": "T1", "title": "Create course folder", "depends": []},
                      {"id": "T2", "title": "Add reference note", "depends": ["T1"]}]}),
                  BADPROP, BADPROP]
        organizer, memory, written = self.drive(script)
        self.assertTrue(organizer.state["paused"])
        before = len(written)
        organizer.send({"api": "openai", "port": self._server.server_port}, "demo", "actually use skills")
        self.wait_idle(organizer)
        post = written[before:]
        self.assertTrue(post, "correction never dispatched")
        self.assertIn("Plan before any change", self.system_of(post[0]))
        self.assertNotIn("Work only on the current tasks", self.system_of(post[0]))

    def test_correction_replan_may_alter_completed_and_retains_staged_ids(self):
        # after a correction the replan is allowed to alter even completed work,
        # while unchanged completed tasks keep their exact staged operations —
        # visible to the model keyed by task with temporary IDs intact
        replan_altering = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Create course folder", "depends": []},
            {"id": "T2", "title": "Different second step", "depends": ["T1"]}]})
        script = [PLAN2, PROP1, BADPROP, BADPROP, replan_altering, BADPROP, BADPROP]
        organizer, memory, written = self.drive(script, requests=("go",))
        self.assertTrue(organizer.state["paused"])
        # staged operations appear keyed by task with their temporary ids
        keyed = None
        for body in written:
            ctx = self.context_of(body)
            if isinstance(ctx.get("staged"), dict) and ctx["staged"]:
                keyed = ctx["staged"]
        self.assertIsNotNone(keyed, "staged ops never surfaced keyed by task")
        self.assertIn("T1", keyed)
        self.assertEqual(keyed["T1"][0]["id"], "new1")

    def test_repeated_open_ends_read_schema(self):
        open_root_child = None  # built from memory below
        def setup(memory):
            pass
        # open the same visible id twice: the repeat error ends browsing and the
        # read schema disappears from later dispatches
        script = [
            json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "x", "depends": []}]}),
            json.dumps({"action": "open", "ids": ["skills"]}),
            json.dumps({"action": "open", "ids": ["skills"]}),
            PROP1,
        ]
        organizer, memory, written = self.drive(script)
        contexts = [self.context_of(b) for b in written]
        # find the dispatch right after the repeated open: browsing must be over
        repeat_feedback = [c for c in contexts if isinstance(c.get("lastResult"), dict)
                           and "already open" in str(c["lastResult"].get("error", ""))]
        self.assertTrue(repeat_feedback, "repeat never fed back")
        later = contexts[contexts.index(repeat_feedback[0]):]
        for ctx in later:
            names = [t["name"] for t in ctx.get("tools", [])]
            self.assertNotIn("open", names)
            self.assertNotIn("availableToOpen", ctx)

    def test_two_plans_merge_within_one_session(self):
        # an explicit replan during execution merges: unchanged completed T1 retained
        replan = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Create course folder", "depends": []},
            {"id": "T2", "title": "Add reference note", "depends": ["T1"]},
            {"id": "T3", "title": "Add second note", "depends": ["T1"]}]})
        script = [PLAN2, PROP1,
                  json.dumps({"action": "replan", "reason": "also add a second note"}),
                  replan, PROP2,
                  json.dumps({"action": "propose", "message": "second note", "changes": [
                      {"op": "create", "id": "new3", "parent": "new1", "kind": "note", "title": "Extra", "text": "more"}]})]
        organizer, memory, written = self.drive(script)
        tasks = {t["id"]: t for t in organizer.state["tasks"]}
        self.assertEqual(tasks["T1"]["status"], "done")
        self.assertEqual(len(organizer.state["proposal"]), 3)
        self.assertEqual(memory.history(), [])

    def test_plain_prose_is_never_a_memory_write_success(self):
        organizer, memory, written = self.drive(["Note added to memory."])
        self.assertEqual(memory.history(), [])
        self.assertEqual(organizer.state["proposal"], [])
        self.assertGreaterEqual(len(written), 2, "prose should be corrected back into the action protocol")
        assistant_text = "\n".join(m["text"] for m in organizer.state["messages"] if m["role"] == "assistant")
        self.assertNotIn("Note added to memory.", assistant_text)

    def test_plan_tool_unavailable_during_execution(self):
        # execution-phase plan changes must go through the explicit replan
        # action: the plan tool itself is not even registered for that role
        script = [PLAN2, PROP1]
        organizer, memory, written = self.drive(script)
        registry = organizer._registry()
        ok, error = registry.call("plan", {"tasks": [
            {"id": "T1", "title": "x", "depends": []}]}, "organizer.execute")
        self.assertFalse(ok)
        self.assertIn("not available", error)
        ok, _ = registry.call("plan", {"tasks": [
            {"id": "T1", "title": "x", "depends": []}]}, "organizer.plan")
        self.assertTrue(ok)
        # execution-phase schema descriptions offer replan, not plan
        names = [d["name"] for d in registry.describe("organizer.execute")]
        self.assertIn("replan", names)
        self.assertNotIn("plan", names)

    def test_call_cap_bounds_runaway(self):
        # model always re-plans: the harness must bound total calls and pause
        script = [json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "a", "depends": []}]})] + [
            json.dumps({"action": "replan", "reason": "again"})] * 40
        organizer, memory, written = self.drive(script)
        self.assertLessEqual(len(written), 35)
        self.assertTrue(organizer.state["paused"] or organizer.state["error"])
        self.assertEqual(memory.history(), [])


if __name__ == "__main__":
    unittest.main()
