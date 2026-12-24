"""Screenshot harness for the usability batch: resizable panels dragged wider,
the continuous PDF viewer, the compact chip in the user bubble, the link review
card with a real model description, and a created-PDF file card.
Light/dark at 1440x900 plus 760x600 for the viewer. Usage:
python3 -m evaluation.shot_polish4 OUTDIR [light|dark|760]"""
import base64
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

from PySide6.QtCore import Qt, QUrl, QPoint, QPointF
from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine
from evaluation.shot_polish import wait_for, find
from evaluation.test_books import write_fixture_pdf

DESCRIBE_REPLY = json.dumps({
    "description": "A concise digital logic chapter covering multiplexers, select lines and "
                   "truth tables at undergraduate level, with worked four-to-one examples.",
    "keywords": ["multiplexers", "digital logic", "truth tables"]})


def make_model(written):
    """Fake provider: describebook calls get a valid description, route steps
    go ready at once, everything else is a short tutor answer."""
    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "demo/plain"}]}).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            written.append(body)
            system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
            if "index entries for a study-notes library" in system:
                reply = DESCRIBE_REPLY
            elif "tutoring session before the tutor answers" in system:
                reply = json.dumps({"action": "ready", "reason": "The question is answerable directly."})
            elif "memory organizer" in system:
                reply = json.dumps({"action": "ready"})
            else:
                reply = ("A multiplexer selects one of several inputs. The select lines choose "
                         "which input reaches the output, so a four-to-one mux needs two select lines.")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def deep_find(item, label):
    if item.objectName() == label:
        return item
    for child in item.childItems():
        if match := deep_find(child, label):
            return match
    return None


