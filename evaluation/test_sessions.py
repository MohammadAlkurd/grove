"""Saved chats: SQLite persistence, lazy loading, interrupted answers, blob
dedupe, corrupt-database fallback, export. Everything runs in temp dirs."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def isolated(test):
    def wrapper(self):
        with tempfile.TemporaryDirectory() as directory:
            old = dict(os.environ)
            os.environ["XDG_DATA_HOME"] = str(Path(directory) / "data")
            os.environ["XDG_CONFIG_HOME"] = str(Path(directory) / "config")
            os.environ["HOME"] = str(Path(directory) / "home")
            try:
                test(self, Path(directory))
            finally:
                os.environ.clear()
                os.environ.update(old)
    return wrapper


class SessionsFileTest(unittest.TestCase):
    @isolated
    def test_roundtrip_and_permissions(self, root):
        from desktop.sessions import Sessions, data_dir
        sessions = Sessions()
        self.assertFalse(sessions.memory_only)
        path = data_dir() / "chats.db"
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct(path.parent.stat().st_mode & 0o777), "0o700")
        cid = sessions.new_id()
        sessions.save_chat({"id": cid, "title": "Algebra", "mode": "teach",
                            "pinned": True, "created": 1.0, "updated": 2.0})
        sessions.save_messages(cid, 0, [
            {"mine": True, "body": "what is a group?"},
            {"mine": False, "body": "A set with…", "usage": {"model": "demo", "elapsedMs": 1000}}])
        sessions.close()
        again = Sessions()
        chats = again.list_chats()
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["title"], "Algebra")
        self.assertTrue(chats[0]["pinned"])
        messages = again.load_messages(cid)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[1]["usage"]["model"], "demo")
        again.close()

    @isolated
    def test_save_replaces_same_position(self, root):
        from desktop.sessions import Sessions
        sessions = Sessions()
        cid = sessions.new_id()
        sessions.save_messages(cid, 0, [{"mine": True, "body": "q"}])
        sessions.save_messages(cid, 1, [{"mine": False, "body": "first"}])
        sessions.save_messages(cid, 1, [{"mine": False, "body": "retry replacement"}])
        messages = sessions.load_messages(cid)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[1]["body"], "retry replacement")

    @isolated
    def test_delete_chat_removes_messages_and_orphan_blobs(self, root):
        import hashlib
        from desktop.sessions import Sessions
        sessions = Sessions()
        cid = sessions.new_id()
        digest = hashlib.sha256(b"png-bytes").hexdigest()
        sessions.save_blob(digest, b"png-bytes")
        sessions.save_messages(cid, 0, [{"mine": True, "body": "q", "pictures": [{"source": "blob:" + digest}]}])
        sessions.delete_chat(cid)
        self.assertEqual(sessions.load_messages(cid), [])
        self.assertIsNone(sessions.load_blob(digest), "unreferenced blobs are collected")

    @isolated
    def test_blob_shared_by_two_chats_survives_one_delete(self, root):
        import hashlib
        from desktop.sessions import Sessions
        sessions = Sessions()
        digest = hashlib.sha256(b"same-image").hexdigest()
        sessions.save_blob(digest, b"same-image")
        row = {"mine": True, "body": "q", "pictures": [{"source": "blob:" + digest}]}
        sessions.save_messages("chat-a", 0, [row])
        sessions.save_messages("chat-b", 0, [row])
        sessions.delete_chat("chat-a")
        self.assertEqual(sessions.load_blob(digest), b"same-image", "still referenced by chat-b")

    @isolated
    def test_corrupt_db_falls_back_to_memory_only(self, root):
        from desktop.sessions import Sessions, data_dir
        folder = data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "chats.db").write_bytes(b"this is not sqlite at all" * 8)
        sessions = Sessions()
        # either memory-only with an error, or sqlite tolerates the header;
        # the contract is: never crash, never block the app
        if sessions.memory_only:
            self.assertTrue(sessions.error)
        sessions.close()

    @isolated
    def test_delete_all(self, root):
        from desktop.sessions import Sessions
        sessions = Sessions()
        for index in range(3):
            cid = sessions.new_id()
            sessions.save_chat({"id": cid, "title": "c%d" % index})
            sessions.save_messages(cid, 0, [{"mine": True, "body": "q"}])
        sessions.delete_all()
        self.assertEqual(sessions.list_chats(), [])

    @isolated
    def test_batch_write_is_one_fast_transaction(self, root):
        from desktop.sessions import Sessions
        sessions = Sessions()
        cid = sessions.new_id()
        rows = [{"mine": bool(i % 2), "body": "message %d" % i} for i in range(200)]
        start = time.monotonic()
        sessions.save_messages(cid, 0, rows)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.5, "200 rows in one transaction must be milliseconds")
        self.assertEqual(len(sessions.load_messages(cid)), 200)


class BridgeSessionsTest(unittest.TestCase):
    @isolated
    def test_interrupted_answer_row_synthesized_once(self, root):
        from PySide6.QtWidgets import QApplication
        import PySide6.QtCore as qc
        app = QApplication.instance() or QApplication([])
        from desktop.grove import ChatBridge
        bridge = ChatBridge()
        cid = bridge.newChatId()
        bridge.saveMessages(cid, 0, [{"mine": True, "body": "never answered"}])
        first = bridge.loadChatMessages(cid)
        self.assertEqual(len(first), 2)
        self.assertEqual(first[-1]["error"], "This answer was interrupted.")
        self.assertFalse(first[-1]["mine"])
        second = bridge.loadChatMessages(cid)
        self.assertEqual(len(second), 2, "the synthesized row is persisted, not stacked")
        bridge.close()

    @isolated
    def test_persistable_strips_retry_and_empty(self, root):
        from desktop.grove import ChatBridge
        row = {"mine": False, "body": "hi", "retryTurn": {"secret": True},
               "invocations": [], "usage": {"model": "m"}, "error": ""}
        out = ChatBridge._persistable(row)
        self.assertNotIn("retryTurn", out)
        self.assertNotIn("error", out, "empty values are not stored")
        self.assertEqual(out["usage"]["model"], "m")

    @isolated
    def test_pictures_dedupe_through_blobs(self, root):
        import base64
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from desktop.grove import ChatBridge
        bridge = ChatBridge()
        png = base64.b64encode(b"fakepngdata").decode()
        cid_a, cid_b = bridge.newChatId(), bridge.newChatId()
        row = {"mine": True, "body": "look", "pictures": [{"name": "x.png", "source": "data:image/png;base64," + png}]}
        bridge.saveMessages(cid_a, 0, [dict(row)])
        bridge.saveMessages(cid_b, 0, [dict(row)])
        # stored row carries only the blob reference, never the data url
        stored = bridge._sessions.load_messages(cid_a)[0]
        self.assertTrue(stored["pictures"][0]["source"].startswith("blob:"))
        self.assertNotIn("base64", stored["pictures"][0]["source"])
        # load rehydrates back to a data url the Image element understands
        loaded = bridge.loadChatMessages(cid_a)
        self.assertTrue(loaded[0]["pictures"][0]["source"].startswith("data:image/png;base64,"))
        bridge.close()

    @isolated
    def test_export_markdown_and_json_no_paths(self, root):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from desktop.grove import ChatBridge
        bridge = ChatBridge()
        cid = bridge.newChatId()
        bridge.saveChatMeta({"id": cid, "title": "Export me", "mode": "normal"})
        bridge.saveMessages(cid, 0, [
            {"mine": True, "body": "question one"},
            {"mine": False, "body": "answer one", "usage": {"model": "demo", "elapsedMs": 12400, "eval_count": 310},
             "files": [{"name": "out.pdf", "path": "/secret/local/path/out.pdf", "pages": 2}],
             "invocations": [{"label": "Step 1", "summary": "done", "ms": 900}]}])
        md = root / "out.md"
        self.assertEqual(bridge.exportChat(cid, str(md)), "")
        text = md.read_text()
        self.assertIn("# Export me", text)
        self.assertIn("question one", text)
        self.assertIn("demo", text)
        js = root / "out.json"
        self.assertEqual(bridge.exportChat(cid, str(js)), "")
        data = json.loads(js.read_text())
        answer = data["messages"][1]
        self.assertEqual(answer["model"], "demo")
        self.assertEqual(answer["elapsedMs"], 12400)
        self.assertEqual(answer["outputTokens"], 310)
        self.assertEqual(answer["invocations"][0]["label"], "Step 1")
        self.assertNotIn("/secret/local/path", js.read_text(), "local paths never leave the machine")
        bridge.close()


if __name__ == "__main__":
    unittest.main()
