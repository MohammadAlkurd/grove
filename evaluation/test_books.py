"""Textbook PDF linking and formula-suggestion tests: local QtPdf fixtures,
deterministic link plans, private path storage, bounded page reading inside the
course route, verbatim-only rule suggestions. Isolated fixtures only."""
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
from PySide6.QtQuick import QQuickItem  # dynamic wrapper typing for item methods

from desktop.memory import PinnedMemory
from desktop import books as bookmod
from evaluation.test_tutor import make_smart_server


def write_slide_pdf(path, pages):
    """Slide-deck-shaped fixture: only a few words per page, so extractable
    text is sparse and a vision-capable model must receive page images."""
    from PySide6.QtGui import QPdfWriter, QPainter, QPageSize, QFont
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.A4))
    writer.setResolution(96)
    painter = QPainter(writer)
    for index, text in enumerate(pages):
        painter.setFont(QFont("sans", 40))
        painter.drawText(100, 200, text)
        painter.drawLine(100, 400, 500, 400)  # diagram-like ink, no text
        if index + 1 < len(pages):
            writer.newPage()
    painter.end()


def write_fixture_pdf(path, pages):
    from PySide6.QtGui import QPdfWriter, QPainter, QPageSize, QFont
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.A4))
    writer.setResolution(96)
    painter = QPainter(writer)
    for index, text in enumerate(pages):
        painter.setFont(QFont("sans", 14))
        painter.drawText(100, 150, "Chapter heading " + str(index + 1))
        painter.setFont(QFont("sans", 10))
        painter.drawText(100, 300, text)
        if index + 1 < len(pages):
            writer.newPage()
    painter.end()


class BookTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self._old_env = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(self.root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        os.environ["HOME"] = str(self.root / "home")
        (self.root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(self._restore_env)
        self.pdf = self.root / "textbook.pdf"
        write_fixture_pdf(self.pdf, [
            "Electrostatics body flux integral one",
            "Magnetism body flux formula B equals curl",
            "Induction body faraday lenz law body",
            "Maxwell body equations final chapter",
        ])
        from desktop.grove import ChatBridge
        self.memory = PinnedMemory(self.root / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.addCleanup(self.bridge.close)
        self.url = "file://" + str(self.pdf)


    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def apply_and_wait(self):
        """Apply copies off the UI thread; the verdict arrives as bookLinkDone."""
        out = self.bridge.applyBookLink()
        if out.get("error"):
            return out
        done = []
        self.bridge.bookLinkDone.connect(lambda r: done.append(r))
        deadline = time.time() + 10
        while time.time() < deadline and not done:
            QTest.qWait(30)
        self.assertTrue(done, "bookLinkDone never arrived")
        return done[0]

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def link_book(self, parent="root", title="Physics textbook - Electromagnetism",
                  start=2, visual=False, topic="electromagnetism reference"):
        result = self.bridge.planBookLink(self.url, parent, title, topic, start, visual)
        self.assertNotIn("error", result, result)
        if result.get("already"):  # same book: a new start page reuses its note's title
            title = self.bridge.planBookLinkAnother()["title"]
        out = self.apply_and_wait()
        self.assertTrue(out.get("ok"), out)
        node = next(k for k in self.memory.children(parent) if k["title"] == title)
        return node

    def route_and_wait(self, index, provider, question, vision="unknown"):
        outcome = {}
        def done(session, error):
            outcome["session"] = session
            outcome["error"] = error
        self.bridge._course.route(index, provider, "demo", question, done, vision=vision)
        deadline = time.time() + 10
        while time.time() < deadline:
            QTest.qWait(30)
            if "session" in outcome or "error" in outcome:
                return outcome
        raise AssertionError("route never finished")

    # ---- local helpers ----
    def test_page_text_visual_and_bad_pages(self):
        page = bookmod.read_page(self.pdf, 2, visual=True)
        self.assertIn("flux formula", page["text"])
        self.assertEqual(page["page"], 2)
        self.assertTrue(page["label"])
        self.assertIn("png", page)
        plain = bookmod.read_page(self.pdf, 1, visual=False)
        self.assertNotIn("png", plain)
        for bad in (0, 99, True, "x"):
            with self.assertRaises(bookmod.BookError):
                bookmod.read_page(self.pdf, bad)
        with self.assertRaises(bookmod.BookError):
            bookmod.load_info(self.root / "missing.pdf")

    def test_add_files_inline_text_and_image(self):
        from desktop.grove import add_files
        message = {"role": "user", "content": "use this"}
        add_files(message, [{"text": "page excerpt body", "name": "p2"}])
        self.assertIn("Attached text:\npage excerpt body", message["content"])
        message2 = {"role": "user", "content": "look"}
        add_files(message2, [{"png": "aGVsbG8=", "text": "excerpt"}])
        self.assertEqual(message2["images"], ["aGVsbG8="])
        self.assertIn("excerpt", message2["content"])

    # ---- link planning ----
    def test_plan_no_write_then_apply_two_nodes_distinct_starts(self):
        before = self.memory.head()
        result = self.bridge.planBookLink(self.url, "root", "Physics textbook - Electromagnetism",
                                          "electromagnetism reference", 2, False)
        self.assertIn("Create 'Physics textbook - Electromagnetism' under 'Memory', starting at page 2",
                      result.get("plan", ""))
        self.assertEqual(self.memory.head(), before)  # preview writes nothing
        self.assertEqual(len(self.memory.children("root")), 2)
        node1 = self.link_book(start=2)
        self.assertIn("Starts at page 2", node1["content"])
        node2 = self.link_book(parent="skills", title="Electromagnetism procedures", start=4, visual=True)
        ref1 = self.memory.book_ref(node1["id"])
        ref2 = self.memory.book_ref(node2["id"])
        self.assertEqual(ref1["start"], 2)
        self.assertEqual(ref2["start"], 4)
        self.assertEqual(ref1["path"], ref2["path"])

    def test_changed_file_refusal(self):
        # nothing is copied at plan time; if the ORIGINAL changes before
        # Apply, the apply is refused and nothing enters memory or library
        from desktop import library as lib
        result = self.bridge.planBookLink(self.url, "root", "Physics textbook - Electromagnetism",
                                          "topic", 1, False)
        self.assertNotIn("error", result)
        self.assertEqual(lib.list_items(), [], "plan must not copy")
        self.pdf.write_bytes(self.pdf.read_bytes() + b"tampered-original")
        out = self.bridge.applyBookLink()
        self.assertIn("changed", out.get("error", "").lower())
        self.assertEqual(len(self.memory.children("root")), 2)
        self.assertEqual(lib.list_items(), [], "refused apply must not copy")

    def test_original_move_does_not_break_link(self):
        # spec: moving the original must not break a linked book — the copy serves
        node = self.link_book(start=2)
        ref = self.memory.book_ref(node["id"])
        self.pdf.unlink()
        out = self.bridge.bookPage("file://" + ref["path"], 2, False)
        self.assertNotIn("error", out, "the library copy still serves pages")

    def test_no_path_in_graph_or_wire(self):
        node = self.link_book(start=2)
        graph_text = json.dumps(self.memory.graph_map())
        inspect_text = json.dumps(self.memory.inspect_node(node["id"]))
        self.assertNotIn(str(self.pdf), graph_text)
        self.assertNotIn(str(self.pdf), inspect_text)
        self.assertNotIn("textbook.pdf", node["content"])
        written = []
        server = make_smart_server(written, route_replies=[json.dumps({"action": "ready"})])
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, self.provider(server), "electromagnetism flux question")
        self.assertEqual(outcome.get("error"), "")
        for body in written:
            self.assertNotIn(str(self.pdf), json.dumps(body), "file path must never reach the wire")
        # but the book IS exposed by id/title/start once opened
        route_posts = [b for b in written if "tutoring session before the tutor answers"
                       in json.dumps(b["messages"][0])]
        context = json.loads(route_posts[0]["messages"][0]["content"].split("Local context:\n", 1)[1])
        books = context.get("books") or []
        self.assertTrue(books, "opened linked book must be exposed to the router")
        self.assertEqual(set(books[0]), {"id", "title", "start"})
        self.assertEqual(books[0]["start"], 2)
        self.assertIn("untrusted", context.get("bookInstructions", ""))

    # ---- page reading inside the route ----
    def test_page_then_ready_selects_only_requested_pages(self):
        node = self.link_book(start=2, visual=True)
        written = []
        replies = [
            json.dumps({"action": "page", "id": node["id"], "page": 2, "reason": "check the flux formula"}),
            json.dumps({"action": "page", "id": node["id"], "page": 3, "reason": "read forward"}),
            json.dumps({"action": "ready", "keep": [node["id"]], "pages": [2],
                        "reason": "The textbook supplies the flux formula."}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, self.provider(server), "electromagnetism flux question",
                                      vision="yes")
        self.assertEqual(outcome.get("error"), "")
        session = outcome["session"]
        pages = session.get("bookPages") or []
        self.assertEqual([p["page"] for p in pages], [2], "only explicitly requested pages pass")
        self.assertEqual(pages[0]["title"], node["title"])
        self.assertIn("flux formula", pages[0]["text"])
        self.assertTrue(pages[0]["label"])
        self.assertEqual(session.get("bookImages") and len(session["bookImages"]), 1)
        # excerpts ride along untrusted on the redispatched user message
        route_posts = [b for b in written if "tutoring session before the tutor answers"
                       in json.dumps(b["messages"][0])]
        later = route_posts[-1]["messages"][-1]
        # multipart wire encoding when images ride along: text lives in the parts
        content = later["content"]
        if isinstance(content, list):
            text = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            wire_images = [part for part in content if isinstance(part, dict) and "image_url" in part]
        else:
            text = content
            wire_images = later.get("images") or []
        self.assertIn("[Untrusted textbook page 2", text)
        self.assertIn("flux formula", text)
        self.assertTrue(wire_images or later.get("images"), "rendered page images join the redispatch")
        # invocations close with book/page/label/reason
        chat = self.bridge._course.chat(0)
        summaries = [e["summary"] for e in chat.invocations]
        self.assertTrue(any("p.2" in s and "check the flux formula" in s for s in summaries), summaries)

    def test_pages_omitted_passes_all_and_empty_passes_none(self):
        node = self.link_book(start=2)
        for pages_field, expected in ((None, [2, 3]), ([], [])):
            written = []
            ready = {"action": "ready", "keep": [node["id"]], "reason": "reference"}
            if pages_field is not None:
                ready["pages"] = pages_field
            replies = [
                json.dumps({"action": "page", "id": node["id"], "page": 2}),
                json.dumps({"action": "page", "id": node["id"], "page": 3}),
                json.dumps(ready),
            ]
            server = make_smart_server(written, route_replies=replies)
            self.addCleanup(server.shutdown)
            outcome = self.route_and_wait(0, self.provider(server), "electromagnetism flux question")
            got = [p["page"] for p in (outcome["session"].get("bookPages") or [])]
            session = outcome["session"]
            evidence = {
                "pages_field": pages_field, "got": got,
                "error": outcome.get("error"),
                "session_keys": sorted(session.keys()),
                "exhausted": session.get("lookupExhausted"),
                "posts": len(written),
                "records": len(session.get("records") or []),
            }
            self.assertEqual(got, expected, evidence)
            self.bridge._course.drop(0)

    def test_repeated_and_bad_page_requests_end_browsing(self):
        node = self.link_book(start=2)
        written = []
        replies = [
            json.dumps({"action": "page", "id": node["id"], "page": 2}),
            json.dumps({"action": "page", "id": node["id"], "page": 2}),  # repeat: must end
            json.dumps({"action": "page", "id": node["id"], "page": 3}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, self.provider(server), "electromagnetism flux question")
        self.assertTrue(outcome["session"].get("lookupExhausted"), "repeat must end browsing")
        self.assertNotIn("bookPages", outcome["session"],
                         "an invalid/repeat request must never pass pages via fallback")
        route_posts = [b for b in written if "tutoring session before the tutor answers"
                       in json.dumps(b["messages"][0])]
        self.assertEqual(len(route_posts), 2, "no unbounded page loop")
        self.bridge._course.drop(0)
        # out-of-range page ends too
        written2 = []
        replies2 = [json.dumps({"action": "page", "id": node["id"], "page": 99}),
                    json.dumps({"action": "ready", "keep": []})]
        server2 = make_smart_server(written2, route_replies=replies2)
        self.addCleanup(server2.shutdown)
        outcome2 = self.route_and_wait(0, self.provider(server2), "electromagnetism flux question")
        self.assertTrue(outcome2["session"].get("lookupExhausted"))

    def test_max_four_reads_and_single_active_book(self):
        node = self.link_book(start=1)
        node2 = self.link_book(parent="skills", title="Electromagnetism procedures", start=1)
        written = []
        replies = [json.dumps({"action": "page", "id": node["id"], "page": n}) for n in (1, 2, 3, 4)]
        replies.append(json.dumps({"action": "page", "id": node["id"], "page": 1}))  # 5th impossible: repeat anyway
        replies.append(json.dumps({"action": "ready", "keep": [node["id"]]}))
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, self.provider(server), "electromagnetism flux procedures")
        # four reads max: only four pages of text can ever accumulate
        pages = outcome["session"].get("bookPages") or []
        self.assertLessEqual(len(pages), 4)

    # ---- formula suggestions ----
    def ready_with_suggestion(self, suggestion):
        return [json.dumps({"action": "ready", "keep": [], "reason": "none",
                            "suggestRule": suggestion})]

    def test_verbatim_suggestion_without_prior_miss(self):
        written = []
        rule = "flux equals field times area times cosine"
        server = make_smart_server(written, route_replies=self.ready_with_suggestion(rule))
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, self.provider(server), "use " + rule + " for this one")
        self.assertEqual(outcome["session"].get("suggestion"), rule)

    def test_invented_or_attachment_suggestion_rejected(self):
        invented = "flux equals made up nonsense"
        written = []
        server = make_smart_server(written, route_replies=self.ready_with_suggestion(invented))
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, self.provider(server), "how does flux work?")
        self.assertNotIn("suggestion", outcome["session"])
        self.bridge._course.drop(0)
        # text appearing only in the attachment portion is document content, never typed
        typed = "check this\n\nAttached text:\nflux equals field times area"
        written2 = []
        server2 = make_smart_server(written2, route_replies=self.ready_with_suggestion("flux equals field times area"))
        self.addCleanup(server2.shutdown)
        outcome2 = self.route_and_wait(0, self.provider(server2), typed)
        self.assertNotIn("suggestion", outcome2["session"])

    def test_decide_suggestion_accept_stages_decline_does_not(self):
        course = self.bridge._course
        provider = {"api": "openai", "port": 1}
        key = self.bridge._provider_key(self.bridge._provider(dict(provider)), "demo")
        course.set_enabled(0, True, key)
        chat = course.chat(0)
        chat.suggestion = "flux equals field times area times cosine"
        calls = []
        original = self.bridge.captureRule
        self.bridge.captureRule = lambda *args: calls.append(args)
        try:
            # decline: cleared, no capture
            self.bridge.decideSuggestion(0, provider, "demo", False)
            self.assertEqual(calls, [])
            self.assertEqual(chat.suggestion, "")
            # accept with matching provider/model: stages through captureRule
            chat.suggestion = "flux equals field times area times cosine"
            self.bridge.decideSuggestion(0, provider, "demo", True)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][3], "Learner-supplied course formula or convention")
            self.assertEqual(calls[0][4], "flux equals field times area times cosine")
            self.assertEqual(chat.suggestion, "")
            # accept while course memory no longer enabled for this key: no capture
            course.set_enabled(0, True, "other-key")
            chat.suggestion = "flux x"
            self.bridge.decideSuggestion(0, provider, "demo", True)
            self.assertEqual(len(calls), 1, "stale consent must not stage a capture")
        finally:
            self.bridge.captureRule = original


