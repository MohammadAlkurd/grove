"""MathReply inline/block markdown formatting (defect g). Offscreen QML:
formatInline output strings and layoutParts row structure."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

QML = str(Path(__file__).resolve().parent.parent / "desktop" / "qml" / "MathReply.qml")


class FormatTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        tmp = tempfile.mkdtemp()
        xdg = Path(tmp) / "config"
        (xdg / "grove").mkdir(parents=True)
        os.environ["XDG_CONFIG_HOME"] = str(xdg)
        os.environ["HOME"] = tmp
        from PySide6.QtCore import QUrl
        from desktop.memory import PinnedMemory
        from desktop.grove import ChatBridge, MAIN_QML, QQmlApplicationEngine
        cls.bridge = ChatBridge(memory=PinnedMemory(Path(tmp) / "m.db"))
        cls.engine = QQmlApplicationEngine()
        cls.engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(Path(tmp) / "p.ini"))})
        cls.engine.rootContext().setContextProperty("localChat", cls.bridge)
        cls.engine.load(str(MAIN_QML))
        assert cls.engine.rootObjects(), "main UI must load for the app context"
        # instantiate a MathReply inside the window so `app` resolves
        from PySide6.QtQml import QQmlComponent
        from PySide6.QtCore import Qt as _Qt
        cls.comp = QQmlComponent(cls.engine, QUrl.fromLocalFile(QML))
        if cls.comp.status() != QQmlComponent.Ready:
            raise AssertionError("MathReply does not compile: " + cls.comp.errorString())
        create = getattr(cls.comp, "createWithInitialProperties", None)
        if create is not None:
            cls.reply = create({"sourceText": "", "parts": [], "size": 16})
        else:
            cls.reply = cls.comp.create()
        if cls.reply is None:
            raise AssertionError("MathReply did not instantiate: " + cls.comp.errorString())

    def fmt(self, text):
        return str(self.reply.formatInline(text))

    def rows(self, source):
        self.reply.setProperty("sourceText", source)
        self.reply.setProperty("parts", [])
        value = self.reply.layoutParts()
        if hasattr(value, "toVariant"):
            value = value.toVariant()
        return list(value)

    # ---- inline ----
    def test_links_bare_and_markdown(self):
        self.assertEqual(self.fmt("see https://a.org/x?y=1&amp;z=2."),
                         'see <a href="https://a.org/x?y=1&amp;z=2">https://a.org/x?y=1&amp;z=2</a>.')
        self.assertEqual(self.fmt("[Docs](https://a.org/d)"), '<a href="https://a.org/d">Docs</a>')
        self.assertEqual(self.fmt("(https://a.org)"), '(<a href="https://a.org">https://a.org</a>)')
        self.assertNotIn("<a", self.fmt("javascript:alert(1) ftp://x.org"))

    def test_bold_italic_bold_italic_nested(self):
        self.assertEqual(self.fmt("***title***"), "<b><i>title</i></b>")
        self.assertEqual(self.fmt("**bold**"), "<b>bold</b>")
        self.assertEqual(self.fmt("some *italic* here"), "some <i>italic</i> here")

    def test_underscore_rules(self):
        self.assertEqual(self.fmt("_x_"), "<i>x</i>")
        self.assertEqual(self.fmt("snake_case stays"), "snake_case stays")
        self.assertEqual(self.fmt("a_b_c"), "a_b_c")

    def test_asterisk_math_untouched(self):
        self.assertEqual(self.fmt("2 * 3 * 4"), "2 * 3 * 4")
        self.assertEqual(self.fmt("* bullet line"), "* bullet line")

    def test_strike_code_link(self):
        self.assertEqual(self.fmt("~~gone~~"), "<s>gone</s>")
        self.assertEqual(self.fmt("use `x_y` here"), 'use <font face="monospace">x_y</font> here')
        self.assertEqual(self.fmt("[site](https://a.com/x)"),
                         '<a href="https://a.com/x">site</a>')
        # non-http schemes stay literal
        self.assertIn("javascript", self.fmt("[x](javascript:alert)"))
        self.assertNotIn("href", self.fmt("[x](javascript:alert)"))

    def test_unbalanced_leading_runs(self):
        self.assertEqual(self.fmt("**title"), "<b>title</b>")
        self.assertEqual(self.fmt("***title**"), "<b>title</b>")
        # balanced cases unaffected
        self.assertEqual(self.fmt("**title**"), "<b>title</b>")

    def test_no_injection(self):
        # model prose is HTML-escaped inside layoutParts before formatting, so
        # literal input never becomes markup even when it looks like html
        rows = self.rows("**<script>alert(1)</script>** and <b>x</b>")
        flat = " ".join(str(r.get("html", "")) for r in rows if isinstance(r, dict))
        self.assertNotIn("<script>", flat)
        self.assertIn("&lt;script&gt;", flat)
        self.assertIn("<b>&lt;script&gt;", flat, "escaping survives inside bold")
        out = self.fmt("a &lt; b")
        self.assertIn("a &lt; b", out)

    # ---- blocks ----
    def kinds(self, rows):
        out = []
        for row in rows:
            if isinstance(row, dict):
                if row.get("rule"):
                    out.append("rule")
                elif row.get("quote") is not None:
                    out.append("quote")
                elif row.get("tableCells") is not None:
                    out.append("table")
                elif row.get("bullet") is not None:
                    out.append("bullet")
                elif row.get("level"):
                    out.append("heading")
                elif row.get("code") is not None:
                    out.append("code")
                else:
                    out.append("para")
        return out

    def test_blocks(self):
        rows = self.rows("# Title\n\ntext\n\n- one\n- two\n\n1. first\n\n> quoted\n\n---\n\ntail")
        kinds = self.kinds(rows)
        self.assertIn("heading", kinds)
        self.assertIn("bullet", kinds)
        self.assertIn("quote", kinds)
        self.assertIn("rule", kinds)
        bullets = [r for r in rows if isinstance(r, dict) and r.get("bullet")]
        self.assertEqual(len(bullets), 3)  # two dashes + one numbered
        self.assertEqual(bullets[2]["bullet"], "1.")

    def test_truth_table(self):
        rows = self.rows("| P | Q | P and Q |\n|---|---|---|\n| T | T | T |\n| T | F | F |")
        tables = [r for r in rows if isinstance(r, dict) and r.get("tableCells")]
        self.assertEqual(len(tables), 1)
        table = tables[0]
        self.assertEqual(table["tableCols"], 3)
        self.assertEqual(table["tableHeader"], ["P", "Q", "P and Q"])
        self.assertEqual(len(table["tableCells"]), 9)  # header row + 2 body rows x 3 cols
        heads = [c for c in table["tableCells"] if c["head"]]
        self.assertEqual(len(heads), 3)
        seps = [c for c in table["tableCells"] if c.get("sep")]
        self.assertEqual(len(seps), 3)  # separator only between body rows

    def test_table_not_triggered_by_prose(self):
        rows = self.rows("a | in prose\nnext line is not a separator")
        self.assertNotIn("table", self.kinds(rows))


if __name__ == "__main__":
    unittest.main()
