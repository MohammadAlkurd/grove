import base64
import os
import json
import re
import sys
import threading
import time
from itertools import count
from pathlib import Path

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, Property, QProcess, QRunnable, QSaveFile, QStandardPaths, Qt, QThreadPool, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QImage, QImageReader
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtWidgets import QApplication, QFileDialog


from desktop.memory import PinnedMemory
from desktop.qtutil import delete_later
from desktop import agent as agentmod
from desktop import books
from desktop.mcp_flow import McpFlow, mcp_configured
from desktop import mcp_config
from desktop.vault import Vault, VaultError


DESKTOP = Path(__file__).resolve().parent
ROOT = DESKTOP.parent
MAIN_QML = DESKTOP / "qml/Main.qml"
WORKER = ROOT / "target/debug/grove-chat"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}


# server-side vision input is capped at 1.2M pixels (mm-processor-kwargs
# max_pixels) — anything larger is rescaled there regardless. Doing the same
# rescale here means the wire payload carries only pixels the model can use.
IMAGE_PIXEL_BUDGET = 1200000


def cap_image_pixels(image, budget=IMAGE_PIXEL_BUDGET):
    """Downscale an image only when it exceeds the pixel budget — large phone
    photos and screenshots shrink to what the vision server actually consumes;
    anything already within budget passes through untouched."""
    w, h = image.width(), image.height()
    pixels = w * h
    if pixels <= budget or pixels <= 0:
        return image
    scale = (budget / pixels) ** 0.5
    return image.scaled(max(1, int(w * scale)), max(1, int(h * scale)),
                        Qt.KeepAspectRatio, Qt.SmoothTransformation)


def encode_png(image):
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise ValueError("Could not encode image.")
    return base64.b64encode(data).decode("ascii")


def read_image(path):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError("Could not read the selected image.")
    return encode_png(cap_image_pixels(image))


def local_paths(urls):
    """Local file paths from QUrl objects, URL strings or plain paths."""
    paths = []
    for url in urls:
        qurl = url if isinstance(url, QUrl) else QUrl(str(url))
        path = qurl.toLocalFile() if qurl.isLocalFile() else (str(url) if isinstance(url, str) else "")
        if path:
            paths.append(path)
    return paths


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


