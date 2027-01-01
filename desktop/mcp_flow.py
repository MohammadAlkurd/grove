"""MCP for one agent turn: discover() lists the configured servers' allowlisted
tools once; execute() runs one call behind the approval card. Each call is a
separate mcp_client.py process that gets only the keys its servers name."""
import base64
import json
import subprocess
import sys
import threading
import time

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QImageReader

from desktop import mcp_config

CALL_BUDGET_S = 40
MAX_RESULT_TEXT = 12000
MAX_ERROR_DETAIL = 2000
TOOL_TITLES = {"create_pdf": "Create PDF", "edit_pdf": "Edit PDF", "web_search_exa": "Search the web", "web_fetch_exa": "Read a web page",
               "find_images": "Find pictures", "fetch_image": "Fetch a picture"}
SERVER_TITLES = {"web": "Web search", "latex": "PDF creator", "images": "Image search"}


def mcp_configured():
    data, _error = mcp_config.read_config()
    return bool(data and data.get("mcpServers"))


def _settings():
    return QSettings(str(mcp_config.config_dir() / "mcp-approvals.ini"), QSettings.IniFormat)


def tool_title(name):
    bare = str(name).partition(".")[2] or str(name)
    words = bare.replace("_", " ")
    return TOOL_TITLES.get(bare) or words[:1].upper() + words[1:]


def server_title(name):
    return SERVER_TITLES.get(str(name), str(name))


