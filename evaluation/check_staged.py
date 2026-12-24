"""Offscreen smoke for the PRODUCTION staged organizer workflow and the course
memory opt-in strip — complementing check_providers, which pins the legacy
organizer baseline. Disposable mock server, temporary memory, no real providers."""
# GROVE_HARNESS_ISOLATION: never touch the real ~/.config/grove or ~/Documents
import os as _os, tempfile as _tf, pathlib as _pl
_iso = _pl.Path(_tf.mkdtemp(prefix="grove-harness-"))
_os.environ["XDG_CONFIG_HOME"] = str(_iso / "config")
_os.environ["XDG_DATA_HOME"] = str(_iso / "data")
_os.environ["HOME"] = str(_iso / "home")
(_iso / "config" / "grove").mkdir(parents=True, exist_ok=True)
(_iso / "home" / "Documents").mkdir(parents=True, exist_ok=True)

import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop.grove import QApplication, ChatBridge, MAIN_QML, QQmlApplicationEngine


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": "demo/plain"}]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(body)
        system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if "tutoring session before the tutor answers" in system:
            # tutorroute preflight: open the course folder once, then ready
            self.server.route_steps = getattr(self.server, "route_steps", 0) + 1
            step = self.server.route_steps
            if step == 1:
                reply = json.dumps({"action": "open", "ids": [self.server.course_folder]})
            elif step == 2:
                reply = json.dumps({"action": "open", "ids": [self.server.course_note]})
            else:
                reply = json.dumps({"action": "ready", "keep": [self.server.course_note],
                                    "reason": "Relevant course convention."})
        elif "memory organizer" in system:
            # production staged workflow: mandatory plan, read the destination,
            # then a validated staged propose
            self.server.organizer_steps = getattr(self.server, "organizer_steps", 0) + 1
            step = self.server.organizer_steps
            if step % 3 == 1:
                reply = json.dumps({"action": "plan", "tasks": [
                    {"id": "T1", "title": "Add KCL skill", "depends": []}]})
            elif step % 3 == 2:
                reply = json.dumps({"action": "open", "ids": ["skills"]})
            else:
                reply = json.dumps({"action": "propose", "message": "One skill staged.", "changes": [
                    {"op": "create", "id": "new1", "parent": "skills", "kind": "skill",
                     "title": "KCL procedure", "text": "fixture-skill-text"}]})
        else:
            reply = "Tutor reply fixture"
        chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
        self.wfile.write(b"data: " + chunk.encode() + b"\n\n")


