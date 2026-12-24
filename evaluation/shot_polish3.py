"""Screenshot harness for the shelf batch: library row hovered, course shelf
open with a PDF and an .md, the reader showing a PDF page and an .md page.
Light and dark at 1440x900 plus 760x600. Usage:
python3 -m evaluation.shot_polish3 OUTDIR [light|dark|760]"""
import json
import os
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import Qt, QUrl
from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine
from evaluation.shot_polish import make_model, wait_for, find
from evaluation.test_books import write_fixture_pdf


def main():
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/polish3")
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

    written = []
    server = make_model(written)

    memory = PinnedMemory(directory / "memory.db")
    bridge = ChatBridge(memory=memory)
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(directory / "prefs.ini"))})
    engine.rootContext().setContextProperty("localChat", bridge)
    engine.load(str(MAIN_QML))
    window = engine.rootObjects()[0]

    def control(label, timeout=12):
        return wait_for(lambda: find(window.contentItem(), label), label, timeout)

    def shoot(name, park=True):
        if park:
            from PySide6.QtCore import QPoint
            QTest.mouseMove(window, QPoint(1, 1))
        QApplication.processEvents()
        QTest.qWait(350)
        img = window.grabWindow()
        path = str(out_dir / name)
        assert img.save(path), "save failed: " + path
        print("shot:", path, flush=True)

    def setup_provider():
        control("modelPicker").click()
        control("addProvider").click()
        control("add-custom").click()
        control("providerName").setProperty("text", "Lab")
        control("providerAddress").setProperty("text", f"http://localhost:{server.server_port}/v1")
        control("Save and list models").click()
        control("model-demo/plain").click()
        wait_for(lambda: window.property("modelsReadyProbe") or None, "model ready")
        window.setProperty("dialog", "")
        QTest.qWait(150)

    # seed library material: a real small PDF and a large markdown file
    pdf = directory / "digital-logic.pdf"
    write_fixture_pdf(pdf, [
        "Chapter 1 multiplexers and select lines",
        "Chapter 2 four to one multiplexer truth table",
        "Chapter 3 enable inputs and cascading multiplexers",
    ])
    md = directory / "logic-notes.md"
    md.write_text("# Logic course notes\n\n" +
                  "\n".join("## Topic %d multiplexer design" % i + "\n\n" +
                            "Multiplexer design notes with enough detail to fill space. " * 24
                            for i in range(1, 9)), encoding="utf-8")
    # import both into the library through the real slot
    imported = []
    bridge.shelfImported.connect(lambda result: imported.extend(result["items"]))
    bridge.shelfImport([str(pdf), str(md)])
    deadline = time.time() + 10
    while time.time() < deadline and len(imported) < 2:
        QTest.qWait(50)
    assert len(imported) >= 2, "library import never finished"

    setup_provider()

    # put both on the shelf of the current chat through the panel API
    window.setProperty("shelfOpen", True)
    QTest.qWait(200)
    panel = find(window.contentItem(), "courseShelfPanel")
    for entry in imported:
        panel.addPath(entry["path"])
        QTest.qWait(120)
    panel.backToList()
    QTest.qWait(200)

    tags = []
    if "light" in variants:
        tags.append(("light", 1440, 900))
    if "dark" in variants:
        tags.append(("dark", 1440, 900))
    if "760" in variants:
        tags.append(("760", 760, 600))

    first = True
    for tag, width, height in tags:
        if not first:
            window.setProperty("shelfOpen", True)
            QTest.qWait(150)
        first = False
        window.setWidth(width)
        window.setHeight(height)
        window.setProperty("dark", tag == "dark")
        QTest.qWait(400)
        # shelf list with a PDF and an .md
        panel.backToList()
        QTest.qWait(250)
        shoot(f"shelf-list-{tag}.png")
        if width >= 900:
            # reader with the PDF page
            entries = panel.items()
            if hasattr(entries, "toVariant"):
                entries = entries.toVariant()
            entries = [e.toVariant() if hasattr(e, "toVariant") else e for e in entries]
            pdf_entry = next((e for e in entries if e["kind"] == "pdf"), None)
            md_entry = next((e for e in entries if e["kind"] == "text"), None)
            if pdf_entry:
                panel.openReader(pdf_entry)
                QTest.qWait(400)
                shoot(f"shelf-reader-pdf-{tag}.png")
            if md_entry:
                panel.openReader(md_entry)
                QTest.qWait(400)
                shoot(f"shelf-reader-md-{tag}.png")
            panel.backToList()
            QTest.qWait(150)
        # library row hovered — the action buttons are invisible until hovered,
        # so use a find variant that does not filter invisible items
        def deep_find(item, label):
            if item.objectName() == label:
                return item
            for child in item.childItems():
                if match := deep_find(child, label):
                    return match
            return None

        window.setProperty("shelfOpen", False)
        window.setProperty("dialog", "library")
        row = wait_for(lambda: deep_find(window.contentItem(), "libraryAttach"), "library row", 10)
        if row is not None:
            from PySide6.QtCore import QPointF, QPoint
            import time as _time
            center = row.mapToItem(window.contentItem(), QPointF(16, 16))
            deadline = _time.time() + 5
            while _time.time() < deadline and not row.isVisible():
                QTest.mouseMove(window, QPoint(int(center.x()), int(center.y())))
                QTest.qWait(80)
            QTest.qWait(200)
        shoot(f"library-hover-{tag}.png", park=False)
        window.setProperty("dialog", "")
        QTest.qWait(200)

    engine.deleteLater()
    server.shutdown()
    print("done", flush=True)


if __name__ == "__main__":
    main()
