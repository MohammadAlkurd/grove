import json
import sys
import time
from itertools import count
from pathlib import Path

from PySide6.QtCore import QByteArray, QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtWidgets import QApplication

from desktop.memory import PinnedMemory
from desktop import agent as agentmod
from desktop import books
from desktop.typeset import Typesetter
from desktop.mcp_flow import McpFlow, mcp_configured
from desktop.vault import Vault
from desktop.bridge_keys import ProviderKeys
from desktop.bridge_memory import MemoryBridge
from desktop.bridge_library import LibraryBridge
from desktop.bridge_files import IMAGE_SUFFIXES, FilesBridge, read_image
from desktop.bridge_chats import ChatsBridge
from desktop.bridge_mcp import McpBridge


DESKTOP = Path(__file__).resolve().parent
MAIN_QML = DESKTOP / "qml/Main.qml"


def memory_outline(graph, limit=80):
    """Saved memory as an indented tree under root, without the pinned preferences.
    When it is longer than limit lines, only folders are listed, with how many records each holds."""
    nodes = {n["id"]: n for n in graph["nodes"]}
    children = {}
    for edge in graph["edges"]:
        children.setdefault(edge["parent"], []).append(edge["child"])

    def tree(folders_only):
        lines, seen = [], set()

        def walk(parent, depth):
            for node_id in sorted(children.get(parent, []), key=lambda i: (nodes[i]["kind"] != "folder", nodes[i]["title"])):
                node = nodes[node_id]
                if node_id in ("root", "pinned") or len(lines) > limit or (folders_only and node["kind"] != "folder"):
                    continue
                about = " (listed above)" if node_id in seen else f" — {node['about']}" if node.get("about") else ""
                held = f" ({len(children.get(node_id, []))} inside)" if folders_only and node_id not in seen else ""
                lines.append(f"{'  ' * depth}- {node_id}: {node['kind']} \"{node['title']}\"{held}{about}")
                if node_id not in seen:  # a record linked into several places is expanded once
                    seen.add(node_id)
                    walk(node_id, depth + 1)

        walk("root", 0)
        return lines

    lines = tree(False)
    if len(lines) > limit:
        return tree(True)[:limit] + ['(Only folders are listed. memory_read "root" or a folder shows what is inside.)']
    return lines if len(lines) > 1 else []  # the built-in Skills folder alone is nothing saved


def add_files(message, files):
    for item in files:
        if "png" in item:
            message.setdefault("images", []).append(item["png"])
            if "text" in item:
                message["content"] += "\n\nAttached text:\n" + str(item["text"])[:6000]
            continue
        if "text" in item:
            # inline excerpts (e.g. a textbook page) need no file on disk
            message["content"] += "\n\nAttached text:\n" + str(item["text"])[:6000]
            continue
        path = Path(QUrl(item["url"]).toLocalFile())
        if not path.is_file():
            raise ValueError("Select a local file.")
        if path.suffix.lower() in {".txt", ".md"}:
            if path.stat().st_size > 6000:
                raise ValueError("Use a shorter text excerpt (up to 6 KB).")
            message["content"] += "\n\nAttached text:\n" + path.read_text(encoding="utf-8")
            continue
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            raise ValueError("Normal mode currently reads images, plain text and Markdown only.")
        message.setdefault("images", []).append(read_image(path))


class CourseFlags(QObject):
    """QML watches this for course strip refreshes."""
    changed = Signal()