def main():
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/polish4")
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

    # seed a multi-page PDF and a markdown file into the library, then the shelf
    pdf = directory / "digital-logic.pdf"
    write_fixture_pdf(pdf, [
        "Chapter 1 multiplexers and select lines with a good deal of explanation text filling the page",
        "Chapter 2 four to one multiplexer truth table with input rows and select line columns",
        "Chapter 3 enable inputs and cascading multiplexers for wider selection networks",
        "Chapter 4 multiplexers as universal logic blocks implementing boolean functions",
        "Chapter 5 demultiplexers and decoders round out the chapter on routing logic",
    ])
    md = directory / "logic-notes.md"
    md.write_text("# Logic course notes\n\n" +
                  "\n".join("## Topic %d multiplexer design" % i + "\n\n" +
                            "Multiplexer design notes with enough detail to fill space. " * 24
                            for i in range(1, 9)), encoding="utf-8")
    imported = []
    bridge.shelfImported.connect(lambda result: imported.extend(result["items"]))
    bridge.shelfImport([str(pdf), str(md)])
    deadline = time.time() + 10
    while time.time() < deadline and len(imported) < 2:
        QTest.qWait(50)
    assert len(imported) >= 2, "library import never finished"

    setup_provider()

    window.setProperty("shelfOpen", True)
    QTest.qWait(200)
    panel = deep_find(window.contentItem(), "courseShelfPanel")
    assert panel, "shelf panel missing"
    for entry in imported:
        panel.addPath(entry["path"])
        QTest.qWait(120)
    panel.backToList()
    QTest.qWait(200)

    # a real chat turn: type, send, wait for the answer so bubbles are genuine
    editor = deep_find(window.contentItem(), "composerEditor") or deep_find(window.contentItem(), "editor")
    conversation = deep_find(window.contentItem(), "conversationPane")
    # send page 2 of the pdf to the composer through the real shelf flow
    entries = panel.items()
    if hasattr(entries, "toVariant"):
        entries = entries.toVariant()
    entries = [e.toVariant() if hasattr(e, "toVariant") else e for e in entries]
    pdf_entry = next(e for e in entries if e["kind"] == "pdf")
    panel.openReader(pdf_entry)
    QTest.qWait(300)
    panel.jumpToPage(2)
    QTest.qWait(150)
    send_page = deep_find(window.contentItem(), "shelfSendPage")
    assert send_page, "send page button missing"
    send_page.click()
    QTest.qWait(250)
    # type a question and send the turn for real
    editor = deep_find(window.contentItem(), "composer")
    if editor is not None:
        editor.setProperty("text", "what does this truth table say?")
        QTest.qWait(100)
        send_btn = deep_find(window.contentItem(), "sendButton")
        if send_btn is not None:
            send_btn.click()
            deadline = time.time() + 20
            while time.time() < deadline and window.property("pendingChat") != -1:
                QTest.qWait(100)
            QTest.qWait(400)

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

        if width >= 900:
            # drag the sidebar handle right and the shelf handle left for real
            side_handle = deep_find(window.contentItem(), "sidebarResizeHandle")
            shelf_handle = deep_find(window.contentItem(), "shelfResizeHandle")
            if side_handle is not None:
                pos = side_handle.mapToItem(window.contentItem(), QPointF(3, 400))
                x, y = int(pos.x()), int(pos.y())
                QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, QPoint(x, y))
                for step in range(1, 7):
                    QTest.mouseMove(window, QPoint(x + step * 12, y))
                    QTest.qWait(30)
                QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, QPoint(x + 72, y))
                QTest.qWait(150)
            if shelf_handle is not None:
                pos = shelf_handle.mapToItem(window.contentItem(), QPointF(3, 400))
                x, y = int(pos.x()), int(pos.y())
                QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, QPoint(x, y))
                for step in range(1, 9):
                    QTest.mouseMove(window, QPoint(x - step * 15, y))
                    QTest.qWait(30)
                QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, QPoint(x - 120, y))
                QTest.qWait(200)
            shoot(f"resized-panels-{tag}.png")

            # continuous pdf viewer, scrolled a little so page 2 is partly up
            panel.openReader(pdf_entry)
            QTest.qWait(500)
            viewer = deep_find(window.contentItem(), "shelfPdfView")
            if viewer is not None:
                viewer.setProperty("contentY", 300)
                QTest.qWait(350)
            shoot(f"shelf-viewer-pdf-{tag}.png")

            # zoom quality: land on page 2's heading first so the zoomed view
            # centers on real text — 300% must re-render sharp after the debounce
            panel.jumpToPage(2)
            QTest.qWait(500)
            panel.zoomAt(3.0, 150, 150)
            QTest.qWait(1300)
            shoot(f"shelf-zoom-300-{tag}.png")
            panel.zoomAt(1.0, 150, 150)
            QTest.qWait(600)
            shoot(f"shelf-zoom-fitwidth-{tag}.png")

            # link-to-memory review card with the model description
            panel.jumpToPage(2)
            QTest.qWait(150)
            link_btn = deep_find(window.contentItem(), "shelfLinkMemory")
            if link_btn is not None:
                link_btn.click()
                deadline = time.time() + 15
                while time.time() < deadline:
                    QTest.qWait(100)
                    review = panel.property("linkReview")
                    if hasattr(review, "toVariant"):
                        review = review.toVariant()
                    if review:
                        break
                QTest.qWait(300)
                shoot(f"link-review-{tag}.png")
                discard = deep_find(window.contentItem(), "shelfLinkDiscard")
                if discard is not None:
                    discard.click()
                    QTest.qWait(150)
        else:
            # narrow: shelf becomes a dialog — shoot the viewer there
            entries_now = panel.items()
            if hasattr(entries_now, "toVariant"):
                entries_now = entries_now.toVariant()
            entries_now = [e.toVariant() if hasattr(e, "toVariant") else e for e in entries_now]
            pdf_now = next((e for e in entries_now if e["kind"] == "pdf"), None)
            if pdf_now:
                panel.openReader(pdf_now)
                QTest.qWait(1600)
                shoot(f"shelf-viewer-pdf-{tag}.png")
                panel.backToList()
                QTest.qWait(150)

        # chat with the chip bubble: close the shelf so the conversation is wide
        window.setProperty("shelfOpen", False)
        QTest.qWait(300)
        shoot(f"chat-chip-{tag}.png")

        # file card: inject a finished answer carrying a created pdf — the card
        # rendering is what matters, the pdf is real on disk
        if width >= 900:
            chats = window.property("chats")
            messages = [
                {"mine": True, "body": "make me a pdf summary of multiplexers",
                 "caption": "make me a pdf summary of multiplexers"},
                {"mine": False, "body": "Here is the document you asked for. The PDF is ready below.",
                 "usage": {"model": "demo/plain"},
                 "files": [{"name": "Multiplexer summary.pdf", "path": str(pdf), "pages": 5, "exists": True}]},
            ]
            grove_docs = home / "Documents" / "Grove"
            grove_docs.mkdir(parents=True, exist_ok=True)
            import shutil as _sh
            created = grove_docs / "Multiplexer summary.pdf"
            if not created.exists():
                _sh.copy(str(pdf), str(created))
            messages[1]["files"] = [{"name": "Multiplexer summary.pdf", "path": str(created), "pages": 5, "exists": True}]
            window.updateChat({"messages": messages}, 0)
            QTest.qWait(400)
            shoot(f"file-card-{tag}.png")

    engine.deleteLater()
    server.shutdown()
    print("done", flush=True)


if __name__ == "__main__":
    main()
