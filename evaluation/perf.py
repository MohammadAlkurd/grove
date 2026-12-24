"""Performance measurements: startup to first frame, opening a saved
60-message chat, and the cost of streaming into that chat. Offscreen numbers
understate real GPU-backed rendering but expose the UI-thread costs that
matter (object creation, layout, JS). Run: python3 -m evaluation.perf"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

report = {}


def main():
    scratch = tempfile.mkdtemp(prefix="grove-perf-")
    os.environ["XDG_CONFIG_HOME"] = str(Path(scratch) / "config")
    os.environ["XDG_DATA_HOME"] = str(Path(scratch) / "data")
    os.environ["HOME"] = str(Path(scratch) / "home")

    from PySide6.QtWidgets import QApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QTest
    from desktop.memory import PinnedMemory
    from desktop.grove import ChatBridge, MAIN_QML
    app = QApplication([])

    # ---- 1. startup to first frame ------------------------------------------
    # cold: a fresh engine loading Main.qml until the first frame is polished
    start = time.monotonic()
    bridge = ChatBridge(memory=PinnedMemory(Path(scratch) / "memory.db"))
    engine = QQmlApplicationEngine()
    engine.addImportPath("desktop/qml")
    engine.rootContext().setContextProperty("localChat", bridge)
    engine.load(str(MAIN_QML))
    roots = engine.rootObjects()
    assert roots, "UI failed to load"
    window = roots[0]
    QTest.qWait(1)  # one event-loop pass: polish + first frame scheduled
    report["startup_to_first_frame_ms"] = int((time.monotonic() - start) * 1000)

    # ---- seed a 60-message chat in the database ------------------------------
    local_chat = bridge
    chat_id = local_chat.newChatId()
    body = ("A paragraph of answer text with some **formatting**, a list:\n- one\n- two\n"
            "and a little inline math like \\(x^2 + y^2 = 1\\) to be representative. ") 
    rows = []
    for i in range(60):
        if i % 2 == 0:
            rows.append({"mine": True, "body": "Question %d — explain the concept again please." % (i // 2)})
        else:
            rows.append({"mine": False, "body": body * 3,
                         "usage": {"model": "demo", "elapsedMs": 4200, "eval_count": 210}})
    local_chat.saveChatMeta({"id": chat_id, "title": "Sixty messages", "mode": "normal",
                             "created": time.time() - 7200, "updated": time.time() - 60})
    local_chat.saveMessages(chat_id, 0, rows)

    # the app started with its fresh empty chat at index 0; inject the saved
    # chat the way startup would have (restart simulation)
    chats = window.property("chats").toVariant()
    window.setProperty("chats", chats + [{"id": chat_id, "title": "Sixty messages",
                                          "mode": "normal", "created": time.time() - 7200,
                                          "updated": time.time() - 60}])
    QTest.qWait(30)

    # ---- 2. time to open the saved 60-message chat ---------------------------
    index = len(chats)  # appended last
    start = time.monotonic()
    window.selectChat(index)
    # rendering is async: pump until the message rows exist
    deadline = time.time() + 10
    rows_built = 0
    while time.time() < deadline:
        QTest.qWait(20)
        chat_obj = window.property("chat").toVariant()
        if chat_obj and len(chat_obj.get("messages") or []) == 60:
            rows_built = 60
            break
    report["open_60_message_chat_ms"] = int((time.monotonic() - start) * 1000)
    report["rows_built"] = rows_built

    # ---- 3. streaming cost into that chat ------------------------------------
    # simulate answer deltas the way the bridge emits them: measure UI-thread
    # time per delta while the long chat is on screen
    window.setProperty("pendingChat", index)
    QTest.qWait(10)
    pieces = ["word%d " % i for i in range(400)]
    start = time.monotonic()
    for piece in pieces:
        window.setProperty("partial", (window.property("partial") or "") + piece)
        QTest.qWait(1)
    elapsed = time.monotonic() - start
    report["streaming_400_deltas_ms"] = int(elapsed * 1000)
    report["streaming_per_delta_ms"] = round(elapsed / len(pieces) * 1000, 2)
    window.setProperty("pendingChat", -1)
    window.setProperty("partial", "")

    # ---- 4. write latency: one answer row, and a 60-row batch ---------------
    import json as _json
    answer_row = {"mine": False, "body": body * 3,
                  "usage": {"model": "demo", "elapsedMs": 4200, "eval_count": 210},
                  "invocations": [{"label": "Step 1", "ms": 800, "summary": "x"}]}
    start = time.monotonic()
    for _ in range(50):
        local_chat.saveMessages(chat_id, 100, [answer_row])
    report["write_one_answer_ms_avg"] = round((time.monotonic() - start) / 50 * 1000, 3)
    batch = [dict(answer_row) for _ in range(60)]
    start = time.monotonic()
    local_chat.saveMessages(chat_id, 200, batch)
    report["write_60_row_batch_ms"] = round((time.monotonic() - start) * 1000, 2)

    print("\n==== performance report ====")
    for key, value in report.items():
        print("%-32s %s" % (key, value))
    return 0


if __name__ == "__main__":
    sys.exit(main())
