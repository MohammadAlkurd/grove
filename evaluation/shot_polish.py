"""Screenshot harness for the polish batch: empty chat, long formatted chat,
activity expanded, live thinking, library states, settings, tools states,
manage chat, memory views, book dialog, memory review card, search.
Light and dark at 1440x900 plus 760x600 light. Usage:
python3 -m evaluation.shot_polish OUTDIR [only] [light|dark]"""
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import Qt, QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine

LONG_ANSWER = """# Matrix multiplication

Matrix multiplication combines rows of the first matrix with **columns** of the second. The entry in row i, column j is the dot product of row i with column j.

## Worked example

Given *A* (2×2) and *B* (2×2):

- Row 1, column 1: `2·1 + 0·0 = 2`
- Row 1, column 2: `2·0 + 0·1 = 0`
- Row 2, column 1: `1·3 + 1·1 = 4`

The result is not commutative: ***order matters***.

## Truth table

| p | q | p ∧ q | p ∨ q |
|---|---|-------|-------|
| T | T | T | T |
| T | F | F | T |
| F | T | F | T |
| F | F | F | F |

> A truth table exhausts every combination of inputs. Two propositions are equivalent when their columns match everywhere.

---

The rotation matrix in two dimensions is \\(R(\\theta) = \\begin{pmatrix} \\cos\\theta & -\\sin\\theta \\\\ \\sin\\theta & \\cos\\theta \\end{pmatrix}\\), and applying it twice gives

\\[R(\\theta)R(\\phi) = R(\\theta + \\phi)\\]

```python
def matmul(a, b):
    return [[sum(x*y for x, y in zip(row, col)) for col in zip(*b)] for row in a]
```

1. Check dimensions first
2. Multiply rows by columns
3. ~~Round the entries~~ keep exact fractions
"""

THINKING = "Let me work through this. The user wants matrix multiplication explained with a truth table. First I should recall how rows combine with columns, then pick a small example that fits in the chat. A 2×2 example keeps the arithmetic readable. I should also include the rotation matrix since it connects to their earlier question about the unit circle…"