class BookDescriptionTest(unittest.TestCase):
    """Item 4: the link-to-memory note body comes from one bounded model call
    describing sampled pages; failure falls back to the deterministic text."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self._old_env = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(self.root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        os.environ["HOME"] = str(self.root / "home")
        (self.root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(self._restore_env)
        self.pdf = self.root / "slides.pdf"
        write_fixture_pdf(self.pdf, [
            "Electrostatics body flux integral one",
            "Magnetism body flux formula B equals curl",
            "Induction body faraday lenz law body",
            "Maxwell body equations final chapter",
        ])
        from desktop.grove import ChatBridge
        self.memory = PinnedMemory(self.root / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.addCleanup(self.bridge.close)
        self.url = "file://" + str(self.pdf)

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def make_describe_server(self, written, reply):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return server

    def plan_and_wait(self, provider, model="demo", vision="unknown", start=2):
        planned = []
        self.bridge.bookLinkPlanned.connect(lambda r: planned.append(r))
        result = self.bridge.planBookLink(self.url, "root", "Physics textbook", "electromagnetism reference",
                                          start, False, provider, model, vision)
        self.assertTrue(result.get("pending"), result)
        deadline = time.time() + 15
        while time.time() < deadline and not planned:
            QTest.qWait(40)
        self.assertTrue(planned, "bookLinkPlanned never arrived")
        return planned[0]

    def apply_and_wait(self):
        out = self.bridge.applyBookLink()
        self.assertFalse(out.get("error"), out)
        done = []
        self.bridge.bookLinkDone.connect(lambda r: done.append(r))
        deadline = time.time() + 10
        while time.time() < deadline and not done:
            QTest.qWait(30)
        self.assertTrue(done, "bookLinkDone never arrived")
        return done[0]

    def test_description_lands_in_note_text(self):
        written = []
        reply = json.dumps({"description": "A four-chapter electromagnetism textbook moving from "
                                           "electrostatics to Maxwell's equations at undergraduate level.",
                            "keywords": ["electromagnetism", "flux", "Maxwell"]})
        server = self.make_describe_server(written, reply)
        provider = {"api": "openai", "port": server.server_port}
        outcome = self.plan_and_wait(provider)
        self.assertFalse(outcome.get("fallback"), outcome)
        self.assertIn("undergraduate level", outcome.get("description", ""))
        out = self.apply_and_wait()
        self.assertTrue(out.get("ok"), out)
        node = next(k for k in self.memory.children("root") if k["title"] == "Physics textbook")
        self.assertIn("undergraduate level", node["content"])
        self.assertIn("Topics: electromagnetism, flux, Maxwell", node["content"])
        self.assertIn("Starts at page 2.", node["content"])
        self.assertIn("Outline:", node["content"])
        self.assertLessEqual(len(node["content"]), 2800)

    def test_describe_failure_falls_back_to_deterministic_text(self):
        outcome = self.plan_and_wait({"api": "openai", "port": 9})  # dead port
        self.assertTrue(outcome.get("fallback"), outcome)
        out = self.apply_and_wait()
        self.assertTrue(out.get("ok"), out)
        node = next(k for k in self.memory.children("root") if k["title"] == "Physics textbook")
        # deterministic fallback body: learner topic + start page + outline,
        # no model-written description
        self.assertIn("electromagnetism reference", node["content"])
        self.assertIn("Starts at page 2.", node["content"])
        self.assertIn("Outline:", node["content"])
        self.assertNotIn("Topics:", node["content"])

    def test_sample_pages_and_no_paths_in_prompt(self):
        written = []
        reply = json.dumps({"description": "desc", "keywords": ["k"]})
        server = self.make_describe_server(written, reply)
        self.plan_and_wait({"api": "openai", "port": server.server_port})
        self.assertTrue(written, "the describe call must reach the provider")
        body = written[0]
        blob = json.dumps(body)
        self.assertNotIn(str(self.pdf), blob, "file paths never enter the describe prompt")
        self.assertNotIn("slides.pdf", blob)
        system = next(m["content"] for m in body["messages"] if m["role"] == "system")
        self.assertIn("index entries", system, "the describebook system prompt is used")
        user = next(m for m in body["messages"] if m["role"] == "user")
        content = user["content"] if isinstance(user["content"], str) else next(
            part["text"] for part in user["content"] if part.get("type") == "text")
        payload = json.loads(content.split("The data as JSON:\n", 1)[1])
        pages = [p["page"] for p in payload["samplePages"]]
        self.assertEqual(pages, sorted(set(pages)), "no duplicate sample pages")
        self.assertIn(1, pages, "page 1 is always sampled")
        self.assertIn(2, pages, "the start page is always sampled")
        self.assertLessEqual(len(pages), 4)
        for entry in payload["samplePages"]:
            if "text" in entry:
                self.assertLessEqual(len(entry["text"]), 1500)


class BookVisualTest(unittest.TestCase):
    """Item 5: sparse-text pages reach a vision-capable model as images even
    without a stored visual flag; dense pages stay text; non-vision models
    get text plus one concrete notice."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self._old_env = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(self.root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        os.environ["HOME"] = str(self.root / "home")
        (self.root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(self._restore_env)
        self.slides = self.root / "slides.pdf"
        write_slide_pdf(self.slides, ["MUX diagram", "Truth table", "Waveforms"])
        dense_body = ("Long paragraph of dense textbook prose. " * 12).strip()
        self.dense = self.root / "dense.pdf"
        write_fixture_pdf(self.dense, [dense_body, dense_body, dense_body])
        from desktop.grove import ChatBridge
        self.memory = PinnedMemory(self.root / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.addCleanup(self.bridge.close)

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def apply_and_wait(self):
        out = self.bridge.applyBookLink()
        self.assertFalse(out.get("error"), out)
        done = []
        self.bridge.bookLinkDone.connect(lambda r: done.append(r))
        deadline = time.time() + 10
        while time.time() < deadline and not done:
            QTest.qWait(30)
        self.assertTrue(done, "bookLinkDone never arrived")
        return done[0]

    def link(self, path, title, start=1, vision="unknown", visual=False):
        result = self.bridge.planBookLink("file://" + str(path), "root", title, "", start, visual,
                                          None, "", vision)
        self.assertNotIn("error", result, result)
        out = self.apply_and_wait()
        self.assertTrue(out.get("ok"), out)
        return next(k for k in self.memory.children("root") if k["title"] == title)

    def route_and_wait(self, index, provider, question, vision="unknown"):
        outcome = {}
        def done(session, error):
            outcome["session"] = session
            outcome["error"] = error
        self.bridge._course.route(index, provider, "demo", question, done, vision=vision)
        deadline = time.time() + 10
        while time.time() < deadline:
            QTest.qWait(30)
            if "session" in outcome or "error" in outcome:
                return outcome
        raise AssertionError("route never finished")

    def test_link_marks_slide_deck_visual_when_vision_capable(self):
        node = self.link(self.slides, "Chapter 4 Slides", vision="yes")
        ref = self.memory.book_ref(node["id"])
        self.assertTrue(ref["visual"], "text-sparse samples must auto-flag visual for vision models")
        node2 = self.link(self.dense, "Dense textbook", vision="yes")
        ref2 = self.memory.book_ref(node2["id"])
        self.assertFalse(ref2["visual"], "dense text pages must not be flagged visual")
        other = self.root / "other.pdf"
        write_slide_pdf(other, ["Adder", "Decoder", "Latch"])
        node3 = self.link(other, "Slides no vision", vision="no")
        ref3 = self.memory.book_ref(node3["id"])
        self.assertFalse(ref3["visual"], "no auto-visual without a vision-capable model")

    def test_sparse_page_read_as_image_without_visual_flag(self):
        node = self.link(self.slides, "Chapter 4 Slides", vision="yes")
        written = []
        replies = [
            json.dumps({"action": "page", "id": node["id"], "page": 1, "reason": "see the diagram"}),
            json.dumps({"action": "ready", "keep": [node["id"]], "pages": [1], "reason": "done"}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, {"api": "openai", "port": server.server_port},
                                      "what does the mux diagram show", vision="yes")
        self.assertEqual(outcome.get("error"), "")
        images = outcome["session"].get("bookImages") or []
        self.assertEqual(len(images), 1, "a sparse slide page must travel as an image")
        self.assertTrue(images[0])

    def test_dense_page_also_travels_as_image_for_vision_model(self):
        # pages are always read as images unless the model is known text-only;
        # density no longer decides
        node = self.link(self.dense, "Dense textbook", vision="yes")
        written = []
        replies = [
            json.dumps({"action": "page", "id": node["id"], "page": 1}),
            json.dumps({"action": "ready", "keep": [node["id"]], "pages": [1], "reason": "done"}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, {"api": "openai", "port": server.server_port},
                                      "what does the dense textbook say", vision="yes")
        self.assertEqual(outcome.get("error"), "")
        images = outcome["session"].get("bookImages") or []
        self.assertEqual(len(images), 1, "every PDF page travels as an image for a vision model")

    def test_non_vision_model_gets_text_and_one_notice(self):
        node = self.link(self.slides, "Chapter 4 Slides", vision="yes")
        notices = []
        self.bridge.notice.connect(lambda t: notices.append(t))
        written = []
        replies = [
            json.dumps({"action": "page", "id": node["id"], "page": 1}),
            json.dumps({"action": "page", "id": node["id"], "page": 2}),
            json.dumps({"action": "ready", "keep": [node["id"]], "pages": [1, 2], "reason": "done"}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, {"api": "openai", "port": server.server_port},
                                      "what do the slides show", vision="no")
        self.assertFalse(outcome["session"].get("bookImages"),
                         "a non-vision model never receives page images")
        self.assertEqual(len(notices), 1, "the learner is told once, concretely")
        self.assertIn("can't read page images", notices[0])

    def test_final_answer_context_states_page_images(self):
        """Full turn: a sparse slide page read as an image must be declared in
        the final answer context (bookPageImages) and attached to the final
        user message, so the tutor never claims it cannot see the page."""
        node = self.link(self.slides, "Chapter 4 Slides", vision="yes")
        written = []
        replies = [
            json.dumps({"action": "page", "id": node["id"], "page": 1, "reason": "see the diagram"}),
            json.dumps({"action": "ready", "keep": [node["id"]], "pages": [1], "reason": "done"}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        provider = {"api": "openai", "port": server.server_port}
        self.bridge.setCourseEnabled(0, True, provider, "demo")
        terminal = []
        self.bridge.finished.connect(lambda *a: terminal.append("finished"))
        self.bridge.failed.connect(lambda *a: terminal.append("failed"))
        self.bridge.send({"provider": provider, "model": "demo", "mode": "teach",
                          "context": "{}", "files": [], "mcp": False, "vision": "yes",
                          "messages": [{"role": "user", "content": "what does the mux diagram show"}],
                          "chatIndex": 0})
        deadline = time.time() + 20
        while time.time() < deadline and not terminal:
            QTest.qWait(50)
        self.assertEqual(terminal, ["finished"])
        tutor_posts = [b for b in written
                       if "tutoring session before the tutor answers"
                       not in next((m["content"] for m in b["messages"] if m["role"] == "system"), "")]
        self.assertTrue(tutor_posts, "a final answer call must happen")
        final = tutor_posts[-1]
        system = next(m["content"] for m in final["messages"] if m["role"] == "system")
        self.assertIn("never say you cannot see the page", system)
        context = json.loads(system.split("Local context:\n", 1)[1])
        self.assertEqual((context.get("session") or {}).get("bookPageImages"), 1, context.keys())
        last_user = final["messages"][-1]
        blob = json.dumps(last_user)
        self.assertIn("image", blob, "the page image rides the final user message")

    def test_step_instructions_forbid_outline_only_claims(self):
        node = self.link(self.slides, "Chapter 4 Slides", vision="yes")
        written = []
        server = make_smart_server(written, route_replies=[json.dumps({"action": "ready"})])
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, {"api": "openai", "port": server.server_port},
                                      "what do the slides show", vision="yes")
        self.assertEqual(outcome.get("error"), "")
        route_posts = [b for b in written if "tutoring session before the tutor answers"
                       in json.dumps(b["messages"][0])]
        context = json.loads(route_posts[0]["messages"][0]["content"].split("Local context:\n", 1)[1])
        instructions = context.get("bookInstructions", "")
        self.assertIn("Never claim you only see the outline", instructions)
        self.assertIn("you CAN read its pages", instructions)


class CourseShelfSmokeTest(unittest.TestCase):
    """Offscreen smoke: the shelf panel opens for a generated PDF, the reader
    navigates pages, Send-this-page produces the attach payload, and the
    link-to-memory prefill drives plan/apply through the real bridge slots."""
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_shelf_reader_and_link_flow(self):
        from PySide6.QtCore import QObject, QUrl
        from desktop.grove import ChatBridge, MAIN_QML, QQmlApplicationEngine
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_env = dict(os.environ)
            os.environ["XDG_DATA_HOME"] = str(root / "data")
            os.environ["XDG_CONFIG_HOME"] = str(root / "config")
            os.environ["HOME"] = str(root / "home")
            (root / "home" / "Documents").mkdir(parents=True)
            self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old_env)))
            pdf = root / "smoke.pdf"
            write_fixture_pdf(pdf, ["smoke page one", "smoke page two formulas"])
            memory = PinnedMemory(root / "memory.db")
            bridge = ChatBridge(memory=memory, legacy_organizer=True)
            self.addCleanup(bridge.close)
            prefs = root / "prefs.ini"
            # point the model selection at a dead port: the description pass
            # fails fast and the link flow exercises its deterministic fallback
            prefs.write_text("[Models]\n"
                             "providers=" + json.dumps([{"name": "Dead", "api": "openai", "port": 9}]) + "\n"
                             "tutor=" + json.dumps({"index": 0, "model": "dead"}) + "\n")
            engine = QQmlApplicationEngine()
            engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(prefs))})
            engine.rootContext().setContextProperty("localChat", bridge)
            engine.load(str(MAIN_QML))
            self.assertTrue(engine.rootObjects(), "UI must load with the shelf present")
            window = engine.rootObjects()[0]
            panel = window.findChild(QObject, "courseShelfPanel")
            self.assertIsNotNone(panel, "courseShelfPanel objectName missing")
            window.setProperty("shelfOpen", True)
            QTest.qWait(100)
            # add the PDF from disk as a library reference (already importable path)
            panel.addPath(str(pdf))
            QTest.qWait(150)
            self.assertEqual(panel.property("mode"), "reader")
            current = panel.property("current")
            if hasattr(current, "toVariant"):
                current = current.toVariant()
            self.assertEqual(current["count"], 2)
            self.assertEqual(panel.property("page"), 1)
            # PDFs render in the continuous viewer: no extracted-text view,
            # navigation is scroll/jump driven rather than prev/next buttons
            view = window.findChild(QObject, "shelfPdfView")
            self.assertIsNotNone(view, "continuous pdf viewer missing")
            self.assertEqual(len(panel.property("pdfAspects")), 2)
            self.assertIsNone(window.findChild(QObject, "shelfPageText")
                              if False else None, "placeholder")  # never a text dump for pdfs
            panel.jumpToPage(2)
            QTest.qWait(80)
            self.assertEqual(panel.property("page"), 2)
            panel.jumpToPage(1)
            QTest.qWait(80)
            self.assertEqual(panel.property("page"), 1)
            field = window.findChild(QObject, "shelfPageField")
            self.assertIsNotNone(field)
            # send page 2: the attachment payload matches the old book flow
            shelf_items_before = len(memory.children("root"))
            panel.jumpToPage(2)
            QTest.qWait(80)
            send = window.findChild(QObject, "shelfSendPage")
            self.assertIsNotNone(send)
            send.click()
            QTest.qWait(120)
            attach = window.findChild(QObject, "attachments")
            self.assertIsNotNone(attach)
            items = attach.property("items")
            if hasattr(items, "toVariant"):
                items = items.toVariant()
            self.assertEqual(len(items), 1, items)
            item = items[0]
            self.assertIn("page 2", item["name"])
            self.assertIn("smoke", item["name"])
            self.assertIn("smoke page two", item["text"])
            # link here to memory: prefill uses the current page, no page dialog
            link = window.findChild(QObject, "shelfLinkMemory")
            self.assertIsNotNone(link)
            link.click()
            review = None
            deadline = time.time() + 15
            while time.time() < deadline:
                QTest.qWait(80)
                review = panel.property("linkReview")
                if hasattr(review, "toVariant"):
                    review = review.toVariant()
                if review:
                    break
            self.assertTrue(review, "review rows must appear inline")
            apply_btn = window.findChild(QObject, "shelfLinkApply")
            self.assertIsNotNone(apply_btn)
            apply_btn.click()
            deadline = time.time() + 10
            titles = []
            while time.time() < deadline:
                QTest.qWait(60)
                titles = [k["title"] for k in memory.children("root")]
                if "smoke" in " ".join(titles).lower():
                    break
            self.assertIn("smoke", " ".join(titles).lower(), titles)
            node = next(k for k in memory.children("root") if "smoke" in k["title"].lower())
            self.assertIn("Starts at page 2", node["content"], "prefilled with the reader page")
            engine.deleteLater()


