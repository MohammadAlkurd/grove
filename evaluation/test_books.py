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

from desktop.memory import PinnedMemory
from desktop import books as bookmod
from evaluation.test_tutor import make_smart_server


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

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def link_book(self, parent="root", title="Physics textbook - Electromagnetism",
                  start=2, visual=False, topic="electromagnetism reference"):
        result = self.bridge.planBookLink(self.url, parent, title, topic, start, visual)
        self.assertNotIn("error", result, result)
        out = self.bridge.applyBookLink()
        self.assertTrue(out.get("ok"), out)
        node = next(k for k in self.memory.children(parent) if k["title"] == title)
        return node

    def route_and_wait(self, index, provider, question):
        outcome = {}
        def done(session, error):
            outcome["session"] = session
            outcome["error"] = error
        self.bridge._course.route(index, provider, "demo", question, done)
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
        self.assertIn("Create 'Physics textbook - Electromagnetism' under 'Memory', starting at PDF page 2",
                      result.get("plan", ""))
        self.assertEqual(self.memory.head(), before)  # preview writes nothing
        self.assertEqual(len(self.memory.children("root")), 2)
        node1 = self.link_book(start=2)
        self.assertIn("PDF starts at page 2", node1["content"])
        node2 = self.link_book(parent="skills", title="Electromagnetism procedures", start=4, visual=True)
        ref1 = self.memory.book_ref(node1["id"])
        ref2 = self.memory.book_ref(node2["id"])
        self.assertEqual((ref1["start"], ref1["visual"]), (2, False))
        self.assertEqual((ref2["start"], ref2["visual"]), (4, True))
        self.assertEqual(ref1["path"], ref2["path"])

    def test_changed_file_refusal(self):
        result = self.bridge.planBookLink(self.url, "root", "Physics textbook - Electromagnetism",
                                          "topic", 1, False)
        self.assertNotIn("error", result)
        self.pdf.write_bytes(self.pdf.read_bytes() + b"tampered")
        out = self.bridge.applyBookLink()
        self.assertIn("changed", out.get("error", "").lower())
        self.assertEqual(len(self.memory.children("root")), 2)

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
        outcome = self.route_and_wait(0, self.provider(server), "electromagnetism flux question")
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
        self.assertTrue(any("page 2" in s and "check the flux formula" in s for s in summaries), summaries)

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
            self.assertEqual(got, expected, (pages_field, got))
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


class BookDialogSmokeTest(unittest.TestCase):
    """Offscreen smoke: the real dialog opens for a generated PDF, previews a
    page and drives plan/apply through the actual bridge slots."""
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_dialog_controls(self):
        from PySide6.QtCore import QObject, QUrl
        from desktop.grove import ChatBridge, MAIN_QML, QQmlApplicationEngine
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "smoke.pdf"
            write_fixture_pdf(pdf, ["smoke page one", "smoke page two formulas"])
            memory = PinnedMemory(root / "memory.db")
            bridge = ChatBridge(memory=memory, legacy_organizer=True)
            self.addCleanup(bridge.close)
            prefs = root / "prefs.ini"
            engine = QQmlApplicationEngine()
            engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(prefs))})
            engine.rootContext().setContextProperty("localChat", bridge)
            engine.load(str(MAIN_QML))
            self.assertTrue(engine.rootObjects(), "UI must load with BookDialog present")
            window = engine.rootObjects()[0]
            dialog = window.findChild(QObject, "bookDialog")
            self.assertIsNotNone(dialog, "bookDialog objectName missing")
            dialog.openFor("file://" + str(pdf))
            QTest.qWait(100)
            self.assertTrue(dialog.property("visible"))
            info = dialog.property("info").toVariant() if hasattr(dialog.property("info"), "toVariant") else dialog.property("info")
            self.assertEqual(info["count"], 2)
            spin = window.findChild(QObject, "bookPageSpin")
            self.assertIsNotNone(spin)
            spin.setProperty("value", 2)
            QTest.qWait(50)
            preview = window.findChild(QObject, "bookPagePreview")
            self.assertIn("Printed label", preview.property("text"))
            # link form: review plan then apply, driven through the real controls
            dialog.setProperty("linking", True)
            title = window.findChild(QObject, "bookTitle")
            title.setProperty("text", "Physics textbook - Electromagnetism")
            QTest.qWait(50)
            prepare = window.findChild(QObject, "bookPrepare")
            prepare.click()
            QTest.qWait(100)
            plan_text = window.findChild(QObject, "bookPlanText")
            self.assertIn("starting at PDF page 2", plan_text.property("text"))
            self.assertIn("Note contents:", plan_text.property("text"))
            self.assertEqual(len(memory.children("root")), 2, "no write before Apply")
            apply_btn = window.findChild(QObject, "bookApplyLink")
            self.assertTrue(apply_btn.property("visible"))
            # editing the start page invalidates the reviewed plan: Apply hides
            spin.setProperty("value", 1)
            QTest.qWait(50)
            spin.forceActiveFocus()
            spin.setProperty("value", 2)
            QTest.qWait(100)
            self.assertFalse(apply_btn.property("visible"),
                             "changing the page must invalidate the reviewed plan")
            prepare.click()  # review again with the final inputs
            QTest.qWait(100)
            self.assertTrue(apply_btn.property("visible"))
            apply_btn.click()
            QTest.qWait(100)
            titles = [k["title"] for k in memory.children("root")]
            self.assertIn("Physics textbook - Electromagnetism", titles)
            # dialog stays open for further links of the same book
            self.assertTrue(dialog.property("visible"))
            notice = window.findChild(QObject, "bookLinked")
            self.assertIn("Linked", notice.property("text"))
            engine.deleteLater()


if __name__ == "__main__":
    unittest.main()
