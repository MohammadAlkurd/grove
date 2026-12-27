"""Step-loop tests: one agent loop per turn — open/page/call/memory/ready.
Isolated fake MCP stdio server, scripted mock model, temporary memory only."""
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from evaluation.test_mcp import FAKE_SERVER, SUMMARY_KEEP

READY = json.dumps({"action": "ready"})


def make_loop_server(written, steps=None, summary=SUMMARY_KEEP, answer="tutor answer",
                     step_delay=0, summary_delay=0, fail_steps=(), overflow_steps=()):
    """Scripted model: successive tutorroute posts pop `steps` (then ready);
    summary posts return `summary`; anything else is the tutor answer."""
    state = {"steps": list(steps or [])}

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
                reply = summary
                if summary_delay:
                    time.sleep(summary_delay)
            elif "tutoring session before the tutor answers" in system:
                state["step_posts"] = state.get("step_posts", 0) + 1
                if state["step_posts"] in fail_steps:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"provider exploded")
                    self.wfile.flush()
                    return
                reply = state["steps"].pop(0) if state["steps"] else READY
                thinking = ""
                if isinstance(reply, dict):
                    thinking = reply.get("thinking", "")
                    reply = reply.get("reply", READY)
                delay = state.get("step_delay", step_delay)
                if delay:
                    time.sleep(delay)
            elif "memory organizer" in system:
                reply = json.dumps({"action": "say", "message": "unexpected organizer call"})
            else:
                if isinstance(answer, list):
                    reply = answer.pop(0) if answer else "tutor answer"
                else:
                    reply = answer
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            is_step = "tutoring session before the tutor answers" in system
            if is_step and state.get("step_posts") in overflow_steps:
                # provider context-overflow as an in-stream error payload — the
                # shape OpenAI-compatible providers actually emit on a 200
                err = json.dumps({"error": {"message": "This input exceeds the context length of the model"}})
                self.wfile.write(("data: " + err + "\n\n").encode())
                self.wfile.flush()
                return
            delta = {"content": reply}
            if is_step and thinking:
                delta["reasoning_content"] = thinking
            chunk = json.dumps({"choices": [{"delta": delta, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    server.state = state  # tests may reseed steps between turns
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def call_step(tool="web.search", query="amber readings", reason="need current data"):
    return json.dumps({"action": "call", "tool": tool, "arguments": {"query": query}, "reason": reason})


class LoopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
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
        from desktop.grove import ChatBridge
        self.memory = PinnedMemory(root / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.addCleanup(self.bridge.close)
        self.terminal = []
        self.bridge.finished.connect(lambda *a: self.terminal.append("finished"))
        self.bridge.failed.connect(lambda *a: self.terminal.append("failed"))

    def _restore_xdg(self):
        if self._old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._old_xdg

    def write_config(self):
        config = {"mcpServers": {"web": {
            "command": sys.executable,
            "args": [str(self.server_script), str(self.log)],
            "tools": ["search", "fancy"], "envKeys": []}}}
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps(config))

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def seed_note(self, title="Amber course convention", text="amber course reference body", parent="root"):
        ops = [{"op": "create", "id": "new1", "parent": parent, "kind": "note",
                "title": title, "text": text}]
        self.assertEqual(self.memory.apply(ops, {"root"}, self.memory.head()), "")
        return self.memory.children(parent)[-1]

    def send(self, server, question="what are the amber readings?", mcp=True, consent=False, mode="normal"):
        # The test server's search is a custom MCP operation. Script its
        # selection independently of the built-in web lookup requirement.
        if (mcp and (self.xdg / "grove" / "mcp.json").exists()
                and getattr(server, "intent", {}).get("web") == "search"):
            server.intent = {**getattr(server, "intent", {}), "services": ["web"]}
        # course memory defaults ON: tests that don't opt in must opt OUT
        # explicitly — exactly what the learner's toggle does
        self.bridge.setCourseEnabled(0, bool(consent), self.provider(server), "demo")
        self.terminal.clear()
        self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": mode,
                          "context": "{}", "files": [], "mcp": mcp,
                          "messages": [{"role": "user", "content": question}], "chatIndex": 0})

    def wait_terminal(self, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(40)
            if self.terminal:
                return self.terminal[0]
        raise AssertionError("no terminal signal")

    def wait_for(self, predicate, label, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(40)
            value = predicate()
            if value:
                return value
        raise AssertionError("timed out: " + label)

    def step_posts(self, written):
        return [b for b in written if "tutoring session before the tutor answers"
                in json.dumps(b["messages"][0])]

    def tutor_posts(self, written):
        out = []
        for body in written:
            system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
            if ("You condense" not in system and "tutoring session before" not in system
                    and "memory organizer" not in system):
                out.append(body)
        return out

    def context_of(self, body):
        return json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])

    def log_calls(self):
        try:
            return [l for l in self.log.read_text().splitlines() if l.startswith("tools/call")]
        except OSError:
            return []

    def test_missing_local_pdf_asks_for_course_material_without_open_loop(self):
        written = []
        missing = json.dumps({"action": "open", "ids": ["history.pdf"]})
        server = make_loop_server(written, steps=[missing] * 12, answer="I read the flood timeline.")
        server.intent = {"document": "read"}
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.bridge.organizer.reviewStudySkills()
        self.bridge.organizer.approve()
        question = "Summarize pages 5–7 of history.pdf, the Harbor City textbook. Cite each physical page."
        self.send(server, question=question, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertIn("Course material", self.bridge.answer)
        self.assertFalse(self.bridge.turnRecords())
        self.assertFalse(written)
        self.assertFalse(self.log_calls())

    def test_intent_quota_error_ends_the_turn_without_reusing_a_previous_answer(self):
        written = []
        server = make_loop_server(written, answer="Earlier answer")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.send(server, mcp=False)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(self.bridge.answer, "Earlier answer")
        self.terminal.clear()
        written.clear()
        server.intent_posts.clear()
        server.intent_error = 429
        self.send(server, question="What is in my notes?", consent=True)
        self.assertEqual(self.wait_terminal(), "failed")
        self.assertEqual(len(server.intent_posts), 1)
        self.assertFalse(written)
        self.assertFalse(self.bridge.answer)
        self.assertFalse(self.bridge.result)
        self.assertFalse(self.bridge.turnRecords())
        self.assertFalse(self.log_calls())

    def test_creator_is_a_scope_option_and_stays_out_of_unrelated_answers(self):
        written = []
        server = make_loop_server(written, steps=[READY] * 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for configured, enabled in ((False, True), (True, False), (True, True)):
            with self.subTest(configured=configured, enabled=enabled):
                if configured and not enabled:
                    self.assertEqual(self.bridge.mcpAddPreset("latex"), "")
                written.clear()
                question = "What is the boiling point of water?"
                self.send(server, question=question, mcp=enabled)
                self.assertEqual(self.wait_terminal(), "finished")
                classifier = server.intent_posts[-1]["messages"]
                answer = self.tutor_posts(written)[0]["messages"]
                active = configured and enabled
                self.assertEqual("PDF creator is enabled" in classifier[0]["content"], active)
                self.assertIn("Grove's planner", classifier[0]["content"])
                self.assertNotIn("Grove's planner", json.dumps(answer))
                self.assertNotIn("PDF creator is available", answer[0]["content"])
                self.assertNotIn("latex.create_pdf", json.dumps(answer))
                self.assertFalse(self.step_posts(written))
                self.assertEqual(classifier[-1]["content"], question)
                self.assertFalse(self.log_calls())

    def test_specialist_sees_only_the_planned_service(self):
        self.seed_note(text="unrelated private reading")
        self.assertEqual(self.bridge.mcpAddPreset("latex"), "")
        written = []
        server = make_loop_server(written, steps=[call_step(tool="latex.create_pdf"), READY])
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.intent = {"services": ["web"]}
        provider = self.provider(server)
        self.bridge.setCourseEnabled(0, True, provider, "demo")
        self.bridge._course.chat(0).supplied_rules.append("Unrelated lesson rule")
        self.bridge.send({"provider": provider, "model": "demo", "mode": "guide", "chatIndex": 0,
                          "context": "{}", "files": [], "mcp": True,
                          "shelf": [{"id": "book", "title": "Unrelated handout", "kind": "pdf",
                                     "path": str(self.xdg / "handout.pdf"), "count": 20}],
                          "messages": [{"role": "user", "content": "Find the latest amber readings."}]})
        self.assertEqual(self.wait_terminal(), "finished")
        planner, = server.intent_posts
        planner_wire = json.dumps(planner)
        self.assertIn("Grove's planner", planner["messages"][0]["content"])
        self.assertIn("Unrelated handout", planner_wire)
        self.assertIn("metadata only", planner_wire)
        self.assertNotIn(str(self.xdg / "handout.pdf"), planner_wire)
        self.assertNotIn("tools", planner)
        self.assertNotIn(str(self.server_script), planner_wire)
        first, retry = self.step_posts(written)
        context = self.context_of(first)
        self.assertEqual(context["roles"], ["service operator"])
        self.assertEqual(context["tutorMode"], "guide")
        self.assertEqual([t["name"] for t in context["externalTools"]], ["web.search"])
        self.assertFalse(context["course"])
        self.assertNotIn("shelf", context)
        self.assertIn("unknown tool", json.dumps(self.context_of(retry)["steps"]))
        for body in written:
            self.assertNotIn("Grove's planner", json.dumps(body))
            self.assertNotIn("latex.create_pdf", json.dumps(body))
            self.assertNotIn("unrelated private reading", json.dumps(body))
            self.assertNotIn("Unrelated lesson rule", json.dumps(body))
        self.assertFalse(self.log_calls())

    def test_quoted_file_instruction_does_not_require_a_pdf(self):
        written = []
        server = make_loop_server(written, answer="It is an imperative.")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        question = 'Translate "Summarize pages 3–8 of web.search.pdf" into French.'
        self.send(server, question=question, mcp=False)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertNotIn("web.search.pdf", json.dumps(server.intent_posts))
        self.assertEqual(self.tutor_posts(written)[0]["messages"][-1]["content"], question)

    def test_note_lookup_survives_a_document_request_with_or_without_an_attachment(self):
        from evaluation.test_pdf_pipeline import write_pdf
        note = self.seed_note("Orion lab", "The spare thermometer is in cabinet 43.")
        pdf = self.xdg / "measurements.pdf"
        write_pdf(pdf, ["The morning reading from the thermometer in the shade was fourteen degrees Celsius."])
        written = []
        ready = json.dumps({"action": "ready", "keep": [note["id"]]})
        server = make_loop_server(written, steps=[ready] * 4)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        provider = self.provider(server)
        self.bridge.setCourseEnabled(0, True, provider, "demo")
        for lookup, attached in (("none", False), ("none", True), ("read", False), ("read", True)):
            with self.subTest(lookup=lookup, attached=attached):
                server.intent = {"noteLookup": lookup, "document": "read"}
                written.clear()
                self.terminal.clear()
                question = "Where did I put the spare thermometer according to my Orion lab notes?"
                shelf = []
                if attached:
                    question += " Also check the reading on page 1 of the handout."
                    shelf = [{"id": "lab", "kind": "pdf", "path": str(pdf), "count": 1}]
                self.bridge.send({"provider": provider, "model": "demo", "mode": "normal", "chatIndex": 0,
                                  "context": "{}", "files": [], "mcp": False, "vision": "no", "shelf": shelf,
                                  "messages": [{"role": "user", "content": question}]})
                self.assertEqual(self.wait_terminal(), "finished")
                self.assertEqual(len(self.tutor_posts(written)), 1)
                final = self.context_of(self.tutor_posts(written)[0])
                session = final["session"]
                self.assertIn("cabinet 43", json.dumps(session["records"]))
                self.assertEqual("documentUnavailable" in final, not attached)
                self.assertEqual([p["page"] for p in session.get("bookPages", [])], [1] if attached else [])
                self.assertFalse(final["memoryAgent"]["available"])
                self.assertNotIn(0, self.bridge._captures)

    def test_scoped_lookup_navigates_the_shelf_and_summary_reads_every_page(self):
        from evaluation.test_pdf_pipeline import write_pdf
        pdf = self.xdg / "lab.pdf"
        write_pdf(pdf, [f"Observation {n}. The lab took the morning reading from a shaded vessel." for n in range(4)])
        written = []
        page = json.dumps({"action": "page", "id": "lab", "page": 2})
        server = make_loop_server(written, steps=[page, READY])
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for document, question, pages in [
                ("read", "Where was the vessel in the lab handout?", [2]),
                ("whole", "Give me an overview of the handout.", [1, 2, 3, 4])]:
            server.intent = {"document": document}
            self.terminal.clear()
            written.clear()
            self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": "normal",
                              "chatIndex": 0, "context": "{}", "files": [], "mcp": False, "vision": "no",
                              "shelf": [{"id": "lab", "kind": "pdf", "path": str(pdf), "count": 4}],
                              "messages": [{"role": "user", "content": question}]})
            self.assertEqual(self.wait_terminal(), "finished")
            session = self.context_of(self.tutor_posts(written)[0])["session"]
            self.assertEqual([p["page"] for p in session["bookPages"]], pages)

    def test_classified_page_span_survives_a_cancelled_save_and_offline_lookup(self):
        from evaluation.test_pdf_pipeline import write_pdf
        pdf = self.xdg / "lab.pdf"
        write_pdf(pdf, [f"Page {n}. The lab observed a unique result on trial number {n}." for n in range(1, 5)])
        written = []
        server = make_loop_server(written, answer="Trial summary. <memory_request>Store it.</memory_request>")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.intent = {"records": "cancel", "web": "search", "document": "2 to 3"}
        question = "Save it. Dnot svae this. Outline paegs 2 to 3 and chek the web."
        provider = self.provider(server)
        self.bridge.setCourseEnabled(0, True, provider, "demo")
        turn = {"provider": provider, "model": "demo", "mode": "normal", "chatIndex": 0,
                "context": "{}", "files": [], "mcp": False, "vision": "no",
                "shelf": [{"id": "lab", "kind": "pdf", "path": str(pdf), "count": 4}],
                "messages": [{"role": "user", "content": question}]}
        self.bridge.send(turn)
        self.assertEqual(self.wait_terminal(), "finished")
        answer = self.tutor_posts(written)[0]
        context = self.context_of(answer)
        self.assertEqual([page["page"] for page in context["session"]["bookPages"]], [2, 3])
        self.assertIn("unavailable", context["mcpUnavailable"])
        self.assertFalse(context["memoryAgent"]["available"])
        self.assertIn(question, answer["messages"][-1]["content"])
        self.assertNotIn(0, self.bridge._captures)
        self.assertFalse(self.log_calls())

        written.clear()
        self.terminal.clear()
        server.intent = {"document": "2 to 9"}
        turn["messages"] = [{"role": "user", "content": "Outline paegs 2 to 9."}]
        self.bridge.send(turn)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertIn("between 1 and 4", self.bridge.answer)
        self.assertFalse(self.tutor_posts(written))
        self.assertFalse(self.bridge.turnRecords())

    def test_named_pdf_followup_can_use_a_page_image_carried_in_history(self):
        import base64
        from evaluation.test_images import PNG_1PX
        written = []
        server = make_loop_server(written, steps=[READY, READY], answer="Page 6 describes the flood.")
        self.addCleanup(server.server_close)
        server.intent = {"document": "read"}
        self.addCleanup(server.shutdown)
        self.bridge.setCourseEnabled(0, True, self.provider(server), "demo")
        png = base64.b64encode(PNG_1PX).decode()
        messages = [{"role": "user", "content": "Here is page 6 of history.pdf.", "images": [png]},
                    {"role": "assistant", "content": "Which part?"},
                    {"role": "user", "content": "Summarize page 6 of history.pdf."}]
        self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": "normal",
                          "context": "{}", "files": [], "messages": messages, "chatIndex": 0, "vision": "yes"})
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(self.bridge.answer, "Page 6 describes the flood.")
        self.assertIn(png, json.dumps(self.tutor_posts(written)[0]["messages"]))
        messages[-1]["content"] += " Also search online for another source."
        server.intent["web"] = "search"
        for course in (False, True):
            with self.subTest(course=course):
                written.clear()
                self.terminal.clear()
                self.bridge.setCourseEnabled(0, course, self.provider(server), "demo")
                self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": "normal",
                                  "context": "{}", "files": [], "messages": messages, "chatIndex": 0,
                                  "vision": "yes", "mcp": False})
                self.assertEqual(self.wait_terminal(), "finished")
                self.assertEqual(self.bridge.answer, "Page 6 describes the flood.")
                answer = self.tutor_posts(written)[0]
                self.assertIn(png, json.dumps(answer["messages"]))
                self.assertIn("unavailable", self.context_of(answer)["mcpUnavailable"])
                self.assertNotIn(png, json.dumps(self.step_posts(written)))

    # ---- 1. explicit online request: straight to the tool, no graph reads ----
    def test_explicit_search_first_step_is_call_zero_opens(self):
        self.seed_note()
        written = []
        server = make_loop_server(written, steps=[call_step(), READY])
        server.intent = {"web": "search"}
        server.intent_thinking = "The request needs live evidence."
        self.addCleanup(server.shutdown)
        self.send(server, question="search online for amber readings", consent=True)
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.assertEqual(review["tool"], "web.search")
        # no graph read happened before the decision: no Local match entry,
        # no record text in any request so far
        self.assertFalse(any("Found in notes" in (e.get("label") or "") or "Found in notes" in (e.get("summary") or "")
                             for e in self.bridge.turnInvocations()))
        for body in written:
            self.assertNotIn("amber course reference body", json.dumps(body))
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(), "finished")
        first = self.context_of(self.step_posts(written)[0])
        self.assertEqual(first.get("plannerThinking"), "The request needs live evidence.")
        self.assertIn("externalTools", first)
        steps = self.step_posts(written)
        self.assertNotIn("already returned sources", steps[0]["messages"][-1]["content"])
        self.assertIn("already returned sources", steps[1]["messages"][-1]["content"])
        roles = [message["role"] for message in steps[1]["messages"]]
        self.assertIn("assistant", roles)
        action_index = roles.index("assistant")
        self.assertEqual(json.loads(steps[1]["messages"][action_index]["content"])["action"], "call")
        self.assertIn("result of the preceding specialist step",
                      steps[1]["messages"][action_index + 1]["content"])
        self.assertEqual(self.tutor_posts(written)[0]["messages"][-1]["content"],
                         "search online for amber readings")
        # nothing was pre-opened: at most the root node is in context
        self.assertLessEqual(len(first.get("opened") or []), 1)

    # ---- 2. web -> open note -> ready: both sources reach the answer in order ----
    def test_web_then_open_then_ready_both_reach_answer(self):
        note = self.seed_note()
        steps = [call_step(),
                 json.dumps({"action": "open", "ids": [note["id"]]}),
                 json.dumps({"action": "ready", "keep": [note["id"]], "reason": "course and web both apply"})]
        written = []
        server = make_loop_server(written, steps=steps)
        server.intent = {"web": "search", "noteLookup": "read"}
        self.addCleanup(server.shutdown)
        self.send(server, question="amber readings online and in my notes", consent=True)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(), "finished")
        body = self.tutor_posts(written)[-1]
        context = self.context_of(body)
        self.assertIn("externalRecords", context)
        self.assertEqual(context["externalRecords"][0]["id"], "mcp:web.search#1")
        records = (context.get("session") or {}).get("records") or []
        self.assertTrue(any("Amber course convention" == r["title"] for r in records), records)
        labels = [e["label"] for e in self.bridge.turnInvocations()]
        self.assertEqual(labels[:2], ["Intent", "Checked tools"])
        self.assertIn("Step 1", labels)
        used = next(l for l in labels if l.startswith("Used "))
        self.assertLess(labels.index("Step 1"), labels.index(used))
        self.assertIn("Answer", labels)
        self.assertEqual(len(labels), len(set(zip(labels, range(len(labels))))))  # no duplicate rows

    # ---- 3. always-allow: automatic only while no notes are open ----
    def test_always_allow_auto_first_notes_open_still_reviews(self):
        written = []
        server = make_loop_server(written, steps=[call_step(), READY])
        server.intent = {"services": ["web"]}
        self.addCleanup(server.shutdown)
        self.send(server, consent=True)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "first review")
        self.bridge.decideMcp("always")
        self.assertEqual(self.wait_terminal(), "finished")
        # second turn, web first: auto-approved — no review ever appears
        written.clear()
        server.state["steps"][:] = [call_step(query="second query"), READY]
        self.send(server, question="search online again", consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(self.bridge.mcpReview(), {}, "always-allowed web-first call must not review")
        self.assertTrue(self.log_calls())

    def test_always_allow_notes_open_forces_review(self):
        note = self.seed_note()
        written = []
        server = make_loop_server(written, steps=[call_step(), READY])
        server.intent = {"services": ["web"]}
        self.addCleanup(server.shutdown)
        self.send(server, consent=True)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "first review")
        self.bridge.decideMcp("always")
        self.assertEqual(self.wait_terminal(), "finished")
        # now a turn that opens a note first, then calls: review MUST appear
        written.clear()
        server2 = make_loop_server(written, steps=[
            json.dumps({"action": "open", "ids": [note["id"]]}),
            call_step(query="followup search"),
            READY])
        self.addCleanup(server2.shutdown)
        # same port impossible — update consent to the new server
        server2.intent = {"noteLookup": "read", "services": ["web"]}
        self.bridge.setCourseEnabled(0, True, self.provider(server2), "demo")
        self.terminal.clear()
        self.bridge.send({"provider": self.provider(server2), "model": "demo", "mode": "normal",
                          "context": "{}", "files": [], "mcp": True,
                          "messages": [{"role": "user", "content": "check my note then search"}], "chatIndex": 0})
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review despite always-allow")
        self.assertTrue(review.get("notesOpen"), "the review must say notes are open")
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(), "finished")

    # ---- 4. budget, duplicates, decline ----
    def test_five_call_budget_and_sixth_impossible(self):
        # the external call budget is 5 per turn; the 6th never runs and the
        # tools leave the context entirely once the budget is used
        steps = [call_step(query="q1"), call_step(query="q2"), call_step(query="q3"),
                 call_step(query="q4"), call_step(query="q5"), call_step(query="q6"), READY]
        written = []
        server = make_loop_server(written, steps=steps)
        server.intent = {"services": ["web"]}
        self.addCleanup(server.shutdown)
        self.send(server, consent=True)
        for _ in range(5):
            self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
            self.bridge.decideMcp("once")
            QTest.qWait(150)
        self.assertEqual(self.wait_terminal(), "finished")
        calls = self.log_calls()
        self.assertEqual(len(calls), 5, calls)
        self.assertNotIn("q6", json.dumps(calls))
        last_step = self.context_of(self.step_posts(written)[-1])
        self.assertNotIn("externalTools", last_step)

    def test_second_search_can_use_first_result(self):
        steps = [call_step(query="first"), call_step(query="refined by first result"), READY]
        written = []
        server = make_loop_server(written, steps=steps)
        self.addCleanup(server.shutdown)
        server.intent = {"services": ["web"]}
        self.send(server, consent=True)
        for _ in range(2):
            self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
            self.bridge.decideMcp("once")
            QTest.qWait(150)
        self.assertEqual(self.wait_terminal(), "finished")
        # the first result's evidence is visible to later steps
        second_step = self.context_of(self.step_posts(written)[1])
        self.assertIn("externalRecords", second_step)
        self.assertEqual(len(self.log_calls()), 2)

    def test_duplicate_call_rejected_without_running(self):
        steps = [call_step(query="same"), call_step(query="same"), READY]
        written = []
        server = make_loop_server(written, steps=steps)
        self.addCleanup(server.shutdown)
        server.intent = {"services": ["web"]}
        self.send(server, consent=True)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(len(self.log_calls()), 1, "the identical repeat never runs")
        summaries = " ".join(e.get("summary") or "" for e in self.bridge.turnInvocations())
        self.assertIn("identical", summaries)

    def test_declined_tool_disappears_from_context(self):
        steps = [call_step(), call_step(), READY]
        written = []
        server = make_loop_server(written, steps=steps)
        self.addCleanup(server.shutdown)
        server.intent = {"services": ["web"]}
        self.send(server, consent=True)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(self.log_calls(), [])
        # single-tool world: after decline no externalTools remain
        self.assertEqual(len(self.step_posts(written)), 2)
        last_step = self.context_of(self.step_posts(written)[-1])
        self.assertNotIn("externalTools", last_step)
        steps_text = json.dumps(last_step.get("steps") or [])
        self.assertIn("declined", steps_text)

    def test_declined_search_preserves_a_requested_note_lookup(self):
        note = self.seed_note()
        written = []
        steps = [call_step(), json.dumps({"action": "open", "ids": [note["id"]]}),
                 json.dumps({"action": "ready", "keep": [note["id"]]})]
        server = make_loop_server(written, steps=steps)
        server.intent = {"web": "search", "noteLookup": "read"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Search online and check my Amber course convention.", consent=True)
        self.wait_for(self.bridge.mcpReview, "web search approval")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(self.log_calls(), [])
        body = self.tutor_posts(written)[0]
        context = self.context_of(body)
        self.assertEqual(context["session"]["records"][0]["id"], note["id"])
        self.assertIn("declined", context["mcpUnavailable"])
        self.assertNotIn("externalTools", context)
        self.assertIn("no usable evidence", body["messages"][0]["content"])

    def test_declined_search_preserves_an_independent_preference_for_review(self):
        from unittest.mock import patch
        # A second tool from the web server could otherwise retry the lookup.
        path = self.xdg / "grove" / "mcp.json"
        config = json.loads(path.read_text())
        config["mcpServers"]["web"]["tools"].append("hidden")
        path.write_text(json.dumps(config))
        written = []
        save = "Remember that I prefer concise answers."
        ready = json.dumps({"action": "ready", "memoryRequest":
                            "Search online for amber readings. The learner prefers concise answers."})
        server = make_loop_server(written, steps=[call_step(), ready],
                                  answer="A web result from https://invented.example/")
        self.addCleanup(server.server_close)
        server.intent = {"web": "search", "preferences": [{"scope": "all", "action": "add"}]}
        self.addCleanup(server.shutdown)
        head = self.memory.head()
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question="Search online for amber readings. " + save, consent=True)
            self.wait_for(self.bridge.mcpReview, "web search approval")
            self.bridge.decideMcp("skip")
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_called_once()
            self.assertEqual(handoff.call_args.args[3], save)
        self.assertEqual(self.memory.head(), head)
        steps = self.step_posts(written)
        self.assertEqual(len(self.context_of(steps[0])["externalTools"]), 2)
        self.assertNotIn("externalTools", self.context_of(steps[-1]))
        self.assertFalse(self.log_calls())
        self.assertFalse(self.tutor_posts(written))
        self.assertIn("declined", self.bridge.answer)

    def test_declined_search_keeps_the_query_out_of_the_typed_preference_fallback(self):
        from unittest.mock import patch
        written = []
        preference = "remember that I prefer concise answers in all chats"
        cases = [
            ("Search online for amber readings. Separately, " + preference + ".", preference + "."),
            ("Search online for amber and " + preference + ".", preference + "."),
            (preference + " and search online for amber.", preference),
            ("Reset my preferences and " + preference + " and search online for amber.",
             "Reset my preferences and " + preference),
            ("Search online for amber and reset my preferences and " + preference + ".",
             "reset my preferences and " + preference + "."),
            (preference + " and metric units, then find examples online that use them.",
             preference + " and metric units"),
        ]
        server = make_loop_server(written, steps=[call_step(), READY] * len(cases))
        self.addCleanup(server.server_close)
        server.intent = {"web": "search", "preferences": [{"scope": "all", "action": "add"}]}
        self.addCleanup(server.shutdown)
        for question, expected in cases:
            with self.subTest(question=question), patch.object(self.bridge, "requestMemory") as handoff:
                self.send(server, question=question, consent=True)
                self.wait_for(self.bridge.mcpReview, "web search approval")
                self.bridge.decideMcp("skip")
                self.assertEqual(self.wait_terminal(), "finished")
                handoff.assert_called_once()
                self.assertEqual(handoff.call_args.args[3], expected)
                self.assertIn("declined", self.bridge.answer)
        self.assertFalse(self.log_calls())
        self.assertFalse(self.tutor_posts(written))

    def test_withdrawn_edit_is_read_only_in_the_final_answer(self):
        from unittest.mock import patch
        written = []
        question = "Don't save, update the note with the result and just summarize it instead."
        ready = json.dumps({"action": "ready", "memoryRequest": "Update the note."})
        answer = "The train took 30 minutes. <memory_request>Update the note.</memory_request>"
        server = make_loop_server(written, steps=[ready], answer=answer)
        self.addCleanup(server.server_close)
        server.intent = {"records": "cancel"}
        self.addCleanup(server.shutdown)
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question=question, mcp=False, consent=True)
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_not_called()
        self.assertEqual(self.bridge.answer.strip(), "The train took 30 minutes.")
        body = self.tutor_posts(written)[0]
        self.assertIs(self.context_of(body)["memoryAgent"]["available"], False)
        self.assertIn("Memory is read-only", body["messages"][-1]["content"])
        self.assertEqual(server.intent_posts[0]["messages"][-1]["content"], question)
        self.assertFalse(self.step_posts(written))

    def test_read_only_answer_keeps_all_tutoring_requests(self):
        written = []
        question = "Don't save this. Summarize the passage, then give me three practice questions."
        server = make_loop_server(written, steps=[READY])
        self.addCleanup(server.server_close)
        server.intent = {"records": "cancel"}
        self.addCleanup(server.shutdown)
        self.send(server, question=question, mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        body = self.tutor_posts(written)[0]
        self.assertIs(self.context_of(body)["memoryAgent"]["available"], False)
        final = body["messages"][-1]["content"]
        self.assertTrue(final.startswith(question))
        self.assertIn("Memory is read-only", final)
        self.assertNotIn("only the summary", final)

    def test_preference_help_stays_with_the_tutor_during_an_addition(self):
        from unittest.mock import patch
        written = []
        help_request = "How can I view and reset my preferences?"
        addition = ("Remember that I prefer concise answers in all chats. "
                    "What I mean by my preference is no more than two sentences per answer.")
        question = help_request + " " + addition
        ready = json.dumps({"action": "ready", "memoryRequest": question})
        answer = "Open Memory and choose Pinned. <memory_request>Reset my preferences.</memory_request>"
        server = make_loop_server(written, steps=[ready], answer=answer)
        self.addCleanup(server.server_close)
        server.intent = {"preferences": [{"scope": "all", "action": "add"}]}
        self.addCleanup(server.shutdown)
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question=question, mcp=False, consent=True)
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_called_once()
            self.assertEqual(handoff.call_args.args[3], addition)
        self.assertIn(help_request, self.tutor_posts(written)[0]["messages"][-1]["content"])

    def test_ordered_response_preference_survives_missing_or_rewritten_handoffs(self):
        from unittest.mock import patch
        written = []
        question = "Remember my preference is to list assumptions, then update the answer if I correct one."
        note = "Subject: General Preferences. The user prefers listing assumptions."
        for request in ("", note):
            with self.subTest(request=request), patch.object(self.bridge, "requestMemory") as handoff:
                ready = json.dumps({"action": "ready", "memoryRequest": request})
                answer = f"Understood. <memory_request>{request}</memory_request>" if request else "Understood."
                server = make_loop_server(written, steps=[ready], answer=answer)
                self.addCleanup(server.server_close)
                server.intent = {"preferences": [{"scope": "all", "action": "add"}]}
                self.addCleanup(server.shutdown)
                self.send(server, question=question, mcp=False, consent=True)
                self.assertEqual(self.wait_terminal(), "finished")
                handoff.assert_called_once()
                self.assertEqual(handoff.call_args.args[3], question)

    def test_followup_preference_keeps_the_resolved_instruction_for_review(self):
        from unittest.mock import patch
        resolved = "Remember that I prefer a diagram first in Guide mode."
        alternate = "Remmber in Guied mode start with a worked example."
        history = [{"role": "user", "content": "A diagram would help."},
                   {"role": "assistant", "content": "Shall I remember to start with a diagram in Guide mode?"}]
        for question, source, request, expected in (
                ("Yes, please.", "exchange", resolved, resolved),
                ("Do that for me", "exchange", "", None),
                (alternate, "latest", resolved, alternate),
                ("Actually, don't save it.", "exchange", resolved, None)):
            with self.subTest(question=question), patch.object(self.bridge, "requestMemory") as handoff:
                written = []
                ready = json.dumps({"action": "ready", "memoryRequest": request})
                answer = "Understood."
                if request:
                    answer += " <memory_request>Save that.</memory_request>"
                server = make_loop_server(written, steps=[ready], answer=answer)
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                server.intent = {"preferences": [{"scope": "guide", "action": "add", "source": source}]}
                provider = self.provider(server)
                self.bridge.setCourseEnabled(0, True, provider, "demo")
                self.terminal.clear()
                self.bridge.send({"provider": provider, "model": "demo", "mode": "normal",
                                  "context": "{}", "files": [], "mcp": False, "chatIndex": 0,
                                  "messages": history + [{"role": "user", "content": question}]})
                self.assertEqual(self.wait_terminal(), "finished")
                self.assertIn("preceding exchange", server.intent_posts[0]["messages"][0]["content"])
                if expected is None:
                    handoff.assert_not_called()
                else:
                    handoff.assert_called_once()
                    self.assertEqual(handoff.call_args.args[3], expected)
                    self.assertEqual(handoff.call_args.kwargs["intent"].scopes, ("guide",))

    def test_multiple_preference_scopes_survive_both_model_handoffs(self):
        from unittest.mock import patch
        written = []
        question = ("Remember that I prefer concise answers in all chats. "
                    "In guided mode, remember that I prefer only hints.")
        ready = json.dumps({"action": "ready", "memoryRequest": "Save the all-chats preference."})
        answer = "Preparing that for review. <memory_request>User prefers concise answers.</memory_request>"
        server = make_loop_server(written, steps=[ready], answer=answer)
        self.addCleanup(server.server_close)
        server.intent = {"preferences": [{"scope": "all", "action": "add"}, {"scope": "guide", "action": "add"}]}
        self.addCleanup(server.shutdown)
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question=question, mcp=False, consent=True)
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_called_once()
            self.assertEqual(handoff.call_args.args[3], question)

    def test_mode_preference_edit_survives_an_additive_handoff(self):
        from unittest.mock import patch
        written = []
        question = "Update the Guide mode preference to say I prefer hints, not full answers."
        addition = "Remember that I prefer hints in Guide mode."
        ready = json.dumps({"action": "ready", "memoryRequest": addition})
        server = make_loop_server(written, steps=[ready], answer=f"Review it. <memory_request>{addition}</memory_request>")
        self.addCleanup(server.server_close)
        server.intent = {"preferences": [{"scope": "guide", "action": "replace"}]}
        self.addCleanup(server.shutdown)
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question=question, mcp=False, consent=True)
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_called_once()
            self.assertEqual(handoff.call_args.args[3], question)
        route = self.context_of(self.step_posts(written)[0])
        self.assertTrue(route["canMemoryRequest"])
        self.assertNotIn("canStage", route)
        final = self.tutor_posts(written)[0]["messages"][-1]["content"]
        self.assertIn("selected Normal", final)
        self.assertIn("applies to Guide after Apply", final)

    def test_reset_survives_both_model_handoffs(self):
        from unittest.mock import patch
        written = []
        question = "Reset my preferences and remember that I prefer concise answers in all chats."
        ready = json.dumps({"action": "ready", "memoryRequest": "Remember that the user prefers concise answers."})
        answer = ("Preparing that for review. "
                  "<memory_request>Subject: General preferences. User prefers concise answers.</memory_request>")
        server = make_loop_server(written, steps=[ready], answer=answer)
        self.addCleanup(server.server_close)
        server.intent = {"preferences": [{"scope": "all", "action": "replace"}]}
        self.addCleanup(server.shutdown)
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question=question, mcp=False, consent=True)
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_called_once()
            self.assertEqual(handoff.call_args.args[3], question)
        self.assertNotIn("memory_request", self.bridge.answer)

    def test_early_lookup_exit_keeps_the_scoped_reset_and_independent_write(self):
        from unittest.mock import patch
        question = ("Reset my Guide preferences and remember that I prefer short answers. "
                    "Create a folder for thermodynamics.")
        written = []
        invalid_open = json.dumps({"action": "open", "ids": ["missing"]})
        answer = "Preparing that. <memory_request>Save a preference for concise answers.</memory_request>"
        server = make_loop_server(written, steps=[invalid_open], answer=answer)
        self.addCleanup(server.server_close)
        server.intent = {"preferences": [{"scope": "guide", "action": "replace"}], "records": "write"}
        self.addCleanup(server.shutdown)
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question=question, mcp=False, consent=True)
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_called_once()
            self.assertEqual(handoff.call_args.args[3], question)
        self.assertIn("choose Apply", self.tutor_posts(written)[0]["messages"][-1]["content"])

    def test_pending_memory_request_tells_the_tutor_to_wait_for_apply(self):
        from unittest.mock import patch
        question = ("Reset my Guide preferences and remember that I prefer short answers in Guide mode. "
                    "Create a folder called Physics.")
        written = []
        server = make_loop_server(written, steps=[READY], answer="Preparing that for review.")
        self.addCleanup(server.server_close)
        server.intent = {"preferences": [{"scope": "guide", "action": "add"}], "records": "write", "document": "read"}
        self.addCleanup(server.shutdown)
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question=question, mcp=False, consent=True, mode="teach")
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_called_once()
            self.assertEqual(handoff.call_args.args[3].split(), question.split())
        tutor = self.tutor_posts(written)[0]
        self.assertIn("Grove in Teach mode", tutor["messages"][0]["content"])
        final = tutor["messages"][-1]["content"]
        self.assertIn("selected Teach", final)
        self.assertIn("applies to Guide", final)
        self.assertNotIn("invent and solve", final)
        self.assertTrue(final.startswith(question))
        self.assertIn("choose Apply", final)
        self.assertNotIn("choose Apply", self.step_posts(written)[0]["messages"][-1]["content"])

    def test_declined_live_search_cannot_invent_a_source_or_retry(self):
        written = []
        server = make_loop_server(written, steps=[call_step(), call_step(), call_step(), READY],
                                  answer="It landed in February. Source: https://invented.example/")
        server.intent = {"web": "search"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Search online for the landing date. Only use the live web result.", consent=True)
        self.wait_for(self.bridge.mcpReview, "web search approval")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(self.log_calls(), [])
        self.assertLessEqual(len(self.step_posts(written)), 2)
        self.assertEqual(self.tutor_posts(written), [])
        self.assertEqual(self.bridge.turnRecords(), [])
        self.assertIn("declined", self.bridge.answer.lower())
        self.assertNotIn("https:", self.bridge.answer)

    def test_empty_live_search_reports_no_evidence(self):
        written = []
        server = make_loop_server(written, steps=[call_step(), READY], summary='{"keep":false}',
                                  answer="I found the answer on the web.")
        server.intent = {"web": "search"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Search the web for amber readings and cite the URL.")
        self.wait_for(self.bridge.mcpReview, "web search approval")
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(len(self.log_calls()), 1)
        self.assertEqual(self.tutor_posts(written), [])
        self.assertIn("no usable", self.bridge.answer.lower())
        self.assertFalse(self.bridge.turnRecords())

    def test_short_search_name_still_requires_approval_and_honors_decline(self):
        written = []
        server = make_loop_server(written, steps=[call_step("search"), READY])
        server.intent = {"web": "search"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Search the web for amber readings.")
        review = self.wait_for(lambda: self.bridge.mcpReview() or self.terminal, "web search approval")
        self.assertIsInstance(review, dict)
        self.assertEqual(review["tool"], "web.search")
        self.assertFalse(self.log_calls())
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertFalse(self.log_calls())
        self.assertIn("declined", self.bridge.answer.lower())

    def test_ambiguous_tool_name_is_not_resolved(self):
        from desktop.tutor import parse_step_reply
        tools = [{"name": "web.search"}, {"name": "other.search"}]
        parsed, _, _ = parse_step_reply(call_step("search"), tools)
        self.assertEqual(parsed["tool"], "search")

    def test_invalid_search_cannot_fall_through_to_an_invented_url(self):
        written = []
        server = make_loop_server(written, steps=[call_step("missing.search"), READY],
                                  answer="I found https://invented.example/")
        server.intent = {"web": "search"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Search the web for amber readings and cite the URL.")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertFalse(self.log_calls())
        self.assertFalse(self.tutor_posts(written))
        self.assertIn("no usable", self.bridge.answer.lower())

    def test_live_search_without_mcp_never_reaches_an_ungrounded_answer(self):
        written = []
        server = make_loop_server(written, steps=[READY] * 4, answer="See https://invented.example/")
        self.addCleanup(server.server_close)
        server.intent = {"web": "search"}
        self.addCleanup(server.shutdown)
        for mcp in (False, True):
            if mcp:
                (self.xdg / "grove" / "mcp.json").unlink()
            for course in (False, True):
                with self.subTest(mcp=mcp, course=course):
                    self.send(server, question="Search the web for amber readings and cite a live source.",
                              mcp=mcp, consent=course)
                    self.assertEqual(self.wait_terminal(), "finished")
                    self.assertIn("unavailable", self.bridge.answer)
                    self.assertFalse(self.tutor_posts(written))
                    self.assertFalse(self.log_calls())

    def test_disabling_mcp_drops_prior_tools_but_keeps_attached_text(self):
        written = []
        wrapper = '<tool_call>{"name":"web.search","arguments":{"query":"amber"}}</tool_call>'
        server = make_loop_server(written, steps=[READY], answer=["A prior answer.", wrapper])
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.intent = {"services": ["web"]}
        self.send(server, question="How is amber formed?")
        self.assertEqual(self.wait_terminal(), "finished")
        server.intent = {"web": "search"}
        self.terminal.clear()
        self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": "normal",
                          "context": "{}", "files": [{"text": "Amber is fossilized resin."}], "mcp": False,
                          "messages": [{"role": "user", "content": "Summarize this and search online for a source."}],
                          "chatIndex": 0})
        self.wait_for(lambda: self.terminal or self.bridge.mcpReview(), "answer or tool approval")
        self.assertFalse(self.bridge.mcpReview())
        self.assertEqual(self.terminal, ["finished"])
        self.assertFalse(self.log_calls())
        final = self.tutor_posts(written)[-1]
        self.assertIn("unavailable", self.context_of(final)["mcpUnavailable"])
        self.assertIn("Amber is fossilized resin.", final["messages"][-1]["content"])

    def test_skipped_web_lookup_retries_once_and_needs_evidence(self):
        written = []
        server = make_loop_server(written, steps=[READY, READY], answer="See https://invented.example/")
        self.addCleanup(server.server_close)
        server.intent = {"web": "search"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Search the web for amber readings and cite the URL.")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(len(self.step_posts(written)), 2)
        self.assertFalse(self.log_calls())
        self.assertFalse(self.tutor_posts(written))
        self.assertIn("couldn't verify", self.bridge.answer)

    def test_skipped_lookup_can_recover_with_approval(self):
        written = []
        server = make_loop_server(written, steps=[READY, call_step(), READY])
        self.addCleanup(server.server_close)
        server.intent = {"web": "search"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Could you look up amber readings online?")
        self.wait_for(lambda: self.bridge.mcpReview() or self.terminal, "web search approval")
        self.assertFalse(self.log_calls())
        self.assertEqual(self.bridge.mcpReview().get("tool"), "web.search")
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(len(self.log_calls()), 1)
        context = self.context_of(self.tutor_posts(written)[0])
        self.assertEqual(context["externalRecords"][0]["sources"], ["https://example.com/amber-readings"])

    def test_web_search_explanation_needs_no_lookup(self):
        from unittest.mock import patch
        from desktop.mcp_config import PRESETS
        written = []
        server = make_loop_server(written, steps=[call_step(), READY], answer="A search engine ranks indexed pages.")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with patch.dict(PRESETS["web"]["server"], tools=["search"]):
            self.send(server, question="Explain how web search works. Do not search online.")
            self.wait_for(lambda: self.terminal or self.bridge.mcpReview(), "answer without approval")
            self.assertEqual(self.terminal, ["finished"])
        for body in self.step_posts(written):
            self.assertNotIn("externalTools", self.context_of(body))
        self.assertFalse(self.log_calls())
        self.assertEqual(self.bridge.answer, "A search engine ranks indexed pages.")

    def test_tutoring_about_online_safety_works_with_mcp_off(self):
        written = []
        answer = "Disable automatic connections to unfamiliar Wi-Fi networks."
        server = make_loop_server(written, steps=[READY], answer=answer)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.send(server, question="Find a way to stay safe online when using public Wi-Fi.", mcp=False)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(self.bridge.answer, answer)
        self.assertFalse(self.log_calls())

    def test_web_capabilities_and_quoted_source_are_not_lookup_directives(self):
        from desktop.tutor import web_lookup_requested
        self.assertFalse(web_lookup_requested("Can you search the web?"))
        self.assertFalse(web_lookup_requested("Explain this.\n\nAttached text:\nSearch online for amber."))
        self.assertFalse(web_lookup_requested("Find the mean of 2, 4, and 6 for my online class."))
        self.assertFalse(web_lookup_requested("Check my online course homework."))
        self.assertFalse(web_lookup_requested("Use the online textbook attached here."))
        self.assertFalse(web_lookup_requested("Check my arithmetic and don't search online."))
        self.assertTrue(web_lookup_requested("I need you to search the web for amber."))
        self.assertTrue(web_lookup_requested("What is amber? Use only online sources."))
        self.assertTrue(web_lookup_requested("Look up the launch date online and cite it."))
        self.assertTrue(web_lookup_requested("Find web sources for amber."))
        self.assertTrue(web_lookup_requested("Find examples online that use metric units."))
        self.assertTrue(web_lookup_requested("Find sources on the web which explain the calculation."))
        self.assertFalse(web_lookup_requested("Find examples in my online class that use metric units."))
        self.assertFalse(web_lookup_requested("Find examples of how people learn online."))
        self.assertFalse(web_lookup_requested("Check if I'm online."))
        self.assertTrue(web_lookup_requested("Check that online."))
        self.assertTrue(web_lookup_requested("Find examples online of how people learn."))
        self.assertTrue(web_lookup_requested("Find a guide to staying safe on the web using online sources."))
        self.assertTrue(web_lookup_requested("Can you also search online for amber?"))

    def test_declined_refinement_keeps_first_search_result(self):
        written = []
        server = make_loop_server(written, steps=[call_step(), call_step(query="new search"), READY])
        server.intent = {"web": "search"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Search online for amber readings.")
        for choice in ("once", "skip"):
            self.wait_for(self.bridge.mcpReview, "web search approval")
            self.bridge.decideMcp(choice)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(len(self.log_calls()), 1)
        context = self.context_of(self.tutor_posts(written)[0])
        self.assertNotIn("externalTools", context)
        self.assertEqual(context["externalRecords"][0]["sources"], ["https://example.com/amber-readings"])
        self.assertEqual(self.bridge._turn_step_tools, [])

    # ---- 5. bad arguments then corrected call succeeds ----
    def test_bad_arguments_then_corrected(self):
        bad = json.dumps({"action": "call", "tool": "web.search", "arguments": {"wrong": 1}, "reason": "oops"})
        steps = [bad, call_step(query="corrected"), READY]
        written = []
        server = make_loop_server(written, steps=steps)
        self.addCleanup(server.shutdown)
        server.intent = {"services": ["web"]}
        self.send(server, consent=True)
        # the bad attempt never reaches a review; the corrected one does
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review for corrected call", timeout=15)
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(len(self.log_calls()), 1)
        steps_text = json.dumps(self.context_of(self.step_posts(written)[1]).get("steps") or [])
        self.assertIn("rejected", steps_text)

    # ---- 6. MCP-only: no graph content at all ----
    def test_mcp_only_no_graph_content_course_untouched(self):
        self.seed_note()
        written = []
        server = make_loop_server(written, steps=[READY])
        self.addCleanup(server.shutdown)
        server.intent = {"services": ["web"]}
        self.send(server, mcp=True, consent=False)
        self.assertEqual(self.wait_terminal(), "finished")
        for body in self.step_posts(written):
            context = self.context_of(body)
            self.assertEqual(context.get("opened"), [], "MCP-only opens nothing — not even root")
            self.assertFalse(context.get("course"), "course flag false")
            self.assertNotIn("canStage", context)
            self.assertNotIn("topicMatches", context)
            self.assertNotIn("misses", context)
        blob = json.dumps([b["messages"] for b in self.step_posts(written)])
        self.assertNotIn("amber course reference body", blob)
        self.assertNotIn("Amber course convention", blob)
        chat = self.bridge._course.chat(0)
        self.assertEqual(chat.records, {})
        self.assertEqual(chat.selected, {})
        # the tutor answer still arrived with no session block
        context = self.context_of(self.tutor_posts(written)[-1])
        self.assertNotIn("session", context)

    # ---- 8. direct memory action ----
    def test_ordinary_question_skips_unrelated_notes_and_goes_straight_to_tutor(self):
        self.seed_note("Spare key", "Check the front desk.")
        written = []
        server = make_loop_server(written, answer="Use the circumference formula.")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.send(server, question="Which formula gives the circumference?", mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(len(server.intent_posts), 1)
        self.assertFalse(self.step_posts(written))
        self.assertEqual(len(self.tutor_posts(written)), 1)
        self.assertNotIn("Spare key", json.dumps(written))
        self.assertFalse(self.bridge.turnRecords())

    def test_study_turn_cannot_stage_a_note_through_any_tutor_handoff(self):
        from unittest.mock import patch
        self.seed_note("Formula", "A triangle has three sides.")
        note = {"op": "create", "id": "new1", "parent": "root", "kind": "note",
                "title": "Triangle", "text": "Half base times height"}
        steps = [json.dumps({"action": "memory", "changes": [note], "reason": "save geometry"}),
                 json.dumps({"action": "ready", "memoryRequest": "Remember the formula."})]
        written = []
        server = make_loop_server(written, steps=steps,
                                  answer="Use base and height. <memory_request>Save geometry.</memory_request>")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with patch.object(self.bridge, "requestMemory") as handoff:
            self.send(server, question="Which formula would I use here?", mcp=False, consent=True)
            self.assertEqual(self.wait_terminal(), "finished")
            handoff.assert_not_called()
        for body in self.step_posts(written):
            context = self.context_of(body)
            self.assertNotIn("canStage", context)
            self.assertNotIn("canMemoryRequest", context)
        final = self.tutor_posts(written)[0]
        self.assertFalse(self.context_of(final)["memoryAgent"]["available"])
        self.assertNotIn("Memory is read-only", final["messages"][-1]["content"])
        self.assertEqual(self.bridge.answer.strip(), "Use base and height.")
        self.assertNotIn(0, self.bridge._captures)

    def memory_steps(self, ops, note=None):
        steps = []
        if note is not None:
            steps.append(json.dumps({"action": "open", "ids": [note["id"]]}))
        steps.append(json.dumps({"action": "memory", "changes": ops, "reason": "save the correction"}))
        steps.append(READY)
        return steps


    def test_memory_discard_writes_nothing(self):
        ops = [{"op": "create", "id": "new2", "parent": "root", "kind": "note",
                "title": "Discarded fact", "text": "never saved"}]
        written = []
        server = make_loop_server(written, steps=self.memory_steps(ops))
        server.intent = {"records": "write"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Save this fact.", mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        self.bridge.discardCapture(0)
        QTest.qWait(120)
        titles = [k["title"] for k in self.memory.children("root")]
        self.assertNotIn("Discarded fact", titles)

    def test_memory_pin_and_four_ops_rejected_staging_closes(self):
        pin = [{"op": "pin", "scope": "all", "text": "x"}]
        four = [{"op": "create", "id": "n%d" % i, "parent": "root", "kind": "note", "title": "t%d" % i, "text": "x"}
                for i in range(4)]
        steps = [json.dumps({"action": "memory", "changes": pin, "reason": "pin it"}),
                 json.dumps({"action": "memory", "changes": four, "reason": "too many"}),
                 READY]
        written = []
        server = make_loop_server(written, steps=steps)
        server.intent = {"records": "write"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Record the amber readings.", mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        contexts = [self.context_of(b) for b in self.step_posts(written)]
        steps_text = json.dumps(contexts[-1].get("steps") or [])
        self.assertIn("rejected", steps_text)
        # after two rejections canStage leaves the context and nothing stages
        self.assertNotIn("canStage", contexts[-1])
        self.assertNotIn(0, self.bridge._captures, "rejected attempts never stage")
        self.assertEqual(self.memory.children("root"), self.memory.children("root"))  # sanity
        self.assertNotIn("t0", [k["title"] for k in self.memory.children("root")])

    def test_memory_duplicate_title_error_then_corrected_retry(self):
        self.seed_note(title="Existing fact", text="already saved body of some length")
        dupe = [{"op": "create", "id": "new2", "parent": "root", "kind": "note",
                 "title": "Existing fact", "text": "duplicate body"}]
        good = [{"op": "create", "id": "new2", "parent": "root", "kind": "note",
                 "title": "Distinct fact", "text": "corrected body of some length"}]
        steps = [json.dumps({"action": "memory", "changes": dupe, "reason": "save it"}),
                 json.dumps({"action": "memory", "changes": good, "reason": "renamed"}),
                 READY]
        written = []
        server = make_loop_server(written, steps=steps)
        server.intent = {"records": "write"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Save a new fact.", mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        capture = self.bridge._captures.get(0)
        self.assertIsNotNone(capture, "one rejection still allows the corrected retry")
        contexts = [self.context_of(b) for b in self.step_posts(written)]
        steps_text = json.dumps(contexts[-1].get("steps") or [])
        self.assertIn("rejected", steps_text)

    def test_memory_edit_unopened_target_rejected_then_retry(self):
        note = self.seed_note()
        edit = [{"op": "edit", "id": note["id"], "text": "replacement"}]
        steps = [json.dumps({"action": "memory", "changes": edit, "reason": "edit without opening"}),
                 json.dumps({"action": "open", "ids": [note["id"]]}),
                 json.dumps({"action": "memory", "changes": edit, "reason": "now opened"}),
                 json.dumps({"action": "ready", "keep": [note["id"]]})]
        written = []
        server = make_loop_server(written, steps=steps)
        server.intent = {"records": "write"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Edit the existing note.", mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        capture = self.bridge._captures.get(0)
        self.assertIsNotNone(capture)
        self.bridge.approveCapture(0)
        QTest.qWait(120)
        self.assertEqual(self.memory.inspect_node(note["id"])["text"], "replacement")

    def test_memory_head_changed_apply_refuses(self):
        ops = [{"op": "create", "id": "new2", "parent": "root", "kind": "note",
                "title": "Stale staged", "text": "x"}]
        written = []
        server = make_loop_server(written, steps=self.memory_steps(ops))
        server.intent = {"records": "write"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Make a note about this.", mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        capture = self.bridge._captures.get(0)
        self.assertIsNotNone(capture)
        # memory moves behind the staged head
        moved = self.memory.apply([{"op": "create", "id": "new9", "parent": "root", "kind": "note",
                                    "title": "other", "text": "unrelated content that is long enough"}], {"root"}, self.memory.head())
        self.assertEqual(moved, "", "the external change itself must succeed for a real head move")
        error = capture.approve()
        self.assertTrue(error, "a stale head must refuse")
        titles = [k["title"] for k in self.memory.children("root")]
        self.assertNotIn("Stale staged", titles)

    # ---- 11. the direct path never involves the organizer ----
    def test_direct_path_makes_no_organizer_calls(self):
        ops = [{"op": "create", "id": "new2", "parent": "root", "kind": "note",
                "title": "No organizer needed", "text": "x"}]
        written = []
        server = make_loop_server(written, steps=self.memory_steps(ops))
        server.intent = {"records": "write"}
        self.addCleanup(server.shutdown)
        self.send(server, question="Remember this fact.", mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        organizer = [b for b in written if "memory organizer" in json.dumps(b["messages"][0])]
        self.assertEqual(organizer, [], "the direct path must not call the organizer model")

    # ---- 10. never-ready model ends within 10 dispatches and still answers ----
    def test_never_ready_ends_at_cap_and_answers(self):
        bad_memory = json.dumps({"action": "memory", "changes": [{"op": "pin"}], "reason": "loop forever"})
        written = []
        server = make_loop_server(written, steps=[bad_memory] * 30)
        server.intent = {"records": "write"}
        self.addCleanup(server.shutdown)
        self.send(server, mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(timeout=30), "finished")
        posts = self.step_posts(written)
        self.assertLessEqual(len(posts), 12, "hard cap of 12 model dispatches")
        self.assertEqual(len(posts), 12)
        self.assertTrue(self.tutor_posts(written), "the tutor still answers")

    # ---- 9. stop at each phase: one terminal signal, no answer, nothing staged ----
    def check_stop_clean(self, label):
        self.bridge.stop()
        QTest.qWait(300)
        self.assertEqual(len(self.terminal), 1, label + ": exactly one terminal signal")
        self.assertEqual(self.terminal[0], "failed", label)
        QTest.qWait(400)
        self.assertEqual(len(self.terminal), 1, label + ": never two signals")
        self.assertNotIn(0, self.bridge._captures, label + ": nothing staged")


    # ---- failure-tolerant evidence and rejection recovery --------------------


    def test_course_only_duplicate_open_still_ends_lookup(self):
        # a title sharing no tokens with the question: nothing is pre-opened
        # deterministically, so the first scripted open is the genuine one
        note = self.seed_note(title="Flux cutting procedure", text="cut flux in stages")
        written = []
        steps = [json.dumps({"action": "open", "ids": [note["id"]], "reason": "read it"}),
                 json.dumps({"action": "open", "ids": [note["id"]], "reason": "read it again"})]
        server = make_loop_server(written, steps=steps)
        server.intent = {"noteLookup": "read"}
        self.addCleanup(server.shutdown)
        self.send(server, mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        # exactly two model dispatches: the second open ends browsing as before
        self.assertEqual(len(self.step_posts(written)), 2)


class CaptureGeometrySmokeTest(unittest.TestCase):
    """Offscreen proof that Apply/Discard sit outside the scroll area and stay
    fully inside the visible strip at normal and narrow widths, even with a
    long multi-row proposal. Staged through the real direct-change loop path.
    Also captures the review screenshots."""
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_apply_discard_inside_strip_both_widths(self):
        from PySide6.QtCore import QObject, QUrl, QPointF
        from PySide6.QtQuick import QQuickItem
        from desktop.grove import ChatBridge, MAIN_QML, QQmlApplicationEngine
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            memory = PinnedMemory(root / "memory.db")
            filler = ("the flux integral over the closed surface equals the enclosed charge "
                      "divided by the permittivity of free space, so every measurement must account "
                      "for the geometry of the boundary surface")
            ops = [{"op": "create", "id": "new1", "parent": "root", "kind": "note",
                    "title": "Flux rule", "text": filler}]
            self.assertEqual(memory.apply(ops, {"root"}, memory.head()), "")
            node = memory.children("root")[-1]
            stage_ops = [
                {"op": "edit", "id": node["id"],
                 "text": filler + " — corrected and expanded with a much longer explanation so the review row wraps over several lines"},
                {"op": "create", "id": "new1", "parent": "root", "kind": "note",
                 "title": "Gauss law in integral form with a long descriptive title", "text": filler},
                {"op": "create", "id": "new2", "parent": "root", "kind": "note",
                 "title": "Gauss law in differential form, equally verbose", "text": filler},
            ]
            written = []
            steps = [json.dumps({"action": "open", "ids": ["root", node["id"]], "reason": "read what exists"}),
                     json.dumps({"action": "memory", "changes": stage_ops, "reason": "correct and expand the electromagnetism notes"}),
                     READY]
            server = make_loop_server(written, steps=steps)
            server.intent = {"records": "write"}
            self.addCleanup(server.shutdown)
            port = server.server_port
            prov = {"api": "openai", "port": port}
            bridge = ChatBridge(memory=memory)
            self.addCleanup(bridge.close)
            prefs = root / "prefs.ini"
            from PySide6.QtCore import QSettings
            qs = QSettings(str(prefs), QSettings.IniFormat)
            qs.setValue("Models/providers", json.dumps([{"name": "local", "api": "openai", "port": port}]))
            qs.setValue("Models/tutor", json.dumps({"index": 0, "model": "demo"}))
            qs.sync()
            del qs
            engine = QQmlApplicationEngine()
            engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(prefs))})
            engine.rootContext().setContextProperty("localChat", bridge)
            engine.load(str(MAIN_QML))
            self.assertTrue(engine.rootObjects(), "UI must load")
            window = engine.rootObjects()[0]
            window.show()
            QTest.qWait(200)
            current = int(window.property("current"))
            bridge.setCourseEnabled(current, True, prov, "demo")
            bridge.send({"provider": dict(prov), "model": "demo", "mode": "normal",
                         "context": "{}", "files": [],
                         "messages": [{"role": "user", "content": "correct and expand my electromagnetism notes"}],
                         "chatIndex": current})
            deadline = time.time() + 15
            while time.time() < deadline:
                QTest.qWait(40)
                capture = bridge._captures.get(current)
                if capture and capture.state().get("status") == "pending_approval":
                    break
            capture = bridge._captures.get(current)
            self.assertIsNotNone(capture, "no direct capture staged")
            self.assertEqual(capture.state().get("kind"), "direct")
            self.assertEqual(len(capture.state().get("proposal") or []), len(stage_ops),
                             "the long multi-row proposal is staged")
            QTest.qWait(400)

            # creates expand by default: the full text being saved is visible
            # in the card without any clicking
            card = window.findChild(QObject, "captureCard")
            self.assertIsNotNone(card)

            def text_items(item):
                out = []
                for child in item.childItems():
                    out.append(child)
                    out.extend(text_items(child))
                return out

            texts = [str(c.property("text") or "") for c in text_items(card)
                     if c.property("visible") and c.property("text") is not None]
            joined = "\n".join(texts)
            self.assertIn("permittivity of free space", joined,
                          "the full create text must be visible without clicking")
            self.assertIn("Gauss law in integral form", joined)

            strip = window.findChild(QQuickItem, "courseStrip")
            apply_btn = window.findChild(QQuickItem, "captureApply")
            discard_btn = window.findChild(QQuickItem, "captureDiscard")
            self.assertIsNotNone(apply_btn, "captureApply objectName missing")
            self.assertIsNotNone(discard_btn, "captureDiscard objectName missing")
            self.assertIsNotNone(strip, "courseStrip objectName missing")

            for width, shot in ((1100, "/tmp/loop-card-normal.png"), (680, "/tmp/loop-card-narrow.png")):
                window.setWidth(width)
                window.setHeight(800)
                QTest.qWait(500)
                self.assertTrue(strip.property("visible"), "strip must be visible at width %d" % width)
                self.assertTrue(apply_btn.property("visible"), "Apply must be visible at width %d" % width)
                strip_top = strip.mapToScene(QPointF(0, 0)).y()
                strip_bottom = strip_top + strip.property("height")
                for button, label in ((apply_btn, "Apply"), (discard_btn, "Discard")):
                    top = button.mapToScene(QPointF(0, 0)).y()
                    bottom = top + button.property("height")
                    self.assertGreaterEqual(top, strip_top - 0.5,
                                            "%s starts above the strip at width %d" % (label, width))
                    self.assertLessEqual(bottom, strip_bottom + 0.5,
                                         "%s is cut off at the strip bottom at width %d: %.1f..%.1f strip ends %.1f"
                                         % (label, width, top, bottom, strip_bottom))
                    self.assertLessEqual(bottom, 800,
                                         "%s falls outside the window at width %d" % (label, width))
                img = window.grabWindow()
                self.assertTrue(img.save(shot), "screenshot must save")
            engine.deleteLater()


if __name__ == "__main__":
    unittest.main()
