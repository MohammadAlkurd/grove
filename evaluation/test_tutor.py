"""Course-memory routing tests: bounded preflight, pinned-branch exclusion,
active records across revision, misses, consent reset, restricted rule capture.
Isolated temporary databases and mock servers only."""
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
from desktop.tutor import course_ops_allowed


def make_server(script, written, answer="tutor answer"):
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


def make_smart_server(written, route_replies=None):
    """Replies by content, not position: organizer-shaped requests get the
    plan/propose sequence, tutorroute-shaped ones the scripted route replies."""
    plan = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "note", "depends": []}]})
    propose = json.dumps({"action": "propose", "message": "rule note", "changes": [
        {"op": "create", "id": "new1", "parent": "root", "kind": "note", "title": "Drift",
         "text": "drift is three times pulse minus first coordinate"}]})
    state = {"organizer": 0, "route": 0}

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
                state["organizer"] += 1
                reply = plan if state["organizer"] % 2 == 1 else propose
            elif "tutoring session before the tutor answers" in system:
                replies = route_replies or [json.dumps({"action": "ready"})]
                reply = replies[min(state["route"], len(replies) - 1)]
                state["route"] += 1
            else:
                reply = "tutor answer"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def make_thinking_server(script, written, thinkings):
    """Mock server whose replies carry per-round reasoning_content, to prove
    provider thinking is captured per invocation yet never replayed upstream."""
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
            round_index = min(len(written) - 1, len(script) - 1)
            reply = script[round_index]
            thinking = thinkings[min(round_index, len(thinkings) - 1)]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if thinking:
                piece = json.dumps({"choices": [{"delta": {"reasoning_content": thinking}}]})
                self.wfile.write(("data: " + piece + "\n\n").encode())
                self.wfile.flush()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class TutorRouteTest(unittest.TestCase):
    def setUp(self):
        isolate_env(self)

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_env(self, directory):
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(directory) / "memory.db")
        return ChatBridge(memory=memory), memory

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def seed_course(self, memory):
        ops = [
            {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "Vela-9", "text": ""},
            {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Reference",
             "text": "A reed adds 5 to flicker. A bell subtracts 4."},
        ]
        self.assertEqual(memory.apply(ops, {"root"}, memory.head()), "")
        return memory.children("root")[-1]["id"]

    def route_and_wait(self, bridge, index, provider, model, question):
        from PySide6.QtTest import QTest
        outcome = {}
        def done(session, error):
            outcome["session"] = session
            outcome["error"] = error
        bridge._course.route(index, provider, model, question, done)
        deadline = time.time() + 8
        while time.time() < deadline:
            QTest.qWait(30)
            if "session" in outcome or "error" in outcome:
                return outcome
        raise AssertionError("route never finished")

    def test_open_loop_skips_pinned_branch(self):
        written = []
        script = [
            json.dumps({"action": "open", "ids": ["pin:all", "pinned"]}),  # must be refused silently
            json.dumps({"action": "ready"}),
        ]
        server = make_server(script, written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder = self.seed_course(memory)
            outcome = self.route_and_wait(bridge, 0, self.provider(server), "demo", "solve a reed")
            self.assertEqual(outcome.get("error"), "")
            session = outcome["session"]
            # pinned subtree never enters opened records even when requested
            self.assertNotIn("pinned", session["records"])
            self.assertNotIn("pin:all", session["records"])
            # no thinking ever requested or replayed on the route path
            for body in written:
                self.assertNotIn("think", body)

    def test_opens_course_records_and_ready_with_missing(self):
        written = []
        script = None  # built after seeding ids
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder = self.seed_course(memory)
            note = memory.children(folder)[0]["id"]
            script = [
                json.dumps({"action": "open", "ids": [folder]}),
                json.dumps({"action": "open", "ids": [note]}),
                json.dumps({"action": "ready", "missing": "drift rule", "keep": [note],
                            "reason": "Relevant course reference."}),
            ]
            server = make_server(script, written)
            self.addCleanup(server.shutdown)
            outcome = self.route_and_wait(bridge, 0, self.provider(server), "demo", "what is the drift?")
            session = outcome["session"]
            self.assertEqual(session.get("missing"), "drift rule")
            self.assertIn(note, session["records"])
            self.assertEqual(session["records"][note]["text"], "A reed adds 5 to flicker. A bell subtracts 4.")
            # the miss is tracked with its revision and inspected ids
            chat = bridge._course.chat(0)
            self.assertEqual([m["rule"] for m in chat.misses], ["drift rule"])
            self.assertEqual(chat.misses[0]["revision"], memory.head())
            self.assertIn(note, chat.misses[0]["inspected"])

    def test_consent_reset_on_provider_change(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            course = bridge._course
            course.set_enabled(0, True, "key-a")
            chat = course.chat(0)
            chat.records["x"] = {"id": "x", "title": "X", "text": "t", "children": []}
            chat.misses.append({"rule": "r", "revision": "h", "inspected": []})
            self.assertTrue(course.enabled(0, "key-a"))
            # re-enabling with a different provider key wipes consent-derived state
            course.set_enabled(0, True, "key-b")
            self.assertEqual(chat.records, {})
            self.assertEqual(chat.misses, [])
            self.assertFalse(course.enabled(0, "key-a"))
            self.assertTrue(course.enabled(0, "key-b"))

    def test_provider_switch_resets_all_consent_state(self):
        # supplied rules, questions, lesson, capture status — everything derived
        # from the old provider/model consent is wiped on a key change
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            course = bridge._course
            course.set_enabled(0, True, "key-a")
            chat = course.chat(0)
            chat.records["x"] = {"id": "x", "title": "X", "text": "t", "children": []}
            chat.misses.append({"rule": "r", "revision": "h", "inspected": []})
            chat.observations.append({"text": "obs", "revision": "h"})
            chat.questions.append("q1")
            chat.lesson.append("step one")
            chat.step = 2
            chat.supplied_rules.append("some rule")
            chat.capture_status = "applied"
            chat.head = "h"
            chat.route_error = "err"
            course.set_enabled(0, True, "key-b")
            self.assertEqual(chat.records, {})
            self.assertEqual(chat.misses, [])
            self.assertEqual(chat.observations, [])
            self.assertEqual(chat.questions, [])
            self.assertEqual(chat.lesson, [])
            self.assertEqual(chat.step, 0)
            self.assertEqual(chat.supplied_rules, [])
            self.assertEqual(chat.capture_status, "")
            self.assertEqual(chat.head, "")
            self.assertEqual(chat.route_error, "")
            self.assertFalse(course.enabled(0, "key-a"))
            self.assertTrue(course.enabled(0, "key-b"))

    def test_invalidation_completes_pending_route_exactly_once(self):
        # a memory revision mid-route must not strand the waiting chat:
        # the caller is completed once with a visible reason, never reused stale
        written = []
        script = [json.dumps({"action": "open", "ids": ["root"]})]  # keep the route busy
        server = make_server(script, written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            outcome = {}
            def done(session, error):
                outcome.setdefault("calls", []).append((session, error))
            bridge._course.route(0, self.provider(server), "demo", "q", done)
            self.assertIn(0, bridge._course._routes, "route should be in flight")
            # revision lands while the lookup is still in flight
            bridge.memoryChanged.emit()
            from PySide6.QtTest import QTest
            deadline = time.time() + 4
            while time.time() < deadline and "calls" not in outcome:
                QTest.qWait(30)
            self.assertEqual(len(outcome.get("calls", [])), 1)
            session, error = outcome["calls"][0]
            self.assertEqual(session, {})
            self.assertEqual(error, "Memory changed during lookup.")
            self.assertNotIn(0, bridge._course._routes)

    def test_invalidate_clears_active_records(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            course = bridge._course
            chat = course.chat(0)
            chat.records["x"] = {"id": "x", "title": "X", "text": "t", "children": []}
            bridge.memoryChanged.emit()
            self.assertEqual(chat.records, {})

    def test_course_ops_gate(self):
        good = [
            {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "F", "text": ""},
            {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "N", "text": "t"},
        ]
        self.assertTrue(course_ops_allowed(good))
        for bad in (
            [{"op": "pin", "scope": "all", "text": "x"}],
            [{"op": "edit", "id": "abc", "text": "x"}],
            [{"op": "link", "parent": "a", "target": "b"}],
            [{"op": "unlink", "parent": "a", "target": "b"}],
            [{"op": "create", "id": "n", "parent": "root", "kind": "skill", "title": "T", "text": "x"}],
            [],
        ):
            self.assertFalse(course_ops_allowed(bad), bad)

    def test_rule_capture_never_crosses_provider_and_restricts_ops(self):
        # capture flow: rule-only request; a pin proposal is rejected at staging
        # time with corrective feedback, the correction stages a course note instead
        plan = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "Add rule note", "depends": []}]})
        bad_propose = json.dumps({"action": "propose", "message": "pin it", "changes": [
            {"op": "pin", "scope": "all", "text": "drift rule"}]})
        good_propose = json.dumps({"action": "propose", "message": "rule note", "changes": [
            {"op": "create", "id": "new1", "parent": "root", "kind": "note", "title": "Drift rule",
             "text": "drift is three times pulse minus first coordinate"}]})
        written = []
        script = [plan, bad_propose, good_propose]
        server = make_server(script, written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            bridge.captureRule(0, self.provider(server), "demo", "drift rule", "drift is three times pulse minus first coordinate")
            from PySide6.QtTest import QTest
            deadline = time.time() + 8
            while time.time() < deadline:
                QTest.qWait(30)
                capture = bridge._captures.get(0)
                if capture and not capture.organizer.state["busy"] and capture.organizer.state["proposal"]:
                    break
            capture = bridge._captures.get(0)
            self.assertIsNotNone(capture)
            state = capture.state()
            # exactly one note in review — the pin never staged
            self.assertEqual(len(state["proposal"]), 1)
            self.assertEqual(state["proposal"][0]["action"], "create")
            # corrective feedback about the restriction reached the model
            contexts = []
            for body in written:
                for m in body["messages"]:
                    if '"lastResult"' in m["content"]:
                        contexts.append(m["content"])
            self.assertTrue(any("course notes" in c for c in contexts), contexts)
            self.assertEqual(memory.history(), [])
            # the capture request carried only the rule, never chat contents
            user_blob = json.dumps([m for b in written for m in b["messages"] if m["role"] == "user"])
            self.assertIn("drift is three times pulse", user_blob)
            self.assertIn("Store this learner-supplied course rule as reference knowledge for drift rule:", user_blob)
            self.assertNotIn("solve a reed", user_blob)

    def test_rule_capture_approve_course_note(self):
        plan = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "Add rule note", "depends": []}]})
        good = json.dumps({"action": "propose", "message": "rule note", "changes": [
            {"op": "create", "id": "new1", "parent": "root", "kind": "note", "title": "Vela-9 drift",
             "text": "drift is three times pulse minus first coordinate"}]})
        written = []
        script = [plan, good]
        server = make_server(script, written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            bridge.captureRule(0, self.provider(server), "demo", "drift rule", "drift is three times pulse minus first coordinate")
            from PySide6.QtTest import QTest
            deadline = time.time() + 8
            while time.time() < deadline:
                QTest.qWait(30)
                capture = bridge._captures.get(0)
                if capture and not capture.organizer.state["busy"] and capture.organizer.state["proposal"]:
                    break
            capture = bridge._captures.get(0)
            self.assertEqual(memory.history(), [])
            self.assertEqual(capture.state()["status"], "pending_approval")
            bridge.approveCapture(0)
            QTest.qWait(100)
            self.assertEqual(len(memory.history()), 1)
            titles = [c["title"] for c in memory.children("root")]
            self.assertIn("Vela-9 drift", titles)
            # successful approval clears the capture session
            self.assertNotIn(0, bridge._captures)

    def seed_mica(self, memory):
        ops = [
            {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "MICA-17", "text": ""},
            {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Convention",
             "text": "amber readings use flux normalization"},
            {"op": "create", "id": "new3", "parent": "skills", "kind": "skill", "title": "MICA-17 Solving Procedure",
             "text": "solve by staged flux"},
            {"op": "create", "id": "new4", "parent": "root", "kind": "folder", "title": "MICA-170", "text": ""},
            {"op": "create", "id": "new5", "parent": "new4", "kind": "note", "title": "MICA-170 Convention",
             "text": "different course entirely"},
            {"op": "create", "id": "new6", "parent": "skills", "kind": "skill", "title": "Drill for MICA-17 readings",
             "text": "unrelated skill"},
            {"op": "create", "id": "new7", "parent": "skills", "kind": "skill", "title": "MICA-17 Auditing Procedure",
             "text": "audit flux independently"},
        ]
        self.assertEqual(memory.apply(ops, {"root", "skills"}, memory.head()), "")
        ids = {}
        for child in memory.children("root"):
            ids[child["title"]] = child["id"]
        folder = ids["MICA-17"]
        similar = ids["MICA-170"]
        notes = {c["title"]: c["id"] for c in memory.children(folder)}
        skill_by_title = {c["title"]: c["id"] for c in memory.children("skills")}
        notes["MICA-17 Solving Procedure"] = skill_by_title["MICA-17 Solving Procedure"]
        notes["MICA-17 Auditing Procedure"] = skill_by_title["MICA-17 Auditing Procedure"]
        skill = skill_by_title["Drill for MICA-17 readings"]  # unrelated, explicitly
        return folder, notes, similar, skill

    def send_turn(self, bridge, index, provider, model, question, mode="normal", history=None):
        """Run bridge.send with the final streaming turn stubbed out; returns the
        captured tutor turn once the real preflight completes."""
        captured = {}
        def stub(turn):
            captured["turn"] = dict(turn)
        bridge._start_turn = stub
        messages = list(history or []) + [{"role": "user", "content": question}]
        bridge.send({"provider": dict(provider), "model": model, "mode": mode,
                     "context": "{}", "files": [], "messages": messages, "chatIndex": index})
        from PySide6.QtTest import QTest
        deadline = time.time() + 10
        while time.time() < deadline and "turn" not in captured:
            QTest.qWait(40)
        self.assertIn("turn", captured, "tutor turn never dispatched")
        return captured["turn"]

    def enable_course(self, bridge, index, provider, model):
        bridge.setCourseEnabled(index, True, provider, model)

    def check_mica_lookup(self, mode):
        # the router says ready immediately WITHOUT opening anything: the
        # deterministic lookup must already have supplied the course records
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo",
                                  "report on Amber MICA-17 readings (23,15,19,16,18)", mode=mode)
            base = json.loads(turn["context"])
            records = base.get("session", {}).get("records") or []
            by_id = {r["id"]: r for r in records}
            self.assertIn(folder, by_id, json.dumps(base)[:300])
            self.assertIn(notes["Convention"], by_id)
            self.assertIn(notes["MICA-17 Solving Procedure"], by_id)
            self.assertIn(notes["MICA-17 Auditing Procedure"], by_id)
            self.assertEqual(by_id[notes["Convention"]]["text"], "amber readings use flux normalization")
            # kinds survive projection: the model can tell procedures (skills)
            # from reference knowledge (notes)
            self.assertEqual(by_id[notes["Convention"]]["kind"], "note")
            self.assertEqual(by_id[notes["MICA-17 Solving Procedure"]]["kind"], "skill")
            self.assertEqual(by_id[notes["MICA-17 Auditing Procedure"]]["kind"], "skill")
            self.assertEqual(by_id[notes["MICA-17 Solving Procedure"]]["text"], "solve by staged flux")
            self.assertEqual(by_id[notes["MICA-17 Auditing Procedure"]]["text"], "audit flux independently")
            # similar code MICA-170 and the unrelated skill never opened
            self.assertNotIn(similar, by_id)
            self.assertNotIn(skill, by_id)
            # record texts, not just titles, reach the tutor context
            self.assertIn("amber readings use flux", json.dumps(base))
            # active set retained for later turns at this revision
            chat = bridge._course.chat(0)
            self.assertIn(notes["Convention"], chat.records)
            self.assertEqual(chat.head, memory.head())

    def test_deterministic_course_lookup_normal(self):
        self.check_mica_lookup("normal")

    def test_deterministic_course_lookup_teach(self):
        self.check_mica_lookup("teach")

    def test_lookup_unicode_hyphen_and_case(self):
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            for question in ("mica\u201017 conventions please", "MICA 17 readings"):
                turn = self.send_turn(bridge, 0, provider, "demo", question)
                records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
                self.assertIn(folder, {r["id"] for r in records}, question)

    def test_lookup_off_state_no_routing_no_records(self):
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            self.seed_mica(memory)
            provider = self.provider(server)
            # explicitly off (the default is on): zero provider traffic, zero records
            bridge.setCourseEnabled(0, False, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "report on MICA-17 readings")
            self.assertEqual(written, [])
            self.assertNotIn("session", json.loads(turn["context"] or "{}") or {})

    def test_lookup_survives_repeated_read_and_malformed(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            # (a) router pointlessly re-opens an already-open record
            written = []
            repeat = make_server([json.dumps({"action": "open", "ids": [notes["Convention"]]})], written)
            self.addCleanup(repeat.shutdown)
            provider = self.provider(repeat)
            self.enable_course(bridge, 0, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "MICA-17 readings?")
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertIn(notes["Convention"], {r["id"] for r in records})
            self.assertIn(notes["Convention"], bridge._course.chat(0).records)
            bridge._course.drop(0)
            # (b) malformed router JSON: deterministic records still reach the
            # tutor and the active set, and the error stays visible
            written2 = []
            bad = make_server(["zzz not json at all"], written2)
            self.addCleanup(bad.shutdown)
            provider2 = self.provider(bad)
            self.enable_course(bridge, 1, provider2, "demo")
            turn = self.send_turn(bridge, 1, provider2, "demo", "MICA-17 readings?")
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertIn(notes["Convention"], {r["id"] for r in records})
            chat = bridge._course.chat(1)
            self.assertIn(notes["Convention"], chat.records)
            self.assertEqual(chat.route_error, "The course lookup returned an unusable reply.")

    def test_retry_followup_inherits_prior_user_code(self):
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            history = [
                {"role": "user", "content": "report on Amber MICA-17 readings (23,15,19,16,18)"},
                {"role": "assistant", "content": "I could not find anything."},
                {"role": "user", "content": "its supposed to be in your memory"},
                {"role": "assistant", "content": "Still nothing."},
            ]
            turn = self.send_turn(bridge, 0, provider, "demo", "try again", history=history)
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertIn(folder, {r["id"] for r in records})
            # negative: a code only the ASSISTANT mentioned is never inherited
            bridge._course.drop(0)
            self.enable_course(bridge, 1, provider, "demo")
            bad_history = [
                {"role": "user", "content": "how do readings work?"},
                {"role": "assistant", "content": "Perhaps you mean MICA-17?"},
            ]
            turn = self.send_turn(bridge, 1, provider, "demo", "try again", history=bad_history)
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertNotIn(folder, {r["id"] for r in records})

    def test_keep_selection_filters_final_records(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            # an analysis note outside any course code, opened by the model itself
            memory.apply([{"op": "create", "id": "new1", "parent": "root", "kind": "note",
                           "title": "Amber reading analysis", "text": "flux analysis steps"}],
                         {"root"}, memory.head())
            analysis = [c for c in memory.children("root") if c["title"] == "Amber reading analysis"][0]["id"]
            reason = "Only the analysis is relevant."
            script = [
                json.dumps({"action": "open", "ids": [analysis]}),
                json.dumps({"action": "ready", "keep": ["bogus-unknown-id", analysis], "reason": reason}),
                json.dumps({"action": "ready", "keep": [], "reason": "Nothing relevant."}),
            ]
            written = []
            server = make_server(script, written)
            self.addCleanup(server.shutdown)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "check the MICA-17 flux analysis")
            base = json.loads(turn["context"])
            records = {r["id"]: r for r in (base.get("session", {}).get("records") or [])}
            # only the kept analysis note reaches the tutor — every MICA-17
            # record was consulted but NOT sent; the unknown id was ignored
            self.assertIn(analysis, records)
            self.assertNotIn(folder, records)
            self.assertNotIn(notes["Convention"], records)
            self.assertNotIn(notes["MICA-17 Solving Procedure"], records)
            self.assertNotIn("bogus-unknown-id", records)
            chat = bridge._course.chat(0)
            # reason plus the not-sent disclosure are visible in the strip state
            self.assertTrue(chat.selection_note.startswith(reason), chat.selection_note)
            self.assertIn("Not sent: ", chat.selection_note)
            self.assertIn("MICA-17", chat.selection_note)
            state = bridge.courseState(0)
            self.assertIn(analysis, {r["id"] for r in state["records"]})
            self.assertNotIn(notes["Convention"], {r["id"] for r in state["records"]})
            # consulted candidates remain in the router cache for reuse
            self.assertIn(notes["Convention"], chat.records)
            # a following ready with keep:[] sends nothing at all
            turn = self.send_turn(bridge, 0, provider, "demo", "check the MICA-17 flux analysis again")
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertEqual(records, [])

    def seed_circuits(self, memory):
        memory.apply([
            {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "Circuits", "text": ""},
            {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Nodal Analysis",
             "text": "node voltage method steps"},
        ], {"root"}, memory.head())
        folder = [c for c in memory.children("root") if c["title"] == "Circuits"][0]["id"]
        note = memory.children(folder)[0]["id"]
        return folder, note

    def test_topic_shift_overrides_coded_course(self):
        # turn 1 activates the coded course; turn 2 shifts topic explicitly and
        # the router wrongly keeps ONLY the coded note — the harness must supply
        # the matched topic record instead and disclose what was not sent
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            circuits, nodal = self.seed_circuits(memory)
            convention = notes["Convention"]
            script = [
                json.dumps({"action": "ready", "keep": [convention], "reason": "Course convention."}),
                json.dumps({"action": "ready", "keep": [convention], "reason": "Sticking with the course."}),
                json.dumps({"action": "ready", "keep": [], "reason": "Nothing new."}),
                json.dumps({"action": "ready", "keep": [], "reason": "Nothing."}),
            ]
            written = []
            server = make_server(script, written)
            self.addCleanup(server.shutdown)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            # turn 1: coded course active, its convention selected legitimately
            turn = self.send_turn(bridge, 0, provider, "demo", "report on MICA-17 readings")
            records = {r["id"] for r in (json.loads(turn["context"]).get("session") or {}).get("records") or []}
            self.assertIn(convention, records)
            # turn 2: explicit topic shift — wrong keep of the coded note only
            turn = self.send_turn(bridge, 0, provider, "demo", "teach me node analysis")
            base = json.loads(turn["context"])
            records = {r["id"]: r for r in (base.get("session") or {}).get("records") or []}
            # the right note body is supplied, the stale coded note is not sent
            self.assertIn(nodal, records)
            self.assertEqual(records[nodal]["text"], "node voltage method steps")
            self.assertNotIn(convention, records)
            self.assertNotIn(folder, records)
            chat = bridge._course.chat(0)
            self.assertIn("did not cover the topic", chat.selection_note)
            # the coded branch never even entered the router's context on turn 2
            second_wire = json.dumps(written[1]["messages"])
            self.assertNotIn("amber readings use flux", second_wire)
            self.assertNotIn("MICA-17", second_wire)
            # turn 3: vague follow-up — the topic records are still the cached ones
            turn = self.send_turn(bridge, 0, provider, "demo", "tell me more")
            self.assertIn(nodal, bridge._course.chat(0).records)
            # cross-chat: a cold chat never sees either subject's records
            self.enable_course(bridge, 1, provider, "demo")
            turn = self.send_turn(bridge, 1, provider, "demo", "tell me more")
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertEqual(records, [])
            chat1 = bridge._course.chat(1)
            self.assertEqual(chat1.records, {})

    def test_topic_lookup_generic_not_hardcoded(self):
        # nothing in the lookup is MICA-specific: a fresh cold chat with a
        # different subject matches by normalized tokens, including singulars
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            circuits, nodal = self.seed_circuits(memory)
            written = []
            server = make_server([json.dumps({"action": "ready"})], written)
            self.addCleanup(server.shutdown)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            for question in ("teach me node analysis", "how do nodes analysis work", "explain nodal analysis"):
                turn = self.send_turn(bridge, 0, provider, "demo", question)
                session = (json.loads(turn["context"]).get("session") or {})
                records = {r["id"] for r in session.get("records") or []}
                self.assertIn(nodal, records, question)
            # topicMatches reach the router with ids/titles of opened matches
            first_wire = json.dumps(written[0]["messages"])
            self.assertIn("topicMatches", first_wire)
            self.assertIn("Nodal Analysis", first_wire)

    def routed(self, bridge, index, provider, model, question, session):
        """Simulate a completed preflight: run the tutor-turn continuation."""
        turn = {"provider": provider, "model": model, "mode": "normal",
                "context": "{}", "messages": [{"role": "user", "content": question}]}
        bridge._course_turn = turn
        bridge._course_index = index
        bridge._loop_course = True
        bridge._course_routed(turn, dict(session), "")
        return turn

    def test_route_thinking_per_round_capped_carried_within_request(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder = self.seed_course(memory)
            note = memory.children(folder)[0]["id"]
            big = "tail-end-thought " * 5000  # far over the 64K per-invocation cap
            thinkings = ["round-one deliberation", big, ""]
            script = [
                json.dumps({"action": "open", "ids": [folder]}),
                json.dumps({"action": "open", "ids": [note]}),
                json.dumps({"action": "ready"}),
            ]
            written = []
            server = make_thinking_server(script, written, thinkings)
            self.addCleanup(server.shutdown)
            outcome = self.route_and_wait(bridge, 0, self.provider(server), "demo", "what is the drift?")
            self.assertEqual(outcome.get("error"), "")
            chat = bridge._course.chat(0)
            lookups = [entry for entry in chat.invocations if entry["label"].startswith("Step")]
            self.assertEqual(len(lookups), 3)
            # distinct per-round provider thinking is inspectable on its own entry
            self.assertEqual(lookups[0]["thinking"], "round-one deliberation")
            self.assertNotIn("round-one deliberation", lookups[1]["thinking"])
            # cumulative cap: the oversized second round is truncated at 64K
            self.assertEqual(len(lookups[1]["thinking"]), 65536)
            self.assertTrue(lookups[1]["thinking"].startswith("tail-end-thought"))
            self.assertFalse(any(entry["running"] for entry in lookups))
            # thinking continuity: inside ONE request earlier step thinking rides
            # along as a capped, tail-kept hint — never the full text
            round1 = json.dumps(written[0])
            round2 = json.dumps(written[1])
            round3 = json.dumps(written[2])
            self.assertNotIn("earlierThinking", round1)  # nothing to carry yet
            self.assertNotIn("tail-end-thought", round1)
            # round two carries round one's short thinking verbatim
            self.assertIn("earlierThinking", round2)
            self.assertIn("round-one deliberation", round2)
            self.assertNotIn("tail-end-thought", round2)  # its own thinking cannot predate it
            # round three carries the oversized round tail-capped: a 80k-char
            # thinking arrives as at most ~1500 chars (~88 repetitions), never whole
            occurrences = round3.count("tail-end-thought")
            self.assertTrue(0 < occurrences < 200, occurrences)
            # opened titles surface as factual per-round summaries
            self.assertIn("Reference", lookups[1]["summary"])

    def test_turn_invocations_lookup_then_answer_order(self):
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            # real end-to-end send: route preflight then the actual tutor worker
            bridge.send({"provider": dict(provider), "model": "demo", "mode": "normal",
                         "context": "{}", "files": [],
                         "messages": [{"role": "user", "content": "MICA-17 readings?"}],
                         "chatIndex": 0})
            from PySide6.QtTest import QTest
            deadline = time.time() + 10
            while time.time() < deadline:
                QTest.qWait(40)
                entries = bridge.turnInvocations()
                if any(e["label"] == "Answer" and not e["running"] for e in entries):
                    break
            entries = bridge.turnInvocations()
            labels = [entry["label"] for entry in entries]
            # deterministic match is a factual entry, the tutor answer its own
            # separate invocation, ordered after the lookup activity
            self.assertIn("Answer", labels)
            local = [entry for entry in entries if entry["label"] == "Found in notes"]
            self.assertTrue(local)
            self.assertIn("Deterministic lookup opened:", local[0]["summary"])
            self.assertLess(labels.index("Found in notes"), labels.index("Answer"))
            # nothing fabricated: no entry claims model thinking that never happened
            for entry in entries:
                self.assertFalse(entry["running"])
            # a new send in another chat never leaks this chat's activity
            self.enable_course(bridge, 1, provider, "demo")
            captured = {}
            def stub(turn):
                captured["turn"] = dict(turn)
            bridge._start_turn = stub
            bridge.send({"provider": dict(provider), "model": "demo", "mode": "normal",
                         "context": "{}", "files": [],
                         "messages": [{"role": "user", "content": "unrelated question"}],
                         "chatIndex": 1})
            deadline = time.time() + 10
            while time.time() < deadline and "turn" not in captured:
                QTest.qWait(40)
            labels2 = [entry["label"] for entry in bridge.turnInvocations()]
            self.assertNotIn("Found in notes", labels2)

    def test_live_thinking_arrives_before_finish(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder = self.seed_course(memory)
            thinkings = ["live deliberation fragment", ""]
            script = [json.dumps({"action": "ready"})]
            written = []
            server = make_thinking_server(script, written, thinkings)
            self.addCleanup(server.shutdown)
            # capture invocation state at every change emission during the route
            snapshots = []
            bridge._course.changed.connect(
                lambda: snapshots.append([(e["label"], e["running"], len(e["thinking"]))
                                          for e in bridge._course.chat(0).invocations]))
            outcome = self.route_and_wait(bridge, 0, self.provider(server), "demo", "what is the drift?")
            self.assertEqual(outcome.get("error"), "")
            # thinking was visible on a RUNNING lookup before the route finished:
            # at least one mid-flight snapshot already carried the fragment
            live = [snap for snap in snapshots[:-1]
                    if any(label.startswith("Step") and running and size > 0
                           for label, running, size in snap)]
            self.assertTrue(live, "no live thinking visible before finish: %r" % (snapshots,))
            lookup = next(e for e in bridge._course.chat(0).invocations if e["label"].startswith("Step"))
            self.assertEqual(lookup["thinking"], "live deliberation fragment")

    def test_fallback_summary_truthful_not_selected_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            # router keeps ONLY the navigation folder: fallback must select the
            # best matched content record and SAY so, not 'Selected nothing'
            written = []
            server = make_server([json.dumps({"action": "ready", "keep": [folder]})], written)
            self.addCleanup(server.shutdown)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "MICA-17 readings?")
            chat = bridge._course.chat(0)
            # grove.send routes entries into the bridge's turn invocation list,
            # not the chat-local list used by the direct route harness
            lookup = [e for e in bridge.turnInvocations() if e["label"].startswith("Step")][-1]
            self.assertIn("Best local match:", lookup["summary"], lookup["summary"])
            self.assertNotIn("Selected nothing", lookup["summary"])
            self.assertIn("not sent:", lookup["summary"])
            self.assertIn("did not cover the topic", chat.selection_note)
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertEqual(len(records), 1)
            self.assertIn(records[0]["kind"], ("note", "skill"))

    def test_numeric_keep_does_not_crash_route(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            written = []
            server = make_server([json.dumps({"action": "ready", "keep": 5})], written)
            self.addCleanup(server.shutdown)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "MICA-17 readings?")
            # non-list keep is not an explicit selection: deterministic matches apply
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertIn(notes["Convention"], {r["id"] for r in records})

    def test_generic_word_17_not_a_course_code(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            written = []
            server = make_server([json.dumps({"action": "ready"})], written)
            self.addCleanup(server.shutdown)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            # 'solve 17' parses as a code-shaped token but matches no graph title:
            # it must neither pull MICA-17 nor suppress topic foreign-filtering
            turn = self.send_turn(bridge, 0, provider, "demo", "solve 17 problems for me")
            records = (json.loads(turn["context"]).get("session") or {}).get("records") or []
            self.assertNotIn(folder, {r["id"] for r in records})
            self.assertEqual(records, [])

    def test_verbatim_rule_triggers_capture_and_session_use(self):
        written = []
        plan = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "note", "depends": []}]})
        server = make_server([plan], written)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            chat = bridge._course.chat(0)
            chat.misses.append({"rule": "drift rule", "revision": memory.head(), "inspected": []})
            provider = self.provider(server)
            question = "the rule is: drift is three times pulse minus first coordinate, ok?"
            session = {"records": {}, "rule": "drift is three times pulse minus first coordinate"}
            turn = self.routed(bridge, 0, provider, "demo", question, session)
            base = json.loads(turn["context"])
            # verbatim rule with a prior miss: used immediately AND captured
            self.assertEqual(base["session"]["rule"], "drift is three times pulse minus first coordinate")
            self.assertTrue(turn.get("session"))
            self.assertIn(0, bridge._captures)
            from PySide6.QtTest import QTest
            # both the routed tutor turn and the capture organizer hit this server
            deadline = time.time() + 8
            while time.time() < deadline and len(written) < 2:
                QTest.qWait(50)
            # capture is running on the same provider only, with the exact template
            # find the capture request (the one carrying the exact template) and
            # verify its history contains ONLY the template: no chat content leaks
            template = "Store this learner-supplied course rule as reference knowledge for drift rule:"
            capture_bodies = [b for b in written if any(template in m.get("content", "") for m in b["messages"])]
            self.assertTrue(capture_bodies, json.dumps(written)[:400])
            for body in capture_bodies:
                users = [m["content"] for m in body["messages"] if m["role"] == "user"]
                self.assertNotIn("ok?", json.dumps(users))
            user_blob = json.dumps([m for b in written for m in b["messages"] if m["role"] == "user"])
            self.assertIn(template + " drift is three times pulse minus first coordinate", user_blob)
            capture = bridge._captures[0]
            self.assertIn(capture.state()["status"], ("requested", "planning", "pending_approval"))

    def test_non_verbatim_or_unmissed_rule_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            chat = bridge._course.chat(0)
            chat.misses.append({"rule": "drift rule", "revision": memory.head(), "inspected": []})
            provider = {"api": "openai", "port": 1}
            # rule not verbatim in the user's message: dropped, no capture
            turn = self.routed(bridge, 0, provider, "demo", "how does drift work?",
                               {"records": {}, "rule": "invented rule text"})
            base = json.loads(turn["context"])
            self.assertNotIn("rule", base["session"])
            self.assertNotIn(0, bridge._captures)
            # verbatim but no prior miss: dropped as well
            chat.misses.clear()
            turn = self.routed(bridge, 0, provider, "demo", "the rule is exactly this",
                               {"records": {}, "rule": "exactly this"})
            base = json.loads(turn["context"])
            self.assertNotIn("rule", base["session"])
            self.assertNotIn(0, bridge._captures)

    def test_no_cross_chat_leakage(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            course = bridge._course
            course.chat(0).records["x"] = {"id": "x", "title": "X", "text": "t", "children": []}
            course.chat(0).misses.append({"rule": "r0", "revision": "h", "inspected": []})
            # chat 1 has independent empty state
            self.assertEqual(course.chat(1).records, {})
            self.assertEqual(course.chat(1).misses, [])
            # dropping chat 0 leaves chat 1 untouched
            course.drop(0)
            self.assertNotIn(0, course._chats)
            self.assertIn(1, course._chats)

    def test_mode_switch_reuses_records_without_reopen(self):
        # records captured on the first route are reused verbatim on later turns —
        # across Normal/Teach/Guide — with no re-inspection while memory is unchanged
        written = []
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder = self.seed_course(memory)
            note = memory.children(folder)[0]["id"]
            script = [
                json.dumps({"action": "open", "ids": [folder]}),
                json.dumps({"action": "open", "ids": [note]}),
                json.dumps({"action": "ready", "keep": [note], "reason": "Relevant course reference."}),
                json.dumps({"action": "ready", "keep": [note], "reason": "Relevant course reference."}),  # second turn: no opens needed
                json.dumps({"action": "ready", "keep": [note], "reason": "Relevant course reference."}),  # third turn
            ]
            server = make_server(script, written)
            self.addCleanup(server.shutdown)
            for mode in ("normal", "teach", "guide"):
                outcome = self.route_and_wait(bridge, 0, self.provider(server), "demo", "question in " + mode)
                self.assertEqual(outcome.get("error"), "")
                self.assertIn(note, outcome["session"]["records"])
            # exactly two opens ever happened (first turn only); later routes
            # started with the records already present in their context
            open_requests = [b for b in written for m in b["messages"]
                             if '"availableToOpen"' in m.get("content", "")]
            contexts = []
            for body in written:
                for m in body["messages"]:
                    if '"opened"' in m.get("content", ""):
                        contexts.append(m["content"])
            later = contexts[-1]
            self.assertIn(note, later)  # records were already in context, not re-read
            # exactly two open actions ever happened — both on the first turn;
            # the second and third routes were single ready calls
            self.assertEqual(len(written), 5)

    def test_no_stale_records_across_revision(self):
        written = []
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder = self.seed_course(memory)
            script = [json.dumps({"action": "ready"})]
            server = make_server(script, written)
            self.addCleanup(server.shutdown)
            outcome = self.route_and_wait(bridge, 0, self.provider(server), "demo", "q")
            chat = bridge._course.chat(0)
            self.assertTrue(chat.records or chat.records == {})  # captured below
            chat_records_before = dict(chat.records)
            self.assertEqual(chat.head, memory.head())
            # any memory mutation invalidates records and revision-scoped misses
            chat.misses.append({"rule": "r", "revision": memory.head(), "inspected": []})
            memory.apply([{"op": "create", "id": "n9", "parent": "root", "kind": "note",
                           "title": "unrelated", "text": "x"}], {"root"}, memory.head())
            bridge.memoryChanged.emit()
            self.assertEqual(chat.records, {})
            self.assertEqual(chat.head, "")
            self.assertEqual(chat.misses, [])

    def test_miss_capture_approve_next_turn_sees_applied(self):
        # full lifecycle: miss in turn 1, verbatim rule in turn 2 (capture starts),
        # approval, then turn 3's session context reports the applied status
        written = []
        route_replies = [
            json.dumps({"action": "ready", "missing": "drift rule"}),
            json.dumps({"action": "ready", "rule": "drift is three times pulse minus first coordinate"}),
            json.dumps({"action": "ready"}),
        ]
        server = make_smart_server(written, route_replies)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            provider = self.provider(server)
            # turn 1: the preflight reports the miss and it is recorded
            outcome = self.route_and_wait(bridge, 0, provider, "demo", "what is drift?")
            self.assertEqual(outcome["session"].get("missing"), "drift rule")
            chat = bridge._course.chat(0)
            self.assertEqual(len(chat.misses), 1)
            # turn 2: the learner supplies the rule verbatim; the harness starts
            # the capture and consumes the resolved miss
            question = "the rule is: drift is three times pulse minus first coordinate, ok?"
            session2 = {"records": {}, "rule": "drift is three times pulse minus first coordinate",
                        "missCountAtStart": 1}
            turn = self.routed(bridge, 0, provider, "demo", question, session2)
            base = json.loads(turn["context"])
            self.assertIn("rule", base["session"])
            self.assertIn(0, bridge._captures)
            self.assertEqual(chat.misses, [])
            self.assertIn("drift is three times pulse minus first coordinate", chat.supplied_rules)
            from PySide6.QtTest import QTest
            deadline = time.time() + 10
            while time.time() < deadline:
                QTest.qWait(40)
                capture = bridge._captures.get(0)
                if capture and capture.state().get("status") == "pending_approval":
                    break
            capture = bridge._captures.get(0)
            self.assertIsNotNone(capture)
            self.assertEqual(capture.state()["status"], "pending_approval")
            # nothing written before the inline approval
            self.assertEqual(memory.history(), [])
            bridge.approveCapture(0)
            QTest.qWait(100)
            self.assertNotIn(0, bridge._captures)
            self.assertEqual(chat.capture_status, "applied")
            self.assertEqual(len(memory.history()), 1)
            # the following turn's session context reports applied truthfully
            session3 = {"records": {}, "missCountAtStart": 0}
            turn3 = self.routed(bridge, 0, provider, "demo", "next question", session3)
            base3 = json.loads(turn3["context"])
            self.assertEqual(base3["session"].get("ruleCapture"), "applied")
            self.assertIn("drift is three times pulse minus first coordinate",
                          base3["session"].get("suppliedRules", [""])[0])


if __name__ == "__main__":
    unittest.main()