def make_model(written, steps=None, answer="Here is the document you asked for. The PDF is ready below."):
    state = {"steps": list(steps or [])}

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
            elif "memory organizer" in system:
                reply = json.dumps({"action": "ready"})
            else:
                reply = answer
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wait_for(get, label, timeout=12):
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
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/polish")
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
    window.setWidth(1440)
    window.setHeight(900)
    QTest.qWait(200)

    def control(label, timeout=12):
        return wait_for(lambda: find(window.contentItem(), label), label, timeout)


    def chats_list():
        raw = window.property("chats")
        return list(raw.toVariant() if hasattr(raw, "toVariant") else raw)

    def shoot(name):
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

    def seed_long_chat():
        """Inject a realistic multi-message chat directly."""
        raw = window.property("chats")
        chats = list(raw.toVariant() if hasattr(raw, "toVariant") else raw)
        usage = {"model": "demo/plain", "elapsedMs": 12400, "eval_count": 310}
        invocations = [
            {"label": "Step 1", "running": False, "thinking": "", "error": "", "ms": 2300,
             "summary": "Opened Matrix methods"},
            {"label": "Step 2", "running": False, "thinking": "", "error": "", "ms": 1800,
             "summary": "Kept: Matrix methods"},
            {"label": "Answer", "running": False, "thinking": "", "error": "", "ms": 6400,
             "summary": "Answered"},
        ]
        messages = [
            {"mine": True, "body": "How does matrix multiplication work, and can you show me a truth table format example too?"},
            {"mine": False, "body": LONG_ANSWER, "usage": usage, "invocations": invocations,
             "thinking": THINKING, "expanded": False},
            {"mine": True, "body": "Why is it not commutative?"},
            {"mine": False, "body": "Because rows meet columns in a fixed order. Swapping the matrices changes which rows meet which columns, so the products differ in general.\n\nA simple counterexample uses any non-symmetric pair: computing AB rows-first gives different entries than BA.",
             "usage": dict(usage, elapsedMs=3100, eval_count=96)},
        ]
        chats[0] = dict(chats[0], title="Matrix multiplication", messages=messages)
        window.setProperty("chats", chats)
        QTest.qWait(200)
        # persist so the DB search (titles + message text) can find it
        chat_id = chats[0].get("id")
        if chat_id:
            bridge.saveChatMeta({"id": chat_id, "title": "Matrix multiplication", "mode": "normal",
                                 "pinned": False, "archived": False, "created": 1, "updated": 2})
            for pos, message in enumerate(messages):
                bridge.saveMessages(chat_id, pos, [dict(message)])

    setup_provider()

    theme = sys.argv[3] if len(sys.argv) > 3 else ""
    themes = {"light": [False], "dark": [True]}.get(theme, [False, True])
    seeded = False
    for dark in themes:
        tag = "dark" if dark else "light"
        window.setProperty("dark", dark)
        QTest.qWait(300)

        if only in ("", "empty"):
            window.setProperty("dialog", "")
            window.newChat()
            QTest.qWait(350)
            shoot(f"empty-chat-{tag}.png")
            if tag == "light":
                window.setWidth(760)
                window.setHeight(600)
                QTest.qWait(350)
                shoot("empty-chat-760-light.png")
                window.setWidth(1440)
                window.setHeight(900)
                QTest.qWait(350)

        if only in ("", "long"):
            window.setProperty("current", 0)
            QTest.qWait(150)
            if not seeded or True:
                seed_long_chat()
            window.setProperty("dialog", "")
            QTest.qWait(400)
            shoot(f"long-chat-{tag}.png")

        if only in ("", "activity"):
            # expand the activity rows of the first answer
            toggle = find(window.contentItem(), "invocationGroupToggle") or find(window.contentItem(), "invocationToggle")
            if toggle:
                toggle.click()
                QTest.qWait(300)
            shoot(f"activity-expanded-{tag}.png")

        if only in ("", "settings"):
            window.setProperty("dialog", "settings")
            QTest.qWait(400)
            shoot(f"settings-{tag}.png")
            if tag == "light":
                window.setWidth(760)
                window.setHeight(600)
                QTest.qWait(350)
                shoot("settings-760-light.png")
                window.setWidth(1440)
                window.setHeight(900)
                QTest.qWait(350)
            window.setProperty("dialog", "")
            if tag == "light":
                # a cloud provider connected for the session: shows in settings
                bridge.setSessionKey("gemini", "grove-screenshot-session-key")
                QTest.qWait(200)
                window.setProperty("dialog", "settings")
                QTest.qWait(450)
                shoot("settings-cloud-light.png")
                window.setProperty("dialog", "")

        if only in ("", "search"):
            window.setProperty("dialog", "search")
            QTest.qWait(400)
            box = find(window.contentItem(), "searchChatsBox")
            if box:
                box.setProperty("text", "commutative")
                QTest.qWait(300)
            shoot(f"search-{tag}.png")
            window.setProperty("dialog", "")

        if only in ("", "manage"):
            window.manageChat(0) if False else None
            window.setProperty("managedIndex", 0)
            window.setProperty("dialog", "manage")
            QTest.qWait(400)
            shoot(f"manage-chat-{tag}.png")
            window.setProperty("dialog", "")

        if only in ("", "library"):
            window.setProperty("dialog", "library")
            QTest.qWait(450)
            shoot(f"library-empty-{tag}.png")
            window.setProperty("dialog", "")
            QTest.qWait(120)
            # seed real library files
            from desktop import library as lib
            import latex_sandbox
            for title, body in (
                ("Linear algebra notes", "\\section{Eigenvalues}A vector $v$ is an eigenvector when $Av = \\lambda v$. The eigenvalue scales without turning."),
                ("Exercises", "\\section{Matrix exercises}Compute the product of a rotation and its inverse. Show all steps."),
            ):
                try:
                    out = latex_sandbox.compile_latex(
                        "\\documentclass{article}\\usepackage{amsmath}\\begin{document}" + body + "\\end{document}")
                    if out.get("pdf"):
                        lib.import_bytes(out["pdf"], title + ".pdf")
                except Exception as error:
                    print("library pdf seed failed:", error, flush=True)
            from PySide6.QtGui import QImage, QColor, QPainter, QPen
            img = QImage(320, 200, QImage.Format_RGB32)
            img.fill(QColor("#F5F7FB"))
            painter = QPainter(img)
            painter.setPen(QPen(QColor("#3D6BCE"), 12))
            painter.drawLine(20, 100, 300, 100)
            painter.drawLine(160, 20, 160, 180)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#2E9E5B"))
            painter.drawEllipse(90, 50, 100, 100)
            painter.end()
            png_path = directory / "matrix-diagram.png"
            img.save(str(png_path), "PNG")
            lib.import_file(str(png_path))
            lib.import_bytes("# Eigenvalues cheat sheet\n\n- Av = lambda v\n- eigenvectors keep direction\n- symmetric matrices have real eigenvalues\n".encode(), "eigenvalues.md")
            window.setProperty("dialog", "library")
            QTest.qWait(500)
            shoot(f"library-{tag}.png")
            for chip in ("PDFs", "Images", "Text", "Created"):
                btn = find(window.contentItem(), "libraryFilter" + chip)
                if btn:
                    btn.click()
                    QTest.qWait(300)
                    shoot(f"library-{chip.lower()}-{tag}.png")
            back = find(window.contentItem(), "libraryFilterAll")
            if back:
                back.click()
            if tag == "light":
                window.setWidth(760)
                window.setHeight(600)
                QTest.qWait(350)
                shoot("library-760-light.png")
                window.setWidth(1440)
                window.setHeight(900)
                QTest.qWait(350)
            window.setProperty("dialog", "")

        if only in ("", "thinking"):
            pane = find(window.contentItem(), "conversationPane")
            window.newChat()  # fresh empty chat: the streaming row is immediately visible
            QTest.qWait(250)
            live_index = len(chats_list()) - 1
            live_chats = chats_list()
            live_chats[live_index] = dict(live_chats[live_index], messages=[
                {"mine": True, "body": "Explain matrix multiplication with a small worked example."}])
            window.setProperty("chats", live_chats)
            QTest.qWait(200)
            window.setProperty("pendingChat", live_index)
            window.setProperty("partial", "Working through the matrix multiplication steps")
            if pane:
                pane.setProperty("thinkingText", "Let me work through this. The user wants matrix multiplication explained. First I should recall how rows combine with columns, then pick a small example. A 2×2 example keeps the arithmetic readable. I should also include the rotation matrix since it connects to their earlier question about the unit circle…")
            toggle = find(window.contentItem(), "toggleThinking")
            if toggle:
                toggle.clicked.emit()  # expand so the streaming thinking text is visible
            QTest.qWait(450)
            shoot(f"live-thinking-{tag}.png")
            window.setProperty("pendingChat", -1)
            window.setProperty("partial", "")
            if pane:
                pane.setProperty("thinkingText", "")

        if only in ("", "tools"):
            window.setProperty("dialog", "tools")
            QTest.qWait(500)
            shoot(f"tools-empty-{tag}.png")
            web = find(window.contentItem(), "preset-web")
            if web:
                web.click()
                QTest.qWait(300)
            latex = find(window.contentItem(), "preset-latex")
            if latex:
                latex.click()
                QTest.qWait(400)
            shoot(f"tools-presets-{tag}.png")
            if tag == "light":
                window.setWidth(760)
                window.setHeight(600)
                QTest.qWait(350)
                shoot("tools-760-light.png")
                window.setWidth(1440)
                window.setHeight(900)
                QTest.qWait(350)
            add = find(window.contentItem(), "addAnother")
            if add:
                add.click()
                QTest.qWait(300)
                shoot(f"tools-addcustom-{tag}.png")
            window.setProperty("dialog", "")

        if only in ("", "pictures"):
            # an answer with two web pictures: captions, source links, credits
            import base64 as b64mod
            window.newChat()
            QTest.qWait(250)
            from PySide6.QtGui import QImage as QI, QColor as QC, QPainter as QP, QPen as QPn
            from PySide6.QtCore import QBuffer, QIODevice
            def picture(color_one, color_two):
                # a small gate-level sketch: input wires, gate boxes, output wire
                pic = QI(520, 300, QI.Format_RGB32)
                pic.fill(QC(color_one))
                painter = QP(pic)
                painter.setPen(QPn(QC(color_two), 3))
                for y in (70, 120, 170):
                    painter.drawLine(30, y, 130, y)          # input wires
                for x, y in ((130, 50), (130, 145), (260, 95)):
                    painter.drawRect(x, y, 90, 50)           # gate bodies
                    painter.drawLine(x + 90, y + 25, x + 150, y + 25)  # gate outputs
                painter.drawLine(280, 120, 280, 145)         # interconnect
                painter.drawLine(350, 120, 450, 120)         # sum out
                painter.drawLine(220, 75, 220, 100)          # carry path
                painter.drawLine(220, 100, 260, 100)
                painter.end()
                buf = QBuffer()
                buf.open(QIODevice.WriteOnly)
                pic.save(buf, "PNG")
                return bytes(buf.data())
            pics = []
            for title, source, credit, colors in (
                ("Full adder logic diagram", "https://commons.wikimedia.org/wiki/File:Full-adder.svg",
                 {"author": " inductiveload", "license": "CC BY-SA 3.0"}, ("#FFFFFF", "#333333")),
                ("4-bit ripple carry adder", "https://commons.wikimedia.org/wiki/File:4-bit_adder.svg",
                 {"author": "Cmputrscii", "license": "CC BY-SA 4.0"}, ("#FBFCFF", "#3D6BCE")),
            ):
                pics.append({"id": "img1", "title": title, "description": "logic diagram",
                             "source": source, "credit": credit,
                             "data": b64mod.b64encode(picture(*colors)).decode()})
            raw = window.property("chats")
            chats = list(raw.toVariant() if hasattr(raw, "toVariant") else raw)
            idx = len(chats) - 1
            chats[idx] = dict(chats[idx], title="Full adder pictures", messages=[
                {"mine": True, "body": "Show me what a full adder circuit looks like"},
                {"mine": False,
                 "body": "A full adder adds three bits: two input bits and a carry-in. It produces a sum bit and a carry-out. Here are two diagrams.\n\nThe first shows the gate-level layout with two XOR gates, two AND gates and an OR gate. The second shows how four full adders chain into a ripple-carry adder.",
                 "usage": {"model": "demo/plain", "elapsedMs": 8200, "eval_count": 144},
                 "replyImages": pics},
            ])
            window.setProperty("chats", chats)
            window.setProperty("current", idx)
            QTest.qWait(500)
            shoot(f"answer-pictures-{tag}.png")

        if only in ("", "approval"):
            # approval card: scripted loop asks for a tool call
            from desktop import mcp_config as _mcp_cfg
            (xdg / "grove" / "mcp.json").write_text(json.dumps({"mcpServers": {"latex": _mcp_cfg.latex_spec()}}))
            from evaluation.test_loop import make_loop_server
            latex_source = "\\documentclass{article}\n\\usepackage{amsmath}\n\\begin{document}\n\\section*{Fraction notes}\nHalf of $x$ is $\\frac{x}{2}$, and a quarter is $\\frac{x}{4}$.\n\\end{document}"
            latex_step = json.dumps({"action": "call", "tool": "latex.create_pdf",
                                     "arguments": {"title": "Fraction notes", "source": latex_source},
                                     "reason": "make a pdf of the fraction notes"})
            approval_server = make_loop_server([], steps=[latex_step])
            cur = int(window.property("current"))
            ap_chats = chats_list()
            ap_chats[cur] = dict(ap_chats[cur], messages=[
                {"mine": True, "body": "Can you make a PDF of my fraction notes?"}])
            window.setProperty("chats", ap_chats)
            QTest.qWait(200)
            window.setProperty("pendingChat", cur)  # the card only renders for a live chat; the direct bridge.send bypasses the composer
            bridge.setCourseEnabled(cur, False, {"api": "openai", "port": approval_server.server_port}, "demo")
            bridge.send({"provider": {"api": "openai", "port": approval_server.server_port},
                         "model": "demo", "mode": "normal", "context": "{}", "files": [], "mcp": True,
                         "messages": [{"role": "user", "content": "make a pdf of the fraction notes"}],
                         "chatIndex": cur})
            try:
                wait_for(lambda: find(window.contentItem(), "mcpAllowOnce"), "approval card", timeout=25)
                QTest.qWait(400)
                shoot(f"approval-card-{tag}.png")
            except AssertionError as error:
                print("approval card not captured:", error, flush=True)
            bridge.stop()
            window.setProperty("pendingChat", -1)
            approval_server.shutdown()
            QTest.qWait(300)

        if only in ("", "memory"):
            # seed realistic memory content
            ops = [
                {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "Linear algebra", "text": ""},
                {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Matrix multiplication", "text": "Rows combine with columns; order matters."},
                {"op": "create", "id": "new3", "parent": "new1", "kind": "note", "title": "Eigenvalues", "text": "Av = λv; eigenvectors keep direction."},
                {"op": "create", "id": "new4", "parent": "skills", "kind": "skill", "title": "Rotation procedure", "text": "Rotate by composing R(θ) matrices."},
            ]
            seed_err = memory.apply(ops, {"root", "skills"}, memory.head())
            if seed_err:
                print("memory seed failed:", seed_err, flush=True)
            window.openMemory("chat")
            QTest.qWait(500)
            shoot(f"memory-chat-{tag}.png")
            window.openMemory("graph")
            QTest.qWait(500)
            shoot(f"memory-graph-{tag}.png")
            window.openMemory("pinned")
            QTest.qWait(400)
            shoot(f"memory-pinned-{tag}.png")
            window.openMemory("activity")
            QTest.qWait(400)
            shoot(f"memory-activity-{tag}.png")
            window.leaveMemory()
            QTest.qWait(250)

        if only in ("", "book"):
            # real pdf through the book dialog
            import subprocess
            pdf_path = directory / "algebra-textbook.pdf"
            if not pdf_path.exists():
                sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
                try:
                    import latex_sandbox
                    out = latex_sandbox.compile_latex(
                        "\\documentclass{article}\\begin{document}\\title{Algebra}\\maketitle\\section{Matrices}Rows and columns.\\end{document}")
                    if out.get("pdf"):
                        pdf_path.write_bytes(out["pdf"])
                except Exception:
                    pass
            if pdf_path.exists():
                window.newChat()  # a fresh chat per theme: re-attaching to the same chat is a no-op
                QTest.qWait(250)
                window.attachPdf("file://" + str(pdf_path))
                QTest.qWait(700)
                shoot(f"shelf-reader-{tag}.png")
                window.setProperty("shelfOpen", False)
                window.setProperty("dialog", "")
                QTest.qWait(200)

        if only in ("", "review"):
            # memory review card: scripted loop stages a direct memory change
            from evaluation.test_loop import make_loop_server
            memory_step = json.dumps({"action": "memory", "changes": [
                {"op": "create", "id": "new1", "parent": "root", "kind": "note",
                 "title": "Rotation composition", "text": "R(θ)R(φ) = R(θ + φ) — rotating twice adds the angles."}
            ], "reason": "save the composition rule"})
            review_server = make_loop_server([], steps=[memory_step])
            editor = window.findChild(QQuickItem, "composer")
            window.setProperty("dialog", "")
            QTest.qWait(150)
            # point the provider at the scripted server by editing settings is
            # complex — instead reuse the running provider but the scripted
            # server: swap the model settings provider port directly
            # simplest reliable path: send through the bridge with the scripted provider
            cur = int(window.property("current"))
            bridge.setCourseEnabled(cur, True, {"api": "openai", "port": review_server.server_port}, "demo")
            bridge.send({"provider": {"api": "openai", "port": review_server.server_port},
                         "model": "demo", "mode": "normal", "context": "{}", "files": [],
                         "messages": [{"role": "user", "content": "remember that rotation composition adds angles"}],
                         "chatIndex": cur})
            try:
                wait_for(lambda: find(window.contentItem(), "captureCard"), "capture card", timeout=25)
                QTest.qWait(400)
                shoot(f"memory-review-{tag}.png")
            except AssertionError as error:
                print("review card not captured:", error, flush=True)
            bridge.stop()
            review_server.shutdown()
            QTest.qWait(200)

    print("done", flush=True)
    engine.deleteLater()
    bridge.close()
    server.shutdown()


if __name__ == "__main__":
    main()