def sanitize_image(item):
    """Decode with an allocation limit, keep frame 0, cap at 1280 px, re-encode PNG."""
    try:
        raw = base64.b64decode(item.get("data", "") or "")
    except ValueError:
        return None
    buffer = QBuffer()
    buffer.setData(QByteArray(raw))
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAllocationLimit(256)
    image = reader.read()
    if image.isNull():
        return None
    if max(image.width(), image.height()) > 1280:
        image = image.scaled(1280, 1280, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    out = QBuffer()
    out.open(QIODevice.WriteOnly)
    if not image.save(out, "PNG") or out.data().size() > 8 * 1024 * 1024:
        return None
    clean = {"data": base64.b64encode(bytes(out.data())).decode(), "mime": "image/png"}
    clean.update({k: item[k][:300] for k in ("title", "description") if isinstance(item.get(k), str)})
    if isinstance(item.get("credit"), dict):
        clean["credit"] = {k: str(v)[:160] for k, v in item["credit"].items() if k in ("author", "license")}
    if str(item.get("source", "")).startswith(("http://", "https://")):
        clean["source"] = item["source"][:500]
    return clean


def run_helper(bridge, line=""):
    """One mcp_client.py run; returns its stdout lines."""
    python = str(mcp_config.VENV_PYTHON) if mcp_config.VENV_PYTHON.exists() else sys.executable
    data, _error = mcp_config.read_config()
    env = mcp_config.helper_env(data, getattr(bridge, "vault", None))
    proc = subprocess.run([python, str(mcp_config.CLIENT)], input=line, capture_output=True,
                          timeout=CALL_BUDGET_S, text=True, env=env)
    return proc.stdout.splitlines()


class McpFlow(QObject):
    changed = Signal()

    def __init__(self, bridge):
        super().__init__(bridge)
        self.bridge, self.turn, self.invocations = bridge, None, []
        self.specs, self.pending, self.phase = [], None, ""
        self._generation, self._done = 0, None
        self.turn_allowed = set()  # tools allowed for this turn, even with private notes open

    def _post(self, generation, callback):
        """Run callback on the UI thread unless the flow was cancelled meanwhile."""
        QTimer.singleShot(0, self, lambda: generation == self._generation and callback())

    def _open(self, label, summary, arguments=None):
        arg = next((v.strip()[:80] for v in (arguments or {}).values()
                    if isinstance(v, str) and v.strip() and "\n" not in v and len(v) <= 80), "")
        entry = {"label": label, "running": True, "thinking": "", "summary": summary, "error": "",
                 "kind": "tool" if arguments is not None else "harness", "t0": time.monotonic(), "arg": arg}
        self.invocations.append(entry)
        self.changed.emit()
        return entry

    def _close(self, entry, summary, error=""):
        entry.update(running=False, summary=summary, error=error,
                     ms=int((time.monotonic() - entry["t0"]) * 1000))
        self.changed.emit()

    def discover(self, turn, invocations, done):
        """done(flow) once; tools that fail discovery are simply absent."""
        self.turn, self.invocations = turn, invocations
        generation = self._generation
        entry = self._open("Checked tools", "Checking configured MCP servers…")

        def work():
            data, _error = mcp_config.read_config()
            key = mcp_config.cache_key(data, getattr(self.bridge, "vault", None))
            cache = getattr(self.bridge, "_mcp_cache", None) or {}
            if cache.get("key") == key and time.time() - cache.get("at", 0) < 300:
                tools, failed = cache["tools"], {}
            else:
                try:
                    lines = run_helper(self.bridge)
                    payload = json.loads(lines[0]) if lines else {}
                except subprocess.TimeoutExpired:
                    payload = {"failed": {"MCP check": f"took over {CALL_BUDGET_S} s"}}
                except (OSError, ValueError):
                    payload = {}
                tools = [t for t in payload.get("tools") or [] if isinstance(t, dict) and t.get("name")]
                failed = payload.get("failed") or {}
                if tools and not failed:
                    self.bridge._mcp_cache = {"key": key, "at": time.time(), "tools": tools}

            def ready():
                self.specs = tools
                summary = (f"{len(tools)} tool(s): " + ", ".join(t["name"] for t in tools)
                           if tools else "No usable MCP tools")
                if failed:
                    summary = "Not connected: " + ", ".join(f"{n} ({e})" for n, e in failed.items()) + ". " + summary
                self._close(entry, summary)
                done(self)
            self._post(generation, ready)

        threading.Thread(target=work, daemon=True).start()

    def tools_context(self):
        return [{"name": t["name"], "description": str(t.get("description", "")),
                 "input_schema": t.get("input_schema") or {"type": "object", "properties": {}}}
                for t in self.specs]

    def _binding(self, tool):
        return next((t.get("binding", "") for t in self.specs if t["name"] == tool), "")

    def execute(self, tool, arguments, reason, done, notes_open=False):
        """done({"text"|"files"|"images"|"error"|"declined"}) exactly once. With private
        notes open even always-allowed tools show the review card."""
        if tool.split(".")[-1] == "fetch_image":
            # the URL must appear in the learner's text or a tool result, so a
            # hostile page cannot make the model fetch an arbitrary address
            url = str((arguments or {}).get("url", ""))
            haystack = getattr(self, "guard_haystack", lambda: "")()
            if not url or url not in haystack:
                return done({"error": "Use a URL from a search result or the learner's message"})
        self._done = done
        self.pending = {"tool": tool, "arguments": arguments, "reason": reason.strip()[:200],
                        "notesOpen": bool(notes_open)}
        binding = self._binding(tool)
        if tool in self.turn_allowed or (
                binding and not notes_open and _settings().value("mcp/always/" + binding, "") == "1"):
            return self._call()
        self.phase = "awaiting_approval"
        self.changed.emit()

    def pending_review(self):
        return dict(self.pending) if self.phase == "awaiting_approval" and self.pending else None

    def decide(self, choice):
        if self.phase != "awaiting_approval" or choice not in ("once", "turn", "always", "skip"):
            return
        if choice == "skip":
            tool = self.pending["tool"]
            entry = self._open(tool_title(tool), "", self.pending["arguments"])
            self._close(entry, "Declined")
            entry["denied"] = True
            return self._finish({"declined": tool})
        if choice == "turn":
            self.turn_allowed.add(self.pending["tool"])
        binding = self._binding(self.pending["tool"])
        if choice == "always" and binding:
            settings = _settings()
            settings.setValue("mcp/always/" + binding, "1")
            server = self.pending["tool"].partition(".")[0]
            owners = str(settings.value("mcp/owner/" + server, "") or "").split()
            settings.setValue("mcp/owner/" + server, " ".join(dict.fromkeys(owners + [binding])))
            settings.sync()
        self._call()

    @staticmethod
    def reset_always():
        settings = _settings()
        settings.remove("mcp")
        settings.sync()

    def _finish(self, result):
        done, self._done, self.pending, self.phase = self._done, None, None, ""
        self.changed.emit()
        if done is not None:
            done(result)

    def _call(self):
        self.phase = "calling"
        tool, arguments = self.pending["tool"], self.pending["arguments"]
        entry = self._open(tool_title(tool), "Calling " + tool_title(tool) + "…", arguments)
        generation = self._generation
        line = json.dumps({"tool": tool, "binding": self._binding(tool), "arguments": arguments},
                          ensure_ascii=False) + "\n"

        def work():
            try:
                lines = run_helper(self.bridge, line)
                payload = json.loads(lines[-1]) if len(lines) > 1 else {"error": "The tool returned nothing."}
            except (OSError, ValueError, subprocess.TimeoutExpired):
                payload = {"error": "The tool call failed."}

            def ready():
                if payload.get("error"):
                    error = (payload["error"] + " " + str(payload.get("detail") or ""))[:MAX_ERROR_DETAIL].strip()
                    self._close(entry, "Call failed", error[:300])
                    return self._finish({"error": error})
                files = [f for f in payload.get("files") or [] if isinstance(f, dict) and f.get("path")][:2]
                images = [i for i in map(sanitize_image, (payload.get("images") or [])[:4]) if i]
                text = str(payload.get("text", ""))[:MAX_RESULT_TEXT]
                self._close(entry, "Created " + ", ".join(f["name"] for f in files) if files
                            else f"{len(images)} image(s)" if images and not text else f"{len(text)} chars")
                self._finish({"text": text, "files": files, "images": images})
            self._post(generation, ready)

        threading.Thread(target=work, daemon=True).start()

    def cancel(self):
        self._generation += 1
        for entry in self.invocations:
            if entry.get("running"):
                entry.update(running=False, error="Stopped", summary="Stopped")
        self.phase, self.pending, self._done, self.turn = "", None, None, None
        self.changed.emit()
        self.setParent(None)
