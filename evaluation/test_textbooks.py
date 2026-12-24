"""Large .txt/.md files as paged books: chunker boundaries, markdown outline
mapping, read-page shapes and errors, and the tutor loop reading a text-book
page through the existing link flow. Isolated fixtures only."""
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


def md_fixture():
    parts = ["# Digital logic notes", ""]
    parts.append("Introductory prose about logic gates. " * 8)
    for section in range(1, 4):
        parts.append("\n## Section %d: combinational logic" % section)
        parts.append(("Section %d body sentence about gates and truth tables. " % section) * 30)
    return "\n".join(parts)


class ChunkerTest(unittest.TestCase):
    def test_nearest_whitespace_cut(self):
        # uniform words: pages end at a space near 3000, never mid-word
        text = "word " * 1200  # 6000 chars
        pages = bookmod.chunk_text(text)
        self.assertEqual(len(pages), 2)
        for page in pages:
            self.assertLessEqual(len(page), 4000)
            self.assertFalse(page.endswith("wo"), "no mid-word cuts")
        self.assertGreater(len(pages[0]), 2700, "cut stays near the target")
        self.assertLess(len(pages[0]), 3100)

    def test_either_side_whitespace_preference(self):
        # a space just before the target is closer than one far after it
        text = "x" * 2990 + " " + "y" * 2500
        pages = bookmod.chunk_text(text)
        self.assertEqual(len(pages[0]), 2990)
        # a space just after the target wins when it is nearest
        text2 = "x" * 3010 + " " + "y" * 2500
        pages2 = bookmod.chunk_text(text2)
        self.assertEqual(len(pages2[0]), 3010)

    def test_hard_max_respected(self):
        # whitespace only far beyond the target: cut at nearest before hard max
        text = "x" * 3990 + " " + "y" * 3000
        pages = bookmod.chunk_text(text)
        self.assertLessEqual(len(pages[0]), 4000)
        self.assertEqual(len(pages[0]), 3990)

    def test_no_whitespace_hard_cut_at_target(self):
        text = "a" * 6500
        pages = bookmod.chunk_text(text)
        self.assertEqual(len(pages[0]), 3000)
        self.assertEqual(len(pages) , 2)

    def test_empty_file_single_empty_page(self):
        pages = bookmod.chunk_text("")
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0], "")

    def test_pages_reassemble_without_loss(self):
        text = md_fixture()
        pages = bookmod.chunk_text(text)
        words = text.split()
        reassembled = " ".join(" ".join(p.split()) for p in pages)
        self.assertEqual(reassembled, " ".join(words), "no word is lost or reordered")