def wait_for(get, label):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if result := get():
            return result
        time.sleep(0.02)
    raise AssertionError(f"Timed out: {label}")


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
    app = QApplication(sys.argv)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    server.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    tmp = tempfile.TemporaryDirectory()
    directory = Path(tmp.name)
    prefs = directory / "prefs.ini"
    memory = PinnedMemory(directory / "memory.db")
    # seed a course folder + note for the route smoke
    memory.apply([
        {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "Vela-9", "text": ""},
        {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Reference", "text": "reed adds 5"},
    ], {"root"}, memory.head())
    folder = memory.children("root")[-1]["id"]
    note = memory.children(folder)[0]["id"]
    server.course_folder = folder
    server.course_note = note

    bridge = ChatBridge(memory=memory)  # production default: staged organizer
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(prefs))})
    engine.rootContext().setContextProperty("localChat", bridge)
    engine.load(str(MAIN_QML))
    window = engine.rootObjects()[0]

    def control(label):
        return wait_for(lambda: find(window.contentItem(), label), label)

    try:
        # --- provider setup through the real UI ---
        control("modelPicker").click()
        control("addProvider").click()
        control("add-custom").click()
        control("providerName").setProperty("text", "Lab")
        control("providerAddress").setProperty("text", f"http://localhost:{server.server_port}/v1")
        control("Save and list models").click()
        control("model-demo/plain").click()

        # the send gate refuses while the readiness probe is still running
        wait_for(lambda: window.property("modelsReadyProbe"), "model ready")

        # --- course memory is ON by default: the first question already routes ---
        editor = control("composer")
        editor.setProperty("text", "first question")
        editor.forceActiveFocus()
        QTest.keyClick(window, Qt.Key_Return)
        wait_for(lambda: window.property("pendingChat") == -1, "first answer")
        assert any("tutoring session before the tutor answers" in json.dumps(r) for r in server.requests), \
            "no preflight with course memory on by default"
        control("coursePanelToggle")  # strip visible while on

        # --- explicit opt-out: no preflight, no strip ---
        control("courseToggle").click()
        QApplication.processEvents()
        assert bridge.courseState(window.property("current")).get("enabled") in (False, 0), "toggle did not disable"
        routed_before = len([r for r in server.requests if "tutoring session before the tutor answers" in json.dumps(r)])
        editor = control("composer")
        editor.setProperty("text", "off question")
        editor.forceActiveFocus()
        QTest.keyClick(window, Qt.Key_Return)
        wait_for(lambda: window.property("pendingChat") == -1, "off answer")
        assert len([r for r in server.requests if "tutoring session before the tutor answers" in json.dumps(r)]) == routed_before, \
            "route ran while course memory was off"
        QTest.qWait(400)
        QApplication.processEvents()
        assert not find(window.contentItem(), "coursePanelToggle"), "strip visible while off"

        # --- opt back in via the composer toggle: preflight resumes, strip appears ---
        control("courseToggle").click()
        QApplication.processEvents()
        assert bridge.courseState(window.property("current")).get("enabled") in (True, 1), "toggle did not enable"
        editor = control("composer")
        editor.setProperty("text", "second question")
        editor.forceActiveFocus()
        QTest.keyClick(window, Qt.Key_Return)
        wait_for(lambda: window.property("pendingChat") == -1, "second answer")
        assert len([r for r in server.requests if "tutoring session before the tutor answers" in json.dumps(r)]) > routed_before, \
            "no tutorroute preflight after opt-in"
        strip_toggle = control("coursePanelToggle")
        assert "record" in (strip_toggle.property("text") or ""), "strip missing record count"
        # course records reached the final tutor turn as session context
        tutor_posts = [r for r in server.requests
                       if "memory organizer" not in json.dumps(r) and "tutoring session" not in json.dumps(r)]
        assert any(note in json.dumps(r) for r in tutor_posts), "supplied records missing from tutor turn"
        assert any('"session"' in r['messages'][0]['content'] and note in r['messages'][0]['content']
                   for r in tutor_posts), "session context or supplied record missing from tutor turn"
        # expand the strip and the per-answer record list
        # the strip auto-opens on enable; click only until the records are visible
        record_toggle = None
        for _ in range(3):
            record_toggle = find(window.contentItem(), "courseRecordToggle")
            if record_toggle:
                break
            strip_toggle.click()
            QApplication.processEvents()
            QTest.qWait(150)
        assert record_toggle, "strip record toggle never appeared"
        record_toggle.click()
        QApplication.processEvents()
        records_toggle = wait_for(lambda: find(window.contentItem(), "answerRecordsToggle"), "per-answer records")
        records_toggle.click()
        QApplication.processEvents()

        # --- per-invocation expandable activity on the completed answer ---
        # finished steps fold into one summary row: expand it first
        group = find(window.contentItem(), "invocationGroupToggle")
        if group:
            group.click()
            QApplication.processEvents()
            QTest.qWait(150)
        toggles = []
        def collect_toggles(item, out):
            if item.isVisible() and item.objectName() == "invocationToggle":
                out.append(item)
            for child in item.childItems():
                collect_toggles(child, out)
        collect_toggles(window.contentItem(), toggles)
        labels = [t.property("text") or "" for t in toggles]
        assert any("Lookup" in text or "Answer" in text or "Found in notes" in text or "Reused notes" in text
                   for text in labels), ("no invocation entries on the answer", labels)
        # expanding an entry reveals its factual detail line
        before = len([t for t in toggles if t.isVisible()])
        toggles[0].click()
        QApplication.processEvents()
        detail = wait_for(lambda: find(window.contentItem(), "invocationDetail"), "invocation detail")
        assert (detail.property("text") or "").strip(), "expanded invocation detail empty"

        # --- narrow width: course toggle and send stay visible, explicit state ---
        original_width = window.width()
        window.setWidth(420)
        QApplication.processEvents()
        QTest.qWait(200)
        narrow_toggle = control("courseToggle")
        assert narrow_toggle.isVisible(), "course toggle hidden at narrow width"
        # narrow hides the label; the tooltip then names the toggle plus its state
        assert (narrow_toggle.property("text") or "") == "",             ("narrow toggle should hide the label", narrow_toggle.property("text"))
        narrow_tip = narrow_toggle.property("tip") or ""
        assert "Course memory" in narrow_tip and ("on" in narrow_tip or "off" in narrow_tip),             ("narrow tooltip not explicit", narrow_tip)
        send_button = control("sendButton")
        assert send_button.isVisible(), "send button hidden at narrow width"
        window.setWidth(900)
        QApplication.processEvents()
        QTest.qWait(200)
        wide_text = control("courseToggle").property("text") or ""
        assert wide_text == "Course memory", ("wide toggle label", wide_text)
        window.setWidth(original_width)

        # --- production staged organizer through the real memory chat UI ---
        window.openMemory("chat")
        QApplication.processEvents()
        composer = control("memoryChatComposer")
        composer.setProperty("text", "remember the KCL procedure")
        control("memoryChatSend").click()
        wait_for(lambda: find(window.contentItem(), "approveMemoryProposal"), "staged proposal card")
        # the plan checklist is visible with the completed task
        plan_toggle = control("memoryPlanToggle")
        assert "1/1" in (plan_toggle.property("text") or ""), \
            ("checklist progress missing", plan_toggle.property("text"))
        # nothing written before Apply
        assert not any(c["title"] == "KCL procedure" for c in bridge.memoryChildren("skills")), \
            "staged workflow wrote before Apply"
        control("approveMemoryProposal").click()
        QApplication.processEvents()
        wait_for(lambda: any(c["title"] == "KCL procedure" for c in bridge.memoryChildren("skills")),
                 "staged apply")
        # per-dispatch organizer activity is expandable in the memory chat UI:
        # the folded steps row lives inside the memory workspace; opening it
        # reveals the actual per-dispatch entries with their factual details
        workspace_item = control("memoryWorkspace") if find(window.contentItem(), "memoryWorkspace") else window.contentItem()
        def scoped_toggles():
            out = []
            collect_toggles(workspace_item, out)
            return out
        group = wait_for(lambda: find(workspace_item, "invocationGroupToggle"), "folded organizer steps row")
        group.click()
        QApplication.processEvents()
        QTest.qWait(150)
        memory_toggles = scoped_toggles()
        memory_labels = [t.property("text") or "" for t in memory_toggles]
        assert any(text.split(" ")[0] in ("Plan", "Execute") for text in memory_labels), \
            ("no per-dispatch organizer entries", memory_labels)
        memory_toggles[0].click()
        QApplication.processEvents()
        wait_for(lambda: find(workspace_item, "invocationDetail"), "organizer invocation detail")

        # verify the plan-then-execute shape of the wire calls
        organizer_posts = [r for r in server.requests if "memory organizer" in json.dumps(r)]
        assert len(organizer_posts) >= 2, "expected plan and execute calls"
        first_system = organizer_posts[0]["messages"][0]["content"]
        second_system = organizer_posts[1]["messages"][0]["content"]
        assert "Plan before any change" in first_system, "first call not a planning turn"
        assert "Work only on the current tasks" in second_system, "second call not an execution turn"
        assert any("stage" in r["messages"][0]["content"] or "propose" in r["messages"][0]["content"]
                   for r in organizer_posts[1:]), "no execution-schema call"
        print("staged workflow + course memory smoke passed.")
    finally:
        engine.deleteLater()
        bridge.close()
        server.shutdown()
        tmp.cleanup()


if __name__ == "__main__":
    main()
