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
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtWidgets import QApplication, QFileDialog

from evaluation.check_modes import CASES, make_turn

from desktop.intent import IntentResolver
from desktop.memory import PinnedMemory
from desktop.qtutil import delete_later, _safe_emit
from desktop.tutor import _sanitize as _sanitize_error
from desktop.tutor import (MISSING_PDF, WEB_UNAVAILABLE, NativeCallStripper, StepJsonFilter, convert_native_call,
                           missing_pdf_source, web_lookup_requested)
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


class ChatBridge(QObject):
    delta = Signal(str)
    streamReset = Signal()
    thinkingDelta = Signal(str)
    finished = Signal("QVariantMap", "QVariantList")
    failed = Signal(str)
    catalogReady = Signal(int, "QVariantList", str)
    checkUpdate = Signal(str, bool)
    checkStatus = Signal(str)
    checkResume = Signal(int)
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
        self._course_turn = None
        self._turn_memory = None
        self._turn_records = []
        self._turn_invocations = []
        self._native_reentered = True  # disabled unless a step-loop turn opts in
        self._turn_reenter = None
        self._turn_step_tools = []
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
            from desktop.organizer import Organizer
            from desktop.tutor import CourseMemory
            self._organizer = Organizer(self, memory, WORKER, staged=not legacy_organizer)
            self._course = CourseMemory(self, memory, WORKER)
            self.memoryChanged.connect(self._course.invalidate)
        self.pin_process = None
        self.pin_cloud = ""
        self.pin_generation = 0
        self._vault_inbox = []
        self._vault_pending = 0
        self.vaultTaskDone.connect(self._handle_vault_task)
        self.worker = QProcess(self)
        self.worker.readyReadStandardOutput.connect(self.read_events)
        self.worker.finished.connect(self.complete)
        self.worker.errorOccurred.connect(self.process_error)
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
        self.checks = None
        self.paused_checks = None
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
        if self.checks and self.checks["provider"].get("cloud") == cloud:
            self.stopChecks()
        if self.paused_checks and self.paused_checks["provider"].get("cloud") == cloud:
            self.paused_checks = None
            _safe_emit(self.checkResume, 0)
        organizer = getattr(self, "_organizer", None)
        if organizer is not None and getattr(organizer, "_session_cloud", "") == cloud:
            organizer.stop()
        for capture in list(self._captures.values()):
            planner = getattr(capture, "organizer", None)  # direct changes make no model calls
            if planner is not None and getattr(planner, "_session_cloud", "") == cloud:
                planner.stop()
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
        if self._course_turn is not None and self._course_turn.get('provider', {}).get('cloud') == cloud:
            self.cancel_course_route()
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

    @Slot(str, str, result=bool)
    def connectCloudflare(self, account, token):
        account = account.strip()
        if not re.fullmatch(r"[a-fA-F0-9]{32}", account) or not token.strip():
            return False
        self.setSessionKey("cloudflare", "")
        self._cf_account = account
        self.setSessionKey("cloudflare", token)
        return True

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

    @Slot(str, result="QVariantList")
    def memoryChildren(self, node):
        if not self.memory:
            return []
        return self.memory.children(str(node))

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

    def _provider_key(self, provider, model):
        return json.dumps([provider.get("api"), provider.get("port"), provider.get("cloud"),
                           provider.get("account_id", ""), model])

    @Slot(int, bool, "QVariantMap", str)
    def setCourseEnabled(self, index, enabled, provider, model):
        if not self._course:
            return
        key = self._provider_key(self._provider(dict(provider)), model)
        chat = self._course.chat(index)
        if chat.consent_key != key:
            # the consent key changed: any capture running under the old
            # provider/model consent is closed with the rest of the state
            capture = self._captures.pop(index, None)
            if capture:
                capture.close()
        self._course.set_enabled(index, enabled, key)
        # the toggle decides this chat explicitly (an off survives provider and
        # model switches) and becomes the default for new chats
        self._course.chat(index).explicit_off = not enabled
        settings = self._mcp_settings()
        settings.setValue("ui/courseOn", "1" if enabled else "0")
        settings.sync()

    @Slot(int, "QVariantMap", str, result=bool)
    def courseEnabledFor(self, index, provider, model):
        """Whether a turn sent now would use course memory: on by default,
        off only when the learner explicitly turned it off for this chat.
        Consent-derived state is still keyed and reset internally at send."""
        if not self._course:
            return False
        chat = self._course.chat(index)
        if chat.explicit_off:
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
    def _sessions_ready(self):
        return getattr(self, "_sessions", None) is not None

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
        from PySide6.QtGui import QDesktopServices
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(path)))

    @Slot(str, result=bool)
    def showFileInFolder(self, path):
        path = str(path)
        if not self._file_openable(path):
            return False
        folder = str(Path(path).parent)
        from PySide6.QtGui import QDesktopServices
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
        chat = self._course.chat(index)
        capture = self._captures.get(index)
        return {
            # display state follows the default-on rule: the first send adopts
            # the consent key internally, but the toggle already shows reality
            "enabled": not chat.explicit_off,
            "routing": self._course.is_routing(index),
            "records": [{"id": n["id"], "title": n["title"], "text": n.get("text", "")}
                        for n in chat.selected.values() if n["id"] != "root"],
            "selectionNote": chat.selection_note,
            "misses": [m["rule"] for m in chat.misses],
            "lesson": list(chat.lesson),
            "step": chat.step,
            "routeError": chat.route_error,
            "captureStatus": capture.state().get("status") if capture else chat.capture_status,
            "capture": capture.state() if capture else None,
            "suggestion": chat.suggestion,
        }

    @Slot(int)
    def dropCourseChat(self, index):
        if self._course:
            self._course.drop(index)
        capture = self._captures.pop(index, None)
        if capture:
            capture.close()
        try:
            from desktop import sessionfiles
            sessionfiles.drop_chat("chat-" + str(index))
        except OSError:
            pass

    def _start_capture(self, index, provider, model, missing, rule, full=False, think=None, native_tools=False,
                       intent=None):
        """Shared lifecycle for rule captures and memory-agent handoffs: same
        provider/model only, never cross-provider, and an existing in-flight or
        pending-review capture is never overwritten."""
        if not self.memory or not rule.strip():
            return None
        from desktop.tutor import RuleCapture
        existing = self._captures.get(index)
        if existing is not None:
            if existing.state().get("status") in ("requested", "planning", "pending_approval"):
                return None  # never overwrite in-flight or pending review work
            existing.close()
            del self._captures[index]
        capture = RuleCapture(self, self.memory, WORKER, index, full=full, intent=intent)
        capture.changed.connect(self.courseCaptureChanged)
        self._captures[index] = capture
        capture.send(self._provider(dict(provider)), model,
                     missing.strip()[:200] or "the missing rule", rule.strip()[:4000 if full else 1200],
                     think=think, native_tools=native_tools)
        self.courseCaptureChanged.emit()
        return capture

    @Slot(int, "QVariantMap", str, str, str)
    def captureRule(self, index, provider, model, missing, rule):
        """Background independent staged organizer for this chat, same provider/model
        only — never cross-provider. Receives just the rule, never the chat. An
        existing pending capture is never overwritten."""
        self._start_capture(index, provider, model, missing, rule, full=False)

    def requestMemory(self, index, provider, model, request, think=None, native_tools=False, intent=None):
        """The tutor's memory-agent handoff: a full (but still Apply-gated and
        head-guarded) staged organizer session receiving only the request."""
        return self._start_capture(index, provider, model, "the tutor's request", request,
                                   full=True, think=think, native_tools=native_tools, intent=intent)

    @Slot(int, "QVariantMap", str, bool)
    def decideSuggestion(self, index, provider, model, accept):
        """The learner answers the 'remember this formula?' prompt. The offer is
        only honored while course memory is still enabled for the same
        provider/model and the exact suggestion is still pending; it is always
        cleared afterwards. Accepting only STARTS the staged capture — nothing
        is saved before the ordinary review/Apply."""
        if not self._course or not self.memory:
            return
        chat = self._course.chat(index)
        suggestion = chat.suggestion
        key = self._provider_key(self._provider(dict(provider)), str(model))
        enabled = self._course.enabled(index, key)
        chat.suggestion = ""
        self.courseCaptureChanged.emit()
        if not accept or not suggestion or not enabled:
            return
        self.captureRule(index, dict(provider), str(model),
                         "Learner-supplied course formula or convention", suggestion)

    courseCaptureChanged = Signal()

    @Slot(int)
    def approveCapture(self, index):
        capture = self._captures.get(index)
        if not capture:
            return
        error = capture.approve()
        chat = self._course.chat(index) if self._course else None
        if chat is not None:
            chat.capture_status = capture.status
        if not error:
            capture.close()
            del self._captures[index]
        self.courseCaptureChanged.emit()

    @Slot(int)
    def discardCapture(self, index):
        capture = self._captures.pop(index, None)
        if capture:
            capture.discard()
            chat = self._course.chat(index) if self._course else None
            if chat is not None:
                chat.capture_status = capture.status
            capture.close()
        self.courseCaptureChanged.emit()

    @Slot(int, "QVariantMap", str)
    def retryCapture(self, index, provider, model):
        """Manually continue a failed staged memory request without discarding
        the validated work Python already owns; never an automatic provider retry."""
        capture = self._captures.get(index)
        if not capture:
            return
        capture.retry(self._provider(dict(provider)), str(model))
        chat = self._course.chat(index) if self._course else None
        if chat is not None:
            chat.capture_status = capture.status
        self.courseCaptureChanged.emit()

    @Slot(int)
    def dismissCapture(self, index):
        """Drop a failed, paused or otherwise terminal capture so a fresh rule
        can be captured later; never interrupts live capture work."""
        capture = self._captures.get(index)
        if not capture:
            return
        if capture.state().get("status") in ("requested", "planning", "pending_approval"):
            return
        capture.close()
        del self._captures[index]
        self.courseCaptureChanged.emit()

    @Slot(str, result="QVariantMap")
    def bookInfo(self, url):
        """Local PDF facts for the link dialog. The path never leaves this machine."""
        from desktop import books as bookmod
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        try:
            return bookmod.load_info(path)
        except bookmod.BookError as error:
            return {"error": str(error)}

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


    def _check_text(self, status="running"):
        state = self.checks
        sections = "\n\n".join(state["sections"])
        effort = state["think"]
        if effort is None:
            effort_label = "default"
        elif isinstance(effort, bool):
            effort_label = "on" if effort else "off"
        else:
            effort_label = effort
        return (f"Prompt checks — {state['model']} · effort {effort_label}\n"
                "Six synthetic cases only; no chat history or memory store.\n\n"
                + (sections + "\n\n" if sections else "")
                + f"Completion status: {status}\n")

    def _finish_checks(self, status, process=None):
        if not self.checks:
            return
        _safe_emit(self.checkStatus, status)
        text = self._check_text(status)
        _safe_emit(self.checkUpdate, text, True)
        self.checks = None
        if process:
            delete_later(process)

    def _start_check_case(self):
        state = self.checks
        if not state:
            return
        index = state["index"]
        if index >= len(CASES):
            self._finish_checks("complete")
            return
        process = None
        try:
            turn = make_turn(index, state["history"], self._provider(state["provider"]), state["model"])
            if state["think"] is not None:
                turn["think"] = state["think"]
            state["case_messages"] = list(turn["messages"])
            process = QProcess(self)
            state["process"] = process
            process.finished.connect(lambda *_args, p=process: self._check_case_done(p))
            process.errorOccurred.connect(
                lambda error, p=process: self._check_case_done(p) if error == QProcess.FailedToStart else None)
            _safe_emit(self.checkStatus, f"Running {index + 1}/{len(CASES)}: {CASES[index][0]}")
            process.start(str(WORKER), [])
            process.write(json.dumps(turn, ensure_ascii=False).encode("utf-8"))
            process.closeWriteChannel()
        except Exception:
            if process and process.state() != QProcess.NotRunning:
                process.kill()
            self._finish_checks("failed; could not run the check. Remaining checks skipped", process)

    def _check_case_done(self, process):
        state = self.checks
        if not state or process is not state.get("process"):
            delete_later(process)
            return
        state["process"] = None
        if state["cancelled"]:
            self._finish_checks("cancelled; remaining checks skipped", process)
            return
        if process.exitCode() != 0:
            error = bytes(process.readAllStandardError()).decode(errors="replace")
            match = re.search(r"(?:cloud provider returned http|http status)\s*:?\s*(\d{3})", error, re.IGNORECASE)
            code = match.group(1) if match else ""
            if code in {"502", "503", "504"}:
                advice = "Service temporarily unavailable. Wait before retrying."
            elif code == "429":
                advice = "Rate limit or quota reached. Wait or check limits."
            elif code in {"401", "403"}:
                advice = "Check provider access and session key."
            else:
                advice = "Check the model, session key and quota."
            case_number = state["index"] + 1
            mode = CASES[state["index"]][0]
            detail = f"HTTP {code}" if code else "no HTTP status"
            transient = code in {"429", "502", "503", "504"}
            if transient and state["index"] >= 1:
                snapshot = dict(state)
                snapshot.pop("case_messages", None)
                snapshot["provider"] = dict(snapshot["provider"])
                snapshot["provider"].pop("token", None)
                snapshot["provider"].pop("account_id", None)
                snapshot["history"] = [dict(message) for message in snapshot["history"]]
                snapshot["sections"] = list(snapshot["sections"])
                snapshot["process"] = None
                self.paused_checks = snapshot
                _safe_emit(self.checkResume, case_number)
            self._finish_checks(
                f"failed at case {case_number}/{len(CASES)} ({mode}, {detail}); "
                f"{advice} Remaining checks skipped", process)
            return
        try:
            events = [json.loads(line) for line in bytes(process.readAllStandardOutput()).decode().splitlines()]
            reply = "".join(event.get("text", "") for event in events)
            if not reply.strip() or not events[-1].get("done") or events[-1].get("done_reason") == "length":
                raise ValueError("incomplete")
        except (ValueError, IndexError):
            self._finish_checks("failed; incomplete reply. Remaining checks skipped", process)
            return
        mode, question, expected = CASES[state["index"]]
        attribution = ""
        if state["provider"].get("cloud") == "openrouter":
            reported = events[-1].get("reported_model") or "not reported"
            attribution = f"Reported model: {reported}\n"
        state["sections"].append(
            f"Case {state['index'] + 1}/{len(CASES)} · {mode}\n"
            f"Question: {question}\n"
            f"Expectation: {expected}\n"
            f"Answer:\n{reply}\n"
            + attribution
            + "Case status: complete")
        state["history"] = state.pop("case_messages") + [{"role": "assistant", "content": reply}]
        state["index"] += 1
        delete_later(process)
        _safe_emit(self.checkUpdate, self._check_text(), False)
        self._start_check_case()

    @Slot("QVariantMap", str, "QVariant")
    def startChecks(self, provider, model, think):
        if self.checks:
            return
        if not isinstance(think, (bool, str)):
            think = None
        self.paused_checks = None
        _safe_emit(self.checkResume, 0)
        try:
            provider = dict(provider)
            provider.pop("token", None)
            provider.pop("account_id", None)
            self.checks = {
                "provider": provider,
                "model": model,
                "think": think,
                "index": 0,
                "history": [],
                "sections": [],
                "process": None,
                "cancelled": False,
            }
            self._start_check_case()
        except Exception:
            self.checks = None
            status = "failed; could not start checks"
            self.checkStatus.emit(status)
            self.checkUpdate.emit(
                f"Prompt checks — {model}\n"
                "Six synthetic cases only; no chat history or memory store.\n\n"
                f"Completion status: {status}\n", True)

    @Slot("QVariantMap", str, "QVariant")
    def resumeChecks(self, provider, model, think):
        if self.checks or not self.paused_checks:
            return
        if not isinstance(think, (bool, str)):
            think = None
        provider = dict(provider)
        provider.pop("token", None)
        provider.pop("account_id", None)
        snapshot = self.paused_checks
        if provider != snapshot["provider"] or model != snapshot["model"] or think != snapshot["think"]:
            return
        self.checks = snapshot
        self.paused_checks = None
        _safe_emit(self.checkResume, 0)
        self._start_check_case()

    @Slot()
    def stopChecks(self):
        if not self.checks:
            return
        self.checks["cancelled"] = True
        process = self.checks.get("process")
        if process and process.state() != QProcess.NotRunning:
            process.kill()
        else:
            self._finish_checks("cancelled; remaining checks skipped")

    def close(self):
        if self._mcp_flow is not None:
            self._mcp_flow.cancel()
            self._mcp_flow = None
        self.stopChecks()
        self.stop()
        self.cancelPin()
        if self._organizer is not None:
            self._organizer.close()
        if self._course is not None:
            self._course.close()
        for capture in self._captures.values():
            capture.close()
        self._captures = {}
        processes = list(self.lookups) + [self.worker, self.math]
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
        turn = dict(turn)
        turn["provider"] = self._provider(turn["provider"])
        self._turn_provider = dict(turn["provider"] or {})
        self._turn_model = str(turn.get("model", ""))
        turn["mcp"] = bool(turn.get("mcp"))  # popped below before any worker wire
        self._turn_invocations = []  # chat switches never leak another turn's activity
        # A provider or attachment failure can finish before _start_turn.
        self.result = None
        self.answer = ""
        self._turn_records = []
        self._turn_files = []
        self._turn_images = []
        # A direct answer must never resume a previous turn's tool loop.
        self._turn_reenter = None
        self._turn_step_tools = []
        try:
            snapshot_files = turn.pop("files")
            self._library_import_attachments(snapshot_files)
            add_files(turn["messages"][-1], snapshot_files)
        except (OSError, ValueError) as error:
            self.failed.emit(str(error))
            return
        index = turn.pop("chatIndex", -1)
        # the course opt-in is only captured here as a consent snapshot;
        # what the turn actually uses is decided inside the step loop itself.
        course_index = -1
        self._turn_memory = None  # consent snapshot for the memory-agent handoff
        self._turn_route_mem_request = None  # route-selected planner handoff; consumed at answer finish
        if (self._course and isinstance(index, int) and index >= 0
                and turn.get("mode") in ("normal", "teach", "guide") and self.memory):
            key = self._provider_key(turn["provider"], turn.get("model", ""))
            # course memory is on by default: adopt this turn's provider/model
            # key (resetting consent-derived state on a switch) unless the
            # learner explicitly turned it off for this chat
            chat_now = self._course.chat(index)
            if chat_now.explicit_off:
                course_wanted = False
            else:
                course_wanted = self._mcp_settings().value("ui/courseOn", "1") == "1"
            if chat_now.consent_key and chat_now.consent_key != key:
                # a model/provider switch closes running captures exactly like
                # the toggle path does — consent-derived state never crosses over
                capture = self._captures.pop(index, None)
                if capture:
                    capture.close()
            self._course.set_enabled(index, course_wanted, key)
            if self._course.enabled(index, key):
                self._turn_memory = {"index": index, "provider": dict(turn["provider"]),
                                     "model": turn.get("model", ""), "key": key,
                                     "think": turn.get("think"),
                                     "nativeTools": bool(turn.get("nativeTools"))}
                course_index = index
                # a new turn must not show the previous turn's selection as if
                # it were live; the internal record cache survives for reuse
                chat = self._course.chat(index)
                chat.selected = {}
                chat.selection_note = ""
                chat.suggestion = ""
                self._course.changed.emit()
        # ONE step loop per turn: the model picks a tool, sees the result and
        # picks again — course records, textbook pages, external MCP calls and
        # small memory changes are all actions inside the same loop. Shelf
        # documents are user-attached chat material, not memory: they engage
        # the document pipeline even when Course memory is off.
        mcp_on = bool(turn.pop("mcp", False)) and mcp_configured()
        course_on = course_index >= 0
        shelf = []
        for entry in (turn.pop("shelf", None) or []):
            if isinstance(entry, dict) and entry.get("kind") == "image":
                continue  # visual material: the model already saw the picture itself
            if isinstance(entry, dict) and entry.get("path") and entry.get("id"):
                shelf.append({"id": str(entry["id"]), "path": str(entry["path"]),
                              "title": str(entry.get("title") or "")[:120],
                              "count": int(entry.get("count") or 0),
                              "kind": "text" if entry.get("kind") == "text" else "pdf",
                              "outline": entry.get("outline") or []})
        tutoring = turn.get("mode") in ("normal", "teach", "guide")
        latest = next((msg for msg in reversed(turn["messages"]) if msg.get("role") == "user"), {})
        question = latest.get("content", "")
        # Conversation can carry the active page on its original user message.
        has_page_image = any(msg.get("role") == "user" and msg.get("images") for msg in turn["messages"])
        if self._course and tutoring and self.memory:
            recent = []
            for message in turn["messages"][:-1][-6:]:
                if message.get("role") in ("user", "assistant") and message.get("content"):
                    recent.append({"role": message["role"],
                                   "content": str(message["content"])[:1200]})
            turn.pop("viewing", None)
            # Re-entry after a native tool call shares the original decision
            # and any denials. Never reclassify the tutor's wire reminders.
            declined_tools = set()
            intent_resolver = IntentResolver()

            def run_route(injected_call=None):
                # a fresh turn state per pass; a re-entered pass (converted native
                # call in the final answer) repeats validation and approval exactly
                # like a model-chosen step — discovery fingerprints persist, so
                # always-allowed tools do not ask twice
                self._course_turn = turn
                self._course_index = index
                self._loop_course = course_on
                flow = None
                if mcp_on:
                    if self._mcp_flow is not None:
                        self._mcp_flow.cancel()
                    flow = McpFlow(self, WORKER)
                    self._mcp_flow = flow
                    flow.changed.connect(self.mcpActivityChanged)
                self._course.route(index, turn["provider"], turn.get("model", ""), question,
                                   lambda session, error: self._course_routed(turn, session, error),
                                   messages=recent, think=turn.get("think"),
                                   images=turn["messages"][-1].get("images"),
                                   has_page_image=has_page_image,
                                   course=course_on, mcp=mcp_on, flow=flow,
                                   invocations=self._turn_invocations,
                                   vision=str(turn.get("vision") or "unknown"),
                                   mode=turn.get("mode") or "normal",
                                   shelf=shelf,
                                   injected_call=injected_call,
                                   intent_resolver=intent_resolver,
                                   declined_tools=declined_tools,
                                   native_tools=bool(turn.get("nativeTools")),
                                   keep_thinking=True,  # always on: multi-step gathering needs the continuity
                                   interrupted_thinking=(getattr(self, "_interrupted", {}) or {}).pop(index, "")
                                   if injected_call is None else "")

            self._native_reentered = False
            self._turn_reenter = run_route
            run_route()
            return
        # Standalone bridges without a course router have no tool access.
        if (tutoring and not shelf and not snapshot_files and not has_page_image
                and missing_pdf_source(question, None)):
            self._start_turn(turn, lookup_notice=MISSING_PDF)
            return
        if tutoring and web_lookup_requested(question):
            if not (snapshot_files or has_page_image or shelf):
                self._start_turn(turn, lookup_notice=WEB_UNAVAILABLE)
                return
            try:
                context = json.loads(turn.get("context") or "{}") or {}
            except ValueError:
                context = {}
            context["mcpUnavailable"] = WEB_UNAVAILABLE
            turn["context"] = json.dumps(context, ensure_ascii=False)
        self._start_turn(turn)

    def _course_routed(self, turn, session, error):
        if self._course_turn is not turn:
            return  # superseded or cancelled while routing
        self._course_turn = None
        index = getattr(self, "_course_index", -1)
        loop_course = bool(getattr(self, "_loop_course", False) and session.get("courseContext", True))
        chat = self._course.chat(index) if (self._course and index >= 0 and loop_course) else None
        if self._turn_memory and "canWrite" in session:
            self._turn_memory["readOnly"] = bool(session.get("withdrawn"))
            self._turn_memory["studyOnly"] = not session.get("canWrite")
            self._turn_memory["intent"] = session.get("intent")
        if self._mcp_flow is not None:
            # the loop is over: discovery/review state must not linger into the answer
            flow = self._mcp_flow
            self._mcp_flow = None
            if flow.discovered:
                # kept for one purpose only: converting a native tool call that
                # surfaces in the final answer back into the step loop
                allowed = {item["name"] for item in (session or {}).get("externalToolsAvailable", [])}
                # Once the file card exists, a model repeating its PDF tool
                # syntax in the final answer must not create another copy.
                self._turn_step_tools = [
                    tool for tool in flow.tools_context() if tool.get("name") in allowed
                    and not (session.get("files") and tool.get("local")
                             and tool["name"].rpartition(".")[-1] == "create_pdf")]
            flow.cancel()
            self.mcpActivityChanged.emit()
        try:
            base = json.loads(turn.get("context") or "{}")
        except ValueError:
            base = {}
        self._turn_images = []
        if session and session.get("images"):
            # chosen pictures: metadata into context, png bytes onto the wire
            # copy only when the model can see them (visible), never history
            chosen = [img for img in session["images"] if isinstance(img, dict) and img.get("data")]
            self._turn_images = chosen[:3]
            if self._turn_images:
                import base64 as _b64
                payload = [(img.get("title") or "image", _b64.b64decode(img["data"]))
                           for img in self._turn_images if img.get("data")]

                if payload:
                    try:
                        from desktop import sessionfiles
                        chat_key = "chat-" + str(index if isinstance(index, int) and index >= 0 else 0)
                        for pos, (title, data) in enumerate(payload):
                            try:
                                stored = sessionfiles.store_bytes(chat_key, data, (title or "image")[:100] + ".png")
                                if pos < len(self._turn_images):
                                    self._turn_images[pos]["temporaryPath"] = str(stored)
                                title_clean = (title or "image")[:100]
                                QTimer.singleShot(0, self, lambda st=str(stored), t=title_clean: self.tempFileCreated.emit({
                                    "path": st, "title": t, "count": 1, "kind": "image",
                                    "outline": [], "temporary": True}))
                            except (OSError, ValueError):
                                pass
                    except OSError:
                        pass
            base["images"] = [{"id": img.get("id", ""), "title": img.get("title", ""),
                               "description": img.get("description", ""),
                               "source": img.get("source", ""), "visible": bool(img.get("visible"))}
                              for img in self._turn_images]
            visible_pngs = [img["data"] for img in self._turn_images if img.get("visible")]
            if visible_pngs and turn.get("messages"):
                final = dict(turn["messages"][-1])
                final["images"] = list(final.get("images") or []) + visible_pngs
                turn["messages"] = list(turn["messages"][:-1]) + [final]
        if session and session.get("externalRecords"):
            # every piece of kept evidence reaches the final answer — even when
            # a later step failed: the failure is visible on the step entry and
            # the tutor is told what is genuinely available rather than nothing
            base["externalRecords"] = list(session["externalRecords"])
        if session and session.get("mcpUnavailable"):
            base["mcpUnavailable"] = session["mcpUnavailable"]
        if session and session.get("documentUnavailable"):
            base["documentUnavailable"] = ("No document was supplied. Use the available notes or sources. "
                                           "Only if a separate document is needed, ask for it. "
                                           + session["documentUnavailable"])
        if session and session.get("lastThinking"):
            base["lastThinking"] = str(session["lastThinking"])[:1600]
        if session and session.get("externalToolsAvailable"):
            base["externalTools"] = [
                {"name": str(t.get("name", ""))[:80], "purpose": str(t.get("purpose", ""))[:140],
                 "local": bool(t.get("local"))}
                for t in session["externalToolsAvailable"]
                if isinstance(t, dict) and t.get("name")]
        if session and session.get("unavailableRequest"):
            base["unavailableRequest"] = str(session["unavailableRequest"])[:80]
        if session and session.get("files"):
            # created documents: names and page counts reach the model, paths
            # stay in bridge state only and never enter any prompt or history
            base["files"] = [{"name": str(f.get("name", ""))[:120],
                              "pages": f.get("pages") if isinstance(f.get("pages"), int) else None}
                             for f in session["files"]]
        if session.get("expectedPdfs") and not session.get("fileOnly"):
            base["pdfReceiptShown"] = True
        if session and not error and session.get("directChange") and index >= 0 and self.memory:
            # placed exactly once, as the answer starts: a direct change staged
            # this turn beats any rule capture from the same turn and clears a
            # pending suggestion so the learner is never asked twice
            direct = session["directChange"]
            existing = self._captures.get(index)
            if existing is not None:
                existing.close()
                del self._captures[index]
            target_chat = self._course.chat(index) if self._course else None
            if target_chat is not None and target_chat.suggestion:
                target_chat.suggestion = ""
            from desktop.tutor import DirectChange
            capture = DirectChange(self, self.memory, index, direct["ops"], direct["opened"],
                                   direct["head"], direct["review"], direct["reason"])
            capture.changed.connect(self.courseCaptureChanged)
            self._captures[index] = capture
            self.courseCaptureChanged.emit()
        include_session = loop_course or bool(session and (
            session.get("stepNotes") or session.get("bookPages") or session.get("bookImages")))
        if session and not error and include_session:
            records = [
                {"id": n["id"], "title": n["title"], "text": n.get("text", ""), "kind": n.get("kind", "")}
                for n in (session.get("records") or {}).values()
                if n["id"] != "root" and not n["id"].startswith("pin:")
            ]
            session_data = {"records": records}
            for key in ("missing", "observation", "question", "lesson", "step", "assume",
                        "observations", "questions", "inspected", "stepNotes"):
                if key in session:
                    session_data[key] = session[key]
            # textbook pages read this turn are untrusted reference context;
            # rendered page images are ephemeral: they travel on the turn and
            # are appended only to the FINAL answer's user message (after MCP),
            # never persisted, cached or sent to the retrieval planner
            if session.get("bookPages"):
                session_data["bookPages"] = [
                    {"title": str(pg.get("title", "")), "page": int(pg.get("page") or 0),
                     "label": str(pg.get("label", "")), "text": str(pg.get("text", ""))[:3500]}
                    for pg in session["bookPages"] if isinstance(pg, dict)]
            if session.get("bookImages"):
                images_now = [img for img in session["bookImages"] if isinstance(img, str)]
                turn["bookImages"] = images_now
                if images_now:
                    # the final answer must know the attachments are page images:
                    # without this it denies ever seeing the page content
                    session_data["bookPageImages"] = len(images_now)
            if isinstance(session.get("suggestion"), str) and chat is not None:
                chat.suggestion = session["suggestion"]
                self._course.changed.emit()  # the suggestion card appears live
            # a supplied rule is honored only when it is verbatim text from the
            # learner's latest message AND resolves a previously recorded miss;
            # anything else is dropped rather than treated as fact
            rule = session.get("rule")
            if isinstance(rule, str) and rule.strip() and not session.get("assume"):
                latest_user = ""
                for message in reversed(turn["messages"]):
                    if message.get("role") == "user":
                        latest_user = message.get("content", "")
                        break
                # only a miss from an EARLIER turn counts: a miss reported in this
                # very route can never resolve itself
                at_start = session.get("missCountAtStart", len(chat.misses) if chat else 0)
                prior = chat.misses[:at_start] if chat else []
                if prior and rule.strip() in latest_user:
                    session_data["rule"] = rule.strip()
                    resolved = prior[-1]
                    chat.misses = [m for m in chat.misses if m is not resolved]
                    if rule.strip() not in chat.supplied_rules:
                        chat.supplied_rules.append(rule.strip())
                        chat.supplied_rules = chat.supplied_rules[-4:]
                    if index >= 0 and session.get("canCaptureRule", session.get("canWrite", True)):
                        self.captureRule(index, turn["provider"], turn.get("model", ""),
                                         resolved["rule"], rule.strip())
            # capture lifecycle is part of future tutor context so the tutor can
            # truthfully say whether the rule was saved; the last status survives
            # in chat state even after the capture object is gone
            capture = self._captures.get(index)
            if capture is not None:
                status = capture.state().get("status", "requested")
                if chat is not None:
                    chat.capture_status = status
                session_data["ruleCapture"] = status
            elif chat is not None and chat.capture_status:
                session_data["ruleCapture"] = chat.capture_status
            if chat is not None and chat.supplied_rules:
                session_data["suppliedRules"] = list(chat.supplied_rules)
            base["session"] = session_data
            # Document evidence can be supplied with Course memory switched off.
            turn["session"] = loop_course
        turn["context"] = json.dumps(base, ensure_ascii=False)
        if session and not error and not session.get("directChange"):
            request = session.get("memoryRequest")
            if isinstance(request, str) and request.strip():
                self._turn_route_mem_request = request.strip()
                if self._turn_memory:
                    self._turn_memory["typedRequest"] = session.get("typedRequest", False)
        # Normal answers can survive lookup failures. A context limit that
        # persists after the no-thinking retry also prevents the answer.
        if error and ("Context limit reached" in error or session.get("intentFailed")):
            self._close_turn_invocation("", error)
            self.failed.emit(error)
            return
        if session.get("expectedPdfs"):
            # A failed export has no grounded answer to generate in chat.
            if session.get("fileOnly") and error and not self._turn_files:
                self.failed.emit("No PDF was created. " + error)
                return
            self._start_turn(turn, expected_pdfs=session["expectedPdfs"], file_only=bool(session.get("fileOnly")))
            return
        if session and session.get("lookupNotice"):
            self._start_turn(turn, lookup_notice=session["lookupNotice"])
            return
        self._start_turn(turn)

    def cancel_course_route(self):
        if self._course is not None and getattr(self, "_course_index", -1) >= 0:
            self._course.cancel(self._course_index)
        self._course_turn = None
        self._course_index = -1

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

    def _start_turn(self, turn, *, expected_pdfs=0, file_only=False, lookup_notice=""):
        self._turn_t0 = time.monotonic()
        self._turn_ttft = None
        self.result = None
        self.answer = ""
        self._raw_answer = ""
        self.cancelled = False
        # Strip memory tags even on study-only turns. A handoff also needs
        # permission for this provider and a classified write request.
        from desktop.tutor import MemoryRequestFilter
        agent_available = False
        consent = getattr(self, "_turn_memory", None)
        if consent and self._course and self._course.enabled(consent["index"], consent["key"]):
            agent_available = True
            try:
                base_ctx = json.loads(turn.get("context") or "{}") or {}
            except ValueError:
                base_ctx = {}
            capture = self._captures.get(consent["index"])
            chat = self._course.chat(consent["index"])
            status = capture.state().get("status") if capture else (chat.capture_status or "")
            busy = capture is not None and status in ("requested", "planning", "pending_approval")
            agent = {"available": not (busy or consent.get("readOnly") or consent.get("studyOnly"))}
            if status:
                agent["status"] = status
            base_ctx["memoryAgent"] = agent
            turn["context"] = json.dumps(base_ctx, ensure_ascii=False)
        self._memfilter = MemoryRequestFilter(agent_available)
        self._nativefilter = NativeCallStripper()
        self._stepjsonfilter = StepJsonFilter()
        self._turn_mem_request = None
        records = []
        try:
            base = json.loads(turn.get("context") or "{}") or {}
            session = base.get("session") or {}
            for record in session.get("records") or []:
                if isinstance(record, dict) and record.get("id"):
                    records.append({"id": str(record["id"]), "title": str(record.get("title", "")),
                                    "text": str(record.get("text", ""))})
            for page in session.get("bookPages") or []:
                if isinstance(page, dict) and (page.get("text") or page.get("page")):
                    text = str(page.get("text", "")) or "(No extractable text on this page.)"
                    records.append({"id": "bookpage:" + str(page.get("page", "")),
                                    "title": "{} — PDF page {} (printed {})".format(
                                        str(page.get("title", ""))[:60], page.get("page", ""), page.get("label", "")),
                                    "text": text})
            for record in base.get("externalRecords") or []:
                if isinstance(record, dict) and record.get("id"):
                    display = str(record.get("text", ""))
                    provenance = []
                    if record.get("tool"):
                        provenance.append("via " + str(record["tool"]))
                    urls = [str(u) for u in (record.get("sources") or []) if isinstance(u, str)]
                    if urls:
                        provenance.append("sources: " + ", ".join(urls[:6]))
                    if provenance:
                        display = display + "\n\n" + " · ".join(provenance) if display else " · ".join(provenance)
                    records.append({"id": str(record["id"]), "title": str(record.get("title", "")),
                                    "text": display})
        except (ValueError, TypeError):
            records = []
        self._turn_records = records
        if expected_pdfs:
            # Use the same distinct files as the Open buttons, even if the
            # model returned ready or ran out of calls before creating them all.
            labels = []
            for info in self._turn_files:
                pages = info.get("pages")
                count = f" ({pages} {'page' if pages == 1 else 'pages'})" if pages else ""
                labels.append(info["name"] + count)
            files = " and ".join(labels)
            if not labels:
                self.answer = "No PDF was created."
            elif len(labels) < expected_pdfs:
                self.answer = f"Created {len(labels)} of {expected_pdfs} requested PDFs. Only {files} is available."
            else:
                self.answer = f"Created {files}."
            if not file_only:
                self.answer += "\n\n"
                self.delta.emit(self.answer)
        if file_only or lookup_notice:
            if lookup_notice:
                self.answer = lookup_notice
            # A separate typed change can go to review without sending a
            # factual file receipt or a declined lookup back to the model.
            self._finish_memfilter()
            if expected_pdfs and self._turn_mem_request:
                self.answer += " Preparing your memory change for review. Choose Apply to save it."
            self.result = {"done": True, "done_reason": "stop"}
            self.delta.emit(self.answer)
            self.finished.emit(self.result, [])
            self._handoff_memory_request()
            return
        # Attach page images and the current memory state only to the wire
        # copy of the final question. Neither belongs in history or MCP.
        book_images = turn.pop("bookImages", None) or []
        read_only = agent_available and consent.get("readOnly")
        preparing_change = agent_available and self._turn_route_mem_request
        if (book_images or read_only or preparing_change or expected_pdfs) and turn.get("messages"):
            final = dict(turn["messages"][-1])
            if book_images:
                final["images"] = list(final.get("images") or []) + list(book_images)
            if expected_pdfs:
                final["content"] += (f"\n\n[Grove: I already showed the result of the file request "
                                     f"({len(self._turn_files)} of {expected_pdfs} created). "
                                     "Answer only the remaining chat question. Start directly with the "
                                     "explanation, omitting file creation, download links and quiz text.]")
            if read_only:
                final["content"] += ("\n\n[Grove: Memory is read-only this turn. No note was changed. "
                                     "Ignore withdrawn edits and omit memory requests or save confirmations. "
                                     "Answer every remaining part of the learner's request directly.]")
            elif preparing_change:
                final["content"] += ("\n\n[Grove: Nothing has been saved yet. Tell the learner the memory "
                                     "change is being prepared for review and they must choose Apply to save it. "
                                     "Answer any other questions directly.]")
                intent = consent.get("intent")
                if intent and intent.scopes:
                    targets = ", ".join("All modes" if scope == "all" else scope.title()
                                        for scope in intent.scopes)
                    active = turn["mode"].title()
                    final["content"] += (f"\n[Grove: The learner selected {active} for this conversation. "
                                         f"The proposed preference applies to {targets} after Apply. "
                                         "Keep tutoring in the selected mode. Only the mode button switches modes. "
                                         "Do not offer to switch modes through chat.]")
            turn = dict(turn, messages=[*turn["messages"][:-1], final])
        self._turn_invocations.append({"label": "Answer", "running": True, "kind": "answer",
                                       "thinking": "", "summary": "Answering…", "error": ""})
        self.worker.start(str(WORKER), [])
        self.worker.write(json.dumps(turn, ensure_ascii=False).encode("utf-8"))
        self.worker.closeWriteChannel()

    def read_events(self):
        while self.worker.canReadLine():
            event = json.loads(bytes(self.worker.readLine()))
            thinking = event.pop("thinking", "")
            if thinking:
                current = self._turn_invocations[-1] if self._turn_invocations else None
                if current is not None and current.get("running"):
                    room = 65536 - len(current["thinking"])
                    if room > 0:
                        current["thinking"] += thinking[:room]
                self.thinkingDelta.emit(thinking)
            if event["text"]:
                piece = event["text"]
                self._raw_answer = getattr(self, "_raw_answer", "") + piece
                if getattr(self, "_nativefilter", None) is not None:
                    piece = self._nativefilter.feed(piece)
                if piece and getattr(self, "_stepjsonfilter", None) is not None:
                    piece = self._stepjsonfilter.feed(piece)
                if piece and getattr(self, "_memfilter", None) is not None:
                    piece = self._memfilter.feed(piece)
                if piece:
                    if getattr(self, "_turn_ttft", None) is None:
                        self._turn_ttft = time.monotonic() - getattr(self, "_turn_t0", time.monotonic())
                    self.answer += piece
                    self.delta.emit(piece)
            if event["done"]:
                event["elapsedMs"] = int((time.monotonic() - getattr(self, "_turn_t0", time.monotonic())) * 1000)
                ttft = getattr(self, "_turn_ttft", None)
                if ttft is not None:
                    event["ttftMs"] = int(ttft * 1000)
                if getattr(self, "_turn_model", ""):
                    event["model"] = self._turn_model
                pname = (getattr(self, "_turn_provider", None) or {}).get("name", "")
                if pname:
                    event["provider"] = pname
                self.result = event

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

    def _finish_nativefilter(self):
        """Flush the native tool-call stripper: held-back text that never
        became a wrapper is still visible answer and must be emitted."""
        filter_ = getattr(self, "_nativefilter", None)
        if filter_ is None:
            return
        tail, _stripped = filter_.finish()
        if tail:
            if getattr(self, "_stepjsonfilter", None) is not None:
                tail = self._stepjsonfilter.feed(tail)
            if tail and getattr(self, "_memfilter", None) is not None:
                tail = self._memfilter.feed(tail)
            if tail:
                self.answer += tail
                self.delta.emit(tail)
        self._nativefilter = None

    def _finish_stepjsonfilter(self):
        """Flush the step-JSON filter: undecided held-back text flushes through
        as prose; a confirmed step-protocol object stays suppressed and the
        user-facing text trapped inside it becomes the answer instead — the
        raw JSON never reaches the bubble."""
        filter_ = getattr(self, "_stepjsonfilter", None)
        if filter_ is None:
            return
        tail, trapped = filter_.finish()
        if trapped:
            # the whole reply was a step object: recover, never show it raw
            piece = trapped
            if getattr(self, "_memfilter", None) is not None:
                piece = self._memfilter.feed(piece)
            if piece:
                self.answer += piece
                self.delta.emit(piece)
            self._stepjsonfilter = None
            return
        if tail:
            if getattr(self, "_memfilter", None) is not None:
                tail = self._memfilter.feed(tail)
            if tail:
                self.answer += tail
                self.delta.emit(tail)
        self._stepjsonfilter = None

    def _finish_memfilter(self):
        """Drain the stream filter: emit any held-back non-tag text, capture a
        valid handoff, annotate malformed ones. Returns nothing."""
        filter_ = getattr(self, "_memfilter", None)
        if filter_ is None:
            return
        tail, request = filter_.finish()
        route_request = getattr(self, "_turn_route_mem_request", None)
        self._turn_route_mem_request = None
        if tail:
            self.answer += tail
            self.delta.emit(tail)
        consent = getattr(self, "_turn_memory", None) or {}
        if consent.get("readOnly") or consent.get("studyOnly"):
            return
        # Keep the specialist's resolved rule when the learner accepted a
        # previous offer, even if the final tutor summarizes it as "save that".
        intent = consent.get("intent")
        if route_request and (consent.get("typedRequest") or (intent and intent.preference_from_history)):
            request = route_request
        if request or route_request:
            self._turn_mem_request = request or route_request
            if not self.answer.strip():
                # an empty bubble would look like a failure: say what is happening
                self.answer = "I'm preparing that memory change for your review."
                self.delta.emit(self.answer)
        elif filter_.malformed:
            self._close_turn_invocation("Memory request was malformed; nothing was sent")

    def _handoff_memory_request(self):
        """Dispatch a validated handoff exactly once, after a successful finish
        only — never on stop, worker failure or a length-limited reply."""
        request = getattr(self, "_turn_mem_request", None)
        self._turn_mem_request = None
        if not request:
            return
        if self.result and self.result.get("done_reason") == "length":
            return
        consent = getattr(self, "_turn_memory", None)
        if not consent or not self._course or not self._course.enabled(consent["index"], consent["key"]):
            return  # consent was revoked or the provider changed mid-turn
        index = consent["index"]
        capture = self._captures.get(index)
        if capture is not None and capture.state().get("status") in ("requested", "planning", "pending_approval"):
            current = self._turn_invocations[-1] if self._turn_invocations else None
            if current is not None:
                current["summary"] = "Memory agent is busy with an earlier request"
            return
        started = self.requestMemory(index, consent["provider"], consent["model"], request,
                                     intent=consent.get("intent"),
                                     think=consent.get("think"),
                                     native_tools=bool(consent.get("nativeTools")))
        if started is not None:
            chat = self._course.chat(index)
            if chat.suggestion:
                chat.suggestion = ""  # the handoff wins; never ask twice
                self._course.changed.emit()

    def _try_native_final_reentry(self):
        """The final answer sometimes carries a recognisable native tool call
        instead of prose (small models fall back to training-time syntax). When
        it converts cleanly against this turn's discovered tools, act on it:
        clear the raw reply and re-enter the step loop once with the call as
        the chosen action — validation, approval and execution identical to a
        model-chosen step. True when the turn was superseded."""
        if getattr(self, "_native_reentered", True):
            return False
        raw = getattr(self, "_raw_answer", "") or self.answer
        if not self.result or not raw.strip() or self.cancelled:
            return False
        tools = getattr(self, "_turn_step_tools", None) or []
        reenter = getattr(self, "_turn_reenter", None)
        if not tools or reenter is None:
            return False
        converted = convert_native_call(raw, tools)
        if converted is None or not isinstance(converted.get("arguments"), dict):
            return False
        discovered = {str(t.get("name", "")) for t in tools if isinstance(t, dict)}
        if converted.get("tool") not in discovered:
            return False  # not a call to anything real: strip, never re-enter
        self._native_reentered = True
        self._turn_mem_request = None  # the discarded reply's handoff dies with it
        self._close_turn_invocation("Reply carried a tool call; acting on it")
        self.answer = ""
        self._turn_ttft = None
        self.streamReset.emit()
        reenter({"action": "call", "tool": converted["tool"], "arguments": converted["arguments"]})
        return True

    def complete(self):
        self.read_events()
        self._finish_nativefilter()
        self._finish_stepjsonfilter()
        self._finish_memfilter()
        if not self.cancelled and self.result and self._try_native_final_reentry():
            return  # the re-entered step loop owns the turn now
        if (not self.cancelled and self.result and not self.answer.strip()
                and any(marker in (getattr(self, "_raw_answer", "") or "")
                        for marker in ("<|tool_call", "<tool_call", "<call:"))):
            # the whole reply was a native tool-call wrapper that could not be
            # converted into a real call: never show it raw, never stay blank
            self.answer = "The model's reply was a tool call that could not be understood."
            self.delta.emit(self.answer)
        if self.cancelled:
            self._close_turn_invocation("", "Stopped")
            self.failed.emit("Stopped.")
        elif self.result and any(marker in self.answer for marker in (r"\(", r"\[", "$")):
            self.math.start("node", ["--max-old-space-size=96", str(DESKTOP / "math.mjs")])
            self.math.write(self.answer.encode())
            self.math.closeWriteChannel()
            self.timeout.start()
        elif self.result:
            self._close_turn_invocation("Answered")
            self.finished.emit(self.result, [])
            self._handoff_memory_request()
        else:
            error = bytes(self.worker.readAllStandardError()).decode(errors="replace")
            safe = _sanitize_error(error, bool((getattr(self, "_turn_provider", None) or {}).get("cloud")))
            self._close_turn_invocation("", safe or "The model stopped unexpectedly.")
            self.failed.emit(safe or "The model stopped unexpectedly.")

    def math_complete(self):
        self.timeout.stop()
        try:
            parts = json.loads(bytes(self.math.readAllStandardOutput()))
        except ValueError:
            parts = []
        self._close_turn_invocation("Answered")
        self.finished.emit(self.result, parts)
        self._handoff_memory_request()

    def math_error(self, error):
        if error == QProcess.FailedToStart:
            self.timeout.stop()
            self._close_turn_invocation("Answered")
            self.finished.emit(self.result, [])
            self._handoff_memory_request()

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self._close_turn_invocation("", "Worker failed to start")
            self.failed.emit("Could not start Grove's chat worker. Run the Grove launcher.")

    @Slot()
    def stop(self):
        # cancel whatever the turn is doing — loop, discovery, review, call,
        # summary or the answer itself — then emit exactly one terminal signal
        thinking = "".join(row.get("thinking", "") for row in self._turn_invocations
                           if str(row.get("label", "")).startswith(("Step", "Answer"))).strip()
        partial = (getattr(self, "_raw_answer", "") or "").strip()
        if thinking or partial:
            # the learner stopped this reply — maybe because it was going wrong:
            # the next message hears what was being thought, once, then it is gone
            capture = thinking[-1800:]
            if partial:
                capture = (capture + "\n[partial reply]\n" + partial[-400:]).strip()
            index = getattr(self, "_course_index", -1)
            if not isinstance(index, int) or index < 0:
                index = 0
            if not hasattr(self, "_interrupted"):
                self._interrupted = {}
            self._interrupted[index] = capture[-2000:]
        pending_terminal = False
        if self._mcp_flow is not None:
            flow = self._mcp_flow
            self._mcp_flow = None
            flow.cancel()
            self.cancelled = True
            pending_terminal = True
            self.mcpActivityChanged.emit()
        if self._course_turn is not None:
            # user stopped while the step loop was still running
            self._course_turn = None
            if self._course:
                for index in list(self._course._routes):
                    self._course.cancel(index)
            self.cancelled = True
            pending_terminal = True
        if self.math.state() != QProcess.NotRunning:
            self.math.kill()
        if self.worker.state() != QProcess.NotRunning:
            self.cancelled = True
            self.worker.kill()  # complete() emits the single terminal signal
        elif pending_terminal:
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
