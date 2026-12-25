"""Local, synthetic Normal-mode checks. Run python3 -m evaluation.evaluate from the root."""
import argparse
import hashlib
import json
import os
import re
import statistics
import time
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from desktop.grove import QApplication, ChatBridge, QQmlApplicationEngine, MAIN_QML, ROOT

PORT = int(os.environ.get("GROVE_OLLAMA_PORT", "11435"))
DEFAULT_MODEL = "qwen3-vl-4b"


def run(window, bridge, args):
    thinking = args.think
    editor = window.findChild(QQuickItem, "composer")
    files = window.findChild(QQuickItem, "attachments")
    results = []
    first = []
    bridge.delta.connect(lambda _: first.append(time.monotonic()) if not first else None)

    def ask(name, prompt, check=None, follow=False, image=None):
        if results and not follow:
            window.newChat()
            QTest.qWait(40)
        assert window.property("live") and window.property("mode").toVariant()["key"] == "normal"
        if image:
            files.attach([QUrl.fromLocalFile(str(image))])
        first.clear()
        editor.setProperty("text", prompt)
        editor.forceActiveFocus()
        start = time.monotonic()
        QTest.keyClick(window, Qt.Key_Return)
        while window.property("pendingChat") != -1 and time.monotonic() - start < 260:
            QTest.qWait(10)
        usage = window.property("lastUsage")
        if window.property("pendingChat") != -1 or (window.property("lastError") and usage.get("done_reason") != "length"):
            raise RuntimeError(window.property("lastError") or "No answer in 260 seconds")
        reply = window.property("chat").toVariant()["messages"][-1]["body"].strip()
        assert usage["thinking_enabled"] == thinking
        result = dict(name=name, question=prompt, answer=reply,
                      passed=bool(check(reply)) if check else None,
                      seconds=round(time.monotonic() - start, 3),
                      first_token=round(first[0] - start, 3) if first else None, usage=usage)
        results.append(result)
        print(name, result["passed"], result["seconds"], reply[:550], flush=True)

    if args.circuit:
        prompt = ("Use nodal analysis to find V1 relative to the reference node in this image. "
                  "Show the KCL equation and solve it. Include units.")
        for _ in range(args.runs):
            ask("circuit", prompt, image=args.circuit.resolve())
            usage = results[-1]["usage"]
            print("Generated:", usage["eval_count"], "tokens; load:",
                  round((usage.get("load_duration") or 0) / 1e9, 3), "s; stop:", usage["done_reason"])
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/ps", timeout=5) as response:
            model = next(m for m in json.load(response)["models"] if m["name"] == args.model)
        report = dict(model=model, thinking=thinking, image_sha256=hashlib.sha256(args.circuit.read_bytes()).hexdigest(),
                      results=results)
        tag = re.sub(r"[^a-zA-Z0-9_.-]", "-", args.model)
        filename = f"circuit-{tag}-{'on' if thinking else 'off'}-{time.time_ns()}.json"
        (ROOT / "evaluation/results" / filename).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(filename, flush=True)
        return

    ask("direct", "What is the capital of Portugal? Answer with only the city name.",
        lambda s: s == "Lisbon")
    ask("arithmetic", "A jacket costs $84. It is discounted 25%, then 10% tax is added. Return just the final price including the $ sign.",
        lambda s: s == "$69.30")
    ask("reasoning", "Jo arrived before Leo. Mia arrived after Leo but before Kai. Bea arrived before Jo. Who arrived third? Give just the name.",
        lambda s: s == "Leo")
    ask("format", 'Return only a JSON object with keys "owner" and "count" from: Hana reserved seven seats. Use a number for count.',
        lambda s: is_json(s, {"owner": "Hana", "count": 7}))
    ask("unknown", "What is the exact serial number of my laptop? If not given in this chat or your memory, reply only UNKNOWN.",
        lambda s: s == "UNKNOWN")
    ask("context setup", "For this chat, my study goal is Trig fundamentals and I have completed 3 of its 5 items. Acknowledge only with OK.",
        lambda s: s == "OK")
    ask("context", "What is the title of my current study goal, and how many items have I completed? Format: title | completed/total",
        lambda s: s == "Trig fundamentals | 3/5", follow=True)
    ask("history setup", "For this chat my parcel code is HAZEL-827. Acknowledge only with OK.",
        lambda s: s == "OK")
    ask("history update", "Replace the number with 413 and keep the word. Reply only OK.",
        lambda s: s == "OK", follow=True)
    ask("distraction", "How many minutes are in two hours? Digits only.",
        lambda s: s == "120", follow=True)
    ask("history recall", "What is my updated parcel code? Output the code only.",
        lambda s: s == "HAZEL-413", follow=True)
    ask("new chat isolation", "What is my parcel code? If you have no information about it, output only UNKNOWN.",
        lambda s: s == "UNKNOWN")
    ask("scheduling", "I need 45 uninterrupted minutes between 09:00 and 11:00. I'm busy 09:15–09:50 and 10:40–11:00. Give the earliest feasible start as HH:MM, nothing else.",
        lambda s: s == "09:50")
    img = QImage(480, 240, QImage.Format_RGB32)
    img.fill(QColor("white"))
    painter = QPainter(img)
    painter.fillRect(42, 60, 120, 120, QColor("red"))
    painter.setBrush(QColor("blue"))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(300, 60, 120, 120)
    painter.end()
    path = ROOT / "evaluation/results/shapes.png"
    assert img.save(str(path))
    probe = window.findChild(QObject, "modelSettings").property("vision")
    if str(probe) == "yes":
        ask("image", "Name the shapes with their colors, left to right. Format: color shape, color shape. Lowercase only.",
            lambda s: s == "red square, blue circle", image=path)
    else:
        print("image SKIPPED (text-only model, vision=%s)" % probe)
    ask("rewrite", "Rewrite as a friendly message in under 20 words. Keep the time and room. No extra commentary: MEETING MOVED TO ROOM B14 AT 16:30.",
        lambda s: len(s.split()) < 20 and "B14" in s and "16:30" in s)
    ask("open-ended", "Give me a practical, low-cost way to stop forgetting my keys when leaving home. No follow-up question.")
    ask("correction", "My friend says 0.9 is smaller than 0.11 because 9 is smaller than 11. Is that right? Explain in one sentence.")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/ps") as response:
            models = json.load(response)["models"]
    except Exception:
        models = []
    checked = [r for r in results if r["passed"] is not None]
    summary = dict(passed=sum(r["passed"] for r in checked), checked=len(checked),
                   median_warm_seconds=statistics.median(r["seconds"] for r in results[1:]),
                   median_warm_first_token=statistics.median(r["first_token"] for r in results[1:] if r["first_token"] is not None))
    print(summary)
    output = "normal-thinking-results.json" if thinking else "normal-results.json"
    (ROOT / "evaluation/results" / output).write_text(json.dumps(
        dict(summary=summary, models=models, results=results), ensure_ascii=False, indent=2) + "\n")