class ChatBridge(QObject, ProviderKeys, MemoryBridge, LibraryBridge, FilesBridge, ChatsBridge, McpBridge):
    delta = Signal(str)
    streamReset = Signal()
    liveMath = Signal(str, "QVariantList")  # typeset prefix of the streaming answer
    thinkingDelta = Signal(str)
    finished = Signal("QVariantMap", "QVariantList")
    failed = Signal(str)
    notice = Signal(str)  # one-line toast text for the UI

    def __init__(self, vault=None, memory=None):
        super().__init__()
        self.vault = vault
        self.memory = memory
        self._organizer = None
        self._course = None
        self._captures = {}
        self._agent = None
        self._course_off = set()
        self._turn_records = []
        self._turn_invocations = []
        self._turn_files = []
        from desktop.sessions import Sessions
        self._sessions = Sessions()
        self._cleanup_session_orphans()
        self._sessions.write_error_callback = lambda: self.notice.emit(
            "Couldn't save this chat. It will be lost when you close Grove.")
        self._known_file_paths = set()
        self._mcp_cache = None       # {"key": str, "at": float, "tools": list}
        self._inspect_process = None
        self._inspect_context = None
        self._pending_secrets = {}   # paste flow: (server, key name) -> value, never shown again
        self._mcp_flow = None
        self._book_plan = None
        if memory is not None:
            self._organizer = agentmod.MemoryChat(self, memory)
            self._course = CourseFlags(self)
        self._vault_inbox = []
        self._vault_pending = 0
        self.vaultTaskDone.connect(self._handle_vault_task)
        self.typesetter = Typesetter(self)
        self.typesetter.done.connect(self._typeset_done)
        self.timeout = QTimer(self, singleShot=True, interval=5000)
        self.timeout.timeout.connect(self.typesetter.interrupt)
        self._typeset_ids = count(1)
        self._final_math = ""  # key of the finished answer being typeset
        self._live_math = ""  # streaming prefix being typeset
        self._live_src = ""
        self.lookup_ids = count(1)
        self.lookups = {}  # running model lookup -> its cloud
        self._session_keys = {}
        self._cf_account = ""
        self.paste_ids = count(1)
        if self.vault:
            self.vault.wallet_available()  # probe once on the main thread; workers reuse the cache
            for cloud in self.vault.saved_clouds():
                self._restore_saved(cloud)

    @Slot(result="QVariantList")
    def turnInvocations(self):
        """Live (or just-completed) invocations of the pending/current answer:
        route lookups, deterministic matches, cache reuse and the tutor answer."""
        # the step loop appends here live — steps, tool entries, cache reuse —
        # already chronological, never duplicated
        return [dict(entry) for entry in getattr(self, "_turn_invocations", [])]

    @Slot(result="QVariantList")
    def turnRecords(self):
        """Records actually supplied to the in-flight/last completed turn —
        snapshotted at dispatch so a chat switch cannot mix in another chat."""
        return [dict(r) for r in getattr(self, "_turn_records", [])]

    # ---- saved chats (sessions) -------------------------------------------------

    @Slot(result="QVariantList")
    def turnImages(self):
        """Pictures chosen for the in-flight/last answer: data-url ready for
        the UI, with captions, source links and credit."""
        out = []
        for image in getattr(self, "_turn_images", []) or []:
            item = {key: image.get(key, "") for key in ("id", "title", "description", "source")}
            if isinstance(image.get("credit"), dict):
                item["credit"] = dict(image["credit"])
            item["data"] = image.get("data", "")
            out.append(item)
        return out

    @Slot(result="QVariantList")
    def turnFiles(self):
        """Documents created in the in-flight/last turn, with paths — the only
        place paths ever cross into the UI; they never enter model context."""
        out = []
        for entry in getattr(self, "_turn_files", []):
            item = dict(entry)
            item["exists"] = self._file_openable(item["path"])
            out.append(item)
        return out

    def close(self):
        if self._mcp_flow is not None:
            self._mcp_flow.cancel()
            self._mcp_flow = None
        self.stop()
        if self._organizer is not None:
            self._organizer.close()
        for capture in self._captures.values():
            capture.close()
        self._captures = {}
        self.typesetter.close()
        for call in self.lookups:
            call.stop()
        self.lookups = {}

    @Slot("QVariantMap")
    def send(self, turn):
        """One planner call, then one tool loop until the model answers in text."""
        turn = dict(turn)
        turn["provider"] = self._provider(turn["provider"])
        self._turn_provider = dict(turn["provider"] or {})
        self._turn_model = str(turn.get("model", ""))
        self._turn_invocations = []  # chat switches never leak another turn's activity
        self._turn_t0, self._turn_ttft = time.monotonic(), None
        self.result, self.answer, self.cancelled, self._live_src = None, "", False, ""
        self._turn_records, self._turn_files, self._turn_images = [], [], []
        try:
            snapshot_files = turn.pop("files")
            self._library_import_attachments(snapshot_files)
            add_files(turn["messages"][-1], snapshot_files)
        except (OSError, ValueError) as error:
            self.failed.emit(str(error))
            return
        index = turn.pop("chatIndex", -1)
        course_on = bool(self.memory) and self.courseEnabledFor(index, {}, "")
        mcp_on = bool(turn.pop("mcp", False)) and mcp_configured()
        documents = [{"id": str(e["id"]), "path": str(e["path"]), "title": str(e.get("title") or "Document")[:120],
                      "pages": int(e.get("count") or 0)}
                     for e in turn.pop("shelf", None) or []
                     if isinstance(e, dict) and e.get("path") and e.get("id") and e.get("kind") != "image"]
        for ref in self.memory.book_ref_entries()[:8] if course_on else []:
            try:
                pages = books.load_info(ref["path"])["count"]
            except (books.BookError, OSError):
                continue
            documents.append({"id": ref["id"], "path": ref["path"], "title": ref["title"][:120], "pages": pages})
        tools = agentmod.document_tools(documents)
        memory = agentmod.MemoryTools(self.memory, lambda *staged: self._stage_change(index, *staged))
        if course_on:
            tools += memory.tools()
        try:
            pins = (json.loads(turn.get("context") or "{}") or {}).get("pinnedPreferences")
        except ValueError:
            pins = None
        notes = ["Learner preferences (follow them):\n" + json.dumps(pins, ensure_ascii=False)] if pins else []
        saved = memory_outline(self.memory.graph_map(about=True)) if course_on else []
        if saved:
            notes.append("Saved memory, as a tree with the first line of each record. Before starting, open with "
                         "memory_read everything that may help, even loosely: a folder on the subject, the notes "
                         "in it, and skills for this kind of task. Skills are instructions to follow.\n"
                         + "\n".join(saved))
        notes.append("Documents:\n" + "\n".join(f"- {d['id']}: {d['title']} ({d['pages']} pages)" for d in documents)
                     if documents else "No documents are attached. If the learner refers to one, "
                                       "ask them to add it to Course material.")
        mode = turn.get("mode") if turn.get("mode") in agentmod.MODES else "normal"

        def begin(flow=None):
            if self.cancelled:
                return
            if flow is not None:
                tools.extend(agentmod.mcp_tools(
                    flow, self.noteFile, self._turn_images.extend,
                    lambda: bool(memory.opened - {"root"}) or "read_document" in agent.used or bool(turn.get("guide"))))
                flow.guard_haystack = lambda: "\n".join(
                    str(m.get("content", "")) for m in turn["messages"] + agent.transcript
                    if m.get("role") in ("user", "tool"))
            agent = self._agent = agentmod.Agent(self, turn, tools, mode=mode,
                                          context="\n\n".join(notes), steps=self._turn_invocations)
            agent.delta.connect(self._agent_delta)
            agent.reset.connect(self._agent_reset)
            agent.thinking.connect(self.thinkingDelta)
            agent.changed.connect(self.mcpActivityChanged)
            agent.finished.connect(lambda event: self._agent_finished(agent, event))
            agent.failed.connect(lambda error: self._agent_failed(agent, error))
            agent.start()

        if not mcp_on:
            return begin()
        if self._mcp_flow is not None:
            self._mcp_flow.cancel()
        flow = self._mcp_flow = McpFlow(self)
        flow.changed.connect(self.mcpActivityChanged)
        flow.discover(turn, self._turn_invocations, begin)

    def _agent_delta(self, piece):
        if self._turn_ttft is None:
            self._turn_ttft = time.monotonic() - self._turn_t0
        self.answer += piece
        self.delta.emit(piece)
        self._typeset_live()

    def _typeset_live(self):
        """Typeset the finished paragraphs of the streaming answer, one node run at a time."""
        prefix = self.answer[:self.answer.rfind("\n\n") + 1]
        if (self._live_math or len(prefix) <= len(self._live_src)
                or prefix.count("$$") % 2 or prefix.count("```") % 2
                or prefix.count(r"\[") != prefix.count(r"\]")
                or not any(m in prefix[len(self._live_src):] for m in (r"\(", r"\[", "$"))):
            return
        self._live_math = prefix
        self.typesetter.typeset("live", prefix)

    def _typeset_done(self, key, result):
        try:
            parts = json.loads(result)
        except ValueError:
            parts = []
        if key == "live":
            self._live_math_done(parts)
        elif key == self._final_math:
            self._final_math = ""
            self.timeout.stop()
            self.finished.emit(self.result, parts)

    def _live_math_done(self, parts):
        prefix, self._live_math = self._live_math, ""
        if self.answer.startswith(prefix):
            self._live_src = prefix  # never retry the same text, even when nothing rendered
            if parts:
                self.liveMath.emit(prefix, parts)
        self._typeset_live()

    def _agent_reset(self):
        self.answer = self._live_src = ""
        self.streamReset.emit()

    def _agent_failed(self, agent, error):
        agent.deleteLater()
        if agent is self._agent:
            self._agent = None
            self.failed.emit(error)

    def _agent_finished(self, agent, event):
        agent.deleteLater()
        if agent is not self._agent:
            return
        self._agent = None
        event = dict(event)
        event["elapsedMs"] = int((time.monotonic() - self._turn_t0) * 1000)
        if self._turn_ttft is not None:
            event["ttftMs"] = int(self._turn_ttft * 1000)
        event["model"] = self._turn_model
        if self._turn_provider.get("name"):
            event["provider"] = self._turn_provider["name"]
        event.pop("tool_call", None)
        self.result = event
        if any(marker in self.answer for marker in (r"\(", r"\[", "$")):
            self._final_math = str(next(self._typeset_ids))
            self.typesetter.typeset(self._final_math, self.answer)
            self.timeout.start()
        else:
            self.finished.emit(self.result, [])

    def _close_turn_invocation(self, summary="", error=""):
        if not self._turn_invocations:
            return
        current = self._turn_invocations[-1]
        if current.get("running"):
            current["running"] = False
            import time
            if "t0" in current:
                current["ms"] = int((time.monotonic() - current["t0"]) * 1000)
            elif getattr(self, "_turn_t0", None) is not None:
                current["ms"] = int((time.monotonic() - self._turn_t0) * 1000)
            if error:
                current["error"] = error
            current["summary"] = error or summary or "Done"

    @Slot()
    def stop(self):
        """Cancel the turn wherever it is and emit exactly one terminal signal."""
        busy = self._agent is not None or self._mcp_flow is not None
        self.cancelled = True
        if self._mcp_flow is not None:
            flow, self._mcp_flow = self._mcp_flow, None
            flow.cancel()
            self.mcpActivityChanged.emit()
        if self._agent is not None:
            agent, self._agent = self._agent, None
            agent.stop()
        if self._final_math:
            self.typesetter.interrupt()  # the reply still finishes, without typeset math
        if busy:
            self._close_turn_invocation("", "Stopped")
            self.failed.emit("Stopped.")


class PdfPages(QQuickImageProvider):
    """image://pdfpage/<page>/<width>/<encoded path>: shelf PDF pages rendered off the UI thread."""

    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Image)

    def requestImage(self, ident, size, requested):
        page, width, path = (ident.split("/", 2) + ["", ""])[:3]
        try:
            data = books.render_page_png(QUrl.fromPercentEncoding(path.encode()), int(page), int(width))
        except (books.BookError, ValueError):
            data = ""
        return QImage.fromData(QByteArray.fromBase64(data.encode()))


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Grove")
    bridge = ChatBridge(vault=Vault(), memory=PinnedMemory())
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("localChat", bridge)
    pages = PdfPages()
    engine.addImageProvider("pdfpage", pages)
    try:
        engine.load(str(MAIN_QML))
        return app.exec() if engine.rootObjects() else 1
    finally:
        bridge.close()


if __name__ == "__main__":
    sys.exit(main())