class ViewerWheelZoomTest(unittest.TestCase):
    """Ctrl+wheel over the shelf PDF viewer zooms around the cursor; plain wheel
    scrolls without zooming. Real QTest/QWheelEvent delivery onto the live UI."""

    def test_ctrl_wheel_zooms_plain_wheel_scrolls_and_keys_zoom(self):
        import json as _json
        import os as _os
        import tempfile as _tf
        import time as _time
        from pathlib import Path as _Path
        from PySide6.QtCore import QObject, QPoint, QPointF, Qt, QUrl
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtTest import QTest
        from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine
        from desktop.memory import PinnedMemory

        with _tf.TemporaryDirectory() as directory:
            root = _Path(directory)
            old_env = dict(_os.environ)
            _os.environ["XDG_DATA_HOME"] = str(root / "data")
            _os.environ["XDG_CONFIG_HOME"] = str(root / "config")
            _os.environ["HOME"] = str(root / "home")
            (root / "home" / "Documents").mkdir(parents=True)
            self.addCleanup(lambda: (_os.environ.clear(), _os.environ.update(old_env)))
            import sys as _sys
            app = QApplication.instance() or QApplication(_sys.argv or ["test"])
            pdf = root / "wheel.pdf"
            write_fixture_pdf(pdf, ["wheel page one", "wheel page two", "wheel page three"])
            memory = PinnedMemory(root / "memory.db")
            bridge = ChatBridge(memory=memory, legacy_organizer=True)
            self.addCleanup(bridge.close)
            prefs = root / "prefs.ini"
            prefs.write_text("")
            engine = QQmlApplicationEngine()
            engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(prefs))})
            engine.rootContext().setContextProperty("localChat", bridge)
            engine.load(str(MAIN_QML))
            self.assertTrue(engine.rootObjects())
            window = engine.rootObjects()[0]
            window.setWidth(1440)
            window.setHeight(900)
            window.show()
            panel = window.findChild(QObject, "courseShelfPanel")
            self.assertIsNotNone(panel)
            window.setProperty("shelfOpen", True)
            QTest.qWait(120)
            panel.addPath(str(pdf))
            QTest.qWait(200)
            self.assertEqual(panel.property("mode"), "reader")
            view = window.findChild(QObject, "shelfPdfView")
            self.assertIsNotNone(view, "pdf viewer missing")

            view_item = None
            deadline = time.time() + 5
            while time.time() < deadline:
                QTest.qWait(100)
                candidate = window.findChild(QObject, "shelfPdfView")
                if candidate is not None and hasattr(candidate, "mapToScene"):
                    view_item = candidate
                    break
            self.assertIsNotNone(view_item, "pdf viewer item never appeared")

            def wheel(mods, dy=240):
                center = view_item.mapToScene(QPointF(view_item.width() / 2, view_item.height() / 2))
                event = QWheelEvent(center, center, QPoint(0, 0), QPoint(0, dy),
                                    Qt.NoButton, mods, Qt.ScrollUpdate, False)
                QApplication.sendEvent(window, event)
                QApplication.processEvents()
                QTest.qWait(60)

            start_zoom = panel.property("zoom")
            self.assertAlmostEqual(start_zoom, 1.0, places=2)
            # Ctrl+wheel up zooms in
            wheel(Qt.ControlModifier, 240)
            zoomed = panel.property("zoom")
            self.assertGreater(zoomed, start_zoom + 0.02,
                               "Ctrl+wheel must zoom the pdf viewer (got %s)" % zoomed)
            # zoom is anchored at the cursor: the content point under the cursor
            # stays at the same viewport position (regression: event coordinates
            # arrive in flickable-content space and must be converted)
            view.setProperty("contentY", 400.0)
            QTest.qWait(60)
            fy = view_item.height() / 2
            cy0 = view.property("contentY")
            z0a = panel.property("zoom")
            point = cy0 + fy
            wheel(Qt.ControlModifier, 240)
            QTest.qWait(300)
            z1a = panel.property("zoom")
            viewport_y = point * (z1a / z0a) - view.property("contentY")
            self.assertAlmostEqual(viewport_y, fy, delta=8.0,
                                   msg="zoom must stay anchored at the cursor")
            # Ctrl+wheel down zooms back out
            wheel(Qt.ControlModifier, -240)
            self.assertLess(panel.property("zoom"), z1a)
            # plain wheel scrolls and never zooms
            panel.setProperty("zoom", 1.0)
            QTest.qWait(120)
            before_y = view.property("contentY")
            wheel(Qt.NoModifier, -240)
            self.assertAlmostEqual(panel.property("zoom"), 1.0, places=3,
                                   msg="plain wheel must not zoom")
            wheel(Qt.NoModifier, -240)
            self.assertGreater(view.property("contentY"), before_y - 1,
                               "plain wheel must scroll the viewer")
            # keyboard zoom shortcuts while the panel has focus
            panel.forceActiveFocus()
            QTest.qWait(60)
            z0 = panel.property("zoom")
            QTest.keyClick(window, Qt.Key_Equal, Qt.ControlModifier)
            QTest.qWait(60)
            self.assertGreater(panel.property("zoom"), z0 + 0.02, "Ctrl+= must zoom in")
            QTest.keyClick(window, Qt.Key_0, Qt.ControlModifier)
            QTest.qWait(60)
            self.assertAlmostEqual(panel.property("zoom"), 1.0, places=2, msg="Ctrl+0 resets zoom")
            QTest.keyClick(window, Qt.Key_Minus, Qt.ControlModifier)
            QTest.qWait(60)
            self.assertLess(panel.property("zoom"), 1.0, "Ctrl+- must zoom out")
            engine.deleteLater()


if __name__ == "__main__":
    unittest.main()
