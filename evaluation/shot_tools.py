"""Screenshot harness for the tools batch: Tools screen states, approval card
with LaTeX source, file card under an answer — light and dark, plus 680px.
Offscreen, mock model, fake stdio MCP server; real config writes stay in tmp."""
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtQuick import QQuickItem  # registers QQuickWindow types
from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine

FAKE_MAKER = '''
import base64
import json
import sys

PDF = open(sys.argv[1], "rb").read() if len(sys.argv) > 1 else b"%PDF-1.4 fake"

def send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    try:
        req = json.loads(line)
    except ValueError:
        continue
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "0.1"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": "create_pdf", "description": "Create a PDF", "inputSchema": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "source": {"type": "string"}},
                "required": ["title", "source"]}},
            {"name": "extra_tool", "description": "Another tool", "inputSchema": {
                "type": "object", "properties": {}}},
        ]}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": "PDF created: 1 pages"},
                        {"type": "resource", "resource": {
                            "uri": "x://o.pdf", "mimeType": "application/pdf",
                            "blob": base64.b64encode(PDF).decode()}}],
            "isError": False}})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}})
'''

LATEX_SOURCE = "\\documentclass{article}\n\\usepackage{amsmath}\n\\begin{document}\nThe fraction $\\frac{1}{2}$ renders nicely.\n\\end{document}"


