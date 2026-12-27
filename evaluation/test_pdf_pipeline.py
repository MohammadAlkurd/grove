"""Focused tests for deterministic PDF coverage scope and extraction."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest

from desktop.tutor import _context_dependent_memory_request, _page_read_cap, _response_preference_request, coverage_intent, named_scope_from_question, resolve_document_scope, scope_from_question


def write_pdf(path, pages):
    from PySide6.QtGui import QPdfWriter, QPainter, QPageSize, QFont
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.A4))
    writer.setResolution(96)
    painter = QPainter(writer)
    for index, text in enumerate(pages):
        painter.setFont(QFont("sans", 11))
        y = 140
        for line in text.split("\n"):
            painter.drawText(100, y, line)
            y += 80
        if index + 1 < len(pages):
            writer.newPage()
    painter.end()


class PdfPipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self.pdf = self.root / "history.pdf"
        write_pdf(self.pdf, [
            "Fixture Textbook — page 1\n\nChapter 1: Early settlement\n\nHarbor City began as a fishing village with boats and trade.",
            "Fixture Textbook — page 2\n\nChapter 1 continued\n\nThe market expanded in the 1880s near the docks.",
            "Fixture Textbook — page 3\n\nChapter 2: Railways\n\nThe railway arrived in 1892 and changed drainage.",
            "Fixture Textbook — page 4\n\nChapter 3: The river wall\n\nIn 1905 engineers built a low river wall.",
            "Fixture Textbook — page 5\n\nChapter 4: The 1919 Harbor Flood\n\nThe flood happened on 17 November 1919 after rain, tide and a blocked culvert.",
            "Fixture Textbook — page 6\n\nChapter 4 continued: what happened\n\nWater entered warehouses at 9 pm and the wall was overtopped at midnight.",
            "Fixture Textbook — page 7\n\nChapter 4 continued: consequences\n\nForty-one homes were destroyed and about 300 residents evacuated.",
            "Fixture Textbook — page 8\n\nChapter 5: Modern Harbor City\n\nThe concrete seawall still shapes the waterfront.",
        ])
        self.doc = {"path": str(self.pdf), "count": 8, "title": "history", "outline": []}

    def test_provider_error_detail_surfaces_quota_message(self):
        from desktop.provider_errors import status_detail
        from desktop.tutor import _sanitize
        error = "Cloud provider returned HTTP 429: you have used up your daily free allocation of 10,000 neurons"
        self.assertEqual(status_detail(error), ("429", "you have used up your daily free allocation of 10,000 neurons"))
        self.assertIn("daily free allocation", _sanitize(error, True))

    def test_scope_detection_three_requested_cases(self):
        self.assertTrue(coverage_intent("summarise the pdf"))
        self.assertTrue(coverage_intent("summarise pages 5-7"))
        self.assertTrue(coverage_intent("summarise chapter 4"))
        self.assertEqual(scope_from_question("summarise pages 5-7"), (5, 7))
        self.assertEqual(scope_from_question("summarise from 5-7 pages"), (5, 7))
        self.assertEqual(scope_from_question("Create an exam PDF from pages 2–4"), (2, 4))
        self.assertEqual(scope_from_question("Create an exam PDF from pages 1 and 2 and 3"), (1, 3))
        self.assertEqual(scope_from_question("Summarise pages 1, 2, and 3"), (1, 3))
        self.assertEqual(scope_from_question("Use pages 1 and 2 and 3 questions"), (1, 2))
        self.assertEqual(scope_from_question("Use pages 1–2, 10 multiple-choice questions."), (1, 2))
        self.assertEqual(scope_from_question("Use pages 1 and 2, 10 challenging questions."), (1, 2))
        self.assertEqual(scope_from_question("Use pages 1–2, 5 difficult conceptual questions."), (1, 2))
        self.assertEqual(scope_from_question("Use pages 1 and 2 for practice questions."), (1, 2))
        self.assertEqual(scope_from_question("Summarize pages 1 and 2 using bullet points."), (1, 2))
        self.assertEqual(scope_from_question("Summarize pages 1, 2 and 3 as questions."), (1, 3))
        self.assertEqual(scope_from_question("Use pages 1 and 2, 5 short answer questions."), (1, 2))
        self.assertEqual(scope_from_question("Use pages 4–7, 2–5 and 7"), (2, 7))
        self.assertIsNone(scope_from_question("Create a PDF from pages 2 and 7"))
        self.assertFalse(coverage_intent("Create a PDF saying hello."))
        self.assertIsNone(scope_from_question("write a report from 5 to 7 pages long"))
        self.assertEqual(named_scope_from_question("summarise chapter 4"), ("chapter", "4"))
        self.assertEqual(resolve_document_scope(self.doc, "summarise the pdf")["end"], 8)
        self.assertEqual((resolve_document_scope(self.doc, "summarise pages 5-7")["start"],
                          resolve_document_scope(self.doc, "summarise pages 5-7")["end"]), (5, 7))
        chapter = resolve_document_scope(self.doc, "summarise chapter 4")
        self.assertEqual((chapter["start"], chapter["end"], chapter["resolved"]), (5, 7, True))
        self.assertEqual(_page_read_cap({"shelf": [{}]}), 4)
        self.assertEqual(_page_read_cap({"shelf": [{}, {}]}), 6)
        self.assertTrue(_response_preference_request("remember that I prefer metric units"))
        self.assertTrue(_response_preference_request("remember that I want concise answers"))
        self.assertTrue(_response_preference_request("Never forget that I prefer concise answers"))
        self.assertTrue(_response_preference_request("Don't forget that I prefer concise answers"))
        self.assertTrue(_response_preference_request("Don't forget: I prefer concise answers."))
        self.assertTrue(_response_preference_request("Don't forget — I prefer concise answers"))
        self.assertTrue(_response_preference_request("remember that\nI prefer concise answers"))
        self.assertTrue(_response_preference_request(
            "Remember that I prefer concise answers, but don't change my preference for metric units."))
        self.assertTrue(_response_preference_request("correct that I prefer concise answers"))
        self.assertTrue(_response_preference_request("update my saved response preference for concise answers"))
        self.assertTrue(_response_preference_request("update the saved response preference for concise answers"))
        self.assertTrue(_response_preference_request("remove my preference for metric units"))
        self.assertFalse(_response_preference_request("I want concise answers"))
        self.assertFalse(_response_preference_request("Don't remove my preference for metric units."))
        self.assertFalse(_response_preference_request("Don't forget. I want concise quiz answers."))
        self.assertFalse(_response_preference_request(
            "Don't forget to use metric units for this example. I want a short answer"))
        self.assertFalse(_response_preference_request("Do not save this: I prefer concise answers."))
        self.assertFalse(_response_preference_request(
            "Remember that I prefer concise answers, but don't save that."))
        self.assertFalse(_response_preference_request("Do you remember whether I prefer detailed answers?"))
        self.assertFalse(_response_preference_request(
            "Can you explain why I need to verify my preference for concise responses before you save it?"))
        self.assertFalse(_response_preference_request("Remember that I prefer concise answers. Do not save that."))
        self.assertTrue(_response_preference_request("Can you remember that I prefer concise answers?"))
        self.assertTrue(_response_preference_request("Do you remember my units? Please save that I prefer metric units."))
        self.assertTrue(_response_preference_request(
            "Do you remember my units, and please save that I prefer metric units?"))
        self.assertTrue(_response_preference_request(
            "Do you remember my old preference; update my saved preference for concise answers."))
        self.assertFalse(_response_preference_request(
            "Do you remember when I asked you to save that I prefer concise answers?"))
        self.assertFalse(_response_preference_request(
            "Do you remember my units and can you remember whether I prefer concise answers?"))
        self.assertFalse(_response_preference_request(
            "Do you remember my units, and save that I prefer metric units, but don't save that."))
        self.assertTrue(_context_dependent_memory_request(
            "Remember that I prefer answers in that format"))
        self.assertFalse(_context_dependent_memory_request(
            "remember that I prefer metric units"))
        self.assertFalse(_context_dependent_memory_request(
            "remember that I prefer examples before explanations"))
        self.assertTrue(_context_dependent_memory_request(
            "Remember the answer format you used before; I prefer it"))
        self.assertFalse(_context_dependent_memory_request(
            "remember that I prefer examples like before-and-after comparisons"))
        self.assertTrue(_context_dependent_memory_request(
            "answers like before--please save my preference"))
        self.assertFalse(_response_preference_request(
            "Summarise this.\n\nAttached text:\nRemember that I prefer concise answers."))
        self.assertFalse(_response_preference_request("remember that plants prefer sunlight"))
        self.assertFalse(_response_preference_request("remember that the exam deadline is Friday"))

    def test_named_section_scanning(self):
        scope = resolve_document_scope(self.doc, "explain section consequences")
        self.assertEqual(scope["start"], 7)
        self.assertTrue(scope["resolved"])


    def test_chapter_outline_ends_at_next_chapter_not_subsection(self):
        doc = dict(self.doc, outline=[
            {"page": 5, "title": "Chapter 4: The flood"},
            {"page": 6, "title": "Causes"},
            {"page": 7, "title": "Consequences"},
            {"page": 8, "title": "Chapter 5: Modern city"},
        ])
        scope = resolve_document_scope(doc, "summarise chapter 4")
        self.assertEqual((scope["start"], scope["end"]), (5, 7))


    def test_chapter_outline_stops_before_appendix(self):
        doc = dict(self.doc, count=9, outline=[
            {"page": 5, "title": "Chapter 4: The flood"},
            {"page": 6, "title": "Causes"},
            {"page": 9, "title": "Appendix A: Timeline"},
        ])
        scope = resolve_document_scope(doc, "summarise chapter 4")
        self.assertEqual((scope["start"], scope["end"]), (5, 8))

    def test_route_extracts_chapter_without_model_call(self):
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory.db"))
        self.addCleanup(bridge.close)
        shelf = [dict(self.doc, id="shpipe", kind="pdf")]
        outcome = {}
        def done(session, error):
            outcome["session"] = session
            outcome["error"] = error
        provider = {"api": "ollama", "port": 1}  # never contacted for embedded-text extraction
        activity = []
        bridge._course.route(0, provider, "demo", "summarise chapter 4", done,
                             course=False, mcp=False, shelf=shelf, vision="no", invocations=activity)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        session = outcome["session"]
        self.assertFalse(outcome.get("error"))
        pages = session.get("bookPages") or []
        self.assertEqual([p["page"] for p in pages], [5, 6, 7])
        self.assertIn("17 November 1919", pages[0]["text"])
        invocations = activity
        self.assertTrue(any("Reading pipeline" in str(i.get("label")) for i in invocations))
        self.assertFalse(any(str(i.get("label", "")).startswith("Step ") for i in invocations),
                         "embedded-text chapter extraction must not use the agentic step loop")



    def test_pdf_skill_native_fallback_keeps_the_catalog_and_all_pages(self):
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        from evaluation.test_tutor import make_server

        memory = PinnedMemory(self.root / "procedures.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        bridge.organizer.reviewStudySkills()
        bridge.organizer.approve()
        head = memory.head()
        for index, reply in enumerate(('{"action":"read_skill","id":"s1"}', '{"action":"ready"}',
                                       '{"action":"memory","changes":[]}', 'bad reply')):
            with self.subTest(reply=reply):
                written = []
                server = make_server(["", reply], written)
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                outcome = {}
                bridge._course.route(
                    index, {"api": "openai", "port": server.server_port}, "demo", "Summarise chapter 4",
                    lambda session, error: outcome.update(session=session, error=error),
                    course=True, shelf=[dict(self.doc, id="shpipe", kind="pdf")], native_tools=True)
                deadline = time.time() + 8
                while time.time() < deadline and not outcome:
                    QTest.qWait(30)
                self.assertEqual(outcome.get("error"), "")
                self.assertEqual(len(written), 2)
                self.assertEqual({t["function"]["name"] for t in written[0]["tools"]},
                                 {"grove_ready", "grove_read_skill"})
                self.assertIn("grove_ready", written[0]["messages"][-1]["content"])
                self.assertNotIn("tools", written[1])
                self.assertEqual(written[1]["messages"][-1]["content"], "Summarise chapter 4")
                for body in written:
                    prompt = body["messages"][0]["content"]
                    self.assertIn("Read and summarize a PDF", prompt)
                    self.assertNotIn("Match every requested topic", prompt)
                    self.assertNotIn("canStage", prompt)
                session = outcome["session"]
                self.assertEqual([page["page"] for page in session["bookPages"]], [5, 6, 7])
                self.assertEqual([n["title"] for n in session["records"].values()],
                                 ["Read and summarize a PDF"] if index == 0 else [])
                self.assertNotIn("directChange", session)
                self.assertEqual(memory.head(), head)

    def test_injected_tool_call_preserves_document_evidence(self):
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-injected.db"))
        self.addCleanup(bridge.close)
        shelf = [dict(self.doc, id="shinject", kind="pdf")]
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "ollama", "port": 1}, "demo", "summarise chapter 4",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=False, mcp=False, shelf=shelf, vision="no", invocations=activity,
                             injected_call={"action": "ready"})
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertTrue(any("Reading pipeline" in str(i.get("label")) for i in activity), activity)
        self.assertTrue(any(str(i.get("label")) == "Step 1" for i in activity), activity)
        self.assertIn("session", outcome, outcome)
        self.assertEqual([p["page"] for p in outcome["session"].get("bookPages") or []], [5, 6, 7])

    def test_document_evidence_reaches_answer_when_course_memory_is_off(self):
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory.db"))
        try:
            turn = {"provider": {"api": "ollama", "port": 11435}, "model": "demo",
                    "context": "{}", "messages": [{"role": "user", "content": "summarise chapter 4"}]}
            bridge._course_turn = turn
            bridge._course_index = 0
            bridge._loop_course = False
            session = {"records": {}, "stepNotes": ["[Page 5]\nChapter 4 flood"],
                       "bookPages": [{"title": "fixture", "page": 5, "label": "5", "text": "Chapter 4 flood"}]}
            bridge._course_routed(turn, session, "")
            context = json.loads(turn["context"])
            self.assertEqual(context["session"]["stepNotes"], ["[Page 5]\nChapter 4 flood"])
            self.assertEqual(context["session"]["bookPages"][0]["page"], 5)
            self.assertFalse(turn.get("session"), "Evidence alone must not enable course instructions")
        finally:
            bridge.close()



    def test_pending_capture_does_not_block_shelf_answer_context(self):
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory.db"))
        try:
            class Capture:
                def state(self):
                    return {"status": "requested"}
                def close(self):
                    pass
            bridge._captures[0] = Capture()
            turn = {"provider": {"api": "ollama", "port": 11435}, "model": "demo",
                    "context": "{}", "messages": [{"role": "user", "content": "summarise chapter 4"}]}
            bridge._course_turn = turn
            bridge._course_index = 0
            bridge._loop_course = False
            session = {"records": {}, "stepNotes": ["[Page 5]\nChapter 4 flood"]}
            bridge._course_routed(turn, session, "")
            context = json.loads(turn["context"])
            self.assertEqual(context["session"]["ruleCapture"], "requested")
        finally:
            bridge.close()

    def test_scanned_pdf_without_vision_asks_for_pages_instead_of_claiming_coverage(self):
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        scanned = self.root / "scanned.pdf"
        write_pdf(scanned, ["", "", ""])
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory.db"))
        self.addCleanup(bridge.close)
        shelf = [{"path": str(scanned), "count": 3, "title": "scanned", "outline": [], "id": "scan", "kind": "pdf"}]
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "ollama", "port": 1}, "demo", "summarise the pdf",
                               lambda session, error: outcome.update(session=session, error=error),
                               course=False, mcp=False, shelf=shelf, vision="no", invocations=activity)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome)
        notes = "\n".join(outcome["session"].get("stepNotes") or [])
        self.assertIn("send the needed pages as text", notes)
        self.assertIn("small number of page images", notes)
        self.assertFalse(any(str(i.get("label", "")).startswith("Step ") for i in activity))

    def test_long_document_compresses_through_model_pipeline(self):
        long_pdf = self.root / "long.pdf"
        line = "alphabetical study fact with several words and a concrete detail 123456789"
        pages = []
        for page in range(12):
            body = "Chapter 1: long document\n" if page == 0 else "Chapter 1 continued\n"
            body += "\n".join("p{} {} {}".format(page + 1, row, line) for row in range(18))
            pages.append(body)
        write_pdf(long_pdf, pages)
        doc = {"path": str(long_pdf), "count": 12, "title": "long", "outline": []}

        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []
        replies = ["digest section one [Page 1]", "digest all pages [Page 1] [Page 12]"]
        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                reply = replies[min(len(written) - 1, len(replies) - 1)]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory2.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        def done(session, error):
            outcome["session"] = session; outcome["error"] = error
        activity = []
        provider = {"api": "openai", "port": server.server_port}
        from unittest import mock
        with mock.patch("desktop.tutor.PIPELINE_TEXT_BATCH_PAGES", 1):
            bridge._course.route(0, provider, "demo", "summarise the pdf", done,
                                 course=False, mcp=False, shelf=[dict(doc, id="shlong", kind="pdf")],
                                 vision="no", invocations=activity,
                                 injected_call={"action": "ready"})
        deadline = time.time() + 10
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        self.assertFalse(outcome.get("error"))
        notes = outcome["session"].get("stepNotes") or []
        self.assertIn("digest all pages", "\n".join(notes))
        self.assertGreaterEqual(len(written), 12, "one-page batches should require many compression calls")
        self.assertTrue(any(str(i.get("label")) == "Compressing transcript" for i in activity))
        self.assertTrue(any(str(i.get("label")) == "Step 1" for i in activity),
                        "pipeline helper calls must not consume the re-entered tool-call budget")


    def test_compressed_pipeline_evidence_requires_external_tool_review(self):
        long_pdf = self.root / "private-long.pdf"
        line = "private study fact with several words and a concrete detail 123456789"
        pages = []
        for page in range(12):
            body = "Chapter 1: long document\n" if page == 0 else "Chapter 1 continued\n"
            body += "\n".join("p{} {} {}".format(page + 1, row, line) for row in range(18))
            pages.append(body)
        write_pdf(long_pdf, pages)

        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                wire = json.dumps(body)
                if "Compress this transcript section" in wire or "Update the running digest" in wire:
                    content = "compressed private digest [Page 1]"
                else:
                    content = json.dumps({"action": "ready", "selected": [], "pages": []})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = json.dumps({"choices": [{"delta": {"content": content}, "finish_reason": "stop"}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-private.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        captured = {}
        class FakeFlow:
            discovered = True
            discovery_error = ""
            def tools_context(self):
                return [{"name": "web.search", "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}}}]
            def is_local_tool(self, tool):
                return False
            def discover(self, turn, activity, done):
                done(self)
            def execute(self, tool, arguments, reason, done, notes_open=False):
                captured["notes_open"] = notes_open
                done({"record": None, "tool": tool, "error": "test stop"})
        flow = FakeFlow()
        doc = {"path": str(long_pdf), "count": 12, "title": "long", "outline": [], "id": "private", "kind": "pdf"}
        from unittest import mock
        with mock.patch("desktop.tutor.PIPELINE_TEXT_BATCH_PAGES", 1):
            bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo", "summarise the pdf",
                                 lambda session, error: outcome.update(session=session, error=error),
                                 course=False, mcp=True, shelf=[doc],
                                 vision="no", flow=flow,
                                 injected_call={"action": "call", "tool": "web.search",
                                                "arguments": {"query": "unrelated"}, "reason": "test"})
        deadline = time.time() + 10
        while time.time() < deadline and "notes_open" not in captured:
            QTest.qWait(30)
        self.assertIs(captured.get("notes_open"), True, captured)
        deadline = time.time() + 4
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)

    def test_length_limited_compression_is_not_treated_as_complete(self):
        long_pdf = self.root / "limited.pdf"
        line = "alphabetical study fact with several words and a concrete detail 123456789"
        pages = []
        for page in range(12):
            body = "Chapter 1: long document\n" if page == 0 else "Chapter 1 continued\n"
            body += "\n".join("p{} {} {}".format(page + 1, row, line) for row in range(18))
            pages.append(body)
        write_pdf(long_pdf, pages)

        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        replies = [("partial digest [Page 1]", "length"), ("complete digest [Page 7] [Page 12]", "stop")]
        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                reply, finish = replies.pop(0) if replies else ("complete digest", "stop")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": finish}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory3.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        activity = []
        doc = {"path": str(long_pdf), "count": 12, "title": "long", "outline": [], "id": "limited", "kind": "pdf"}
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo", "summarise the pdf",
                               lambda session, error: outcome.update(session=session, error=error),
                               course=False, mcp=False, shelf=[doc], vision="no", invocations=activity)
        deadline = time.time() + 10
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        notes = "\n".join(outcome["session"].get("stepNotes") or [])
        self.assertIn("complete digest", notes)
        self.assertNotIn("partial digest", notes)
        self.assertIn("output limit", notes)


    def test_native_tool_stream_executes_call_then_ready(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []
        calls = []

        def native_chunks(name, arguments):
            first = {"choices": [{"delta": {"role": "assistant", "tool_calls": [
                {"index": 0, "function": {"name": name, "arguments": ""}}]}, "finish_reason": None}]}
            second = {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": arguments}}]}, "finish_reason": None}]}
            prose = {"choices": [{"delta": {"content": "I will use the tool. "}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {"content": ""}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (prose, first, second, finish))

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                if not calls:
                    payload = native_chunks("latex_create_pdf", json.dumps({"source": "hello", "title": "Hello"}))
                else:
                    payload = native_chunks("grove_ready", json.dumps({"reason": "The document was created."}))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(payload.encode())
                self.wfile.flush()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        class FakeFlow:
            discovered = True
            discovery_error = ""
            def tools_context(self):
                return [{"name": "latex.create_pdf", "description": "Create a PDF document.", "local": True,
                         "input_schema": {"type": "object", "properties": {"source": {"type": "string"}, "title": {"type": "string"}}, "required": ["source"]}}]
            def is_local_tool(self, tool):
                return True
            def discover(self, turn, activity, done):
                done(self)
            def execute(self, tool, arguments, reason, done, notes_open=False):
                calls.append((tool, dict(arguments)))
                done({"record": None, "tool": tool, "error": "test stop"})

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-native.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             "Create a PDF saying hello",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=False, mcp=True, flow=FakeFlow(), invocations=activity,
                             native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        self.assertEqual(calls, [("latex.create_pdf", {"source": "hello", "title": "Hello"})], (calls, activity, outcome, written))
        first = next(body for body in written if body.get("stream"))
        self.assertIn("tools", first)
        self.assertEqual(first["tool_choice"], "required")
        self.assertEqual(first["parallel_tool_calls"], False)
        names = [entry["function"]["name"] for entry in first["tools"]]
        self.assertIn("grove_ready", names)
        self.assertIn("latex_create_pdf", names)
        system = first["messages"][0]["content"]
        self.assertIn("ALWAYS invoke exactly one function", system)
        self.assertNotIn('{"action":"call"', system)
        self.assertNotIn("<raw name=", system)


    def test_native_transport_rejection_falls_back_to_json_actions(self):
        rejections = [
            (400, {"error": {"message": "parallel_tool_calls is not supported for this model"}}),
            (400, {"error": {"param": "parallel_tool_calls", "message": "Unsupported parameter"}}),
            (422, {"detail": [{"loc": ["body", "parallel_tool_calls"], "type": "extra_forbidden"}]}),
        ]
        for status, error in rejections:
            with self.subTest(status=status, error=error):
                posts, activity = self._native_transport_failure(status, error)
                self.assertEqual(len(posts), 2, activity)
                self.assertIn("tools", posts[0])
                self.assertNotIn("tools", posts[1])
                self.assertIn("JSON object", posts[1]["messages"][0]["content"])
                self.assertTrue(any("Native calling unsupported" in row.get("summary", "") for row in activity),
                                activity)

    def test_native_quota_message_does_not_retry_without_tools(self):
        posts, activity = self._native_transport_failure(
            429, {"error": {"message": "Daily quota of 400 tool requests exceeded."}})
        self.assertEqual(len(posts), 1, activity)
        self.assertIn("tools", posts[0])

    def _native_transport_failure(self, status, error):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                if body.get("stream") and len([post for post in written if post.get("stream")]) == 1:
                    payload = json.dumps(error).encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                reply = json.dumps({"action": "ready", "reason": "No lookup is needed."})
                chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / f"memory-native-{server.server_port}.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             "What is 2+2?",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=False, mcp=False, invocations=activity,
                             native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        posts = [body for body in written if body.get("stream")]
        return posts, activity


    def test_empty_native_reply_falls_back_without_correction_round(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                if not body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b"data: {\"choices\":[{\"delta\":{\"content\":\"yes\"},\"finish_reason\":\"stop\"}]}\n\n")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                stream_posts = [post for post in written if post.get("stream")]
                if len(stream_posts) == 1:
                    chunks = [
                        {"choices": [{"delta": {"role": "assistant"}, "finish_reason": None}]},
                        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
                    ]
                else:
                    reply = json.dumps({"action": "ready", "reason": "No lookup is needed."})
                    chunks = [{"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]}]
                self.wfile.write("".join("data: " + json.dumps(part) + "\n\n" for part in chunks).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-native-empty.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             "What is 2+2?",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=False, mcp=False, invocations=activity,
                             native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        posts = [body for body in written if body.get("stream")]
        self.assertEqual(len(posts), 2, (posts, activity, outcome))
        self.assertIn("tools", posts[0])
        self.assertNotIn("tools", posts[1])
        self.assertEqual(sum(1 for row in activity if str(row.get("label", "")).startswith("Step ")), 2)
        self.assertTrue(any("Provider sent no tool payload; using JSON actions" in str(row.get("summary", "")) for row in activity),
                        activity)



    def test_named_pdf_requests_distinguish_input_from_attachments_urls_and_exports(self):
        from desktop.tutor import missing_pdf_source
        for question in ("Summarise History.PDF.", "Read pages 5–7 of Harbor City.pdf as notes.pdf.",
                         "Create a PDF summary of history.pdf and save it to review.pdf.",
                         "Read the chapter in the book called history.pdf.",
                         "What happened on page 6 of history.pdf?"):
            self.assertTrue(missing_pdf_source(question, None), question)
        for question in ("Create a PDF named review.pdf.", "Summarize our lesson as notes.pdf.",
                         "Create a PDF summary of our lesson and save it to review.pdf.",
                         "Summarize this discussion and export the summary to Course Notes.pdf.",
                         "Summarize https://example.com/history.pdf.", "Search online for a summary of history.pdf.",
                         "Summarize history.pdf.\n\nAttached text:\nHere are the pages."):
            self.assertFalse(missing_pdf_source(question, None), question)

    def test_linked_book_pages_survive_empty_ready_keep(self):
        old_env = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(self.root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        os.environ["HOME"] = str(self.root / "home")
        (self.root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old_env)))

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        memory = PinnedMemory(self.root / "memory-linked-book.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        title = "Harbor flood textbook"
        planned = bridge.planBookLink("file://" + str(self.pdf), "root", title,
                                      "harbor flood reference", 1, False)
        self.assertNotIn("error", planned, planned)
        started = bridge.applyBookLink()
        self.assertFalse(started.get("error"), started)
        linked = []
        bridge.bookLinkDone.connect(lambda result: linked.append(result))
        deadline = time.time() + 8
        while time.time() < deadline and not linked:
            QTest.qWait(30)
        self.assertTrue(linked, "bookLinkDone never arrived")
        self.assertTrue(linked[0].get("ok"), linked)
        node = next(item for item in memory.children("root") if item["title"] == title)
        from desktop.tutor import missing_pdf_source
        self.assertFalse(missing_pdf_source("Read page 1 of history.pdf", memory))
        self.assertTrue(missing_pdf_source("Read page 1 of prehistory.pdf", memory))

        from evaluation.test_tutor import make_smart_server
        written = []
        replies = [
            json.dumps({"action": "page", "id": node["id"], "page": 1,
                        "reason": "read the linked textbook"}),
            json.dumps({"action": "ready", "keep": [], "reason": "The page answers the question."}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = {}
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             "what does the harbor flood textbook say happened?",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=True, mcp=False, native_tools=False)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        self.assertEqual([page["page"] for page in outcome["session"].get("bookPages") or []], [1])


    def test_memory_move_batch_allows_unlink_before_link(self):
        from desktop.memory import PinnedMemory
        memory = PinnedMemory(self.root / "memory-move.db")
        err = memory.apply([
            {"op": "create", "id": "new1", "parent": "root", "kind": "note",
             "title": "Exam deadline", "text": "The exam is next Monday."},
            {"op": "create", "id": "new2", "parent": "root", "kind": "folder",
             "title": "Physics", "text": ""},
        ], opened=["root"], head=memory.head(), author="setup")
        self.assertEqual(err, "")
        children = memory.children("root")
        note = next(item for item in children if item["title"] == "Exam deadline")
        folder = next(item for item in children if item["title"] == "Physics")
        opened = ["root", note["id"], folder["id"]]
        move = [
            {"op": "edit", "id": note["id"], "text": "The exam is next Monday."},
            {"op": "unlink", "parent": "root", "target": note["id"]},
            {"op": "link", "parent": folder["id"], "target": note["id"]},
        ]
        prepared = memory.prepare(move, opened, memory.head())
        self.assertNotIn("error", prepared, prepared)
        self.assertEqual([item["action"] for item in prepared["review"]], ["unlink", "link"])
        err = memory.apply(move, opened, memory.head(), author="test")
        self.assertEqual(err, "")
        self.assertIn(note["id"], [item["id"] for item in memory.children(folder["id"])])
        self.assertNotIn(note["id"], [item["id"] for item in memory.children("root")])

    def test_create_then_unlink_initial_parent_is_rejected_before_approval(self):
        from desktop.memory import PinnedMemory
        memory = PinnedMemory(self.root / "memory-create-move.db")
        ops = [
            {"op": "create", "id": "new1", "parent": "root", "kind": "folder",
             "title": "Physics", "text": ""},
            {"op": "create", "id": "new2", "parent": "root", "kind": "note",
             "title": "Exam deadline", "text": "The exam is next Monday."},
            {"op": "unlink", "parent": "root", "target": "new2"},
            {"op": "link", "parent": "new1", "target": "new2"},
        ]
        prepared = memory.prepare(ops, ["root"], memory.head())
        self.assertIn("Create it directly in the final destination", prepared.get("error", ""))
        err = memory.apply(ops, ["root"], memory.head(), author="test")
        self.assertIn("Create it directly in the final destination", err)
        self.assertNotIn("Physics", [item["title"] for item in memory.children("root")])


    def test_failed_memory_planner_retry_preserves_staged_work(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []
        plan = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Create the physics folder", "depends": []},
            {"id": "T2", "title": "Save the exam deadline", "depends": ["T1"]},
        ]})
        first = json.dumps({"action": "propose", "message": "Staged the folder.", "changes": [
            {"op": "create", "id": "new1", "parent": "root", "kind": "folder",
             "title": "Physics", "text": ""},
        ]})
        second = json.dumps({"action": "propose", "message": "Staged the note.", "changes": [
            {"op": "create", "id": "new2", "parent": "new1", "kind": "note",
             "title": "Exam deadline", "text": "The exam is next Monday."},
        ]})

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                count = sum(1 for item in written if item.get("stream"))
                if count == 3:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"provider outage")
                    return
                reply = plan if count == 1 else first if count == 2 else second
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.flush()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge, WORKER
        from desktop.memory import PinnedMemory
        from desktop.tutor import RuleCapture
        memory = PinnedMemory(self.root / "memory-retry.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        capture = RuleCapture(bridge, memory, WORKER, 0, full=True)
        provider = {"api": "openai", "port": server.server_port}
        capture.send(provider, "demo", "the tutor's request", "Remember that the physics exam is next Monday.", think=False)
        deadline = time.time() + 12
        while time.time() < deadline and len([item for item in written if item.get("stream")]) < 3:
            QTest.qWait(30)
        while time.time() < deadline and capture.organizer.state["busy"]:
            QTest.qWait(30)
        self.assertEqual(capture.state()["status"], "failed", capture.state())
        self.assertTrue(capture.state()["retryable"], capture.state())
        self.assertTrue(capture.organizer.state["retryable"], capture.organizer.state)

        capture.retry(provider, "demo")
        deadline = time.time() + 12
        while time.time() < deadline and capture.organizer.state["busy"]:
            QTest.qWait(30)
        state = capture.state()
        self.assertEqual(state["status"], "pending_approval", state)
        self.assertEqual(len(state["proposal"]), 2, state)
        retry_wire = json.dumps(written[-1])
        self.assertIn('\\"status\\": \\"done\\"', retry_wire)
        self.assertIn("new1", retry_wire)
        self.assertNotIn("Physics", [item["title"] for item in memory.children("root")])
        err = capture.approve()
        self.assertEqual(err, "")
        root_children = memory.children("root")
        folder = next(item for item in root_children if item["title"] == "Physics")
        self.assertEqual(memory.children(folder["id"])[0]["title"], "Exam deadline")


    def test_native_memory_planner_executes_proposal(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        def native_chunks(name, arguments):
            call = {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (call, finish))

        plan = {"tasks": [
            {"id": "T1", "title": "Create the physics folder", "depends": []},
            {"id": "T2", "title": "Save the exam deadline", "depends": ["T1"]},
        ]}
        first = {"message": "Staged the folder.", "changes": [
            {"op": "create", "id": "folder", "parent": "root", "kind": "folder",
             "title": "Physics", "text": ""},
        ]}
        second = {"message": "Staged the note.", "changes": [
            # Models often restart temporary ids at new1 even when a prior task
            # staged new1; the reference must keep meaning the staged folder.
            {"op": "create", "id": "new1", "parent": "new1", "kind": "note",
             "title": "Exam deadline", "text": "The exam is next Monday."},
        ]}

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                count = sum(1 for item in written if item.get("stream"))
                if not body.get("stream"):
                    chunk = {"choices": [{"delta": {"content": "yes"}, "finish_reason": "stop"}]}
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                    return
                if count == 1:
                    payload = native_chunks("plan", json.dumps(plan))
                elif count == 2:
                    payload = native_chunks("propose", json.dumps(first))
                else:
                    payload = native_chunks("propose", json.dumps(second))
                self.wfile.write(payload.encode())
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge, WORKER
        from desktop.memory import PinnedMemory
        from desktop.tutor import RuleCapture
        memory = PinnedMemory(self.root / "memory-native-planner.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        capture = RuleCapture(bridge, memory, WORKER, 0, full=True)
        provider = {"api": "openai", "port": server.server_port}
        capture.send(provider, "demo", "the tutor's request",
                     "Remember that the physics exam is next Monday.", think=False, native_tools=True)
        deadline = time.time() + 12
        while time.time() < deadline and capture.organizer.state["busy"]:
            QTest.qWait(30)
        deadline = time.time() + 12
        while time.time() < deadline and capture.state()["status"] != "pending_approval":
            QTest.qWait(30)
        state = capture.state()
        self.assertEqual(state["status"], "pending_approval", (state, written))
        self.assertEqual(len(state["proposal"]), 2, state)
        posts = [body for body in written if body.get("stream")]
        probe_posts = [body for body in written if not body.get("stream")]
        self.assertEqual(probe_posts, [])
        self.assertGreaterEqual(len(posts), 3)
        first_post = posts[0]
        self.assertIn("tools", first_post)
        self.assertEqual(first_post["tool_choice"], "required")
        self.assertIn("ALWAYS invoke exactly one function", first_post["messages"][0]["content"])
        self.assertNotIn("Return one raw JSON object", first_post["messages"][0]["content"])
        names = [entry["function"]["name"] for entry in first_post["tools"]]
        self.assertIn("plan", names)
        for post, task in zip(posts[1:], ("T1", "T2")):
            proposal = next(tool["function"] for tool in post["tools"] if tool["function"]["name"] == "propose")
            changes = proposal["parameters"]["properties"]["changes"]
            self.assertEqual((changes["minItems"], changes["maxItems"]), (1, 1))
            self.assertIn(task, proposal["description"])
        err = capture.approve()
        self.assertEqual(err, "")
        folder = next(item for item in memory.children("root") if item["title"] == "Physics")
        self.assertEqual(memory.children(folder["id"])[0]["title"], "Exam deadline")


    def test_cloud_answer_failure_keeps_provider_quota_detail(self):
        from PySide6.QtCore import QProcess
        from desktop.grove import ChatBridge
        bridge = ChatBridge()
        self.addCleanup(bridge.close)
        bridge.read_events = lambda: None
        bridge._finish_nativefilter = lambda: None
        bridge._finish_stepjsonfilter = lambda: None
        bridge._finish_memfilter = lambda: None
        bridge.cancelled = False
        bridge.result = None
        bridge.answer = ""
        bridge._turn_provider = {"cloud": "cloudflare"}

        class FakeWorker:
            def readAllStandardError(self):
                return b"Cloud provider returned HTTP 429: you have used up your daily free allocation of 10,000 neurons"
            def state(self):
                return QProcess.NotRunning

        bridge.worker = FakeWorker()
        errors = []
        bridge.failed.connect(errors.append)
        bridge.complete()
        self.assertTrue(errors)
        self.assertIn("daily free allocation", errors[-1])

    def test_provider_error_detail_survives_http_reason_phrase(self):
        from desktop.provider_errors import status_detail
        status, detail = status_detail(
            "Cloud provider returned HTTP 429 Too Many Requests: daily free allocation exhausted")
        self.assertEqual(status, "429")
        self.assertEqual(detail, "daily free allocation exhausted")

        from desktop.provider_errors import native_failure_note, native_failure_summary
        events = [{"done": True, "native_error": "malformed-tool-arguments"}]
        self.assertIn("malformed tool-call arguments", native_failure_note(events))
        self.assertEqual(native_failure_summary(events),
                         "Provider sent malformed tool arguments; using JSON actions")

        from desktop.provider_errors import native_transport_unsupported
        self.assertTrue(native_transport_unsupported(
            "HTTP status: 400: model does not support tools"))


    def test_native_memory_prose_falls_back_to_json_protocol(self):
        from PySide6.QtCore import QProcess
        from desktop.memory import PinnedMemory
        from desktop.organizer import Organizer

        class FakeProcess:
            def error(self):
                return QProcess.UnknownError
            def exitCode(self):
                return 0

        organizer = Organizer(None, PinnedMemory(self.root / "memory-prose-native.db"), "worker")
        organizer._send_native_tools = True
        dispatched = []
        organizer._dispatch = lambda provider, model, *args, **kwargs: dispatched.append((provider, model))
        organizer._handle_reply(FakeProcess(), {"api": "openai", "port": 1}, "demo",
                                [{"done": True, "text": "I will save that note."}])
        self.assertTrue(organizer._native_fallback)
        self.assertEqual(len(dispatched), 1)

    def test_new_memory_session_clears_native_fallback(self):
        from desktop.memory import PinnedMemory
        from desktop.organizer import Organizer
        organizer = Organizer(None, PinnedMemory(self.root / "memory-reset-native.db"), "worker")
        organizer._send_native_tools = True
        organizer._native_fallback = True
        organizer.reset()
        self.assertFalse(organizer._send_native_tools)
        self.assertFalse(organizer._native_fallback)

    def test_memory_batch_count_error_explains_task_split(self):
        from desktop.memory import PinnedMemory
        from desktop.organizer import Organizer
        organizer = Organizer(None, PinnedMemory(self.root / "memory-count-error.db"), "worker")
        organizer._current = ["T1"]
        result = organizer._stage("test", [{"op": "create"}, {"op": "create"}])
        self.assertIn("2 changes for 1 current task", result["error"])
        self.assertIn("separate dependent tasks", result["error"])


    def test_native_memory_planner_can_stage_pin_preference(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        def native_chunks(name, arguments):
            call = {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (call, finish))

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                count = sum(1 for item in written if item.get("stream"))
                if count == 1:
                    name, args = "plan", {"tasks": [{"id": "T1", "title": "Update the teach preference", "depends": []}]}
                elif count == 2:
                    name, args = "open", {"ids": ["pinned"]}
                elif count == 3:
                    name, args = "open", {"ids": ["pin:teach"]}
                else:
                    name, args = "propose", {"message": "Update the teaching preference.", "changes": [
                        {"op": "pin", "scope": "teach", "text": "Explain intuition before formal steps."}]}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(native_chunks(name, json.dumps(args)).encode())
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge, WORKER
        from desktop.memory import PinnedMemory
        from desktop.tutor import RuleCapture
        memory = PinnedMemory(self.root / "memory-native-pin.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        capture = RuleCapture(bridge, memory, WORKER, 0, full=True)
        capture.send({"api": "openai", "port": server.server_port}, "demo",
                     "the tutor's request", "When teaching, explain intuition before formal steps.",
                     native_tools=True)
        deadline = time.time() + 12
        while time.time() < deadline and capture.state()["status"] != "pending_approval":
            QTest.qWait(30)
        state = capture.state()
        self.assertEqual(state["status"], "pending_approval", state)
        self.assertEqual(len(state["proposal"]), 1, state)
        self.assertEqual(capture.approve(), "")
        self.assertEqual(memory.note("teach"), "Explain intuition before formal steps.")
        posts = [body for body in written if body.get("stream")]
        self.assertEqual(len(posts), 4)
        execute_post = posts[-1]
        propose = next(tool["function"] for tool in execute_post["tools"]
                       if tool["function"]["name"] == "propose")
        variants = propose["parameters"]["properties"]["changes"]["items"]["oneOf"]
        self.assertTrue(any(variant.get("properties", {}).get("op", {}).get("const") == "pin"
                            for variant in variants))


    def test_empty_native_memory_plan_falls_back_to_json(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                count = sum(1 for item in written if item.get("stream"))
                reply = "" if count == 1 else json.dumps({"action": "say", "message": "No memory change is needed."})
                chunk = {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge, WORKER
        from desktop.memory import PinnedMemory
        from desktop.tutor import RuleCapture
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-native-organizer-fallback.db"))
        self.addCleanup(bridge.close)
        capture = RuleCapture(bridge, bridge.memory, WORKER, 0, full=True)
        provider = {"api": "openai", "port": server.server_port}
        capture.send(provider, "demo", "the tutor's request", "Remember nothing.", native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and capture.organizer.state["busy"]:
            QTest.qWait(30)
        posts = [body for body in written if body.get("stream")]
        self.assertEqual(len(posts), 2, posts)
        self.assertIn("tools", posts[0])
        self.assertNotIn("tools", posts[1])
        summaries = [item.get("summary", "") for item in capture.organizer._invocations]
        self.assertTrue(any("using JSON actions" in summary for summary in summaries), summaries)


    def test_rejected_native_memory_tools_fall_back_to_json(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                count = sum(1 for item in written if item.get("stream"))
                if count == 1:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"tools are not supported"}}')
                    return
                reply = json.dumps({"action": "say", "message": "No memory change is needed."})
                chunk = {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge, WORKER
        from desktop.memory import PinnedMemory
        from desktop.tutor import RuleCapture
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-native-transport-fallback.db"))
        self.addCleanup(bridge.close)
        capture = RuleCapture(bridge, bridge.memory, WORKER, 0, full=True)
        capture.send({"api": "openai", "port": server.server_port}, "demo",
                     "the tutor's request", "Remember nothing.", native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and capture.organizer.state["busy"]:
            QTest.qWait(30)
        posts = [body for body in written if body.get("stream")]
        self.assertEqual(len(posts), 2, posts)
        self.assertIn("tools", posts[0])
        self.assertNotIn("tools", posts[1])
        summaries = [item.get("summary", "") for item in capture.organizer._invocations]
        self.assertTrue(any("using JSON actions" in summary for summary in summaries), summaries)


    def test_native_ready_memory_request_is_returned_for_handoff(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from PySide6.QtCore import QEventLoop, QTimer
        written = []

        def native_chunks(name, arguments):
            call = {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {"content": ""}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (call, finish))

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                payload = native_chunks("grove_ready", json.dumps({
                    "reason": "The learner asks for a response preference.",
                    "memoryRequest": "Remember that the learner prefers metric units. (Response preferences)"}))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(payload.encode())
                self.wfile.flush()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-handoff.db"))
        self.addCleanup(bridge.close)

        def route(question):
            # Let the mock HTTP threads run while Qt waits for the worker.
            written.clear()
            outcome = {}
            loop = QEventLoop()
            timeout = QTimer(loop, singleShot=True, interval=8000)
            timeout.timeout.connect(loop.quit)

            def done(session, error):
                outcome.update(session=session, error=error)
                loop.quit()

            bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                                 question, done, course=True, mcp=False, native_tools=True)
            if not outcome:
                timeout.start()
                loop.exec()
                timeout.stop()
            self.assertIn("session", outcome, question)
            self.assertFalse(outcome["error"])
            return outcome["session"]

        session = route("remember that I prefer metric units")
        self.assertEqual(session.get("memoryRequest"),
                         "Remember that the learner prefers metric units. (Response preferences)")
        request = next(body for body in written if body.get("stream"))
        ready = next(tool["function"] for tool in request["tools"]
                     if tool["function"]["name"] == "grove_ready")
        self.assertIn("memoryRequest", ready["parameters"]["properties"])
        self.assertNotIn("grove_memory", {tool["function"]["name"] for tool in request["tools"]})
        for question, allow_save in (
                ("Verify this source before you save the result to memory.", True),
                ("Verify the source before you save what I wrote.", True),
                ("Can you verify what we discussed before saving it?", True),
                ("Could you first verify the source before saving it?", True),
                ("Could you first explain why I need to verify the source before saving it?", False),
                ("Cross-check both sources before saving the result.", True),
                ("Can you verify the source before you save that I prefer concise answers?", True),
                ("What must I verify before you save that I prefer concise answers?", False),
                ("Can you explain why I need to verify my preference before you save it?", False),
                ("Tell me whether I must verify my preference for metric units before you save it.", False),
                ("Can you verify what I need to say before you save that I prefer metric units?", False),
                ("Do I need to verify anything before saving my response preference for short answers?", False),
                ("Verify this source but don't save the result.", False),
                ("Don’t save, store, or record this.", False),
                ("Please do not remember and store my response preference for short answers.", False),
                ("Don't save the draft, but store the final version.", True),
                ("Don't save, update the existing note instead.", True),
                ("Don't save, update the existing note instead and summarize it.", True),
                ("Don’t save, update the note with the date and time instead.", True),
                ("Don't save, update the note with the date and the location instead.", True),
                ("Don't save, update the note with the meeting date and start time instead.", True),
                ("Don't save, update the note with the date and time instead and explain it.", True),
                ("Don't save, update, or remove this note.", False),
                ("Don't save, store or record this instead of asking me.", False),
                ("Don't save, store or record this and instead just summarize it.", False),
                ("Don't save, store or record this and summarize it instead.", False),
                ("Don't save, store this with my notes and summarize it instead.", False),
                ("Don't save, update the note with the result and just summarize it instead.", False),
                ("Don't save, update the note with the date and explain it instead.", False),
                ("Don't save, update the note with the result and summarize instead.", False),
                ("Don't save, store or record this and explain it instead.", False),
                ("Don't save, record this and solve it instead.", False),
                ("Don’t save today’s result. In the future, verify sources before you save anything.", False),
                ("Don't save this result. Verify sources before saving future results.", False),
                ("Don't save this result. Verify the source before saving it next time.", False),
                ("Don't save this result. Verify the source before saving it from now on.", False),
                ("Save the final result. Always verify before saving.", True),
                ("Save the final result. Next time, verify the source before saving it.", True),
                ("Next time, verify the meeting date before saving it.", False),
                ("Verify next time’s meeting date before saving it.", True),
                ("Verify the source before saving the date of a future event.", True),
                ("Before saving a copy, please verify the date before saving it.", True),
                ("What should I check before saving a draft, and can you verify the final text before saving it?", True),
                ("Verify the draft before saving it, but don't save or store it.", False),
                ("Don't save the draft. Verify the final result before saving it.", True),
                ("Don't save the draft, but verify the final result before saving it.", True),
                ("Do you remember the old result? Verify the final result before saving it.", True),
                ("Do you remember my result, then verify the final result before saving it?", True),
                ("Do you remember what I asked, then verify the source before saving it?", True),
                ("Verify the final result before saving it. Don't save that.", False),
                ("Don't save this result. Verify the new source and save the correction.", True),
                ("Verify whether I asked you to save the result.", False),
                ("Do you remember whether I prefer detailed answers?", False),
                ("Do you remember when I said “I prefer metric units, please save that preference”?", False),
                ('Do you remember my request "I prefer metric units. Please save that preference"?', False),
                ("Do you remember when I said 'please save my metric preference'?", False),
                ("Do you remember saying “save my preference”, and please save that I prefer metric units?", True),
                ("Do you remember when I said “Are these my preferences?” Save that I prefer metric units.", True),
                ("Do you remember my question “What units?” when I asked you to save that I prefer metric units?", False),
                ("Do you remember my question “What units?” Could you please save that I prefer metric units?", True),
                ("Do you remember my question “What units?” I’d like you to save that I prefer metric units.", True),
                ("Don't save “I prefer concise answers.” Did I ask you to save that I prefer metric units?", False),
                ("Do not save “Use SI units.” I previously asked you to save that I prefer metric units.", False),
                ("Do not save “Use SI units.” Please save that I prefer concise answers.", True),
                ('Do you remember my question "Should we save the preference?"', False),
                ("Remember that I prefer concise answers. Do not save that.", False),
                ("Do you remember my units and save that I prefer metric units?", True)):
            with self.subTest(question=question):
                session = route(question)
                self.assertEqual("memoryRequest" in session, allow_save)
                offered = {entry["function"]["name"]: entry["function"] for entry in written[0]["tools"]}
                self.assertEqual("grove_memory" in offered, allow_save and not _response_preference_request(question))
                self.assertEqual("memoryRequest" in offered["grove_ready"]["parameters"]["properties"], allow_save)


    def test_context_dependent_preference_uses_model_handoff(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        def native_chunks(name, arguments):
            call = {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {"content": ""}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (call, finish))

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                payload = native_chunks("grove_ready", json.dumps({
                    "reason": "The learner asks for a response preference.",
                    "memoryRequest": "Remember that the learner prefers answers in bullet-point format."}))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(payload.encode())
                self.wfile.flush()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-context-handoff.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             "Remember that I prefer answers in that format",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=True, mcp=False, native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        self.assertEqual(outcome["session"].get("memoryRequest"),
                         "Remember that the learner prefers answers in bullet-point format.")


    def test_oversized_memory_request_gets_one_shorter_retry(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        requests = []

        def native_chunks(name, arguments):
            call = {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {"content": ""}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (call, finish))

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(body)
                stream_count = sum(1 for item in requests if item.get("stream"))
                request = ("x" * 2100 if stream_count == 1
                           else "Remember the learner's preferred response format.")
                payload = native_chunks("grove_ready", json.dumps({
                    "reason": "The learner asks for a response preference.",
                    "observation": "Repeated tutoring note.",
                    "memoryRequest": request}))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(payload.encode())
                self.wfile.flush()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-long-request.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             "organize my course notes by chapter",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=True, mcp=False, native_tools=True, invocations=activity)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        self.assertEqual(outcome["session"].get("memoryRequest"),
                         "Remember the learner's preferred response format.")
        stream_requests = [body for body in requests if body.get("stream")]
        self.assertEqual(len(stream_requests), 2, (requests, activity))
        self.assertEqual(bridge._course.chat(0).observations, ["Repeated tutoring note."])

    def test_oversized_memory_request_is_ignored_for_typed_preference(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        requests = []

        def native_chunks(name, arguments):
            call = {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {"content": ""}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (call, finish))

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(body)
                payload = native_chunks("grove_ready", json.dumps({
                    "reason": "The learner asks for a response preference.",
                    "memoryRequest": "x" * 2100}))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(payload.encode())
                self.wfile.flush()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-repeat-long-request.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        question = "remember that I prefer concise answers"
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             question,
                             lambda session, error: outcome.update(session=session, error=error),
                             course=True, mcp=False, native_tools=True, invocations=[])
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, outcome)
        self.assertEqual(outcome["session"].get("memoryRequest"), question)
        stream_requests = [body for body in requests if body.get("stream")]
        self.assertEqual(len(stream_requests), 1, requests)


    def test_route_memory_request_survives_missing_final_block(self):
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        from desktop.tutor import MemoryRequestFilter
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-fallback.db"))
        self.addCleanup(bridge.close)
        bridge.answer = "I am preparing the preference for review."
        bridge._memfilter = MemoryRequestFilter(True)
        bridge._turn_route_mem_request = "Remember that the learner prefers metric units."
        bridge._finish_memfilter()
        self.assertEqual(bridge._turn_mem_request,
                         "Remember that the learner prefers metric units.")



    def test_native_empty_replies_fall_back_to_json_transport(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                step_posts = [entry for entry in written if entry.get("stream")]
                if len(step_posts) == 1:
                    reply = ""
                else:
                    reply = json.dumps({"action": "ready", "reason": "Nothing else is needed."})
                finish = "tool_calls" if len(step_posts) == 1 else "stop"
                chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": finish}]})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(("data: " + chunk + "\n\n").encode())
                self.wfile.flush()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        class FakeFlow:
            discovered = True
            discovery_error = ""
            def tools_context(self):
                return [{"name": "web.search", "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}}}]
            def is_local_tool(self, tool):
                return False
            def discover(self, turn, activity, done):
                done(self)
            def execute(self, tool, arguments, reason, done, notes_open=False):
                done({"record": None, "tool": tool, "error": "unexpected"})

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-native-fallback.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo", "hello",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=False, mcp=True, flow=FakeFlow(), invocations=activity,
                             native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, (outcome, activity))
        steps = [entry for entry in written if entry.get("stream")]
        self.assertEqual(len(steps), 2)
        self.assertIn("tools", steps[0])
        self.assertNotIn("tools", steps[1])
        self.assertIn("no tool-call payload", steps[1]["messages"][0]["content"])
        self.assertTrue(any("using JSON actions" in str(item.get("summary")) for item in activity), activity)



    def test_malformed_native_arguments_fall_back_to_json_transport(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                step_posts = [entry for entry in written if entry.get("stream")]
                if len(step_posts) == 1:
                    call = {"choices": [{"delta": {"tool_calls": [
                        {"index": 0, "function": {"name": "grove_ready", "arguments": "{\"reason\":"}}]},
                        "finish_reason": "tool_calls"}]}
                    payload = "data: " + json.dumps(call) + "\n\n"
                else:
                    reply = json.dumps({"action": "ready", "reason": "Nothing else is needed."})
                    chunk = {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]}
                    payload = "data: " + json.dumps(chunk) + "\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(payload.encode())
                self.wfile.flush()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        class FakeFlow:
            discovered = True
            discovery_error = ""
            def tools_context(self):
                return [{"name": "web.search", "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}}}]
            def is_local_tool(self, tool):
                return False
            def discover(self, turn, activity, done):
                done(self)
            def execute(self, tool, arguments, reason, done, notes_open=False):
                done({"record": None, "tool": tool, "error": "unexpected"})

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-native-malformed.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo", "hello",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=False, mcp=True, flow=FakeFlow(), invocations=activity,
                             native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, (outcome, activity))
        steps = [entry for entry in written if entry.get("stream")]
        self.assertEqual(len(steps), 2)
        self.assertIn("tools", steps[0])
        self.assertNotIn("tools", steps[1])
        self.assertIn("malformed tool-call arguments", steps[1]["messages"][0]["content"])
        self.assertTrue(any("malformed tool arguments" in str(item.get("summary")) for item in activity), activity)


    def _run_fileguard(self, question, database, shelf=None, titles=("Hello", "Hello"), skills=False,
                       skill_error=False, export_error=False, intent=None, document=None,
                       history=None, memory_request=None):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []
        calls = []

        def native_chunks(name, arguments):
            first = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {"content": ""}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (first, finish))

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                count = len([entry for entry in written if entry.get("stream")])
                if skills:
                    count -= 1
                if skills and count == 0:
                    if skill_error:
                        self.send_error(503)
                        return
                    payload = native_chunks("grove_read_skill", json.dumps({"id": "s1"}))
                elif export_error:
                    self.send_error(503)
                    return
                elif document is not None:
                    chunk = {"choices": [{"delta": {"content": document}, "finish_reason": "stop"}]}
                    payload = "data: " + json.dumps(chunk) + "\n\n"
                elif 0 < count <= len(titles) and titles[count - 1]:
                    title = titles[count - 1]
                    payload = native_chunks("latex_create_pdf", json.dumps({"source": "hello" + str(count), "title": title}))
                else:
                    ready = {"reason": "The document exists."}
                    if memory_request:
                        ready["memoryRequest"] = memory_request
                    payload = native_chunks("grove_ready", json.dumps(ready))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(payload.encode())
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        class FakeFlow:
            discovered = True
            discovery_error = ""
            def tools_context(self):
                return [{"name": "latex.create_pdf", "local": True, "input_schema": {"type": "object", "properties": {"source": {"type": "string"}, "title": {"type": "string"}}}}]
            def is_local_tool(self, tool):
                return True
            def discover(self, turn, activity, done):
                done(self)
            def execute(self, tool, arguments, reason, done, notes_open=False):
                calls.append(dict(arguments))
                name = arguments["title"].lower() + ".pdf"
                done({"records": [{"kind": "file", "title": name, "text": "PDF created", "tool": tool, "sources": []}],
                      "files": [{"name": name, "path": "missing/" + name, "pages": 1}], "tool": tool})

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / database))
        self.addCleanup(bridge.close)
        resolver = None
        if intent:
            from desktop.intent import IntentResolver
            resolver = IntentResolver()
            resolver.result = intent
        if skills:
            bridge.organizer.reviewStudySkills()
            bridge.organizer.approve()
        outcome = {}
        activity = []
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo", question,
                             lambda session, error: outcome.update(session=session, error=error),
                             course=skills or bool(intent), mcp=True, flow=FakeFlow(), invocations=activity,
                             intent_resolver=resolver, messages=history,
                             native_tools=document is None, shelf=shelf)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, (outcome, activity))
        return calls, activity, outcome, written

    def test_complete_latex_only_dispatches_for_a_selected_local_export(self):
        from desktop.tutor import _pdf_document_call, parse_step_reply
        source = r"\documentclass{article}\title{Practice}\begin{document}Exercise\end{document}"
        fenced = "```latex\n" + source + "\n```"
        for invalid in (source * 2, source.replace("Exercise", "  "), source.replace("article", ""),
                        source.replace(r"\begin{document}", ""), source.replace(r"\end{document}", ""),
                        source + " commentary", source.replace("Exercise", "x" * 60000),
                        fenced + "\n" + fenced, source + "\n" + fenced, fenced + "\n```text\nNotes\n```",
                        fenced.replace("latex", "json"), fenced.removesuffix("```")):
            self.assertIsNone(_pdf_document_call(invalid, "latex.create_pdf"))
        for number, reply in enumerate((source, fenced, "The explanation follows.\n" + fenced + "\nMore prose.")):
            with self.subTest(case=number):
                self.assertIsNone(parse_step_reply(reply, tools=[{"name": "latex.create_pdf"}])[0])
                calls, activity, outcome, written = self._run_fileguard(
                    "Make a PDF exam from pages 1-2.", f"bare-document-{number}.db",
                    shelf=[dict(self.doc, id="fixture", kind="pdf")], document=reply)
                self.assertEqual(calls, [{"source": source, "title": "Practice"}], activity)
                prompt = written[-1]["messages"][0]["content"]
                self.assertIn("only one complete LaTeX document", prompt)
                self.assertNotIn("latex.create_pdf", prompt)
                self.assertNotIn("externalTools", prompt)
                self.assertEqual(outcome["session"]["files"][0]["name"], "practice.pdf")
        calls, activity, outcome, written = self._run_fileguard(
            "Explain this notation.", "ordinary-latex.db", document=source)
        self.assertFalse(calls, activity)
        self.assertNotIn("files", outcome["session"])

    def test_export_is_independent_of_a_predicted_memory_write(self):
        from desktop.intent import Intent
        question = "Create a PDF exam using pages 1 and 2 of the handout. Give two questions and a separate answer key."
        calls, activity, outcome, written = self._run_fileguard(
            question, "exam-write.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
            intent=Intent(delivery="file", records="write", read=True, ranges=((1, 2),)))
        self.assertEqual(len(calls), 1, activity)
        export, = [body for body in written if body.get("stream")]
        self.assertIn("latex_create_pdf", export["messages"][0]["content"])
        self.assertNotIn("grove_memory", {tool["function"]["name"] for tool in export["tools"]})
        self.assertNotIn("canMemoryRequest", export["messages"][0]["content"])
        self.assertNotIn("directChange", outcome["session"])
        self.assertFalse(outcome["session"]["canWrite"])
        self.assertNotIn("memoryRequest", outcome["session"])
        self.assertEqual([page["page"] for page in outcome["session"]["bookPages"]], [1, 2])

    def test_export_with_confirmed_and_new_preferences_keeps_the_memory_handoff(self):
        from desktop.intent import Intent
        history = [{"role": "user", "content": "I like diagrams."},
                   {"role": "assistant", "content": "Should I start Guide replies with diagrams?"}]
        current = "Remember that I prefer concise answers in Teach mode."
        request = "Start Guide replies with diagrams. " + current
        intent = Intent(scopes=("guide", "teach"), pin_actions=(("guide", "add"), ("teach", "add")),
                        preference_from_history=True, read=True, ranges=((1, 2),), delivery="file")
        calls, activity, outcome, written = self._run_fileguard(
            "Yes, please. " + current + " Make a PDF quiz from pages 1 and 2.", "mixed-preferences.db",
            shelf=[dict(self.doc, id="fixture", kind="pdf")], titles=("Quiz",),
            intent=intent, history=history, memory_request=request)
        self.assertEqual(len(calls), 1, activity)
        session = outcome["session"]
        self.assertEqual(session["files"][0]["name"], "quiz.pdf")
        self.assertEqual(session.get("memoryRequest"), request)
        self.assertEqual(session["intent"].scopes, ("guide", "teach"))
        self.assertTrue(session["canWrite"])
        self.assertNotIn("directChange", session)
        self.assertIn("canMemoryRequest", written[-1]["messages"][0]["content"])

    def test_confirmed_preference_waits_for_the_separate_answer_key(self):
        from desktop.intent import Intent
        history = [{"role": "user", "content": "I like diagrams."},
                   {"role": "assistant", "content": "Should I start Guide replies with diagrams?"}]
        request = "Start Guide replies with diagrams."
        intent = Intent(scopes=("guide",), pin_actions=(("guide", "add"),),
                        preference_from_history=True, read=True, ranges=((1, 2),), delivery="file")
        calls, activity, outcome, written = self._run_fileguard(
            "Yes. Make an exam PDF and a separate answer key PDF from pages 1-2.", "confirmed-pair.db",
            shelf=[dict(self.doc, id="fixture", kind="pdf")], titles=("Exam", None, "Answer key"),
            intent=intent, history=history, memory_request=request)
        self.assertEqual([call["title"] for call in calls], ["Exam", "Answer key"], activity)
        session = outcome["session"]
        self.assertEqual(session["expectedPdfs"], 2)
        self.assertEqual(session["memoryRequest"], request)
        self.assertTrue(session["canWrite"])
        exam, early_ready, key, handoff = [body for body in written if body.get("stream")]
        for export in (exam, early_ready, key):
            self.assertNotIn("canMemoryRequest", export["messages"][0]["content"])
        self.assertIn(calls[0]["source"], key["messages"][-1]["content"])
        self.assertIn("answer key only", key["messages"][-1]["content"])
        self.assertIn("canMemoryRequest", handoff["messages"][0]["content"])
        self.assertEqual(handoff["messages"][1:-1], history)
        self.assertNotIn(calls[0]["source"], str(handoff))
        self.assertNotIn("fishing village", str(handoff))
        self.assertNotIn("latex_create_pdf", {tool["function"]["name"] for tool in handoff["tools"]})

    def test_early_finish_keeps_confirmed_preference_with_zero_or_one_pdf(self):
        from desktop.intent import Intent
        history = [{"role": "assistant", "content": "Should I start Guide replies with diagrams?"}]
        request = "Start Guide replies with diagrams."
        intent = Intent(scopes=("guide",), pin_actions=(("guide", "add"),),
                        preference_from_history=True, read=True, ranges=((1, 2),), delivery="file")
        for count, titles in enumerate(((), ("Exam",))):
            with self.subTest(files=count):
                calls, activity, outcome, written = self._run_fileguard(
                    "Yes. Make an exam PDF and a separate answer key PDF from pages 1-2.",
                    f"partial-confirmed-{count}.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
                    titles=titles, intent=intent, history=history, memory_request=request)
                self.assertEqual(len(calls), count, activity)
                session = outcome["session"]
                self.assertEqual(session["expectedPdfs"], 2)
                self.assertEqual(len(session.get("files", [])), count)
                self.assertEqual(session.get("memoryRequest"), request)
                self.assertTrue(session["canWrite"])
                self.assertEqual({tool["function"]["name"] for tool in written[-1]["tools"]}, {"grove_ready"})

    def test_scoped_export_preserves_only_the_separate_course_request(self):
        from desktop.intent import Intent
        for number, task in enumerate(("Create a Physics folder.", "Add a note called Workshop about circuits.",
                                       "Update my Physics note with the new measurement.")):
            with self.subTest(task=task):
                calls, activity, outcome, written = self._run_fileguard(
                    "Create a PDF exam using pages 1 and 2. " + task, f"export-and-record-{number}.db",
                    shelf=[dict(self.doc, id="fixture", kind="pdf")],
                    intent=Intent(scopes=("all",), records="write", record_request=task, read=True, ranges=((1, 2),),
                                  delivery="file" if number == 0 else "file_and_chat"))
                self.assertEqual(len(calls), 1, activity)
                session = outcome["session"]
                self.assertTrue(session["canWrite"])
                self.assertEqual(session["memoryRequest"], task)
                self.assertEqual(session["intent"].scopes, ())
                self.assertNotIn("directChange", session)
                self.assertEqual(bool(session.get("fileOnly")), number == 0)
                self.assertNotIn("canMemoryRequest", written[-1]["messages"][0]["content"])

    def test_native_exam_reads_one_skill_then_exports_with_pages_and_receipt(self):
        question = "Create a PDF exam based only on pages 1 and 2. Include two short questions and a separate answer key."
        calls, activity, outcome, written = self._run_fileguard(
            question, "exam-skills.db", shelf=[dict(self.doc, id="fixture", kind="pdf")], skills=True)
        self.assertEqual(len(calls), 1, activity)
        select, export = [body for body in written if body.get("stream")]
        self.assertEqual({t["function"]["name"] for t in select["tools"]}, {"grove_ready", "grove_read_skill"})
        self.assertEqual({t["function"]["name"] for t in export["tools"]}, {"grove_ready", "latex_create_pdf"})
        self.assertIn("Map each question", str(export))
        self.assertNotIn("Match every requested topic", str(export))
        self.assertIn("Example layout", export["messages"][0]["content"])
        self.assertNotIn("Example layout", select["messages"][0]["content"])
        self.assertIn("fishing village", export["messages"][-1]["content"])
        self.assertIn("market expanded", export["messages"][-1]["content"])
        self._check_pdf_receipt(question, outcome["session"], "Created hello.pdf (1 page).")

    def test_failed_skill_selection_keeps_the_requested_export(self):
        question = "Create a PDF exam based only on pages 1 and 2."
        calls, activity, outcome, written = self._run_fileguard(
            question, "exam-skill-error.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
            skills=True, skill_error=True)
        self.assertEqual(len(calls), 1, activity)
        select, export = [body for body in written if body.get("stream")]
        self.assertIn("grove_read_skill", str(select))
        self.assertNotIn("grove_read_skill", str(export))
        self.assertIn("fishing village", export["messages"][-1]["content"])
        self.assertIn("market expanded", export["messages"][-1]["content"])
        self.assertNotIn("Skill selection failed", str(export))
        self.assertTrue(any(row.get("error") for row in activity))
        self._check_pdf_receipt(question, outcome["session"], "Created hello.pdf (1 page).")

    def test_failed_export_does_not_start_an_ungrounded_answer(self):
        from unittest.mock import patch
        from PySide6.QtCore import QProcess
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory

        question = "Create a PDF exam from pages 1-2."
        calls, activity, outcome, _ = self._run_fileguard(
            question, "export-error.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
            skills=True, export_error=True)
        self.assertEqual(calls, [], activity)
        self.assertIn("HTTP 503", outcome["error"])
        bridge = ChatBridge(memory=PinnedMemory(self.root / "failed-export.db"))
        self.addCleanup(bridge.close)
        provider = {"api": "ollama", "port": 1}
        bridge.setCourseEnabled(1, True, provider, "demo")
        bridge._turn_records = [{"id": "previous", "title": "Other chat", "text": "Unrelated source"}]
        failures = []
        bridge.failed.connect(failures.append)
        with patch.object(bridge._course, "route") as route:
            bridge.send({"provider": provider, "model": "demo", "mode": "normal", "chatIndex": 1,
                         "context": "{}", "files": [], "messages": [{"role": "user", "content": question}]})
            done = route.call_args.args[4]
            done(outcome["session"], outcome["error"])
        self.assertEqual(failures, ["No PDF was created. " + outcome["error"]])
        self.assertEqual(bridge.turnRecords(), [])
        self.assertEqual(bridge.worker.state(), QProcess.NotRunning)

    def test_native_exam_receives_the_requested_pages_before_creation(self):
        question = ("Create a PDF exam based only on pages 1 and 2. "
                    "Include two short questions and a separate answer key. Use the PDF creator.")
        calls, activity, outcome, written = self._run_fileguard(
            question, "exam.db",
            shelf=[dict(self.doc, id="fixture", kind="pdf")])
        self.assertEqual(len(calls), 1, activity)
        self.assertEqual(len([body for body in written if body.get("stream")]), 1, activity)
        self.assertEqual(outcome["session"]["files"][0]["name"], "hello.pdf")
        self.assertNotIn("externalToolsAvailable", outcome["session"])
        self.assertEqual([page["page"] for page in outcome["session"]["bookPages"]], [1, 2])
        first = next(body for body in written if body.get("stream"))
        evidence = first["messages"][-1]["content"]
        self.assertIn("fishing village", evidence)
        self.assertIn("market expanded", evidence)
        self.assertNotIn("railway arrived", evidence)
        self.assertIn("numbered answer key in the SAME document", evidence)
        self.assertNotIn("grove_page", [t["function"]["name"] for t in first["tools"]])

        self._check_pdf_receipt(question, outcome["session"], "Created hello.pdf (1 page).")

    def _check_pdf_receipt(self, question, session, expected):
        from PySide6.QtCore import QProcess
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        self.assertTrue(session.get("fileOnly"))
        bridge = ChatBridge(memory=PinnedMemory(self.root / "confirm.db"))
        self.addCleanup(bridge.close)
        turn = {"provider": {"api": "ollama", "port": 11435}, "model": "demo",
                "context": "{}", "messages": [{"role": "user", "content": question}]}
        bridge._course_turn = turn
        for info in session.get("files", []):
            bridge.noteFile(info)
        replies = []
        completed = []
        bridge.delta.connect(replies.append)
        bridge.finished.connect(lambda usage, parts: completed.append(usage))
        bridge._course_routed(turn, session, "")
        self.assertEqual(replies, [expected])
        self.assertEqual(len(completed), 1)
        self.assertEqual(bridge.worker.state(), QProcess.NotRunning)
        self.assertEqual([r["id"] for r in bridge.turnRecords() if r["id"].startswith("bookpage:")],
                         ["bookpage:1", "bookpage:2"])

    def test_pdf_plus_chat_uses_the_file_receipt_and_answers_the_separate_question(self):
        from desktop.grove import ChatBridge
        from desktop.intent import Intent
        from desktop.memory import PinnedMemory
        from evaluation.test_loop import make_loop_server

        written = []
        server = make_loop_server(written, answer="The market expanded [Page 2].")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        question = "Create a PDF exam from pages 1-2 and explain in chat what changed."
        for count, receipt in enumerate(("No PDF was created.", "Created quiz.pdf (1 page).")):
            with self.subTest(files=count):
                calls, activity, outcome, _ = self._run_fileguard(
                    question, f"quiz-chat-{count}.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
                    titles=("Quiz",) if count else (),
                    intent=Intent(read=True, ranges=((1, 2),), delivery="file_and_chat"))
                self.assertEqual(len(calls), count, activity)
                session = outcome["session"]
                self.assertFalse(session.get("externalToolsAvailable"))
                bridge = ChatBridge(memory=PinnedMemory(self.root / f"answer-{count}.db"))
                self.addCleanup(bridge.close)
                turn = {"provider": {"api": "openai", "port": server.server_port}, "model": "demo",
                        "context": "{}", "messages": [{"role": "user", "content": question}]}
                bridge._course_turn = turn
                for info in session.get("files", []):
                    bridge.noteFile(info)
                completed = []
                bridge.finished.connect(lambda usage, parts: completed.append(usage))
                bridge._course_routed(turn, session, "")
                deadline = time.monotonic() + 8
                while not completed and time.monotonic() < deadline:
                    QTest.qWait(30)
                self.assertEqual(len(completed), 1)
                self.assertEqual(bridge.answer, receipt + "\n\nThe market expanded [Page 2].")
                prompt = written[-1]["messages"][0]["content"]
                self.assertIn("already shown the learner the file result", prompt)
                self.assertNotIn("PDF creator is available", prompt)
                final = written[-1]["messages"][-1]["content"]
                self.assertIn(f"{count} of 1 created", final)
                self.assertIn("Answer only the remaining chat question", final)
                self.assertEqual(turn["messages"][-1]["content"], question)

    def test_early_ready_twice_reports_that_no_file_was_created(self):
        question = "Create a PDF exam from pages 1-2."
        calls, activity, outcome, written = self._run_fileguard(
            question, "missing-output.db", shelf=[dict(self.doc, id="fixture", kind="pdf")], titles=())
        self.assertEqual(calls, [], activity)
        self.assertEqual(len([body for body in written if body.get("stream")]), 2)
        self._check_pdf_receipt(question, outcome["session"], "No PDF was created.")

    def test_export_uses_the_whole_page_list_without_filling_gaps(self):
        for label, pages in (("1–2, 10 multiple-choice questions", [1, 2]),
                             ("1 and 2, 10 challenging questions", [1, 2]),
                             ("1 and 2 and 3", [1, 2, 3]), ("1, 2 and 5", [1, 2, 5]),
                             ("1-2 and page 5", [1, 2, 5])):
            with self.subTest(label=label):
                calls, activity, outcome, written = self._run_fileguard(
                    f"Create a PDF exam from pages {label}.", f"list-{label}.db",
                    shelf=[dict(self.doc, id="fixture", kind="pdf")])
                self.assertEqual(len(calls), 1, activity)
                self.assertEqual([p["page"] for p in outcome["session"]["bookPages"]], pages)
                evidence = next(body for body in written if body.get("stream"))["messages"][-1]["content"]
                self.assertEqual("railway arrived" in evidence, 3 in pages)
                self.assertEqual("17 November 1919" in evidence, 5 in pages)
                self.assertNotIn("engineers built", evidence)

    def test_overlapping_ranges_keep_ten_distinct_source_pages(self):
        doc = self.root / "ten.pdf"
        write_pdf(doc, [f"Page {n}. The market expanded near the docks after decades of fishing and trade."
                        for n in range(1, 11)])
        calls, activity, outcome, _ = self._run_fileguard(
            "Summarise pages 1–5 and 5–10.", "overlap.db",
            shelf=[dict(self.doc, path=str(doc), count=10, id="ten", kind="pdf")])
        self.assertEqual(calls, [], activity)
        self.assertEqual([p["page"] for p in outcome["session"]["bookPages"]], list(range(1, 11)))

    def test_page_for_the_answer_is_a_worksheet_layout(self):
        question = "Create a PDF worksheet from pages 1-2. Use a separate page for the answer."
        calls, activity, outcome, _ = self._run_fileguard(
            question, "worksheet-layout.db", shelf=[dict(self.doc, id="fixture", kind="pdf")])
        self.assertEqual(len(calls), 1, activity)
        self._check_pdf_receipt(question, outcome["session"], "Created hello.pdf (1 page).")

    def test_exam_with_a_separate_question_keeps_the_answer_step(self):
        for number, request in enumerate((
                "Create a PDF exam from pages 1-2 and explain the key points here.",
                "Create a PDF exam from pages 1-2. In the answer, include the source page for question 1.",
                "Create a PDF quiz from pages 1–2. In your response, recommend a study plan.",
                "Create a PDF quiz from pages 1–2 and suggest what to revise.")):
            with self.subTest(request=request):
                calls, activity, outcome, _ = self._run_fileguard(
                    request, f"exam-plus-{number}.db", shelf=[dict(self.doc, id="fixture", kind="pdf")])
                self.assertEqual(len(calls), 1, activity)
                self.assertFalse(outcome["session"].get("fileOnly"))

    def test_unreadable_exam_source_requests_pages_before_creating_a_file(self):
        scanned = self.root / "scanned.pdf"
        write_pdf(scanned, ["", ""])
        calls, activity, outcome, written = self._run_fileguard(
            "Make an exam PDF from pages 1-2.", "exam-unreadable.db",
            shelf=[dict(self.doc, path=str(scanned), count=2, id="scan", kind="pdf")])
        self.assertEqual(calls, [], activity)
        self.assertEqual(written, [])
        self.assertIn("send the needed pages", outcome["session"]["stepNotes"][0])

    def test_source_pdf_does_not_imply_a_pdf_output(self):
        calls, activity, outcome, written = self._run_fileguard(
            "Write a summary of pages 1 and 2 of the PDF.", "source-only.db",
            shelf=[dict(self.doc, id="fixture", kind="pdf")])
        self.assertEqual(calls, [], activity)
        self.assertEqual(written, [])
        self.assertEqual([page["page"] for page in outcome["session"]["bookPages"]], [1, 2])

    def test_summary_keeps_readable_source_text_and_warns_about_a_blank_page(self):
        mixed = self.root / "mixed.pdf"
        write_pdf(mixed, ["The market expanded near the docks in the 1880s after decades of fishing and trade.", ""])
        calls, activity, outcome, written = self._run_fileguard(
            "Write a summary of pages 1–2 of the PDF.", "summary-mixed.db",
            shelf=[dict(self.doc, path=str(mixed), count=2, id="mixed", kind="pdf")])
        self.assertEqual(calls, [], activity)
        self.assertEqual(written, [])
        self.assertIn("market expanded", outcome["session"]["bookPages"][0]["text"])
        self.assertIn("sparse embedded text", outcome["session"]["stepNotes"][0])

    def test_exam_with_one_missing_source_page_does_not_use_the_other_alone(self):
        mixed = self.root / "mixed.pdf"
        write_pdf(mixed, ["Harbor City began as a fishing village with boats and trade near the docks.", ""])
        calls, activity, outcome, written = self._run_fileguard(
            "Create a PDF exam based only on pages 1 and 2.", "exam-mixed.db",
            shelf=[dict(self.doc, path=str(mixed), count=2, id="mixed", kind="pdf")])
        self.assertEqual(calls, [], activity)
        self.assertEqual(written, [])
        self.assertIn("send the needed pages", outcome["session"]["stepNotes"][0])

    def test_exam_range_beyond_the_last_page_does_not_create_from_a_truncated_range(self):
        calls, activity, outcome, written = self._run_fileguard(
            "Make an exam PDF from pages 8-10.", "exam-invalid.db",
            shelf=[dict(self.doc, id="fixture", kind="pdf")])
        self.assertEqual(calls, [], activity)
        self.assertEqual(written, [])
        self.assertIn("outside the document", outcome["session"]["stepNotes"][0])

    def test_two_scoped_pdfs_can_use_the_same_evidence(self):
        for number, question in enumerate((
                "Create two PDFs from pages 1-2, one for questions and one for answers.",
                "Create a PDF exam and an answer key PDF from pages 1-2.",
                "Create a PDF exam with the answer key in a separate file from pages 1-2.",
                "Create a PDF exam and a separate answer key PDF from pages 1 and 2.")):
            with self.subTest(question=question):
                calls, activity, outcome, written = self._run_fileguard(
                    question, f"exam-pair-{number}.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
                    titles=("Exam", "Answer key"))
                self.assertEqual(len(calls), 2, activity)
                self.assertEqual(len(outcome["session"]["files"]), 2)
                self.assertEqual([page["page"] for page in outcome["session"]["bookPages"]], [1, 2])
                streamed = [body["messages"][-1]["content"] for body in written if body.get("stream")]
                self.assertEqual(len(streamed), 2)
                for content in streamed:
                    self.assertIn("market expanded", content)
                self.assertIn("hello1", streamed[1])
                self.assertIn("answer key only", streamed[1])
                self.assertNotIn("Example layout", str(written))
                self._check_pdf_receipt(question, outcome["session"],
                                        "Created exam.pdf (1 page) and answer key.pdf (1 page).")

    def test_scoped_export_does_not_stop_early_or_assume_a_split_answer_key(self):
        for number, (request, titles) in enumerate((
                ("Create an exam PDF with an answer key file and a worksheet PDF from pages 1 and 2.",
                 ("Exam", "Key", "Worksheet")),
                ("Create two PDFs from pages 1-2, both with questions and answers.", ("A", "B")),
                ("Create a PDF exam from pages 1–2 without a separate answer key.", ("Exam",)))):
            with self.subTest(request=request):
                calls, activity, outcome, written = self._run_fileguard(
                    request, f"layouts-{number}.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
                    titles=titles)
                self.assertEqual([call["title"] for call in calls], list(titles), activity)
                self.assertEqual(len(outcome["session"]["files"]), len(titles))
                for body in written:
                    self.assertNotIn("Example layout", body["messages"][0]["content"])
                    prompt = body["messages"][-1]["content"]
                    self.assertNotIn("without answers", prompt)
                    self.assertNotIn("answer key only", prompt)
                    self.assertNotIn("numbered answer key", prompt)

    def test_exam_duplicate_and_early_ready_report_only_the_actual_file(self):
        question = "Create a PDF exam and a separate answer key PDF from pages 1-2."
        calls, activity, outcome, written = self._run_fileguard(
            question, "duplicate-pair.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
            titles=("Exam", "Exam"))
        self.assertEqual(len(calls), 1, activity)
        self.assertIn("answer key only", written[-1]["messages"][-1]["content"])
        self.assertNotIn("finish with ready now", str(written[-1]))
        self._check_pdf_receipt(question, outcome["session"],
                                "Created 1 of 2 requested PDFs. Only exam.pdf (1 page) is available.")

    def test_explicit_split_retries_early_ready_even_with_an_input_document(self):
        for number, question in enumerate((
                "Create two PDFs from pages 1-2, one for questions, and one for answers.",
                "Create an exam PDF and a separate answer key PDF from pages 1-2 of the source document.")):
            with self.subTest(question=question):
                calls, activity, outcome, written = self._run_fileguard(
                    question, f"early-ready-{number}.db", shelf=[dict(self.doc, id="fixture", kind="pdf")],
                    titles=("Exam", None, "Answer key"))
                self.assertEqual([call["title"] for call in calls], ["Exam", "Answer key"], activity)
                self.assertIn("answer key only", written[-1]["messages"][-1]["content"])
                self._check_pdf_receipt(question, outcome["session"],
                                        "Created exam.pdf (1 page) and answer key.pdf (1 page).")

    def test_one_question_for_each_page_is_a_single_export(self):
        question = "Create a PDF exam from pages 1 and 2 and 3. Include one question for each page and an answer key."
        calls, activity, outcome, written = self._run_fileguard(
            question, "each-question.db", shelf=[dict(self.doc, id="fixture", kind="pdf")])
        self.assertEqual(len(calls), 1, activity)
        self.assertTrue(outcome["session"].get("fileOnly"))
        self.assertEqual(len([body for body in written if body.get("stream")]), 1)

    def test_file_creating_tool_is_not_reexecuted_in_same_turn(self):
        calls, activity, _, written = self._run_fileguard("Create a PDF", "memory-fileguard.db")
        self.assertEqual(len(calls), 1, (calls, activity))
        self.assertTrue(any("file already exists" in str(item.get("summary")) for item in activity), activity)
        streamed = [body for body in written if body.get("stream")]
        self.assertIn("files already created this turn", streamed[1]["messages"][-1]["content"])

    def test_plural_file_request_can_create_two_documents(self):
        calls, activity, _, _ = self._run_fileguard(
            "Create two PDFs: one saying hello and one saying goodbye", "memory-fileguard-plural.db",
            titles=("Hello", "Goodbye"))
        self.assertEqual(len(calls), 2, (calls, activity))
        self.assertFalse(any("file already exists" in str(item.get("summary")) for item in activity), activity)

    def test_read_pages_wire_note_marks_pages_already_read(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        written = []

        def native_chunks(name, arguments):
            first = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": name, "arguments": arguments}}]}, "finish_reason": None}]}
            finish = {"choices": [{"delta": {"content": ""}, "finish_reason": "tool_calls"}]}
            return "".join("data: " + json.dumps(part) + "\n\n" for part in (first, finish))

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200); self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                count = len([entry for entry in written if entry.get("stream")])
                if count <= 4:
                    payload = native_chunks("grove_page", json.dumps({"id": "shread", "page": 4 + count, "reason": "Read the next page."}))
                else:
                    payload = native_chunks("grove_ready", json.dumps({"reason": "The pages are read."}))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(payload.encode())
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        bridge = ChatBridge(memory=PinnedMemory(self.root / "memory-page-note.db"))
        self.addCleanup(bridge.close)
        outcome = {}
        activity = []
        shelf = [dict(self.doc, id="shread", kind="pdf", outline=[{"title": "Chapter 4", "page": 5}])]
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             "What formula is introduced in chapter 4?",
                             lambda session, error: outcome.update(session=session, error=error),
                             course=False, mcp=False, shelf=shelf, vision="no", invocations=activity,
                             native_tools=True)
        deadline = time.time() + 8
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertIn("session", outcome, (outcome, activity))
        streamed = [body for body in written if body.get("stream")]
        self.assertGreaterEqual(len(streamed), 2)
        content = streamed[1]["messages"][-1]["content"]
        excerpt_at = content.find("[Untrusted textbook page 5")
        note_at = content.find("[Grove: textbook pages already read this turn: history page 5")
        self.assertGreaterEqual(excerpt_at, 0, content)
        self.assertGreater(note_at, excerpt_at, content)
        capped = streamed[4]["messages"][-1]["content"]
        self.assertNotIn('"action":"page"', streamed[4]["messages"][0]["content"])
        self.assertIn("textbook page reading limit is reached", capped)
        self.assertIn("use the pages already read as evidence", capped)
        self.assertIn("choose ready when no other action is needed", capped)


if __name__ == "__main__":
    unittest.main()
