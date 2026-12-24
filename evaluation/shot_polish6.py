"""Screenshot harness for item C: temporary tool-created files in the Course
material panel — a temporary PDF and a temporary image with the tag and Save
to Library / Discard hover actions, the saved state, and the image viewer.
Light/dark at 1440x900. Usage: python3 -m evaluation.shot_polish6 OUTDIR [light|dark]"""
import base64
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import Qt, QUrl, QPoint
from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine
from evaluation.shot_polish import wait_for, find
from evaluation.shot_polish5 import make_model, deep_find
from evaluation.test_books import write_fixture_pdf


def make_png(width, height, color=(70, 120, 200)):
    from PySide6.QtGui import QImage
    from PySide6.QtCore import QBuffer, QIODevice
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(0xFF000000 | (color[0] << 16) | (color[1] << 8) | color[2])
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def main():
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/polish6")
    out_dir.mkdir(parents=True, exist_ok=True)
    variants = sys.argv[2:] or ["light", "dark"]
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
    assert engine.rootObjects(), "UI must load"
    window = engine.rootObjects()[0]

    def control(label, timeout=12):
        return wait_for(lambda: find(window.contentItem(), label), label, timeout)

    def shoot(name, park=True):
        if park:
            QTest.mouseMove(window, QPoint(1, 1))
        QApplication.processEvents()
        QTest.qWait(350)
        img = window.grabWindow()
        path = str(out_dir / name)
        assert img.save(path), "save failed: " + path
        print("shot:", path, flush=True)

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

    # fabricate temporary files the way a tool turn leaves them: in the
    # session-files area, then onto the shelf through the live signal
    from desktop import sessionfiles
    pdf_src = directory / "multiplexer-summary-src.pdf"
    write_fixture_pdf(pdf_src, [
        "Multiplexer summary — a mux selects one of 2^n inputs using n select lines",
        "Truth tables for the four-to-one multiplexer with enable input rows",
        "Cascading multiplexers for wider selection networks in large designs",
    ])
    temp_pdf = sessionfiles.store_file("chat-0", str(pdf_src), "Multiplexer summary.pdf")
    temp_png = sessionfiles.store_bytes("chat-0", make_png(640, 400), "big chungus.png")

    window.setProperty("shelfOpen", True)
    QTest.qWait(200)
    panel = deep_find(window.contentItem(), "courseShelfPanel")
    assert panel, "shelf panel missing"

    # the same entries the live signal produces, driven through the panel's
    # own addTempEntry — the chat exists because the harness starts with one
    panel.addTempEntry({"path": str(temp_pdf), "title": "Multiplexer summary",
                        "count": 3, "kind": "pdf", "outline": [], "temporary": True})
    panel.addTempEntry({"path": str(temp_png), "title": "big chungus",
                        "count": 1, "kind": "image", "outline": [], "temporary": True})
    QTest.qWait(400)

    for tag in variants:
        window.setWidth(1440)
        window.setHeight(900)
        window.setProperty("dark", tag == "dark")
        QTest.qWait(400)

        # 1. the panel with both temporary items: tags visible
        panel.backToList()
        QTest.qWait(300)
        shoot(f"temp-panel-{tag}.png")

        # 2. hover actions on the pdf row: Save to Library + Discard
        rows = []
        def collect(item):
            if item.objectName() == "shelfItemSaveToLibrary":
                rows.append(item)
            for child in item.childItems():
                collect(child)
        collect(window.contentItem())
        if rows:
            row = rows[0]
            center = row.mapToItem(window.contentItem(), QPoint(int(row.width() / 2), int(row.height() / 2)))
            QTest.mouseMove(window, center.toPoint())
            QTest.qWait(400)
            shoot(f"temp-hover-{tag}.png", park=False)
            QTest.mouseMove(window, QPoint(1, 1))

        # 3. after saving: the Saved state
        entries = panel.items()
        if hasattr(entries, "toVariant"):
            entries = entries.toVariant()
        entries = [e.toVariant() if hasattr(e, "toVariant") else e for e in entries]
        pdf_entry = next((e for e in entries if e.get("kind") == "pdf"), None)
        if pdf_entry is not None:
            panel.saveTemp(pdf_entry)
            QTest.qWait(400)
            shoot(f"temp-saved-{tag}.png")

        # 4. the image viewer with the temporary image
        img_entry = next((e for e in entries if e.get("kind") == "image"), None)
        if img_entry is not None:
            panel.openReader(img_entry)
            QTest.qWait(500)
            shoot(f"temp-imageviewer-{tag}.png")
            panel.backToList()
            QTest.qWait(150)

    print("done")


if __name__ == "__main__":
    main()
