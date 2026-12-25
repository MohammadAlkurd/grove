"""Step-timeline activity UI: steps expandable with their thinking, tool
calls plain one-line rows, group folding, download slots."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


def find(item, label):
    if item.objectName() == label:
        return item
    for child in item.childItems():
        if match := find(child, label):
            return match
    return None


def click_item(window, item):
    from PySide6.QtCore import QPointF, Qt
    center = item.mapToItem(window.contentItem(), QPointF(item.width() / 2, item.height() / 2))
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, center.toPoint())
    QTest.qWait(80)


def find_all(item, label, out):
    if item.objectName() == label:
        out.append(item)
    for child in item.childItems():
        find_all(child, label, out)
    return out


def synthetic_invocations():
    return [
        {"label": "Checked tools", "kind": "harness", "running": False, "thinking": "",
         "summary": "2 servers connected", "error": "", "ms": 120},
        {"label": "Step 1", "kind": "step", "running": False, "thinking": "first the web, notes are thin",
         "summary": "Chose call — web search", "error": "", "ms": 1500},
        {"label": "Searched the web", "kind": "tool", "running": False, "thinking": "",
         "summary": "web.search returned 4321 chars", "error": "", "ms": 1100, "arg": "full adder"},
        {"label": "Step 2", "kind": "step", "running": False, "thinking": "the table on page two matters",
         "summary": "Read Physics textbook p.2", "error": "", "ms": 900},
        {"label": "Step 3", "kind": "step", "running": False, "thinking": "",
         "summary": "Chose ready — Selected Reference", "error": "", "ms": 700},
        {"label": "Answer", "kind": "answer", "running": False, "thinking": "compose the truth table plainly",
         "summary": "Answered", "error": "", "ms": 2100},
    ]


class TimelineCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self._old = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(root / "config")
        os.environ["HOME"] = str(root / "home")
        (root / "home" / "Documents").mkdir(parents=True)
        (root / "config" / "grove").mkdir(parents=True)
        self.addCleanup(self._restore)

        from PySide6.QtQuick import QQuickWindow  # noqa: F401 — so window.contentItem() resolves
        from desktop.grove import ChatBridge, MAIN_QML, QQmlApplicationEngine
        from desktop.memory import PinnedMemory
        from PySide6.QtCore import QUrl
        memory = PinnedMemory(root / "memory.db")
        self.bridge = ChatBridge(memory=memory)
        self.addCleanup(self.bridge.close)
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.engine.deleteLater)
        prefs = root / "prefs.ini"
        prefs.write_text("")
        self.engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(prefs))})
        self.engine.rootContext().setContextProperty("localChat", self.bridge)
        self.engine.load(str(MAIN_QML))
        assert self.engine.rootObjects(), "UI must load"
        self.window = self.engine.rootObjects()[0]
        self.window.setWidth(1440)
        self.window.setHeight(900)
        self.window.show()
        QTest.qWait(300)

    def _restore(self):
        os.environ.clear()
        os.environ.update(self._old)

    def seed_message(self, invocations):
        messages = [
            {"mine": True, "body": "explain full adders"},
            {"mine": False, "body": "A full adder adds three bits.",
             "invocations": invocations, "thinking": "", "usage": {"model": "demo"}},
        ]
        self.window.updateChat({"messages": messages}, self.window.property("current"))
        QTest.qWait(300)

    def group_toggle(self):
        # several InvocationLists exist in the scene (empty ones for other
        # messages/panels) — the seeded one is the visible toggle
        for toggle in find_all(self.window.contentItem(), "invocationGroupToggle", []):
            if toggle.isVisible():
                return toggle
        return None

    def open_group(self):
        toggle = self.group_toggle()
        self.assertIsNotNone(toggle, "group toggle missing")
        toggle.click()
        QTest.qWait(200)

    def row_texts(self):
        rows = find_all(self.window.contentItem(), "invocationRowText", [])
        return [row.property("text") for row in rows if row.isVisible()]

    def test_rows_render_in_order_and_tool_rows_never_expand(self):
        self.seed_message(synthetic_invocations())
        # finished turn: group collapsed — only the summary row shows
        texts = self.row_texts()
        self.assertEqual(texts, [], texts)
        toggle = self.group_toggle()
        self.assertIn("Worked for", toggle.property("text"))
        self.assertIn("6 steps", toggle.property("text"))
        self.open_group()
        texts = self.row_texts()
        self.assertEqual(len(texts), 6, texts)
        self.assertTrue(texts[1].startswith("Step 1"), texts[1])
        self.assertIn("Chose call", texts[1])
        # the tool row: one line, tool title + quoted key argument, no summary noise
        self.assertIn("Searched the web", texts[2])
        self.assertIn('"full adder"', texts[2])
        self.assertNotIn("returned 4321", texts[2])
        # harness sub-line carries the detail instead of the row line
        self.assertNotIn("2 servers", texts[0])
        # clicking the tool row must not expand anything: count visible detail bodies
        toggles = [t for t in find_all(self.window.contentItem(), "invocationToggle", []) if t.isVisible()]
        self.assertEqual(len(toggles), 6, len(toggles))
        # tool toggle (index 2) is disabled — no expansion behavior at all
        self.assertFalse(toggles[2].property("enabled"))
        before = len(find_all(self.window.contentItem(), "invocationDetail", []))
        click_item(self.window, toggles[2])
        QTest.qWait(200)
        after = find_all(self.window.contentItem(), "invocationDetail", [])
        self.assertEqual(len(after), before)

    def test_step_toggle_two_open_and_no_thinking_line(self):
        self.seed_message(synthetic_invocations())
        self.open_group()
        toggles = [t for t in find_all(self.window.contentItem(), "invocationToggle", []) if t.isVisible()]
        # open step 1 and step 2 — both stay open at once
        click_item(self.window, toggles[1])
        QTest.qWait(150)
        click_item(self.window, toggles[3])
        QTest.qWait(250)
        details = [d for d in find_all(self.window.contentItem(), "invocationDetail", [])
                   if d.isVisible()]
        self.assertEqual(len(details), 2, len(details))
        bodies = sorted(str(d.property("text")) for d in details)
        self.assertIn("first the web", bodies[0] + bodies[1])
        self.assertIn("table on page two", bodies[0] + bodies[1])
        # step 3 has no thinking: opening it shows the muted one-liner, no empty box
        click_item(self.window, toggles[4])
        QTest.qWait(250)
        # every body contains the no-thinking line — the visible one is step 3's
        empties = [e for e in find_all(self.window.contentItem(), "invocationNoThinking", [])
                   if e.isVisible()]
        self.assertTrue(empties, "step 3 must show the muted no-thinking line")
        # close step 1 again — step 2 stays open
        click_item(self.window, toggles[1])
        QTest.qWait(200)
        visible = [d for d in find_all(self.window.contentItem(), "invocationDetail", []) if d.isVisible()]
        self.assertEqual(len(visible), 1)
        self.assertIn("table on page two", str(visible[0].property("text")))

    def test_live_update_keeps_open_step(self):
        # the streaming path mutates entries on the SAME InvocationList instance
        # (pane.liveInvocations rebinding) — expansion keyed by index must survive
        live = [dict(row) for row in synthetic_invocations()]
        live[1]["thinking"] = "partial thought"
        self.seed_message(live[:2])  # harness row + first step
        self.open_group()
        toggles = [t for t in find_all(self.window.contentItem(), "invocationToggle", []) if t.isVisible()]
        click_item(self.window, toggles[1])
        QTest.qWait(200)
        detail = find(self.window.contentItem(), "invocationDetail")
        self.assertIsNotNone(detail)
        # streaming extended the step's thinking: reassign entries on the very
        # same list instance — exactly what the live refresh does each delta
        target = None
        for lst in find_all(self.window.contentItem(), "invocationList", []):
            if lst.isVisible():
                target = lst
                break
        self.assertIsNotNone(target, "live invocation list missing")
        grown = [dict(row) for row in live[:2]]
        grown[1]["thinking"] = "partial thought with more streaming text"
        target.setProperty("entries", grown)
        QTest.qWait(300)
        detail_after = find(self.window.contentItem(), "invocationDetail")
        self.assertIsNotNone(detail_after)
        self.assertTrue(detail_after.isVisible())
        self.assertIn("more streaming text", str(detail_after.property("text")))


class PersistenceCapTest(unittest.TestCase):
    def test_persistable_caps_step_thinking_at_6000_tail(self):
        from desktop.grove import ChatBridge
        big = "x" * 9000
        message = {"mine": False, "body": "answer",
                   "invocations": [{"label": "Step 1", "thinking": big, "t0": 123.0,
                                    "summary": "s", "ms": 5, "error": "", "running": False}]}
        out = ChatBridge._persistable(dict(message))
        row = out["invocations"][0]
        self.assertEqual(len(row["thinking"]), 6000)
        self.assertNotIn("t0", row)

    def test_download_slots_write_identical_bytes_only_to_target(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        old = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(root / "config")
        os.environ["HOME"] = str(root / "home")
        (root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        from desktop import sessionfiles
        from PySide6.QtCore import QUrl
        bridge = ChatBridge(memory=PinnedMemory(root / "memory.db"))
        self.addCleanup(bridge.close)
        # a pdf in the session area
        payload = b"%PDF-1.4 fake bytes for download"
        stored = sessionfiles.store_bytes("chat-0", payload, "Notes.pdf")
        target = root / "picked" / "my copy.pdf"
        target.parent.mkdir(parents=True)
        ok = bridge.downloadFile(str(stored), QUrl.fromLocalFile(str(target)))
        self.assertTrue(ok)
        self.assertEqual(target.read_bytes(), payload, "identical bytes at the chosen spot")
        # wrong suffix refused, nothing written
        bad = root / "picked" / "evil.exe"
        self.assertFalse(bridge.downloadFile(str(stored), QUrl.fromLocalFile(str(bad))))
        self.assertFalse(bad.exists())
        # non-local url refused
        self.assertFalse(bridge.downloadFile(str(stored), QUrl("https://example.com/x.pdf")))
        # arbitrary path outside grove areas refused as a SOURCE
        outside = root / "outside.pdf"
        outside.write_bytes(b"%PDF-1.4 outside")
        other = root / "picked" / "other.pdf"
        self.assertFalse(bridge.downloadFile(str(outside), QUrl.fromLocalFile(str(other))))
        self.assertFalse(other.exists())
        # image copy: identical bytes, png-only
        import base64
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
        img_target = root / "picked" / "pic.png"
        self.assertTrue(bridge.saveImageCopy(base64.b64encode(png).decode(),
                                             QUrl.fromLocalFile(str(img_target))))
        self.assertEqual(img_target.read_bytes(), png)
        not_png = root / "picked" / "pic.gif"
        self.assertFalse(bridge.saveImageCopy(base64.b64encode(png).decode(),
                                              QUrl.fromLocalFile(str(not_png))))
        self.assertFalse(not_png.exists())
        garbage = root / "picked" / "garbage.png"
        self.assertFalse(bridge.saveImageCopy(base64.b64encode(b"not a png at all").decode(),
                                              QUrl.fromLocalFile(str(garbage))))
        self.assertFalse(garbage.exists())


if __name__ == "__main__":
    unittest.main()