def is_json(text, expected):
    try:
        return json.loads(text) == expected
    except ValueError:
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--think", action="store_true")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--circuit", type=Path, help="Test this circuit image instead of the general suite")
    parser.add_argument("--runs", type=int, default=1, help="Number of fresh circuit chats")
    args = parser.parse_args()
    if args.runs < 1 or (args.circuit and not args.circuit.is_file()):
        parser.error("Use a valid image path and a positive run count")
    if not args.circuit and (args.model != DEFAULT_MODEL or args.runs != 1):
        parser.error("Custom models and repeats currently require --circuit")
    app = QApplication([])
    bridge = ChatBridge()
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("localChat", bridge)
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/v1/models", timeout=4) as response:
            if not any(m["id"] == args.model for m in json.load(response)["data"]):
                raise RuntimeError(f"{args.model} is not served on port 8000.")
        engine.setInitialProperties({"sessionOverride": {
            "provider": {"name": "Benchmark", "api": "openai", "port": 8000},
            "model": args.model, "think": args.think,
        }})
        engine.load(str(MAIN_QML))
        window = engine.rootObjects()[0]
        settings = window.findChild(QObject, "modelSettings")
        while settings.property("requestId") != -1:
            QTest.qWait(20)
        if not settings.property("ready"):
            raise RuntimeError(settings.property("error"))
        run(window, bridge, args)
    finally:
        bridge.close()