class ChatBridge(QObject):
    delta = Signal(str)
    streamReset = Signal()
    thinkingDelta = Signal(str)
    finished = Signal("QVariantMap", "QVariantList")
    failed = Signal(str)
    catalogReady = Signal(int, "QVariantList", str)
    credentialsChanged = Signal(str, str)
    pinProposal = Signal(str, str)
    memoryChanged = Signal()
    notice = Signal(str)  # one-line toast text for the UI
    bookLinkDone = Signal("QVariantMap")
    bookLinkPlanned = Signal("QVariantMap")  # description pass finished; review rows ready
    libraryImported = Signal("QVariantMap")
    shelfImported = Signal("QVariantMap")
    vaultTaskDone = Signal()
    vaultBusyChanged = Signal()

    def __init__(self, vault=None, memory=None, legacy_organizer=False):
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
            self._organizer = agentmod.MemoryChat(self, memory, WORKER)
            self._course = CourseFlags(self)
        self.pin_process = None
        self.pin_cloud = ""
        self.pin_generation = 0
        self._vault_inbox = []
        self._vault_pending = 0
        self.vaultTaskDone.connect(self._handle_vault_task)
        self.math = QProcess(self)
        self.math.finished.connect(self.math_complete)
        self.math.errorOccurred.connect(self.math_error)
        self.timeout = QTimer(self, singleShot=True, interval=5000)
        self.timeout.timeout.connect(self.math.kill)
        self.lookup_ids = count(1)
        self.lookups = set()
        self.lookup_clouds = {}
        self._session_keys = {}
        self._cf_account = ""
        self.paste_ids = count(1)
        if self.vault:
            self.vault.wallet_available()  # probe once on the main thread; workers reuse the cache
            for cloud in self.vault.saved_clouds():
                self._restore_saved(cloud)

    def _change_pending(self, delta):
        self._vault_pending = max(0, self._vault_pending + delta)
        self.vaultBusyChanged.emit()

    def _run_vault_task(self, op, cloud, action):
        self._change_pending(1)

        bridge = self

        class Task(QRunnable):
            def run(self):
                result, error = None, ""
                try:
                    result = action()
                except VaultError as vault_error:
                    error = str(vault_error)
                except Exception:
                    error = "Credential operation failed."
                bridge._vault_inbox.append((op, cloud, result, error))
                bridge.vaultTaskDone.emit()

        QThreadPool.globalInstance().start(Task())

    def _handle_vault_task(self):
        while self._vault_inbox:
            op, cloud, result, error = self._vault_inbox.pop(0)
            self._change_pending(-1)
            if op in {"save", "restore"} and not error and result:
                self._connect_session(cloud, result.get("token", ""), result.get("account", ""))
            self.credentialsChanged.emit(cloud, error)

    def _restore_saved(self, cloud):
        def action():
            return self.vault.load(cloud)
        self._run_vault_task("restore", cloud, action)

    def _connect_session(self, cloud, token, account):
        self.setSessionKey(cloud, "")
        if cloud == "cloudflare":
            self._cf_account = account
        self.setSessionKey(cloud, token)

    @Property(bool, notify=vaultBusyChanged)
    def vaultBusy(self):
        return self._vault_pending > 0

    @Slot(result=bool)
    def vaultUsesFileBackend(self):
        if not self.vault:
            return False
        backends = {self.vault.record_backend(name) for name in self.vault.saved_clouds()}
        backends.discard("")
        if backends:
            return backends == {"file"}
        return not self.vault.wallet_available()

    @Slot(str, result=bool)
    def isSaved(self, cloud):
        return bool(self.vault) and self.vault.has(self._cloud_name(cloud))

    @Slot(str, str, str, bool)
    def connectProvider(self, cloud, token, account, remember):
        cloud = self._cloud_name(cloud)
        if not cloud:
            return
        token = token.strip()
        account = account.strip()
        if not token:
            self.credentialsChanged.emit(cloud, "Enter a session key first.")
            return
        if cloud == "cloudflare" and not re.fullmatch(r"[a-fA-F0-9]{32}", account):
            self.credentialsChanged.emit(cloud, "Enter the 32-digit hexadecimal Cloudflare Account ID and a token.")
            return
        if self._vault_pending:
            self.credentialsChanged.emit(cloud, "A credential operation is still running.")
            return
        remember = bool(remember) and bool(self.vault)
        if not remember:
            if self.vault and self.vault.has(cloud):
                self.credentialsChanged.emit(
                    cloud, "A saved credential exists on this device. Forget it before connecting for this session only.")
                return
            self._connect_session(cloud, token, account)
            self.credentialsChanged.emit(cloud, "")
            return

        def action():
            self.vault.save(cloud, token, account)
            return {"token": token, "account": account}

        self._run_vault_task("save", cloud, action)

    @Slot(str)
    def forgetProvider(self, cloud):
        cloud = self._cloud_name(cloud)
        if not cloud:
            return
        if self._vault_pending:
            self.credentialsChanged.emit(cloud, "A credential operation is still running.")
            return
        self.setSessionKey(cloud, "")
        if self.vault and self.vault.has(cloud):

            def action():
                self.vault.forget(cloud)
                return None

            self._run_vault_task("forget", cloud, action)
            return
        self.credentialsChanged.emit(cloud, "")

    @staticmethod
    def _cloud_name(value):
        value = str(value or "").strip().lower()
        return value if value in {"gemini", "openrouter", "cloudflare", "openai", "anthropic"} else ""

    @Slot(str, result=bool)
    def hasSessionKey(self, cloud):
        return self._cloud_name(cloud) in self._session_keys

    @Slot(str, str)
    def setSessionKey(self, cloud, value):
        cloud = self._cloud_name(cloud)
        if not cloud:
            return
        organizer = getattr(self, "_organizer", None)
        if organizer is not None and getattr(organizer, "_session_cloud", "") == cloud:
            organizer.stop()
        # the credential in-flight work relied on is gone: cancel BOTH the loop
        # and any pending discovery/review/call, emit exactly one failure and
        # never start an answer — even when both were active at once
        disconnect_failure = ""
        if self._mcp_flow is not None and (self._mcp_flow.turn or {}).get("provider", {}).get("cloud") == cloud:
            flow = self._mcp_flow
            self._mcp_flow = None
            flow.cancel()
            self.mcpActivityChanged.emit()
            disconnect_failure = "The provider connection changed during lookup."
        if self._agent is not None and self._agent.turn["provider"].get("cloud") == cloud:
            self._agent.stop()
            self._agent = None
            disconnect_failure = "The provider connection changed during lookup."
        if disconnect_failure:
            self._close_turn_invocation("", "Provider disconnected")
            self.failed.emit(disconnect_failure)
        value = value.strip()
        if value:
            self._session_keys[cloud] = value
            return
        self._session_keys.pop(cloud, None)
        if cloud == "cloudflare":
            self._cf_account = ""
        for process, process_cloud in list(self.lookup_clouds.items()):
            if process_cloud == cloud and process.state() != QProcess.NotRunning:
                process.kill()
        if self.pin_cloud == cloud:
            self.cancelPin()


    def _provider(self, provider):
        provider = dict(provider)
        provider.pop("token", None)
        provider.pop("account_id", None)
        cloud = self._cloud_name(provider.get("cloud"))
        if cloud:
            provider = {"api": provider.get("api"), "cloud": cloud, "port": provider.get("port", 0)}
            if cloud in self._session_keys:
                provider["token"] = self._session_keys[cloud]
            if cloud == "cloudflare" and self._cf_account:
                provider["account_id"] = self._cf_account
        return provider

    @Slot(str, result=str)
    def pinnedNote(self, scope):
        if not self.memory:
            return ""
        return self.memory.note(scope)

    @Slot(str, str, str, result=str)
    def savePin(self, scope, original, text):
        if not self.memory:
            return "Pinned memory is not available."
        if not isinstance(text, str):
            return "Invalid note."
        result = self.memory.save(scope, original, text)
        if not result:
            self.memoryChanged.emit()
        return result

    @Slot(str, str, str, str, result=str)
    def applyPin(self, scope, base, text, model):
        if not self.memory:
            return "Pinned memory is not available."
        if not isinstance(text, str):
            return "Invalid note."
        result = self.memory.save(scope, base, text, author="agent-approved", model=model)
        if not result:
            self.memoryChanged.emit()
        return result

    @Slot(result="QVariantList")
    def memoryHistory(self):
        if not self.memory:
            return []
        return self.memory.history()

    @Slot(str, result=str)
    def undoMemory(self, revision):
        if not self.memory:
            return "Pinned memory is not available."
        result = self.memory.undo(str(revision))
        if not result:
            self.memoryChanged.emit()
        return result


    @Slot(result=str)
    def memoryProblem(self):
        if not self.memory:
            return "Pinned memory is not available."
        return self.memory.error

    @Slot(result="QVariantMap")
    def memoryMap(self):
        if not self.memory:
            return {"nodes": [], "edges": []}
        return self.memory.graph_map()

    @Slot(str, result="QVariantMap")
    def memoryNode(self, node):
        if not self.memory:
            return {}
        return self.memory.inspect_node(str(node)) or {}

    @Property(QObject, constant=True)
    def organizer(self):
        return self._organizer

    @Property(QObject, constant=True)
    def courseMemory(self):
        return self._course


    @Slot(int, bool, "QVariantMap", str)
    def setCourseEnabled(self, index, enabled, provider, model):
        if not self._course:
            return
        (self._course_off.discard if enabled else self._course_off.add)(index)
        settings = self._mcp_settings()
        settings.setValue("ui/courseOn", "1" if enabled else "0")
        settings.sync()
        self._course.changed.emit()

    @Slot(int, "QVariantMap", str, result=bool)
    def courseEnabledFor(self, index, provider, model):
        """Course memory is on by default; off only when turned off for this chat."""
        if not self._course or not isinstance(index, int) or index < 0 or index in self._course_off:
            return False
        return self._mcp_settings().value("ui/courseOn", "1") == "1"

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

    filesChanged = Signal()
    tempFileCreated = Signal("QVariantMap")

    def noteFile(self, info):
        """A created document, recorded live from the step loop: the card
        appears even before the answer starts, and survives a stopped answer."""
        entry = {"name": str(info.get("name", ""))[:120],
                 "path": str(info.get("path", "")),
                 "pages": info.get("pages") if isinstance(info.get("pages"), int) else None}
        if not entry["path"] or any(f["path"] == entry["path"] for f in self._turn_files):
            return
        self._turn_files.append(entry)
        self._known_file_paths.add(entry["path"])
        self.filesChanged.emit()
        if info.get("temporary"):
            # created PDFs join the course material panel as temporary items:
            # the model can read them on later turns like any shelf document
            self.tempFileCreated.emit({
                "path": entry["path"], "title": entry["name"].rsplit(".", 1)[0],
                "count": entry.get("pages") or 1, "kind": "pdf", "outline": [],
                "temporary": True})

    # ---- temporary session files ---------------------------------------------------
    def _session_path_ok(self, path):
        """Slots may only touch files inside the session-files area: never
        library files, never arbitrary paths the model or a page invented."""
        try:
            from desktop import sessionfiles
            root = sessionfiles.root_dir().resolve()
            target = Path(str(path)).resolve()
            return root in target.parents and target.is_file() and not target.is_symlink()
        except (OSError, ValueError):
            return False

    @Slot(str, result=bool)
    def saveTempToLibrary(self, path):
        """Copy one temporary file into the Library (dedupe applies there);
        the temp copy stays until the chat is deleted or the file discarded."""
        if not self._session_path_ok(path):
            return False
        try:
            from desktop import library as lib
            lib.import_file(str(path))
            return True
        except (OSError, ValueError):
            return False

    @Slot(str, result=bool)
    def discardTempFile(self, path):
        if not self._session_path_ok(path):
            return False
        try:
            os.unlink(str(path))
            return True
        except OSError:
            return False

    @Slot(str, result=bool)
    def tempFileExists(self, path):
        try:
            return Path(str(path)).is_file()
        except (OSError, ValueError):
            return False

    def _cleanup_session_orphans(self):
        """Startup sweep: session dirs no chat references any more are deleted.
        References live in chat metadata (shelf entries); anything touched in
        the last day is kept regardless so an active session never loses files."""
        try:
            from desktop import sessionfiles
            sessions = getattr(self, "_sessions", None)
            valid = set()
            if sessions is not None:
                for row in sessions.list_chats():
                    extra = json.dumps(row.get("extra") or {})
                    valid.update(re.findall(r"session-files/(chat-[A-Za-z0-9_-]+)", extra))
            root = sessionfiles.root_dir()
            if not root.is_dir():
                return
            import shutil, time as _time
            for entry in root.iterdir():
                if not entry.is_dir() or entry.name in valid:
                    continue
                try:
                    if _time.time() - entry.stat().st_mtime < 86400:
                        continue
                except OSError:
                    continue
                shutil.rmtree(str(entry), ignore_errors=True)
        except OSError:
            pass

    # ---- library -----------------------------------------------------------------
    @Slot(result="QVariantList")
    def libraryItems(self):
        try:
            from desktop import library as lib
            return lib.list_items()
        except OSError:
            return []

    @Slot("QVariantList", result="QVariantMap")
    def libraryImport(self, urls):
        """Import files chosen in the dialog or dropped onto the page. Copies
        run off the UI thread; the result arrives as libraryImported."""
        paths = local_paths(urls)

        def work():
            from desktop import library as lib
            imported, errors = 0, []
            for path in paths:
                try:
                    lib.import_file(path)
                    imported += 1
                except OSError as error:
                    errors.append(str(error)[:120])
            result = {"imported": imported, "errors": errors}
            QTimer.singleShot(0, self, lambda: self.libraryImported.emit(result))

        threading.Thread(target=work, daemon=True).start()
        return {"busy": True}

    @Slot("QVariantList", result="QVariantMap")
    def shelfImport(self, urls):
        """Import shelf files into the library off the UI thread, then describe
        each as a shelf item (title/count/outline/kind) via shelfImported."""
        paths = local_paths(urls)

        def work():
            from desktop import library as lib
            from desktop import books as bookmod
            items, errors = [], []
            for path in paths:
                try:
                    copied, _dup = lib.import_file(path)
                    info = bookmod.load_info(str(copied))
                    items.append({"path": str(Path(str(copied)).resolve()),
                                  "title": info["title"], "count": info["count"],
                                  "outline": info["outline"][:12],
                                  "kind": "text" if info.get("kind") == "text" else "pdf"})
                except (OSError, bookmod.BookError) as error:
                    errors.append(str(error)[:120])
            result = {"items": items, "errors": errors}
            QTimer.singleShot(0, self, lambda: self.shelfImported.emit(result))

        threading.Thread(target=work, daemon=True).start()
        return {"busy": True}

    @Slot(str, result="QVariantMap")
    def pdfShape(self, url):
        """Page count and per-page aspect ratios for the shelf PDF viewer."""
        from desktop import books as bookmod
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        try:
            return bookmod.page_aspects(path)
        except bookmod.BookError as error:
            return {"error": str(error)}

    @Slot(str, int, int, result=str)
    def pdfPagePng(self, url, page, width):
        """One PDF page rendered at the given width as base64 png ('' on error).
        Viewer-only: the shelf renders its own library files, never arbitrary paths."""
        from desktop import books as bookmod
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        try:
            if isinstance(page, bool):
                raise bookmod.BookError("That page is outside this book.")
            return bookmod.render_page_png(path, int(page), int(width))
        except (bookmod.BookError, TypeError, ValueError):
            return ""

    @Slot(str, result="QVariantMap")
    def shelfInfo(self, path):
        """Describe a library file as a shelf item without importing it."""
        from desktop import books as bookmod
        try:
            info = bookmod.load_info(path)
            return {"path": str(Path(path).resolve()), "title": info["title"],
                    "count": info["count"], "outline": info["outline"][:12],
                    "kind": "text" if info.get("kind") == "text" else "pdf"}
        except bookmod.BookError as error:
            return {"error": str(error)}

    @Slot(str, result="QVariantMap")
    def libraryRemove(self, path):
        """Move an item to the trash — never unlink. PDFs linked in memory
        report how many notes reference them."""
        from desktop import library as lib
        real = lib.path_inside(path)
        if real is None:
            return {"error": "That file is not inside the library."}
        linked = 0
        if self.memory and str(real).lower().endswith(".pdf"):
            linked = self.memory.count_book_refs(str(real))
        try:
            from PySide6.QtCore import QFile
            if not QFile.moveToTrash(str(real)):
                return {"error": "Could not move the file to the trash."}
        except Exception as error:
            return {"error": str(error)[:120]}
        return {"ok": True, "linked": linked}

    @Slot(str, result=int)
    def libraryLinkCount(self, path):
        if not self.memory:
            return 0
        from desktop import library as lib
        real = lib.path_inside(path)
        return self.memory.count_book_refs(str(real)) if real else 0

    @Slot(str, result=bool)
    def libraryOpen(self, path):
        from desktop import library as lib
        real = lib.path_inside(path)
        if real is None:
            return False
        return QDesktopServices.openUrl(QUrl.fromLocalFile(str(real)))

    @Slot(str, result=bool)
    def libraryShowInFolder(self, path):
        from desktop import library as lib
        real = lib.path_inside(path)
        if real is None:
            return False
        folder = str(real.parent)
        # highlight the file where the platform supports it
        import sys as _sys
        if _sys.platform == "darwin":
            import subprocess
            subprocess.Popen(["open", "-R", str(real)])
            return True
        if _sys.platform.startswith("win"):
            import subprocess
            subprocess.Popen(["explorer", "/select,", str(real)])
            return True
        return QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    # ---- saved chats (sessions) -------------------------------------------------

    @Slot(result="QVariantMap")
    def sessionsInfo(self):
        sessions = getattr(self, "_sessions", None)
        return {"memoryOnly": bool(sessions is None or sessions.memory_only),
                "error": sessions.error if sessions is not None else ""}

    @Slot(result="QVariantList")
    def sessionsList(self):
        sessions = getattr(self, "_sessions", None)
        return sessions.list_chats() if sessions is not None else []

    @Slot(result=str)
    def newChatId(self):
        sessions = getattr(self, "_sessions", None)
        if sessions is not None:
            return sessions.new_id()
        import uuid
        return uuid.uuid4().hex

    @Slot("QVariantMap")
    def saveChatMeta(self, chat):
        sessions = getattr(self, "_sessions", None)
        if sessions is not None:
            sessions.save_chat(dict(chat))

    @Slot(str, result="QVariantList")
    def searchChats(self, query):
        sessions = getattr(self, "_sessions", None)
        if sessions is None:
            return []
        return sessions.search(query)

    @Slot(str, result="QVariantList")
    def loadChatMessages(self, chat_id):
        """Messages of one chat, lazily. A trailing user message with no answer
        gets a synthetic interrupted assistant row — persisted once so the
        alternation the UI relies on survives reloads."""
        sessions = getattr(self, "_sessions", None)
        if sessions is None:
            return []
        messages = sessions.load_messages(chat_id)
        for message in messages:
            self._rehydrate_pictures(sessions, message)
        if messages and messages[-1].get("role") == "user" or messages and messages[-1].get("mine"):
            row = {"mine": False, "body": "", "error": "This answer was interrupted.",
                   "interrupted": True, "invocations": [], "parts": [], "files": [],
                   "courseRecords": [], "usage": {}}
            messages.append(row)
            sessions.save_messages(chat_id, len(messages) - 1, [self._persistable(row)])
        return messages

    @staticmethod
    def _persistable(message):
        """Strip live-only state before writing; keep body, caption, pictures,
        parts, thinking, invocations, usage, error, files, courseRecords,
        activeImages — never retryTurn or provider data."""
        keep = ("mine", "body", "caption", "pictures", "parts", "thinking", "expanded",
                "error", "usage", "files", "courseRecords", "activeImages", "invocations",
                "interrupted", "replyImages")
        out = {key: message[key] for key in keep if key in message and message[key] not in (None, "", [], {})}
        if "mine" in message:
            out["mine"] = bool(message["mine"])
        if isinstance(out.get("invocations"), list):
            capped = []
            for inv in out["invocations"]:
                if not isinstance(inv, dict):
                    continue
                row = dict(inv)
                row.pop("t0", None)  # monotonic clock means nothing after restore
                text = str(row.get("thinking", "") or "")
                if len(text) > 6000:
                    row["thinking"] = text[-6000:]
                capped.append(row)
            out["invocations"] = capped
        return out

    @staticmethod
    def _extract_pictures(sessions, message, blob_list=None):
        """Pictures travel as data: URLs inside the UI; in the database the png
        bytes live once in the blobs table and the row keeps only the hash."""
        import base64, hashlib
        reply_images = message.get("replyImages")
        if reply_images:
            stored_images = []
            for image in reply_images:
                item = dict(image) if isinstance(image, dict) else {}
                data64 = item.pop("data", "")
                if data64:
                    try:
                        data = base64.b64decode(data64)
                    except ValueError:
                        data = b""
                    if data:
                        digest = hashlib.sha256(data).hexdigest()
                        if blob_list is not None:
                            blob_list.append((digest, data))
                        else:
                            sessions.save_blob(digest, data)
                        item["blob"] = digest
                stored_images.append(item)
            message["replyImages"] = stored_images
        pictures = message.get("pictures")
        if not pictures:
            return
        stored = []
        for pic in pictures:
            item = dict(pic) if isinstance(pic, dict) else {"name": "", "source": str(pic)}
            source = item.get("source", "")
            if source.startswith("data:image/png;base64,"):
                try:
                    data = base64.b64decode(source.split(",", 1)[1])
                except ValueError:
                    data = b""
                if data:
                    digest = hashlib.sha256(data).hexdigest()
                    if blob_list is not None:
                        blob_list.append((digest, data))
                    else:
                        sessions.save_blob(digest, data)
                    item["source"] = "blob:" + digest
            stored.append(item)
        message["pictures"] = stored

    @staticmethod
    def _rehydrate_pictures(sessions, message):
        import base64
        for image in message.get("replyImages") or []:
            digest = image.get("blob", "") if isinstance(image, dict) else ""
            if digest:
                data = sessions.load_blob(digest)
                if data:
                    image["data"] = base64.b64encode(data).decode()
        pictures = message.get("pictures")
        if not pictures:
            return
        for pic in pictures:
            source = pic.get("source", "") if isinstance(pic, dict) else ""
            if source.startswith("blob:"):
                data = sessions.load_blob(source[5:])
                if data:
                    pic["source"] = "data:image/png;base64," + base64.b64encode(data).decode()

    @Slot(str, int, "QVariantList")
    def saveMessages(self, chat_id, position, messages):
        """Append-or-replace message rows in one transaction. Also upserts the
        chat's own updated timestamp when metadata is passed along separately."""
        sessions = getattr(self, "_sessions", None)
        if sessions is None:
            return
        rows = []
        blob_list = []
        for message in messages:
            row = self._persistable(dict(message))
            self._extract_pictures(sessions, row, blob_list)
            rows.append(row)
        sessions.save_bundle(chat_id, position, rows, blobs=blob_list)

    @Slot(str)
    def deleteChatRecord(self, chat_id):
        sessions = getattr(self, "_sessions", None)
        if sessions is not None:
            sessions.delete_chat(chat_id)

    @Slot()
    def deleteAllChats(self):
        sessions = getattr(self, "_sessions", None)
        if sessions is not None:
            sessions.delete_all()
        try:
            from desktop import sessionfiles
            import shutil
            root = sessionfiles.root_dir()
            if root.is_dir():
                shutil.rmtree(str(root), ignore_errors=True)
        except OSError:
            pass

    @Slot(str, str, result=str)
    def exportChat(self, chat_id, path):
        """Write one chat as Markdown or JSON, chosen by the file extension.
        JSON carries model/timings/invocations for model comparison; local
        paths never leave the machine."""
        sessions = getattr(self, "_sessions", None)
        if sessions is None:
            return "Saved chats are unavailable."
        messages = sessions.load_messages(chat_id)
        meta = {}
        for row in sessions.list_chats():
            if row["id"] == chat_id:
                meta = row
                break
        try:
            if path.lower().endswith(".json"):
                out = {"title": meta.get("title", ""), "mode": meta.get("mode", "normal"),
                       "created": meta.get("created", 0), "exported": "grove", "messages": []}
                for message in messages:
                    entry = {"role": "user" if message.get("mine") else "assistant",
                             "body": message.get("body", "") or message.get("caption", "")}
                    usage = message.get("usage") or {}
                    for key in ("model", "provider", "elapsedMs", "ttftMs"):
                        if usage.get(key) is not None:
                            entry[key] = usage[key]
                    for key in ("eval_count", "completion_tokens", "output_tokens"):
                        if usage.get(key) is not None:
                            entry["outputTokens"] = usage[key]
                            break
                    if message.get("error"):
                        entry["error"] = message["error"]
                    if message.get("invocations"):
                        entry["invocations"] = [
                            {k: v for k, v in inv.items() if k in ("label", "summary", "error", "ms", "detail", "thinking", "usage")}
                            for inv in message["invocations"]]
                    if message.get("thinking"):
                        entry["thinking"] = message["thinking"]
                    out["messages"].append(entry)
                text = json.dumps(out, ensure_ascii=False, indent=2)
            else:
                lines = ["# " + (meta.get("title") or "Chat"), ""]
                for message in messages:
                    if message.get("mine"):
                        lines.append("**You:** " + (message.get("body") or message.get("caption") or ""))
                    else:
                        if message.get("error") and not message.get("body"):
                            lines.append("**Grove:** _(error: " + str(message["error"]) + ")_")
                        else:
                            lines.append("**Grove:** " + (message.get("body") or ""))
                        usage = message.get("usage") or {}
                        for image in message.get("replyImages") or []:
                            title = str(image.get("title", ""))[:120] or "Picture"
                            source = str(image.get("source", ""))
                            if source.startswith(("http://", "https://")):
                                lines.append("_Picture: [%s](%s)_" % (title, source))
                            else:
                                lines.append("_Picture: %s_" % title)
                        if usage.get("model"):
                            bits = [str(usage["model"])]
                            if usage.get("elapsedMs"):
                                bits.append("%.1f s" % (usage["elapsedMs"] / 1000))
                            lines.append("")
                            lines.append("_" + " · ".join(bits) + "_")
                    lines.append("")
                text = "\n".join(lines)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            return ""
        except OSError as error:
            return str(error)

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
            item["exists"] = self._file_openable(item["path"], recorded=False)
            out.append(item)
        return out

    @staticmethod
    def _documents_grove():
        from desktop.mcp_client import documents_dir
        return documents_dir() / "Grove"

    def _file_openable(self, path, recorded=True):
        """Open targets must sit exactly where Grove itself writes documents —
        inside the Grove output folder, a regular non-symlink pdf — never
        arbitrary text a message or the model claims is a file. Session-
        recorded paths are the common case; the folder rule is what protects
        paths persisted in older messages."""
        try:
            candidate = Path(str(path))
            folder = self._documents_grove()
            inside_output = True
            try:
                candidate.resolve().relative_to(folder.resolve())
            except (ValueError, OSError):
                inside_output = False
            inside_session = False
            try:
                from desktop import sessionfiles
                candidate.resolve().relative_to(sessionfiles.root_dir().resolve())
                inside_session = True
            except (ValueError, OSError):
                inside_session = False
            if not inside_output and not inside_session:
                return False
            if inside_output and candidate.parent.resolve() != folder.resolve():
                return False  # top level of the output folder only, no nesting tricks
            if candidate.is_symlink() or not candidate.is_file():
                return False
            return candidate.suffix.lower() == ".pdf"
        except (OSError, ValueError):
            return False

    @Slot(str, result=bool)
    def openFile(self, path):
        path = str(path)
        if not self._file_openable(path):
            return False
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(path)))

    @Slot(str, result=bool)
    def showFileInFolder(self, path):
        path = str(path)
        if not self._file_openable(path):
            return False
        folder = str(Path(path).parent)
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(folder)))

    @Slot(str, str, result=QUrl)
    def downloadDestination(self, name, suffix):
        """Qt Quick's fallback dialog only pre-fills names of existing files.
        The widget save dialog can suggest a new name without creating it."""
        from desktop.mcp_client import sanitize_filename
        if suffix not in ("pdf", "png"):
            return QUrl()
        stem = name[:-(len(suffix) + 1)] if name.lower().endswith("." + suffix) else name
        stem = sanitize_filename(stem) or ("document" if suffix == "pdf" else "picture")
        folder = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        if not folder or not Path(folder).is_dir():
            folder = str(Path.home())
        dialog = QFileDialog(None, "Download", folder, f"{suffix.upper()} files (*.{suffix})")
        dialog.setAcceptMode(QFileDialog.AcceptSave)
        dialog.setDefaultSuffix(suffix)
        dialog.selectFile(f"{stem}.{suffix}")
        if dialog.exec() != QFileDialog.Accepted:
            return QUrl()
        return dialog.selectedUrls()[0]

    @Slot(str, "QUrl", result=bool)
    def saveFileCopy(self, path, url):
        """Copy a created document to a learner-chosen location. The target
        must be a new local .pdf — never the source itself, never an
        existing file the dialog did not confirm."""
        path = str(path)
        if not self._file_openable(path):
            return False
        try:
            if not url.isLocalFile():
                return False
            target = Path(url.toLocalFile())
        except Exception:
            return False
        if target.suffix.lower() != ".pdf":
            return False
        try:
            import shutil as _shutil
            if target.resolve() == Path(path).resolve():
                return False
            _shutil.copyfile(path, str(target))
            return True
        except OSError:
            return False

    @Slot(str, "QUrl", result=bool)
    def downloadFile(self, path, url):
        """Copy a created/fetched file to a learner-chosen download location.
        Same source rules as opening; the target must be local, keep the
        source's extension family, and never be the source itself."""
        path = str(path)
        if not self._file_openable(path) and not self._session_path_ok(path):
            return False
        try:
            if not url.isLocalFile():
                return False
            target = Path(url.toLocalFile())
        except Exception:
            return False
        source_suffix = Path(path).suffix.lower()
        if source_suffix not in (".pdf", ".png", ".jpg", ".jpeg"):
            return False
        if target.suffix.lower() != source_suffix:
            return False
        try:
            import shutil as _shutil
            if target.resolve() == Path(path).resolve():
                return False
            _shutil.copyfile(path, str(target))
            return True
        except OSError:
            return False

    @Slot(str, "QUrl", result=bool)
    def saveImageCopy(self, data64, url):
        """Write one answer picture's bytes to a learner-chosen location —
        a plain download, never a Library import. Target must be a local
        .png; the payload must decode and stay within the image size caps."""
        import base64 as _b64
        try:
            if not url.isLocalFile():
                return False
            target = Path(url.toLocalFile())
        except Exception:
            return False
        if target.suffix.lower() != ".png":
            return False
        try:
            data = _b64.b64decode(str(data64), validate=True)
        except ValueError:
            return False
        if not data or len(data) > 8 * 1024 * 1024 or not data.startswith(b"\x89PNG"):
            return False
        try:
            target.write_bytes(data)
            return True
        except OSError:
            return False

    @Slot(str, result=bool)
    def fileExists(self, path):
        return self._file_openable(str(path), recorded=False)

    @Slot(int, result="QVariantMap")
    def courseState(self, index):
        if not self._course or not self.memory:
            return {}
        capture = self._captures.get(index)
        return {"enabled": index not in self._course_off, "routing": False, "records": [],
                "selectionNote": "", "misses": [], "lesson": [], "step": 0, "routeError": "",
                "captureStatus": capture.status if capture else "",
                "capture": capture.state() if capture else None, "suggestion": ""}

    @Slot(int)
    def dropCourseChat(self, index):
        self._course_off.discard(index)
        capture = self._captures.pop(index, None)
        if capture:
            capture.close()
        try:
            from desktop import sessionfiles
            sessionfiles.drop_chat("chat-" + str(index))
        except OSError:
            pass

    def _stage_change(self, index, ops, opened, head, review, reason):
        old = self._captures.pop(index, None)
        if old:
            old.close()
        self._captures[index] = agentmod.StagedChange(self, self.memory, ops, opened, head, review, reason)
        self.courseCaptureChanged.emit()

    @Slot(int, "QVariantMap", str, bool)
    def decideSuggestion(self, index, provider, model, accept):
        pass

    courseCaptureChanged = Signal()

    @Slot(int)
    def approveCapture(self, index):
        capture = self._captures.get(index)
        if capture and not capture.approve():
            capture.close()
            del self._captures[index]
        self.courseCaptureChanged.emit()

    @Slot(int)
    def discardCapture(self, index):
        capture = self._captures.pop(index, None)
        if capture:
            capture.discard()
            capture.close()
        self.courseCaptureChanged.emit()

    @Slot(int, "QVariantMap", str)
    def retryCapture(self, index, provider, model):
        pass

    @Slot(int)
    def dismissCapture(self, index):
        capture = self._captures.pop(index, None)
        if capture:
            capture.close()
        self.courseCaptureChanged.emit()


    @Slot(str, result=bool)
    def textBookEligible(self, url):
        """True when a .txt/.md file is large enough to be used as a paged book."""
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        try:
            p = Path(path)
            return p.is_file() and p.suffix.lower() in {".txt", ".md"} and p.stat().st_size > 6000
        except OSError:
            return False

    @Slot(str, int, bool, result="QVariantMap")
    def bookPage(self, url, page, visual):
        """One physical page preview for the dialog or a one-off attachment."""
        from desktop import books as bookmod
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        try:
            if isinstance(page, bool):
                page = 0
            return bookmod.read_page(path, int(page), visual=bool(visual))
        except bookmod.BookError as error:
            return {"error": str(error)}
        except (TypeError, ValueError):
            return {"error": "That page is outside this book."}

    @staticmethod
    def _clean_book_title(path):
        """Memory-node title from a file name: no extension, no '(1)' copy
        junk, no separator noise — the fallback when no model or learner
        title is available."""
        import re
        stem = Path(str(path)).stem
        stem = re.sub(r"\s*[\(\[]\d+[\)\]]\s*$", "", stem)  # trailing (1) / [2]
        stem = re.sub(r"[_\-]+", " ", stem)
        stem = " ".join(stem.split()).strip(" .")
        return (stem or "Linked document")[:80]

    @staticmethod
    def _sanitize_model_title(raw, path):
        """Model-supplied titles still get the filename-junk treatment: no
        extensions, no copy markers, capped, never empty."""
        import re
        title = " ".join(str(raw or "").split())
        title = re.sub(r"\.(pdf|txt|md|epub)$", "", title, flags=re.IGNORECASE)
        title = re.sub(r"\s*[\(\[]\d+[\)\]]\s*$", "", title)
        title = title.strip(" .")
        if not title:
            return ""
        return title[:80]

    def _find_linked_book(self, path):
        """Existing memory nodes already linking this same book: matched by
        the library copy's realpath, or by size plus streaming sha256 when the
        paths differ. Never raises; worst case is no detection."""
        import hashlib
        if not self.memory:
            return []
        entries = self.memory.book_ref_entries()
        if not entries:
            return []
        try:
            source_real = str(Path(path).resolve())
            source_size = Path(path).stat().st_size
        except OSError:
            return []

        def digest_of(target):
            try:
                digest = hashlib.sha256()
                with open(target, "rb") as handle:
                    while True:
                        block = handle.read(1 << 20)
                        if not block:
                            break
                        digest.update(block)
                return digest.hexdigest()
            except OSError:
                return ""

        matches = []
        source_digest = ""
        for entry in entries:
            ref_path = entry.get("path") or ""
            try:
                if str(Path(ref_path).resolve()) == source_real:
                    matches.append(entry)
                    continue
            except OSError:
                pass
            if entry.get("size") != source_size:
                continue
            if not source_digest:
                source_digest = digest_of(path)
            if source_digest and digest_of(ref_path) == source_digest:
                matches.append(entry)
        return matches

    @Slot(str, str, str, str, int, bool, "QVariantMap", str, str, result="QVariantMap")
    def planBookLink(self, url, parent, title, topic, page, visual,
                     provider=None, model="", vision="unknown"):
        """Single-create plan for a textbook link. When the chat's provider and
        model are supplied, one bounded model call describes the book from
        sampled pages and the description becomes the note body; the review
        rows then arrive through bookLinkPlanned (this call returns pending).
        Without a model the deterministic outline text is used immediately.
        Preview-only either way: memory.prepare validates without committing,
        and paths never enter prompts."""
        from desktop import books as bookmod
        if not self.memory:
            return {"error": "Pinned memory is not available."}
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        title = str(title).strip()[:120]
        topic = str(topic).strip()[:600]
        parent = str(parent)
        try:
            if isinstance(page, bool):
                raise bookmod.BookError("That page is outside this book.")
            info = bookmod.load_info(path)
            if not isinstance(page, int) or page < 1 or page > info["count"]:
                raise bookmod.BookError("That page is outside this book.")
        except bookmod.BookError as error:
            return {"error": str(error)}
        self._book_plan = None  # a new plan always supersedes an unapplied one
        target = self.memory.inspect_node(parent)
        if not target or target.get("kind") != "folder" or parent.startswith("pin:") or parent == "pinned":
            return {"error": "Choose a memory folder outside the pinned branch."}
        outline_lines = ["- {} (page {})".format(entry["title"], entry["page"])
                         for entry in info["outline"][:30]]
        fallback_title = title or self._clean_book_title(path)
        text = topic if topic else "Linked textbook reference."
        text += "\n\nStarts at page " + str(page) + "."
        if outline_lines:
            text += "\n\nOutline:\n" + "\n".join(outline_lines)
        text = text[:2800]  # stays inside the memory content limit regardless of outline size
        ops = [{"op": "create", "id": "new1", "kind": "note", "parent": parent,
                "title": fallback_title, "text": text}]
        head = self.memory.head()
        preview = self.memory.prepare(ops, [parent], head)
        if preview.get("error"):
            return {"error": preview["error"]}
        # nothing is copied at plan time: the Apply step copies into the
        # library off the UI thread. Until then the original's own stat is
        # the change detector.
        try:
            stat = bookmod.stat_of(path)
        except bookmod.BookError as error:
            return {"error": str(error)}
        # the same book already linked elsewhere is never described again and
        # never duplicated silently: the card offers the existing note instead
        existing = self._find_linked_book(path)
        if existing:
            best = existing[0]
            same_page = any(int(e.get("start") or 1) == page for e in existing)
            self._book_already = {"url": str(url), "parent": parent, "page": page,
                                  "existing": existing, "title": best.get("title") or ""}
            return {"already": {"title": best.get("title") or "", "node": best.get("id") or "",
                                "samePage": bool(same_page)}}
        self._book_already = None
        is_text = info.get("kind") == "text"
        # sample the first pages plus the start page: they drive both the
        # description call and the visual decision
        count = int(info.get("count") or 1)
        spread = []
        for cand in (1, 2, 3, page):
            cand = max(1, min(count, int(cand)))
            if cand not in spread:
                spread.append(cand)
        spread = spread[:4]
        samples = []
        sparse_votes = 0
        vision_yes = str(vision) != "no"
        for physical in spread:
            try:
                read = bookmod.read_page(path, physical, visual=False)
            except bookmod.BookError:
                continue
            text_now = (read.get("text") or "")[:1500]
            sparse = len(text_now.strip()) < 150
            if sparse:
                sparse_votes += 1
            entry = {"page": physical, "text": text_now}
            # page samples go to the model as images plus text
            if not is_text:
                try:
                    rendered = bookmod.read_page(path, physical, visual=True)
                    if rendered.get("png"):
                        entry["png"] = rendered["png"]
                        entry["image"] = True
                except bookmod.BookError:
                    pass
            samples.append(entry)
        # slides and scan-like books are visual by nature: decide from the
        # samples, never from a checkbox. Text books are never visual.
        auto_visual = bool(samples) and sparse_votes * 2 >= len(samples) and vision_yes
        book_visual = (bool(visual) or auto_visual) and not is_text
        self._book_plan = {
            "ops": ops, "head": preview.get("head", head), "parent": parent, "title": fallback_title,
            "user_title": title, "fallback_title": fallback_title,
            "source": str(Path(path).resolve()), "source_stat": stat,
            "book": {"start": page, "visual": book_visual},
            "topic": topic, "outline_lines": outline_lines, "page": page,
            "samples": samples, "count": count, "is_text": is_text,
        }
        plan_label = "Create '{}' under '{}', starting at page {}".format(fallback_title, target["title"], page)
        if not provider or not model:
            # no model given: deterministic text at once (the fallback body)
            return {"review": preview.get("review", []), "head": self._book_plan["head"],
                    "plan": plan_label, "title": fallback_title, "fallback": True}
        started = self._describe_book(provider, model)
        if not started:
            return {"review": preview.get("review", []), "head": self._book_plan["head"],
                    "plan": plan_label, "title": fallback_title, "fallback": True}
        return {"pending": True, "plan": plan_label}

    def _kill_book_describe(self):
        state = getattr(self, "_book_describe", None)
        self._book_describe = None
        if not state:
            return
        timer = state.get("timer")
        if timer:
            timer.stop()
            timer.deleteLater()
        proc = state.get("process")
        if proc:
            if proc.state() != QProcess.NotRunning:
                proc.kill()
            proc.deleteLater()

    def _book_note_text(self, plan, description="", keywords=None):
        """Note body: optional learner topic first, then the model description
        and topic keywords, then the start page and outline — capped as before."""
        topic = plan.get("topic") or ""
        parts = []
        if topic:
            parts.append(topic)
        if description:
            parts.append(description)
        elif not topic:
            parts.append("Linked textbook reference.")
        if keywords:
            parts.append("Topics: " + ", ".join(keywords))
        parts.append("Starts at page " + str(plan.get("page") or 1) + ".")
        text = "\n\n".join(parts)
        if plan.get("outline_lines"):
            text += "\n\nOutline:\n" + "\n".join(plan["outline_lines"])
        return text[:2800]

    def _describe_book(self, provider, model):
        """One bounded model call describing the planned book from its sampled
        pages — same worker plumbing as a turn, never a path in the prompt.
        The result rebuilds the note body and emits bookLinkPlanned exactly
        once; any failure falls back to the deterministic outline text."""
        plan = getattr(self, "_book_plan", None)
        if not plan or not plan.get("samples"):
            return False
        self._kill_book_describe()  # a new plan supersedes a running pass
        pages_payload = []
        images = []
        for entry in plan["samples"]:
            if entry.get("image") and entry.get("png"):
                pages_payload.append({"page": entry["page"], "note": "this page is attached as an image"})
                images.append(entry["png"])
            else:
                pages_payload.append({"page": entry["page"], "text": entry.get("text", "")})
        payload = {"title": plan["title"], "pages": plan["count"],
                   "outline": plan.get("outline_lines", [])[:30],
                   "samplePages": pages_payload}
        message = {"role": "user",
                   "content": "Describe this document. The data as JSON:\n" + json.dumps(payload, ensure_ascii=False)}
        if images:
            message["images"] = images
        turn = {"provider": self._provider(dict(provider)), "model": str(model),
                "mode": "describebook", "context": "{}", "messages": [message]}
        process = QProcess(self)
        state = {"process": process, "text": "", "done": False}
        self._book_describe = state
        timer = QTimer(self)
        timer.setSingleShot(True)
        state["timer"] = timer

        def finish(description="", keywords=None, fallback=True, model_title=""):
            if getattr(self, "_book_describe", None) is not state or state.get("done"):
                return
            state["done"] = True
            self._kill_book_describe()
            current = getattr(self, "_book_plan", None)
            if current is not plan or not self.memory:
                return  # superseded or cancelled while the call ran
            # the learner's own title always wins; then the model's; last the
            # cleaned file name — never raw first-page text anywhere
            final_title = (plan.get("user_title") or model_title
                           or plan.get("fallback_title") or "Linked document")[:80]
            plan["title"] = final_title
            text = self._book_note_text(plan, description, keywords)
            ops = [{"op": "create", "id": "new1", "kind": "note",
                    "parent": plan["parent"], "title": final_title, "text": text}]
            preview = self.memory.prepare(ops, [plan["parent"]], plan["head"])
            if preview.get("error"):
                self.bookLinkPlanned.emit({"error": preview["error"]})
                return
            plan["ops"] = ops
            self.bookLinkPlanned.emit({"review": preview.get("review", []),
                                       "fallback": bool(fallback),
                                       "description": description,
                                       "title": final_title})

        def drain():
            if getattr(self, "_book_describe", None) is not state:
                return
            while process.canReadLine():
                try:
                    event = json.loads(bytes(process.readLine()))
                except ValueError:
                    continue
                state["text"] += str(event.get("text") or "")
                if event.get("done"):
                    pass

        def completed():
            if getattr(self, "_book_describe", None) is not state or state.get("done"):
                return
            raw = state["text"].strip()
            description, keywords, model_title = "", None, ""
            start = raw.find("{")
            end = raw.rfind("}")
            if start >= 0 and end > start:
                try:
                    parsed = json.loads(raw[start:end + 1])
                    if isinstance(parsed.get("description"), str) and parsed["description"].strip():
                        description = " ".join(parsed["description"].split())[:900]
                    if isinstance(parsed.get("title"), str) and parsed["title"].strip():
                        model_title = self._sanitize_model_title(parsed["title"], plan.get("source", ""))
                    if isinstance(parsed.get("keywords"), list):
                        keys = [str(k).strip()[:40] for k in parsed["keywords"]
                                if isinstance(k, str) and k.strip()][:8]
                        if keys:
                            keywords = keys
                except ValueError:
                    pass
            if description:
                finish(description, keywords, fallback=False, model_title=model_title)
            else:
                finish()

        def failed(*_args):
            finish()

        process.readyReadStandardOutput.connect(drain)
        process.finished.connect(lambda *_a: (drain(), completed()))
        process.errorOccurred.connect(lambda *_a: failed())
        timer.timeout.connect(failed)
        timer.start(120000)
        process.start(str(WORKER), [])
        if not process.waitForStarted(3000):
            finish()
            return True
        process.write(json.dumps(turn, ensure_ascii=False).encode("utf-8"))
        process.closeWriteChannel()
        return True

    @Slot(result="QVariantMap")
    def planBookLinkAnother(self):
        """'Link another start page' on an already-linked book: a new node at
        the chosen page reusing the existing node's title and description —
        zero model calls, since the book was already described once."""
        import re
        from desktop import books as bookmod
        stashed = getattr(self, "_book_already", None)
        if not stashed or not self.memory:
            return {"error": "There is no earlier link to reuse."}
        existing = stashed.get("existing") or []
        if not existing:
            return {"error": "There is no earlier link to reuse."}
        path = QUrl(str(stashed["url"])).toLocalFile() if QUrl(str(stashed["url"])).isLocalFile() else str(stashed["url"])
        page = int(stashed.get("page") or 1)
        parent = str(stashed.get("parent") or "root")
        try:
            info = bookmod.load_info(path)
            stat = bookmod.stat_of(path)
        except bookmod.BookError as error:
            return {"error": str(error)}
        node = self.memory.inspect_node(existing[0]["id"])
        if not node:
            return {"error": "The earlier note no longer exists."}
        title = str(node.get("title") or existing[0].get("title") or "")[:80]
        body = str(node.get("text") or "")
        line = "Starts at page " + str(page) + "."
        if re.search(r"Starts at page \d+\.", body):
            body = re.sub(r"Starts at page \d+\.", line, body, count=1)
        else:
            body = (body + "\n\n" + line).strip()
        ops = [{"op": "create", "id": "new1", "kind": "note",
                "parent": parent, "title": title, "text": body[:2800]}]
        head = self.memory.head()
        preview = self.memory.prepare(ops, [parent], head)
        if preview.get("error"):
            return {"error": preview["error"]}
        self._kill_book_describe()
        self._book_plan = {
            "ops": ops, "head": preview.get("head", head), "parent": parent, "title": title,
            "user_title": "", "fallback_title": title,
            "source": str(Path(path).resolve()), "source_stat": stat,
            "book": {"start": page, "visual": bool((existing[0] or {}).get("visual"))},
            "topic": "", "outline_lines": [], "page": page,
            "samples": [], "count": int(info.get("count") or 1),
            "is_text": info.get("kind") == "text",
        }
        return {"review": preview.get("review", []), "head": self._book_plan["head"],
                "plan": "Create '{}' starting at page {}".format(title, page),
                "title": title, "reused": True}

    @Slot()
    def cancelBookLink(self):
        """Closing the dialog without Apply discards any staged link plan."""
        self._kill_book_describe()
        self._book_plan = None
        self._book_already = None

    @Slot(result="QVariantMap")
    def applyBookLink(self):
        """Apply the pending textbook link after explicit final approval:
        re-validates the head, refuses a changed file, then commits the note
        and the private file mapping in one transaction."""
        from desktop import books as bookmod
        plan = getattr(self, "_book_plan", None)
        if not plan or not self.memory:
            return {"error": "There is no textbook link to apply."}
        if getattr(self, "_book_busy", False):
            return {"busy": True}
        if not bookmod.unchanged(plan["source"], plan["source_stat"]):
            return {"error": "The PDF changed since the link was planned. Plan it again."}
        # copy + commit off the UI thread: large books never freeze the dialog
        self._book_busy = True

        def work():
            # the slow part — copying the book — happens here off the UI
            # thread; the quick memory commit then runs back on the UI thread
            # like every other write, so no sqlite lock crosses threads
            from desktop import library as lib
            copied = {}
            try:
                copy_path, _duplicate = lib.import_file(plan["source"])
                copied["path"] = copy_path
            except (OSError, bookmod.BookError) as error:
                copied["error"] = "Could not copy the PDF into the library: " + str(error)[:140]

            def finish():
                self._book_busy = False
                if "error" in copied:
                    self.bookLinkDone.emit({"error": copied["error"]})
                    return
                stat = bookmod.stat_of(str(copied["path"]))
                book = dict(plan["book"])
                book.update({"path": str(Path(str(copied["path"])).resolve()),
                             "mtime_ns": stat["mtime_ns"], "size": stat["size"]})
                error = self.memory.apply(plan["ops"], [plan["parent"]], plan["head"],
                                          author="user-approved", book=book)
                if error:
                    self.bookLinkDone.emit({"error": error})
                    return
                self._book_plan = None
                self.memoryChanged.emit()
                self.bookLinkDone.emit({"ok": True})
            QTimer.singleShot(0, self, finish)

        threading.Thread(target=work, daemon=True).start()
        return {"busy": True}

    @Slot(str, result="QVariantMap")
    def pinnedContext(self, mode):
        if not self.memory:
            return {}
        return self.memory.context(str(mode))

    @Slot("QVariantMap", str, str, str)
    def proposePin(self, provider, model, scope, request):
        if not self.memory:
            self.pinProposal.emit("", "Pinned memory is not available.")
            return
        if scope not in ("all", "normal", "teach", "guide"):
            return
        if self.pin_process and self.pin_process.state() != QProcess.NotRunning:
            return
        original = self.memory.note(scope)
        turn = {
            "provider": self._provider(provider),
            "model": model,
            "mode": "pin",
            "context": json.dumps({"scope": scope, "original": original}),
            "messages": [{"role": "user", "content": str(request)}],
        }
        if turn["provider"].get("cloud") and not turn["provider"].get("token"):
            self.pinProposal.emit("", "Connect the cloud provider before asking for a change.")
            return
        self.pin_generation += 1
        generation = self.pin_generation
        process = QProcess(self)
        self.pin_process = process
        self.pin_cloud = turn["provider"].get("cloud") or ""

        def done():
            if generation != self.pin_generation or process is not self.pin_process:
                delete_later(process)
                return
            self.pin_process = None
            failure = ""
            proposal = ""
            if process.error() == QProcess.FailedToStart:
                failure = "The memory proposal worker failed to start. Nothing was changed."
            elif process.exitCode() != 0:
                stderr = bytes(process.readAllStandardError()).decode(errors="replace")
                from desktop.provider_errors import append_detail, status_detail
                status, detail = status_detail(stderr)
                if status:
                    label = "cloud provider" if self.pin_cloud else "provider"
                    failure = append_detail("The " + label + " returned HTTP " + status + ".",
                                            detail if self.pin_cloud else "")
                    failure += " Nothing was changed."
                else:
                    failure = "The memory proposal worker failed. Nothing was changed."
            else:
                events = []
                try:
                    events = [json.loads(line) for line in bytes(process.readAllStandardOutput()).decode().splitlines()]
                except ValueError:
                    pass
                if not events or not events[-1].get("done"):
                    failure = "The model did not return a valid proposal. Nothing was changed."
                elif events[-1].get("done_reason") == "length":
                    failure = "The proposal was cut off by the output limit. Nothing was changed."
                else:
                    reply = "".join(event.get("text", "") for event in events).strip()
                    if not reply:
                        failure = "The model returned an empty reply. Nothing was changed."
                    else:
                        fence = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", reply, re.DOTALL | re.IGNORECASE)
                        try:
                            def no_duplicates(pairs):
                                keys = [key for key, _ in pairs]
                                if len(keys) != len(set(keys)):
                                    raise ValueError("duplicate keys")
                                return dict(pairs)
                            parsed = json.loads(fence.group(1) if fence else reply, object_pairs_hook=no_duplicates)
                            if not isinstance(parsed, dict) or set(parsed.keys()) != {"text"} or not isinstance(parsed["text"], str):
                                raise ValueError("shape")
                            stripped = parsed["text"].strip()
                            if len(stripped) > 1200:
                                failure = "The proposal is too long for a pinned note. Nothing was changed."
                            elif stripped == original:
                                failure = "The proposal matches the current note. Nothing was changed."
                            else:
                                proposal = stripped
                        except ValueError:
                            failure = "The model did not return a valid proposal. Nothing was changed."
            self.pinProposal.emit(proposal, failure)
            delete_later(process)

        process.finished.connect(done)
        process.errorOccurred.connect(lambda error: done() if error == QProcess.FailedToStart else None)
        process.start(str(WORKER), [])
        process.write(json.dumps(turn, ensure_ascii=False).encode("utf-8"))
        process.closeWriteChannel()

    @Slot()
    def cancelPin(self):
        self.pin_generation += 1
        if self.pin_process and self.pin_process.state() != QProcess.NotRunning:
            self.pin_process.kill()

    @Slot(QUrl, str, result=bool)
    def saveCode(self, url, text):
        if not url.isLocalFile():
            return False
        path = Path(url.toLocalFile())
        if path.suffix.lower() != ".txt":
            return False
        try:
            output = QSaveFile(str(path))
            if not output.open(QIODevice.WriteOnly):
                return False
            output.write(text.encode("utf-8"))
            return output.commit()
        except OSError:
            return False

    @Slot("QVariantList", result="QVariantMap")
    def snapshotFiles(self, files):
        items = []
        try:
            for item in files:
                copied = dict(item)
                url = QUrl(copied.get("url", ""))
                if url.scheme().lower() in {"http", "https"}:
                    raise ValueError("Select a local file.")
                if "png" not in copied:
                    if not url.isLocalFile():
                        raise ValueError("Select a local file.")
                    path = Path(url.toLocalFile())
                    if not path.is_file():
                        raise ValueError("Select a local file.")
                    if path.suffix.lower() in IMAGE_SUFFIXES:
                        copied["png"] = read_image(path)
                items.append(copied)
            return {"items": items}
        except (OSError, TypeError, ValueError) as error:
            return {"error": str(error)}

    @Slot(result="QVariantMap")
    def clipboardImages(self):
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        if not mime:
            return {}
        if mime.hasUrls():
            urls = [url.toString(QUrl.FullyEncoded) for url in mime.urls()
                    if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_SUFFIXES]
            if urls:
                return {"urls": urls}

        # Some Wayland sources offer encoded image bytes rather than Qt's image type.
        formats = [fmt for fmt in mime.formats() if fmt.startswith("image/") and fmt != "image/svg+xml"]
        if not mime.hasImage() and not formats:
            return {}
        image = clipboard.image()
        for fmt in formats:
            if not image.isNull():
                break
            image = QImage.fromData(mime.data(fmt))
        if image.isNull():
            return {"error": "Could not read the copied image."}
        try:
            preview = image.scaled(72, 72, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            return {"image": {
                "name": f"Pasted image {next(self.paste_ids)}.png",
                "url": "data:image/png;base64," + encode_png(preview),
                "png": encode_png(cap_image_pixels(image)),
            }}
        except ValueError as error:
            return {"error": str(error)}

    @Slot("QVariantMap", str, result=int)
    def lookup(self, provider, model):
        provider = self._provider(provider)
        process = QProcess(self)
        self.lookups.add(process)
        self.lookup_clouds[process] = provider.get("cloud")
        key = next(self.lookup_ids)

        def done():
            self.lookups.discard(process)
            self.lookup_clouds.pop(process, None)
            try:
                error = bytes(process.readAllStandardError()).decode(errors="replace").strip()
                try:
                    models = json.loads(bytes(process.readAllStandardOutput()))
                except ValueError:
                    models = []
                    error = error or "Could not read model information."
            except RuntimeError:
                return  # teardown already destroyed the process object
            self.catalogReady.emit(key, models, error[:200])
            delete_later(process)

        process.finished.connect(done)
        process.errorOccurred.connect(lambda error: done() if error == QProcess.FailedToStart else None)
        process.start(str(WORKER), ["--models"])
        process.write(json.dumps({"provider": provider, "model": model}).encode())
        process.closeWriteChannel()
        return key


    def close(self):
        if self._mcp_flow is not None:
            self._mcp_flow.cancel()
            self._mcp_flow = None
        self.stop()
        self.cancelPin()
        if self._organizer is not None:
            self._organizer.close()
        for capture in self._captures.values():
            capture.close()
        self._captures = {}
        processes = list(self.lookups) + [self.math]
        if self.pin_process:
            processes.append(self.pin_process)
        for process in processes:
            if process.state() != QProcess.NotRunning:
                process.kill()
                process.waitForFinished(2000)

    def _library_import_attachments(self, snapshot):
        """Images and text/markdown attachments join the library when the
        message is actually sent. Import failure never blocks sending."""
        # turn["files"] is the list Conversation.qml builds (snapshot.items);
        # tolerate the {items: [...]} shape too
        if isinstance(snapshot, dict):
            items = snapshot.get("items")
        else:
            items = snapshot
        if not items:
            return
        threading.Thread(target=self._import_attachment_items,
                         args=(list(items),), daemon=True).start()

    def _import_attachment_items(self, items):
        from desktop import library as lib
        imported = 0
        for item in items:
            try:
                name = str(item.get("name", ""))
                lower = name.lower()
                path = QUrl(str(item.get("url", ""))).toLocalFile() if item.get("url") else str(item.get("path", ""))
                if path.lower().endswith(".pdf") and path and Path(path).is_file():
                    # a textbook page attachment imports the PDF itself
                    lib.import_file(path)
                    imported += 1
                    continue
                if not lower.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".txt", ".md")):
                    continue
                if path and Path(path).is_file():
                    lib.import_file(path, name)
                    imported += 1
                elif item.get("png"):
                    import base64
                    lib.import_bytes(base64.b64decode(item["png"]), name or "image.png")
                    imported += 1
                elif item.get("text") is not None and lower.endswith((".txt", ".md")):
                    lib.import_bytes(str(item["text"]).encode("utf-8"), name or "notes.txt")
                    imported += 1
            except (OSError, ValueError) as error:
                text = "Could not add a file to the library: " + str(error)[:100]
                QTimer.singleShot(0, self, lambda line=text: self.notice.emit(line))

    @Slot("QVariantMap")
    def send(self, turn):
        """One planner call, then one tool loop until the model answers in text."""
        turn = dict(turn)
        turn["provider"] = self._provider(turn["provider"])
        self._turn_provider = dict(turn["provider"] or {})
        self._turn_model = str(turn.get("model", ""))
        self._turn_invocations = []  # chat switches never leak another turn's activity
        self._turn_t0, self._turn_ttft = time.monotonic(), None
        self.result, self.answer, self.cancelled = None, "", False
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
                    lambda: bool(memory.opened - {"root"}) or "read_document" in agent.used))
                flow.guard_haystack = lambda: "\n".join(
                    str(m.get("content", "")) for m in turn["messages"] + agent.transcript
                    if m.get("role") in ("user", "tool"))
            agent = self._agent = agentmod.Agent(self, WORKER, turn, tools, mode=mode,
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
        flow = self._mcp_flow = McpFlow(self, WORKER)
        flow.changed.connect(self.mcpActivityChanged)
        flow.discover(turn, self._turn_invocations, begin)

    def _agent_delta(self, piece):
        if self._turn_ttft is None:
            self._turn_ttft = time.monotonic() - self._turn_t0
        self.answer += piece
        self.delta.emit(piece)

    def _agent_reset(self):
        self.answer = ""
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
            self.math.start("node", ["--max-old-space-size=96", str(DESKTOP / "math.mjs")])
            self.math.write(self.answer.encode())
            self.math.closeWriteChannel()
            self.timeout.start()
        else:
            self.finished.emit(self.result, [])

    mcpActivityChanged = Signal()

    @Slot(str)
    def decideMcp(self, choice):
        if self._mcp_flow is not None:
            self._mcp_flow.decide(str(choice))
            self.mcpActivityChanged.emit()

    @Slot(result="QVariantMap")
    def mcpReview(self):
        if self._mcp_flow is None:
            return {}
        pending = self._mcp_flow.pending_review()
        if pending is None:
            return {}
        # long or multiline string arguments (LaTeX source arrives this way,
        # usually verbatim from a <raw> block) are shown as readable plain text
        # in their own labelled boxes; everything else stays compact JSON
        arguments = pending["arguments"] if isinstance(pending["arguments"], dict) else {}
        long_args = []
        rest = {}
        short_args = []
        for key, value in arguments.items():
            if isinstance(value, str) and (len(value) > 160 or "\n" in value):
                long_args.append({"name": str(key), "text": value})
            elif isinstance(value, str):
                short_args.append({"name": str(key), "text": value})
            else:
                rest[key] = value
        from desktop.mcp_flow import tool_title, server_title
        tool = str(pending["tool"])
        server, _, bare = tool.partition(".")
        reason = str(pending.get("reason", "") or "")
        if reason:
            reason = reason[:1].upper() + reason[1:]
        # known servers introduce themselves by their human title; a custom
        # server names both itself and the tool
        if server in ("web", "latex", "images"):
            title = server_title(server)
        else:
            title = server + ": " + tool_title(bare) if server else tool_title(bare)
        return {"tool": tool, "reason": reason,
                "title": title,
                "arguments": json.dumps(rest, ensure_ascii=False, indent=1),
                "shortArguments": short_args,
                "longArguments": long_args,
                "notesOpen": bool(pending.get("notesOpen"))}

    @Slot(result=bool)
    def mcpAvailable(self):
        return mcp_configured()

    @Slot()
    def resetMcpAlways(self):
        McpFlow.reset_always()
        self.mcpActivityChanged.emit()

    mcpToolsChanged = Signal()
    mcpInspectResult = Signal(str, "QVariantMap")  # purpose tag, result

    # ---- tools screen: on/off persistence -----------------------------------
    @staticmethod
    def _mcp_settings():
        import os as _os
        from PySide6.QtCore import QSettings as _QS
        root = _os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return _QS(str(Path(root) / "grove" / "mcp-approvals.ini"), _QS.IniFormat)

    @Slot(result=bool)
    def mcpEnabled(self):
        return self._mcp_settings().value("ui/mcpOn", "1") == "1"

    @Slot(bool)
    def setMcpEnabled(self, on):
        settings = self._mcp_settings()
        settings.setValue("ui/mcpOn", "1" if on else "0")
        settings.sync()
        self.mcpToolsChanged.emit()

    def _mcp_auto_on(self):
        """The first server being added switches MCP on automatically."""
        if not self.mcpEnabled():
            self.setMcpEnabled(True)

    # ---- tools screen: rows --------------------------------------------------
    @Slot(result="QVariantMap")
    def mcpToolsState(self):
        """Everything the Tools screen shows: rows, error, install hint."""
        data, error = mcp_config.read_config()
        out = {"error": error, "servers": [], "installed": mcp_config.VENV_PYTHON.exists()}
        if data is None:
            return out
        discovered = {}
        if self._mcp_cache:
            for tool in self._mcp_cache.get("tools") or []:
                server = str(tool.get("name", "")).partition(".")[0]
                short = str(tool.get("name", "")).partition(".")[2]
                discovered.setdefault(server, []).append(
                    {"name": short, "description": str(tool.get("description", ""))[:300]})
        rows = []
        for name, server in sorted((data.get("mcpServers") or {}).items()):
            if not isinstance(server, dict):
                continue
            allowlist = [str(t) for t in server.get("tools") or []]
            tools = []
            seen = set()
            for entry in discovered.get(name) or []:
                tools.append({"name": entry["name"], "description": entry["description"],
                              "enabled": entry["name"] in allowlist})
                seen.add(entry["name"])
            for tool_name in allowlist:
                if tool_name not in seen:
                    tools.append({"name": tool_name, "description": "", "enabled": True})
            rows.append({
                "name": name,
                "host": mcp_config.host_label(server),
                "local": mcp_config.is_builtin_latex(server),
                "transport": "url" if server.get("url") else "command",
                "target": str(server.get("url") or server.get("command") or ""),
                "args": list(server.get("args") or []),
                "tools": tools,
                "keys": sorted(set(list(server.get("envKeys") or [])
                                   + list((server.get("headerKeys") or {}).values()))),
            })
        out["servers"] = rows
        return out

    def _write_tools_config(self, data):
        mcp_config.write_config(data)
        self._mcp_cache = None  # any config change fails closed past the cache
        self.mcpToolsChanged.emit()

    @Slot(str, str, bool, result=str)
    def mcpToggleTool(self, name, tool, on):
        """Allowlist checkboxes apply immediately; nothing is ever half-saved."""
        data, error = mcp_config.read_config()
        if data is None:
            return error
        server = (data.get("mcpServers") or {}).get(str(name))
        if not isinstance(server, dict):
            return "Unknown server."
        tools = [str(t) for t in server.get("tools") or []]
        tool = str(tool)
        if on and tool not in tools:
            tools.append(tool)
        elif not on and tool in tools:
            tools.remove(tool)
        if not tools:
            return "A server needs at least one tool — remove the server instead."
        server = dict(server)
        server["tools"] = tools
        data["mcpServers"][str(name)] = server
        try:
            self._write_tools_config(data)
        except OSError:
            return "Could not write the tools configuration."
        return ""

    @Slot(str, result=str)
    def mcpRemoveServer(self, name):
        name = str(name)
        data, error = mcp_config.read_config()
        if data is None:
            return error
        if name not in (data.get("mcpServers") or {}):
            return "Unknown server."
        del data["mcpServers"][name]
        # its vault keys go with it: orphaned secrets never linger
        if self.vault is not None:
            prefix = "mcp-%s-" % name
            for record_id in self.vault._all_records():
                if record_id.startswith(prefix):
                    try:
                        self.vault.forget(record_id)
                    except Exception:
                        pass
        # its always-allow entries go with it, via the owner index written at
        # decision time; entries too old to have an owner row are inert anyway
        # because the binding covers the exact config bytes
        settings = self._mcp_settings()
        for fingerprint in str(settings.value("mcp/owner/" + name, "") or "").split():
            settings.remove("mcp/always/" + fingerprint)
        settings.remove("mcp/owner/" + name)
        settings.sync()
        try:
            self._write_tools_config(data)
        except OSError:
            return "Could not write the tools configuration."
        return ""

    @Slot(result="QVariantList")
    def mcpPresets(self):
        return [{"key": key, "name": preset["name"], "title": preset["title"],
                 "text": preset["text"]} for key, preset in mcp_config.PRESETS.items()]

    @Slot(str, result=str)
    def mcpAddPreset(self, key):
        preset = mcp_config.PRESETS.get(str(key))
        if preset is None:
            return "Unknown preset."
        data, error = mcp_config.read_config()
        if data is None:
            return error
        servers = data.setdefault("mcpServers", {})
        name = preset["name"]
        if name in servers:
            return "'" + name + "' is already configured."
        problem = mcp_config.validate_server(name, preset["server"])
        if problem:
            return problem
        servers[name] = dict(preset["server"])
        try:
            self._write_tools_config(data)
        except OSError:
            return "Could not write the tools configuration."
        self._mcp_auto_on()
        return ""

    # ---- tools screen: paste config ------------------------------------------
    @Slot(str, result="QVariantMap")
    def mcpPasteConfig(self, text):
        """Parse pasted mcpServers JSON. Secret values are held only in memory
        until Save writes them to the vault — never shown again, never in the
        file."""
        entries, error = mcp_config.parse_pasted(str(text))
        if error:
            return {"error": error, "entries": []}
        for entry in entries:
            for key, value in (entry.pop("secrets", {}) or {}).items():
                self._pending_secrets[(str(entry.get("name", "")), key)] = value
        return {"error": "", "entries": [
            {"name": e["name"], "server": e["server"],
             "keyNames": sorted(set((e["server"].get("envKeys") or [])
                                    + list((e["server"].get("headerKeys") or {}).values())))}
            for e in entries]}

    # ---- tools screen: inspect / test ----------------------------------------
    def _start_inspect(self, entry, purpose):
        """One QProcess running mcp_client --inspect; result arrives through
        mcpInspectResult. Nothing is written anywhere by inspecting."""
        if self._inspect_process is not None:
            self.mcpInspectResult.emit(purpose, {"error": "Another check is still running."})
            return False
        python = str(mcp_config.VENV_PYTHON)
        if not Path(python).exists():
            self.mcpInspectResult.emit(purpose, {
                "error": "MCP support is not installed. Run: python3 -m venv .venv-mcp && .venv-mcp/bin/pip install mcp"})
            return False
        server_name = str(entry.get("name", ""))
        env_keys = list(entry.get("envKeys") or []) + list((entry.get("headerKeys") or {}).values())
        from PySide6.QtCore import QProcessEnvironment
        environment = QProcessEnvironment.systemEnvironment()
        for key in env_keys:
            value = ""
            if (server_name, key) in self._pending_secrets:
                value = self._pending_secrets[(server_name, key)]
            elif self.vault is not None:
                try:
                    # vault first, per key order — inspect never writes anything
                    value = self.vault.load(
                        mcp_config.key_id(server_name, key)).get("token", "")
                except Exception:
                    value = ""
            if not value:
                import os as _os
                value = _os.environ.get(key, "")
            if value:
                environment.insert(mcp_config.env_var_name(server_name, key), value)
        process = QProcess(self)
        process.setProcessEnvironment(environment)
        self._inspect_process = process
        self._inspect_context = purpose

        def finished():
            raw = bytes(process.readAllStandardOutput()).decode(errors="replace")
            payload = {}
            for line in raw.splitlines():
                try:
                    payload = json.loads(line)
                    break
                except ValueError:
                    continue
            if not payload:
                payload = {"error": "The server did not answer."}
            if isinstance(payload.get("tools"), list):
                payload = {"tools": [{"name": str(t.get("name", "")),
                                      "description": str(t.get("description", ""))[:300],
                                      "supported": bool(t.get("supported"))}
                                     for t in payload["tools"] if isinstance(t, dict)]}
            elif "error" not in payload:
                payload = {"error": "The server did not answer."}
            purpose_now = self._inspect_context or purpose
            self._inspect_process = None
            self._inspect_context = None
            delete_later(process)
            self.mcpInspectResult.emit(purpose_now, payload)

        process.finished.connect(finished)
        process.start(python, [str(mcp_config.CLIENT), "--inspect"])
        process.write(json.dumps(entry, ensure_ascii=False).encode())
        process.closeWriteChannel()
        return True

    @Slot("QVariantMap", result=bool)
    def mcpInspectCandidate(self, entry):
        """The add-custom flow's Connect step: inspect one candidate server."""
        data = dict(entry)
        return self._start_inspect(data, "add")

    @Slot(str, result=bool)
    def mcpTestServer(self, name):
        data, error = mcp_config.read_config()
        if data is None:
            self.mcpInspectResult.emit("test:" + str(name), {"error": error})
            return False
        server = (data.get("mcpServers") or {}).get(str(name))
        if not isinstance(server, dict):
            self.mcpInspectResult.emit("test:" + str(name), {"error": "Unknown server."})
            return False
        entry = dict(server)
        entry["name"] = str(name)
        return self._start_inspect(entry, "test:" + str(name))

    # ---- tools screen: save ---------------------------------------------------
    @Slot("QVariantMap", result=str)
    def mcpSaveServer(self, entry):
        """Write one server entry: config atomically, secrets to the vault —
        values never touch the file. Nothing was written before this call."""
        entry = dict(entry)
        name = str(entry.get("name", ""))
        server = {k: v for k, v in entry.items() if k != "name"}
        # password-field values arrive only through the matching keys map and
        # go straight to the vault; what remains in `server` are key NAMES
        secrets_in = entry.get("secretValues") if isinstance(entry.get("secretValues"), dict) else {}
        server.pop("secretValues", None)
        problem = mcp_config.validate_server(name, server)
        if problem:
            return problem
        data, error = mcp_config.read_config()
        if data is None:
            return error
        if self.vault is None and secrets_in:
            return "The vault is unavailable; keys cannot be stored safely."
        first = not (data.get("mcpServers") or {})
        named = list(server.get("envKeys") or []) + list((server.get("headerKeys") or {}).values())
        merged = {}
        for key in named:
            if key in secrets_in and str(secrets_in[key]):
                merged[key] = str(secrets_in[key])
            elif (name, key) in self._pending_secrets:
                merged[key] = self._pending_secrets[(name, key)]
        for key, value in merged.items():
            if not value:
                continue
            try:
                self.vault.save(mcp_config.key_id(name, key), value, "")
            except Exception as vault_error:
                return "Could not store the key in the vault: " + str(vault_error)[:120]
            self._pending_secrets.pop((name, key), None)
        data["mcpServers"][name] = server
        try:
            self._write_tools_config(data)
        except OSError:
            return "Could not write the tools configuration."
        if first:
            self._mcp_auto_on()
        return ""

    @Slot(result=str)
    def mcpInstallHint(self):
        return "python3 -m venv .venv-mcp && .venv-mcp/bin/pip install mcp"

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

    def math_complete(self):
        self.timeout.stop()
        try:
            parts = json.loads(bytes(self.math.readAllStandardOutput()))
        except ValueError:
            parts = []
        self.finished.emit(self.result, parts)

    def math_error(self, error):
        if error == QProcess.FailedToStart:
            self.timeout.stop()
            self.finished.emit(self.result, [])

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
        if self.math.state() != QProcess.NotRunning:
            self.math.kill()
        if busy:
            self._close_turn_invocation("", "Stopped")
            self.failed.emit("Stopped.")


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Grove")
    bridge = ChatBridge(vault=Vault(), memory=PinnedMemory())
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("localChat", bridge)
    try:
        engine.load(str(MAIN_QML))
        return app.exec() if engine.rootObjects() else 1
    finally:
        bridge.close()


if __name__ == "__main__":
    sys.exit(main())
