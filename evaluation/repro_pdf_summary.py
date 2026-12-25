"""Faithful end-to-end reproduction of the user's PDF test, through the real GUI:
the Chapter 4 slides on the course shelf, one prompt — "summarise chapter 4" —
normal mode, real MCP tools config, real vLLM server. Dumps every step's label,
summary, error, raw-reply detail and thinking plus the final answer.

Run: QT_QPA_PLATFORM=offscreen python3 -m evaluation.repro_pdf_summary [--think]
"""
import argparse
import glob
import json
import sys
import time
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from desktop.grove import QApplication, ChatBridge, QQmlApplicationEngine, MAIN_QML, ROOT
from desktop.memory import PinnedMemory
from desktop.vault import Vault

PDF_GLOB = "/home/mohammad/Documents/Grove/Library/PDFs/Chapter 4 Slides*.pdf"
MODEL = "qwen3-vl-4b"
TIMEOUT = 900  # thinking steps are slow: up to 12 x ~25s steps + a long answer


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--think", action="store_true", default=True)
    args = parser.parse_args()

    pdfs = glob.glob(PDF_GLOB)
    if not pdfs:
        raise SystemExit("no Chapter 4 PDF in the library")
    pdf = pdfs[0]
    print("pdf:", pdf, flush=True)

    app = QApplication([])
    # memory+vault exactly like the real app: without them course routing never engages
    bridge = ChatBridge(vault=Vault(), memory=PinnedMemory())
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("localChat", bridge)
    try:
        with urllib.request.urlopen("http://127.0.0.1:8100/v1/models", timeout=4) as response:
            if not any(m["id"] == MODEL for m in json.load(response)["data"]):
                raise RuntimeError(f"{MODEL} is not served on port 8000.")
        engine.setInitialProperties({"sessionOverride": {
            "provider": {"name": "Benchmark", "api": "openai", "port": 8100},
            "model": MODEL, "think": args.think,
        }})
        engine.load(str(MAIN_QML))
        window = engine.rootObjects()[0]
        settings = window.findChild(QObject, "modelSettings")
        while settings.property("requestId") != -1:
            QTest.qWait(20)
        if not settings.property("ready"):
            raise RuntimeError(settings.property("error"))

        # a fresh chat, then the PDF on its course shelf exactly like the UI does
        window.newChat()
        QTest.qWait(120)
        info = bridge.shelfInfo(pdf)
        if info.get("error"):
            raise RuntimeError("shelfInfo: " + str(info["error"]))
        entry = dict(info)
        entry["id"] = "shrepro" + str(int(time.time()))
        chat = window.property("chat").toVariant()
        extra = dict(chat.get("extra") or {})
        extra["shelf"] = [entry]
        window.updateChat({"extra": extra}, window.property("current"))
        window.persistMeta(window.property("current"))
        QTest.qWait(60)
        print("shelf entry:", json.dumps({k: entry.get(k) for k in ("id", "title", "count", "kind")})[:200], flush=True)

        editor = window.findChild(QQuickItem, "composer")
        editor.setProperty("text", "summarise chapter 4")
        editor.forceActiveFocus()
        start = time.monotonic()
        QTest.keyClick(window, Qt.Key_Return)
        print("sent; waiting (up to %ds)..." % TIMEOUT, flush=True)
        last_report = 0
        while window.property("pendingChat") != -1 and time.monotonic() - start < TIMEOUT:
            QTest.qWait(500)
            elapsed = int(time.monotonic() - start)
            if elapsed - last_report >= 20:
                last_report = elapsed
                invs = bridge.turnInvocations()
                rows = []
                for iv in invs:
                    flag = "..." if iv.get("running") else "done"
                    rows.append("%s[%s]" % (iv.get("label", "?"), flag))
                print("  %ds: %s" % (elapsed, " ".join(rows[-6:])), flush=True)

        if window.property("pendingChat") != -1:
            raise RuntimeError("no completion within timeout")
        err = window.property("lastError")
        if err:
            print("lastError:", err, flush=True)

        invs = bridge.turnInvocations()
        print("\n" + "=" * 70)
        print("STEP RECORDS")
        for iv in invs:
            print("-" * 70)
            print("[%s] %s — %sms" % (iv.get("kind"), iv.get("label"), iv.get("ms")))
            print("  summary:", str(iv.get("summary", ""))[:300])
            if iv.get("error"):
                print("  error:", str(iv["error"])[:300])
            if iv.get("detail"):
                print("  detail:", str(iv["detail"])[:500])
            th = str(iv.get("thinking") or "")
            if th:
                print("  thinking (%d chars): %s ... %s" % (len(th), th[:200].replace("\n", " "), th[-200:].replace("\n", " ")))
        messages = window.property("chat").toVariant()["messages"]
        answer = messages[-1]["body"] if messages else ""
        print("=" * 70)
        print("ANSWER (%d chars):\n" % len(answer), answer[:1500])
        out = ROOT / "evaluation/results" / ("repro-pdf-%d.json" % int(time.time()))
        out.write_text(json.dumps({
            "invocations": [{k: v for k, v in iv.items() if k != "running"} for iv in invs],
            "answer": answer,
            "seconds": round(time.monotonic() - start, 1),
        }, ensure_ascii=False, indent=2) + "\n")
        print("\nfull dump:", out, flush=True)
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
