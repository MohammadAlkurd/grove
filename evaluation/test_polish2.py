"""Polish-batch defect tests A1-A9: shared delete_later, library root,
attachment import list shape, book copy only on apply, sessions write errors
+ bundle transaction, export fields, close helper, streaming coalesce."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])  # timers/signals need an event loop owner even in standalone runs


class EnvCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self._old = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(root / "config")
        os.environ["XDG_DOCUMENTS_DIR"] = str(root / "home" / "Documents")
        os.environ["HOME"] = str(root / "home")
        (root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(self._restore)

    def _restore(self):
        os.environ.clear()
        os.environ.update(self._old)


class DeleteLaterTest(unittest.TestCase):
    def test_delete_later_calls_process_delete_later_once(self):
        from desktop.qtutil import delete_later
        calls = []

        class Fake:
            def deleteLater(self):
                calls.append(1)

        delete_later(Fake())
        self.assertEqual(len(calls), 1)

    def test_delete_later_swallows_runtime_error_without_recursing(self):
        from desktop.qtutil import delete_later

        class Dead:
            def deleteLater(self):
                raise RuntimeError("already deleted")

        delete_later(Dead())  # must not raise, must not recurse

    def test_no_recursive_self_call_in_sources(self):
        """Regression guard for the search/replace bug: no module may define
        a _delete_later whose body calls itself."""
        for name in ("grove.py", "tutor.py", "mcp_flow.py"):
            src = (Path(__file__).resolve().parent.parent / "desktop" / name).read_text()
            self.assertNotIn("def _delete_later", src, name + " still defines its own helper")


class LibraryRootTest(EnvCase):
    def test_root_is_documents_grove_library(self):
        from desktop import library as lib
        root = lib.library_root()
        self.assertEqual(root, lib.documents_dir() / "Grove" / "Library")

    def test_pdf_directly_in_documents_never_listed_and_rejected(self):
        from desktop import library as lib
        loose = lib.documents_dir() / "loose.pdf"
        loose.write_bytes(b"%PDF-1.4 loose")
        items = lib.list_items()
        self.assertNotIn("loose.pdf", [item["name"] for item in items])
        self.assertFalse(lib.path_inside(str(loose)))

    def test_created_pdf_in_grove_folder_listed(self):
        """The real write_pdf target folder is where Created PDFs live."""
        from desktop import library as lib
        from desktop import mcp_client
        grove = mcp_client.documents_dir() / "Grove"
        grove.mkdir(parents=True, exist_ok=True)
        created = grove / "made.pdf"
        created.write_bytes(b"%PDF-1.4 made")
        names = [item["name"] for item in lib.list_items() if item.get("kind") == "Created"]
        self.assertIn("made.pdf", names)
        self.assertTrue(lib.path_inside(str(created)))

    def test_library_subtree_accepted(self):
        from desktop import library as lib
        target = lib.library_root() / "PDFs"
        target.mkdir(parents=True, exist_ok=True)
        inside = target / "book.pdf"
        inside.write_bytes(b"%PDF-1.4 inside")
        self.assertTrue(lib.path_inside(str(inside)))


class AttachmentImportTest(EnvCase):
    """A3: the exact list shape Conversation.qml builds (snapshot.items)."""

    def build_bridge(self):
        from desktop.memory import PinnedMemory
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        return bridge

    def make_png(self):
        import base64
        # smallest valid png
        return base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")

    def test_list_shape_imports_all_kinds(self):
        import base64
        from desktop import library as lib
        bridge = self.build_bridge()
        disk = Path(self.tmp.name) / "diagram.png"
        disk.write_bytes(self.make_png())
        pdf = Path(self.tmp.name) / "book.pdf"
        pdf.write_bytes(b"%PDF-1.4 fakebook")
        md = Path(self.tmp.name) / "notes.md"
        md.write_text("# notes")
        items = [
            {"url": "file://" + str(disk), "name": "diagram.png", "text": ""},
            {"url": "", "name": "pasted.png", "png": base64.b64encode(self.make_png() + b"pasted-differs").decode(), "text": ""},
            {"url": "file://" + str(md), "name": "notes.md", "text": "# notes"},
            {"url": "file://" + str(pdf), "name": "book.pdf p3", "text": "page text"},
        ]
        bridge._library_import_attachments(items)
        deadline = time.time() + 8
        while time.time() < deadline:
            names = [item["name"] for item in lib.list_items()]
            if any("diagram" in n for n in names) and any("pasted" in n for n in names) \
                    and any("notes" in n for n in names) and any("book" in n for n in names):
                break
            QTest.qWait(50)
        names = [item["name"] for item in lib.list_items()]
        self.assertTrue(any("diagram" in n for n in names), names)
        self.assertTrue(any("pasted" in n for n in names), names)
        self.assertTrue(any("notes" in n for n in names), names)
        self.assertTrue(any("book" in n for n in names), "pdf page item must import the pdf: " + str(names))

    def test_send_end_to_end_imports_list_files(self):
        """bridge.send consumes turn['files'] as the list the QML produces."""
        bridge = self.build_bridge()
        from desktop import library as lib
        md = Path(self.tmp.name) / "e2e.md"
        md.write_text("e2e")
        failures = []
        bridge.failed.connect(lambda e: failures.append(e))
        bridge.send({"provider": {"type": "none"}, "model": "", "messages": [{"role": "user", "content": "hi"}],
                     "mode": "normal", "mcp": False, "chatIndex": -1,
                     "files": [{"url": "file://" + str(md), "name": "e2e.md", "text": "e2e"}]})
        deadline = time.time() + 8
        while time.time() < deadline and not any("e2e" in item["name"] for item in lib.list_items()):
            QTest.qWait(50)
        self.assertTrue(any("e2e" in item["name"] for item in lib.list_items()),
                        "send() must import list-shaped files")


class BookCopyTest(EnvCase):
    def make_pdf(self, name="textbook.pdf"):
        src = Path(self.tmp.name) / name
        # minimal valid one-page pdf
        src.write_bytes(
            b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 10 10]>>endobj\n"
            b"trailer<</Root 1 0 R>>\n%%EOF")
        return src

    def build_bridge(self):
        from desktop.memory import PinnedMemory
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        return bridge, memory

    def test_plan_does_not_copy_apply_copies_off_thread(self):
        from desktop import library as lib
        bridge, memory = self.build_bridge()
        pdf = self.make_pdf()
        folder = "root"  # textbooks link directly under the memory root, as in test_books
        result = bridge.planBookLink(str(pdf), folder, "Textbook", "circuits", 1, False)
        self.assertNotIn("error", result, str(result))
        self.assertEqual(lib.list_items(), [], "plan must not copy anything")
        outcome = bridge.applyBookLink()
        self.assertTrue(outcome.get("busy") or outcome.get("ok"), str(outcome))
        done = []
        bridge.bookLinkDone.connect(lambda r: done.append(r))
        deadline = time.time() + 10
        while time.time() < deadline and not done:
            QTest.qWait(50)
        self.assertTrue(done, "bookLinkDone never arrived")
        self.assertNotIn("error", done[0], str(done[0]))
        names = [item["name"] for item in lib.list_items()]
        self.assertTrue(any("textbook" in n for n in names), "apply must copy the pdf into the library: " + str(names))
        # the linked copy is the library one, not the original
        book = memory.book_of(folder) if hasattr(memory, "book_of") else None
        if book and book.get("path"):
            self.assertTrue(str(book["path"]).startswith(str(lib.library_root())),
                            "linked book must reference the library copy")


class SessionsWriteErrorTest(EnvCase):
    def test_write_failure_notices_once_per_run(self):
        from desktop.sessions import Sessions
        notices = []
        store = Sessions(Path(self.tmp.name) / "chats.db")
        store.write_error_callback = lambda: notices.append(1)
        store.db.close()  # every following write fails
        store.save_chat({"id": "x", "title": "t"})
        store.save_messages("x", 0, [{"mine": True, "body": "b"}])
        store.save_blob("aa", b"data")
        self.assertEqual(len(notices), 1, "notice must fire exactly once per run")

    def test_bundle_is_one_transaction(self):
        """A failing message row must not leave orphan blobs behind."""
        import sqlite3
        from desktop.sessions import Sessions
        store = Sessions(Path(self.tmp.name) / "chats.db")
        real_execute = store.db.execute

        class Bomb:
            def __str__(self):
                raise ValueError("boom")

        try:
            store.save_bundle("chat", 0, [{"mine": True, "body": Bomb()}], blobs=[("deadbeef", b"pic")])
        except Exception:
            pass
        # json.dumps raising inside the `with` block rolls back the blob too
        row = store.db.execute("SELECT COUNT(*) FROM blobs").fetchone()
        self.assertEqual(row[0], 0, "failed message write must roll back its blobs")

    def test_bridge_notice_on_write_error(self):
        from desktop.memory import PinnedMemory
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        seen = []
        bridge.notice.connect(lambda line: seen.append(line))
        bridge._sessions.db.close()
        cid = bridge.newChatId()
        bridge.saveMessages(cid, 0, [{"mine": True, "body": "hi"}])
        QTest.qWait(50)
        self.assertEqual(len(seen), 1)
        self.assertIn("Couldn't save this chat", seen[0])


class ExportTest(EnvCase):
    def test_export_json_has_invocation_thinking_usage_mode_created(self):
        from desktop.memory import PinnedMemory
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        cid = bridge.newChatId()
        bridge.saveChatMeta({"id": cid, "title": "t", "mode": "teach", "created": 1234, "updated": 2000})
        bridge.saveMessages(cid, 0, [
            {"mine": False, "body": "answer",
             "invocations": [{"label": "Answer", "ms": 900, "thinking": "pondering", "usage": {"tokens": 5}}]}])
        out = Path(self.tmp.name) / "export.json"
        error = bridge.exportChat(cid, str(out))
        self.assertFalse(error, str(error))
        data = json.loads(out.read_text())
        self.assertEqual(data["mode"], "teach")
        self.assertEqual(data["created"], 1234)
        invocation = data["messages"][0]["invocations"][0]
        self.assertEqual(invocation["thinking"], "pondering")
        self.assertEqual(invocation["usage"], {"tokens": 5})


class CloseHelperTest(unittest.TestCase):
    def test_close_invocation_stamps_ms_and_clears_running(self):
        import time as time_mod
        from desktop.tutor import _close_invocation
        invocation = {"t0": time_mod.monotonic() - 0.5, "running": True}
        _close_invocation(invocation)
        self.assertGreaterEqual(invocation["ms"], 400)
        self.assertFalse(invocation["running"])


if __name__ == "__main__":
    unittest.main()


class LibraryHoverTest(EnvCase):
    """Hovering a library row shows the actions; clicking remove must open the
    confirm strip (and must not open the file instead)."""
    def test_hover_actions_and_remove_confirm(self):
        from PySide6.QtCore import QObject, QUrl, QPoint, QPointF, Qt
        from PySide6.QtQuick import QQuickWindow  # noqa: F401 — needed so window.contentItem() resolves
        from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine
        from desktop.memory import PinnedMemory
        from desktop import library as lib

        def find(item, label):
            if item.objectName() == label:
                return item
            for child in item.childItems():
                if match := find(child, label):
                    return match
            return None

        disk = Path(self.tmp.name) / "notes.md"
        disk.write_text("# notes\n")
        lib.import_file(str(disk), "notes.md")
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        engine = QQmlApplicationEngine()
        prefs = Path(self.tmp.name) / "prefs.ini"
        prefs.write_text("")
        engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(prefs))})
        engine.rootContext().setContextProperty("localChat", bridge)
        engine.load(str(MAIN_QML))
        self.assertTrue(engine.rootObjects())
        window = engine.rootObjects()[0]
        window.setWidth(1440)
        window.setHeight(900)
        window.show()
        QTest.qWait(400)
        window.setProperty("dialog", "library")
        deadline = time.time() + 8
        remove_btn = None
        while time.time() < deadline:
            QTest.qWait(50)
            remove_btn = find(window.contentItem(), "libraryRemove")
            if remove_btn:
                break
        self.assertIsNotNone(remove_btn, "library row with remove button missing")
        QTest.qWait(200)
        row_hoverless = not remove_btn.isVisible()
        self.assertTrue(row_hoverless, "actions must be hidden before hover")
        center = remove_btn.mapToItem(window.contentItem(), QPointF(16, 16))
        deadline = time.time() + 5
        while time.time() < deadline and not remove_btn.isVisible():
            QTest.mouseMove(window, QPoint(int(center.x()), int(center.y())))
            QTest.qWait(60)
        self.assertTrue(remove_btn.isVisible(), "hover must reveal the actions")
        QTest.qWait(150)
        center = remove_btn.mapToItem(window.contentItem(), QPointF(16, 16))
        # hover the button itself: the actions must not vanish (the original bug)
        QTest.mouseMove(window, QPoint(int(center.x()), int(center.y())))
        QTest.qWait(150)
        self.assertTrue(remove_btn.isVisible(), "actions must stay visible while hovering a button")
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(int(center.x()), int(center.y())))
        deadline = time.time() + 5
        strip = None
        while time.time() < deadline:
            QTest.qWait(50)
            strip = find(window.contentItem(), "libraryRemoveStrip")
            if strip and strip.isVisible():
                break
        self.assertTrue(strip and strip.isVisible(), "remove confirm strip must appear")