def make_model(written, steps):
    state = {"steps": list(steps)}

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
            if "tutoring session before the tutor answers" in system:
                reply = state["steps"].pop(0) if state["steps"] else json.dumps({"action": "ready"})
            else:
                reply = "Here is the document you asked for. The PDF is ready below."
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wait_for(get, label, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if result := get():
            return result
        time.sleep(0.03)
    raise AssertionError("Timed out: " + label)


def find(item, label):
    if not item.isVisible():
        return None
    if item.objectName() == label or (hasattr(item, "click") and item.property("text") == label):
        return item
    for child in item.childItems():
        if match := find(child, label):
            return match
    return None


def main():
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/toolshots")
    out_dir.mkdir(parents=True, exist_ok=True)
    only = sys.argv[2] if len(sys.argv) > 2 else ""
    app = QApplication.instance() or QApplication(sys.argv)
    tmp = tempfile.TemporaryDirectory()
    directory = Path(tmp.name)
    xdg = directory / "config"
    (xdg / "grove").mkdir(parents=True)
    home = directory / "home"
    (home / "Documents").mkdir(parents=True)
    os.environ["XDG_CONFIG_HOME"] = str(xdg)
    os.environ["HOME"] = str(home)

    # a real small pdf for the fake maker server to embed
    pdf_src = directory / "seed.pdf"
    if not pdf_src.exists():
        # minimal valid single-page pdf harvested from the sandbox smoke
        import subprocess
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
        try:
            import latex_sandbox
            out = latex_sandbox.compile_latex(
                "\\documentclass{article}\\begin{document}Hi\\end{document}")
            pdf_src.write_bytes(out["pdf"] or b"%PDF-1.4 seed")
        except Exception:
            pdf_src.write_bytes(b"%PDF-1.4 seed")

    fake_script = directory / "fake_maker.py"
    fake_script.write_text(FAKE_MAKER)

    written = []
    call_step = (json.dumps({"action": "call", "tool": "maker.create_pdf",
                             "arguments": {"title": "Fraction notes"}, "reason": "Create the PDF"})
                 + "\n<raw name=\"source\">\n" + LATEX_SOURCE + "\n</raw>")
    server = make_model(written, steps=[call_step])

    memory = PinnedMemory(directory / "memory.db")
    bridge = ChatBridge(memory=memory)
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(directory / "prefs.ini"))})
    engine.rootContext().setContextProperty("localChat", bridge)
    engine.load(str(MAIN_QML))
    window = engine.rootObjects()[0]

    def control(label):
        return wait_for(lambda: find(window.contentItem(), label), label)

    def shoot(name, width=None):
        if width:
            window.setWidth(width)
            QTest.qWait(350)
        QApplication.processEvents()
        QTest.qWait(300)
        img = window.grabWindow()
        path = str(out_dir / name)
        assert img.save(path), "save failed: " + path
        print("shot:", path)

    try:
        # provider setup through the real UI so app.live is true
        control("modelPicker").click()
        control("addProvider").click()
        control("add-custom").click()
        control("providerName").setProperty("text", "Lab")
        control("providerAddress").setProperty("text", f"http://localhost:{server.server_port}/v1")
        control("Save and list models").click()
        control("model-demo/plain").click()
        QTest.qWait(200)

        theme = sys.argv[3] if len(sys.argv) > 3 else ""
        themes = {"light": [False], "dark": [True]}.get(theme, [False, True])
        for dark in themes:
            tag = "dark" if dark else "light"
            window.setProperty("dark", dark)
            QTest.qWait(250)

            if only in ("", "tools"):
                # ---- tools empty ----
                window.setProperty("dialog", "")
                QTest.qWait(150)
                window.setProperty("dialog", "tools")
                QTest.qWait(500)
                QApplication.processEvents()
                wait_for(lambda: find(window.contentItem(), "toolsEmpty"), "empty tools", timeout=15)
                shoot(f"tools-empty-{tag}.png")

                # ---- both presets added ----
                control("preset-web").click()
                QTest.qWait(200)
                control("preset-latex").click()
                QTest.qWait(300)
                shoot(f"tools-presets-{tag}.png")
                shoot(f"tools-680-{tag}.png", width=680)
                window.setWidth(1100)
                QTest.qWait(300)

                # ---- add-custom after connecting ----
                control("addAnother").click()
                QTest.qWait(150)
                control("serverName").setProperty("text", "maker")
                control("serverTarget").setProperty("text", sys.executable)
                control("serverArgs").setProperty("text", str(fake_script) + "\n" + str(pdf_src))
                control("connectServer").click()
                # wait for inspect to complete: offered tool checkboxes appear
                wait_for(lambda: find(window.contentItem(), "offer-create_pdf"), "offered tools", timeout=20)
                QTest.qWait(400)
                flick = find(window.contentItem(), "settingsFlickable")
                if flick is not None:
                    flick.setProperty("contentY", max(0, flick.property("contentHeight") - flick.property("height")))
                    QTest.qWait(250)
                    flick.setProperty("contentY", max(0, flick.property("contentHeight") - flick.property("height")))
                QTest.qWait(200)
                shoot(f"tools-addcustom-{tag}.png")
                # save it so the approval/card flow can use it
                control("saveServer").click()
                QTest.qWait(300)
                window.setProperty("dialog", "")
                QTest.qWait(200)

            if only in ("", "turn"):
                if dark is False or only == "turn":
                    pass  # the turn flow runs once per theme below
                # enable tools, send a message that triggers the scripted call
                toggle = control("mcpToggle")
                toggle.click()
                QTest.qWait(150)
                on_item = wait_for(lambda: find(window.contentItem(), "mcpToggleOn"), "menu")
                on_item.click()
                QTest.qWait(200)
                editor = control("composer")
                editor.setProperty("text", "make a pdf of the fraction notes")
                editor.forceActiveFocus()
                QTest.keyClick(window, Qt.Key_Return)
                # approval card with visible latex source
                wait_for(lambda: find(window.contentItem(), "mcpReviewCard"), "review card", timeout=15)
                QTest.qWait(400)
                shoot(f"approval-latex-{tag}.png")
                control("mcpAllowOnce").click()
                # answer completes with the file card underneath
                wait_for(lambda: window.property("pendingChat") == -1, "answer done", timeout=30)
                wait_for(lambda: find(window.contentItem(), "fileCardOpen"), "file card", timeout=8)
                QTest.qWait(400)
                shoot(f"filecard-{tag}.png")
    finally:
        engine.deleteLater()
        server.shutdown()
    print("done")


if __name__ == "__main__":
    main()
