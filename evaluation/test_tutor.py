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

from evaluation.intent_fixture import serve_intent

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
            if serve_intent(self, body):
                return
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
            if serve_intent(self, body):
                return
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

    def test_unavailable_memory_does_not_block_tutoring(self):
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            memory.error = "Memory storage is unavailable."
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "Explain gravity.")
            self.assertNotIn("read_skill", str(written))
            self.assertFalse(json.loads(turn["context"]).get("session", {}).get("records"))

    def test_lesson_lookup_notes_hide_the_solution(self):
        solution = "The missing root is -5"
        replies = [json.dumps({"action": "ready", "keep": [], "reason": solution})]
        server = make_server(replies, [])
        server.intent = {"noteLookup": "read"}
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, _ = self.make_env(directory)
            self.addCleanup(bridge.close)
            provider = self.provider(server)
            for index, mode in enumerate(("guide", "teach", "normal")):
                with self.subTest(mode=mode):
                    self.enable_course(bridge, index, provider, "demo")
                    self.send_turn(bridge, index, provider, "demo", "I got x = 5 for x² = 25.", mode=mode)
                    notes = bridge._course.chat(index).selection_note
                    steps = [entry["summary"] for entry in bridge.turnInvocations()]
                    self.assertTrue(any("Chose ready" in step for step in steps))
                    self.assertEqual(solution in notes, mode == "normal")
                    self.assertEqual(any(solution in step for step in steps), mode == "normal")

    def test_broken_formula_in_route_reason_uses_one_correction_without_tools(self):
        written = []
        server = make_server([r'{"action":"ready","reason":"Use \sqrt{a}"}'], written)
        server.intent = {"noteLookup": "read"}
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, _ = self.make_env(directory)
            self.addCleanup(bridge.close)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "Remind me of the rule.", mode="guide")
            self.assertEqual(len(written), 2)
            self.assertNotIn("sqrt", turn["context"])

    def test_lesson_skill_choice_uses_the_learners_topic_and_source_material(self):
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        # Exercise the selection step even when all relevant skills are filtered.
        server.intent = {"noteLookup": "read"}
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            bridge.organizer.reviewStudySkills()
            bridge.organizer.approve()
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")

            def catalog(prompt, history=None, mode="guide"):
                self.send_turn(bridge, 0, provider, "demo", prompt, mode=mode, history=history)
                context = json.loads(written[-1]["messages"][0]["content"].split("Local context:\n", 1)[1])
                return [skill["title"] for skill in context.get("skills", [])]

            self.assertEqual(catalog("I solved x² = 25 and got x = 5. Just tell me the answer."), [])
            self.assertEqual(catalog("Can you remind me of the general rule for solving this equation?"), [])
            bus = [{"role": "user", "content": "A bus travels 90 km in 1.5 hours. What is its average speed?"}]
            self.assertEqual(catalog("How far in another 30 minutes at that speed?", bus, mode="normal"), [])
            self.assertIn("Read and summarize a PDF", catalog("Summarize the next chapter of my textbook."))
            self.assertEqual(memory.apply([
                {"op": "create", "id": "new1", "parent": "skills", "kind": "skill", "title": "Geometry",
                 "text": "Use when: finding the area of a triangle.\nAsk about the base and height."}
            ], {"skills"}, memory.head()), "")
            history = [{"role": "user", "content": "Find the area of a triangle."}]
            self.assertEqual(catalog("Tell me the formula please.", history), ["Geometry"])

    def test_skill_catalog_exposes_only_headers_then_reads_exact_selection(self):
        written = []
        server = make_server([
            json.dumps({"action": "read_skill", "id": "s1"}),
            json.dumps({"action": "ready", "keep": ["s1"]}),
            json.dumps({"action": "ready"}),
        ], written)
        server.intent = {"noteLookup": "read"}
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            procedure = "Use when: comparing sources.\nPrefer the dated primary source."
            self.assertEqual(memory.apply([
                {"op": "create", "id": "new1", "parent": "skills", "kind": "skill",
                 "title": "Cooking", "text": "Secret recipe."},
                {"op": "create", "id": "new2", "parent": "skills", "kind": "skill",
                 "title": "Evidence audit", "text": procedure}
            ], {"skills"}, memory.head()), "")
            head = memory.head()
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "Verify these sources using a saved procedure.")
            first = written[0]["messages"][0]["content"]
            self.assertIn('"action":"read_skill"', first)
            catalog = json.loads(first.split("Local context:\n", 1)[1])["skills"]
            self.assertEqual(catalog[0]["when"], "comparing sources.")
            self.assertNotIn("when", catalog[1])
            self.assertNotIn("dated primary source", first)
            self.assertNotIn("Secret recipe", str(written))
            self.assertNotIn("canStage", first)
            self.assertIn("dated primary source", written[1]["messages"][0]["content"])
            self.assertNotIn("availableToOpen", written[1]["messages"][0]["content"])
            records = json.loads(turn["context"])["session"]["records"]
            self.assertEqual([node["text"] for node in records], [procedure])
            self.assertEqual(memory.head(), head)
            self.assertNotIn("when", str(memory.graph_map()))
            next_turn = self.send_turn(bridge, 0, provider, "demo", "Explain the solar system.")
            self.assertNotIn("dated primary source", str(written[-1]))
            self.assertNotIn("dated primary source", next_turn["context"])

    def test_skill_reader_rejects_unlisted_ids_and_stale_catalogs(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            bridge.organizer.reviewStudySkills()
            bridge.organizer.approve()
            course = bridge._course
            skills = course._topic_lookup("Summarize a PDF.", [])["skills"]
            state = {"course": True, "skills": skills, "head": memory.head(),
                     "opened": {}, "foreign": set(), "rounds": 0}
            registry = course._registry(state)
            for args in ({}, {"id": "pin:all"}, {"id": "root"}, {"id": skills["s1"]["id"]},
                         {"id": "s99"}, {"id": ["s1"]}, {"id": "s1", "approved": True}):
                self.assertFalse(registry.call("read_skill", args, "tutor")[0])
            state["course"] = False
            self.assertFalse(registry.call("read_skill", {"id": "s1"}, "tutor")[0])
            state["course"] = True
            self.assertEqual(memory.save("all", "", "A new revision"), "")
            ok, result = registry.call("read_skill", {"id": "s1"}, "tutor")
            self.assertTrue(ok)
            self.assertIn("error", result)
            self.assertFalse(state["opened"])
            state["head"] = memory.head()
            self.assertTrue(registry.call("read_skill", {"id": "s1"}, "tutor")[0])
            for key in ("s1", "s2"):
                self.assertFalse(registry.call("read_skill", {"id": key}, "tutor")[0])
            self.assertEqual(list(state["opened"]), [skills["s1"]["id"]])

    def test_skill_catalog_ranks_header_matches_and_excludes_other_course_codes(self):
        from desktop.tutor import SKILL_CATALOG_LIMIT

        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            self.seed_mica(memory)
            for n in range(SKILL_CATALOG_LIMIT + 1):
                self.assertEqual(memory.apply([
                    {"op": "create", "parent": "skills", "kind": "skill", "id": "new1",
                     "title": f"Method {n}", "text": "Use when: counting photons." if n == SKILL_CATALOG_LIMIT else "x"}
                ], {"skills"}, memory.head()), "")
            skills = bridge._course._topic_lookup("Count photons", [])["skills"]
            self.assertEqual(len(skills), SKILL_CATALOG_LIMIT)
            self.assertEqual(skills["s1"]["when"], "counting photons.")
            skills = bridge._course._topic_lookup("MICA-170 readings", [])["skills"]
            self.assertNotIn("MICA-17 Solving Procedure", [n["title"] for n in skills.values()])

    def check_mica_lookup(self, mode):
        # the router says ready immediately WITHOUT opening anything: the
        # deterministic lookup must already have supplied the course records
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        server.intent = {"noteLookup": "read"}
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
        server.intent = {"noteLookup": "read"}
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
            # Only the classifier sees the question with course memory off.
            bridge.setCourseEnabled(0, False, provider, "demo")
            turn = self.send_turn(bridge, 0, provider, "demo", "report on MICA-17 readings")
            self.assertEqual(written, [])
            self.assertEqual(len(server.intent_posts), 1)
            self.assertNotIn("flux normalization", json.dumps(server.intent_posts))
            self.assertNotIn("session", json.loads(turn["context"] or "{}") or {})

    def test_lookup_survives_repeated_read_and_malformed(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            folder, notes, similar, skill = self.seed_mica(memory)
            # (a) router pointlessly re-opens an already-open record
            written = []
            repeat = make_server([json.dumps({"action": "open", "ids": [notes["Convention"]]})], written)
            repeat.intent = {"noteLookup": "read"}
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
            bad.intent = {"noteLookup": "read"}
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
        server.intent = {"noteLookup": "read"}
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


    def seed_circuits(self, memory):
        memory.apply([
            {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "Circuits", "text": ""},
            {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Nodal Analysis",
             "text": "node voltage method steps"},
        ], {"root"}, memory.head())
        folder = [c for c in memory.children("root") if c["title"] == "Circuits"][0]["id"]
        note = memory.children(folder)[0]["id"]
        return folder, note


    def routed(self, bridge, index, provider, model, question, session):
        """Simulate a completed preflight: run the tutor-turn continuation."""
        turn = {"provider": provider, "model": model, "mode": "normal",
                "context": "{}", "messages": [{"role": "user", "content": question}]}
        bridge._course_turn = turn
        bridge._course_index = index
        bridge._loop_course = True
        bridge._course_routed(turn, dict(session), "")
        return turn


    def test_turn_invocations_lookup_then_answer_order(self):
        written = []
        server = make_server([json.dumps({"action": "ready"})], written)
        server.intent = {"noteLookup": "read"}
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
            server.intent = {"noteLookup": "read"}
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
            server.intent = {"noteLookup": "read"}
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


    def test_supplied_rule_resolves_a_miss_without_a_memory_write(self):
        rule = "drift equals three times pulse"
        server = make_server([json.dumps({"action": "ready", "rule": rule})], [])
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_env(directory)
            self.addCleanup(bridge.close)
            provider = self.provider(server)
            self.enable_course(bridge, 0, provider, "demo")
            chat = bridge._course.chat(0)
            chat.misses.append({"rule": "drift", "revision": memory.head(), "inspected": []})
            head = memory.head()
            turn = self.send_turn(bridge, 0, provider, "demo", "For this exercise, " + rule)
            self.assertEqual(json.loads(turn["context"])["session"]["rule"], rule)
            self.assertEqual(chat.misses, [])
            self.assertEqual(chat.supplied_rules, [rule])
            self.assertNotIn(0, bridge._captures)
            self.assertEqual(memory.head(), head)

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