class TextBookFileTest(unittest.TestCase):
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
        self.md = self.root / "logic-notes.md"
        self.md.write_text(md_fixture() * 3, encoding="utf-8")  # comfortably > 6 KB
        self.txt = self.root / "plain.txt"
        self.txt.write_text("plain notes body. " * 600, encoding="utf-8")

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def test_load_info_shapes_and_outline(self):
        info = bookmod.load_info(self.md)
        for key in ("title", "count", "outline", "firstLabels", "stat"):
            self.assertIn(key, info)
        self.assertEqual(info["kind"], "text")
        self.assertGreater(info["count"], 1)
        headings = [e for e in info["outline"] if e["title"].startswith("Section")]
        self.assertTrue(headings, info["outline"])
        for entry in headings:
            self.assertEqual(entry["depth"], 2)
            self.assertGreaterEqual(entry["page"], 1)
            self.assertLessEqual(entry["page"], info["count"])
        # outline pages ascend with document order
        seq = [e["page"] for e in info["outline"]]
        self.assertEqual(seq, sorted(seq))

    def test_txt_has_no_outline(self):
        info = bookmod.load_info(self.txt)
        self.assertEqual(info["outline"], [])

    def test_heading_page_mapping_accurate(self):
        info = bookmod.load_info(self.md)
        for entry in info["outline"]:
            page_text = bookmod.read_page(self.md, entry["page"])["text"]
            # the heading itself starts on its mapped page or an earlier one
            # only when several headings share one page
            title = entry["title"].split(":")[0]
            self.assertIn(title, "\n".join(p["text"] for p in
                          [bookmod.read_page(self.md, pg) for pg in range(1, entry["page"] + 1)]))

    def test_read_page_shape_and_visual_ignored(self):
        page = bookmod.read_page(self.md, 1, visual=True)
        self.assertEqual(page["page"], 1)
        self.assertIn("count", page)
        self.assertNotIn("png", page, "text books never render images")
        self.assertIn("logic gates", page["text"])

    def test_read_page_past_end_errors(self):
        info = bookmod.load_info(self.md)
        for bad in (0, info["count"] + 1, True, "x"):
            with self.assertRaises(bookmod.BookError):
                bookmod.read_page(self.md, bad)

    def test_oversize_file_rejected(self):
        big = self.root / "huge.md"
        big.write_text("x" * (5 * 1024 * 1024 + 10), encoding="utf-8")
        with self.assertRaises(bookmod.BookError):
            bookmod.load_info(big)

    def test_invalid_utf8_replaced_not_fatal(self):
        bad = self.root / "broken.md"
        bad.write_bytes(b"\xff\xfe valid ascii body\n" * 400)
        info = bookmod.load_info(bad)
        self.assertGreaterEqual(info["count"], 1)
        page = bookmod.read_page(bad, 1)
        self.assertIn("valid ascii body", page["text"])

    def test_cache_invalidated_by_change(self):
        first = bookmod.load_info(self.md)
        time.sleep(0.01)
        self.md.write_text(self.md.read_text(encoding="utf-8") + "\nextra trailing content\n" * 200,
                           encoding="utf-8")
        os.utime(self.md, None)
        second = bookmod.load_info(self.md)
        self.assertGreaterEqual(second["count"], first["count"])
        self.assertNotEqual(first["stat"]["size"], second["stat"]["size"])

    # ---- tutor loop: link a markdown book and read its pages ----
    def test_link_and_read_md_through_tutor_loop(self):
        memory = PinnedMemory(self.root / "memory.db")
        from desktop.grove import ChatBridge
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        url = "file://" + str(self.md)
        result = bridge.planBookLink(url, "root", "Logic notes", "combinational logic reference", 1, False)
        self.assertNotIn("error", result, result)
        done = []
        out = bridge.applyBookLink()
        self.assertFalse(out.get("error"), out)
        bridge.bookLinkDone.connect(lambda r: done.append(r))
        deadline = time.time() + 10
        while time.time() < deadline and not done:
            QTest.qWait(30)
        self.assertTrue(done and done[0].get("ok"), done)
        node = next(k for k in memory.children("root") if k["title"] == "Logic notes")
        written = []
        replies = [
            json.dumps({"action": "page", "id": node["id"], "page": 1, "reason": "check the notes"}),
            json.dumps({"action": "ready", "keep": [node["id"]], "pages": [1],
                        "reason": "The notes answer the question."}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = {}
        def finished(session, error):
            outcome["session"] = session
            outcome["error"] = error
        bridge._course.route(0, {"api": "openai", "port": server.server_port}, "demo",
                             "logic gates question", finished)
        deadline = time.time() + 10
        while time.time() < deadline and "session" not in outcome and "error" not in outcome:
            QTest.qWait(30)
        self.assertEqual(outcome.get("error"), "", outcome)
        session = outcome["session"]
        pages = session.get("bookPages") or []
        self.assertEqual([p["page"] for p in pages], [1])
        self.assertIn("logic gates", pages[0]["text"])
        self.assertFalse(session.get("bookImages"), "text books never carry page images")
        # paths never enter the wire prompt
        wire = json.dumps(written)
        self.assertNotIn(str(self.md), wire)
        self.assertNotIn(str(self.root), wire)


if __name__ == "__main__":
    unittest.main()
