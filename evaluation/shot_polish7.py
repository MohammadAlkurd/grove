"""Screenshot harness for the step-timeline activity UI: collapsed group,
expanded group with one step's thinking open, live running state, 760 width,
dark. Usage: python3 -m evaluation.shot_polish7 OUTDIR [light|dark|760]"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine
from evaluation.test_timeline import synthetic_invocations, find_all, click_item
from PySide6.QtCore import QUrl
from PySide6.QtQuick import QQuickWindow  # noqa: F401


def main():
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/polish7")
    out_dir.mkdir(parents=True, exist_ok=True)
    variants = sys.argv[2:] or ["light", "dark", "760"]
    app = QApplication.instance() or QApplication(sys.argv)
    tmp = tempfile.TemporaryDirectory()
    directory = Path(tmp.name)
    xdg = directory / "config"
    (xdg / "grove").mkdir(parents=True)
    home = directory / "home"
    (home / "Documents").mkdir(parents=True)
    os.environ["XDG_CONFIG_HOME"] = str(xdg)
    os.environ["XDG_DATA_HOME"] = str(directory / "data")
    os.environ["HOME"] = str(home)

    memory = PinnedMemory(directory / "memory.db")
    bridge = ChatBridge(memory=memory)
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(directory / "prefs.ini"))})
    engine.rootContext().setContextProperty("localChat", bridge)
    engine.load(str(MAIN_QML))
    assert engine.rootObjects(), "UI must load"
    window = engine.rootObjects()[0]
    window.setWidth(1440)
    window.setHeight(900)
    window.show()
    QTest.qWait(400)

    invocations = synthetic_invocations()
    invocations[1]["thinking"] = ("The learner asks about full adders. My notes are thin on this, "
                                  "so first a web search for the truth table and a clean explanation; "
                                  "then the textbook chapter if the summary is not enough.")
    invocations[3]["thinking"] = ("The search summary mentions the truth table but not the carry-out "
                                  "equation. The textbook's second page has it — read that page before "
                                  "answering, the question is clearly homework-flavoured.")
    invocations[5]["thinking"] = ("Compose the answer around the truth table: inputs A, B, carry-in; "
                                  "sum is XOR of the three, carry-out is majority. Keep it short, "
                                  "use one small example with concrete bits.")
    messages = [
        {"mine": True, "body": "explain how a full adder works, especially the carry logic"},
        {"mine": False,
         "body": "A full adder adds three bits: A, B and the carry-in. The sum output is the XOR "
                 "of all three, and the carry-out is the majority — it is 1 whenever at least two "
                 "inputs are 1.\n\nFor example, adding 1 + 1 with carry-in 1 gives sum 1 and carry-out 1.",
         "invocations": invocations, "thinking": "", "usage": {"model": "demo"}},
    ]
    window.updateChat({"messages": messages}, window.property("current"))
    QTest.qWait(400)

    def shoot(name, park=True):
        if park:
            QTest.mouseMove(window, QPoint(1, 1))
        QApplication.processEvents()
        QTest.qWait(350)
        img = window.grabWindow()
        path = str(out_dir / name)
        assert img.save(path), "save failed: " + path
        print("shot:", path, flush=True)

    def visible_toggle():
        for toggle in find_all(window.contentItem(), "invocationGroupToggle", []):
            if toggle.isVisible():
                return toggle
        return None

    for tag in variants:
        dark = tag == "dark"
        width = 760 if tag == "760" else 1440
        window.setWidth(width)
        window.setHeight(900 if width == 1440 else 600)
        window.setProperty("dark", dark)
        QTest.qWait(400)

        # 1. collapsed group: the 'Worked for' summary row
        shoot(f"timeline-collapsed-{tag}.png")

        # 2. expanded group with one step's thinking open
        toggle = visible_toggle()
        toggle.click()
        QTest.qWait(250)
        toggles = [t for t in find_all(window.contentItem(), "invocationToggle", []) if t.isVisible()]
        click_item(window, toggles[1])  # step 1 thinking
        QTest.qWait(300)
        shoot(f"timeline-expanded-{tag}.png")

        # 3. two steps open plus the answer's thinking
        click_item(window, toggles[5])  # answer
        QTest.qWait(300)
        shoot(f"timeline-twoopen-{tag}.png")

        # collapse everything again for the live state
        click_item(window, toggles[1])
        click_item(window, toggles[5])
        QTest.qWait(150)

        # 4. live running state: mid-turn, step 3 streaming, thinking open
        live = [dict(row) for row in invocations[:4]]
        live.append({"label": "Step 3", "kind": "step", "running": True,
                     "thinking": "the pieces are in place — the truth table, the carry equation. "
                                 "ready is the honest call now: nothing left to look up",
                     "summary": "Choosing the next step…", "error": ""})
        for row in live[:2]:
            pass
        live_messages = [messages[0], dict(messages[1], invocations=live)]
        window.updateChat({"messages": live_messages}, window.property("current"))
        QTest.qWait(300)
        toggles = [t for t in find_all(window.contentItem(), "invocationToggle", []) if t.isVisible()]
        click_item(window, toggles[3])  # open the running step's thinking
        QTest.qWait(300)
        shoot(f"timeline-live-{tag}.png")
        window.updateChat({"messages": messages}, window.property("current"))
        QTest.qWait(200)

    print("done")


if __name__ == "__main__":
    main()
