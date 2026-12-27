from PySide6.QtCore import Qt as _Qt
"""MCP machinery for one tutor turn, split into two halves the step loop drives:

discover(done) — once per turn, before the first model dispatch: finds the
configured servers' allowlisted tools (config+schema bound, secrets redacted).

execute(tool, arguments, reason, done, notes_open=False) — one external call:
review/approval -> call -> summary -> kept evidence record or a failure,
exactly once per execution. The loop owns all source decisions; there is no
planner here anymore.

Helper processes and model workers are owned here; every callback is guarded
by generation so cancellation, provider changes or chat switches never deliver
stale results. Thinking is display-only, capped per invocation, and never
replayed anywhere.
"""
import json
import os
import re
import subprocess
import sys
import time
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QSettings, QTimer, Signal

from desktop.tools import ToolError, Tool, ToolRegistry
from desktop import mcp_config
from desktop.mcp_client import normalize_schema


TIMEOUT_MS = 90_000
CALL_BUDGET_S = 40
MAX_RESULT_TEXT = 12000
MAX_ERROR_DETAIL = 1200
VENV_PYTHON = Path(__file__).resolve().parent.parent / ".venv-mcp" / "bin" / "python"
CLIENT = Path(__file__).resolve().parent / "mcp_client.py"


def config_file():
    root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "grove" / "mcp.json"


def mcp_configured():
    try:
        data = json.loads(config_file().read_text())
        return isinstance(data, dict) and bool(data.get("mcpServers"))
    except (OSError, ValueError):
        return False


def _strip_schema_meta(schema):
    """Drop only pure metadata: $schema/title/default and the literal marker
    additionalProperties:false. A schema-VALUED additionalProperties is never
    dropped — it would silently narrow validation — it simply fails the
    supported-subset check and the tool is omitted. Object schemas without an
    explicit properties map are closed by enforcing properties={}."""
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key in ("$schema", "title", "default"):
            continue
        if key == "additionalProperties" and value is False:
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {k: _strip_schema_meta(v) for k, v in value.items()}
        elif key == "items":
            out[key] = _strip_schema_meta(value)
        else:
            out[key] = value
    if out.get("type") == "object" and "properties" not in out:
        out["properties"] = {}
    return out


def _settings():
    root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return QSettings(str(Path(root) / "grove" / "mcp-approvals.ini"), QSettings.IniFormat)


def sanitize_image(item):
    """Decode through QImageReader (allocation limit), drop anything that is
    not a real still image, scale the longest side to 1280 and re-encode PNG.
    SVG never arrives (the client filters it); animated input collapses to
    its first frame because only frame 0 is read."""
    import base64
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QImageReader
    try:
        raw = base64.b64decode(item.get("data", "") or "")
    except Exception:
        return None
    if not raw or raw[:1] == b"<":
        return None
    reader = QImageReader()
    reader.setAllocationLimit(256)  # MB of decoded pixels, never more
    buffer = QBuffer()
    buffer.setData(QByteArray(raw))
    buffer.open(QIODevice.ReadOnly)
    reader.setDevice(buffer)
    image = reader.read()  # first frame only
    buffer.close()
    if image.isNull():
        return None
    longest = max(image.width(), image.height())
    if longest > 1280:
        image = image.scaled(1280, 1280, _Qt.KeepAspectRatio, _Qt.SmoothTransformation)
    out_buffer = QBuffer()
    out_buffer.open(QIODevice.WriteOnly)
    if not image.save(out_buffer, "PNG"):
        out_buffer.close()
        return None
    png = bytes(out_buffer.data())
    out_buffer.close()
    if len(png) > 8 * 1024 * 1024:
        return None
    clean = {"data": base64.b64encode(png).decode(), "mime": "image/png"}
    for key in ("title", "description"):
        if isinstance(item.get(key), str) and item[key].strip():
            clean[key] = item[key][:300]
    if isinstance(item.get("credit"), dict):
        credit = {k: str(v)[:160] for k, v in item["credit"].items()
                  if k in ("author", "license") and isinstance(v, str) and v.strip()}
        if credit:
            clean["credit"] = credit
    source = item.get("source")
    if isinstance(source, str) and source.startswith(("http://", "https://")):
        clean["source"] = source[:500]
    return clean


TOOL_TITLES = {
    "create_pdf": "Create PDF",
    "web_search_exa": "Search the web",
    "web_fetch_exa": "Read a web page",
    "find_images": "Find pictures",
    "fetch_image": "Fetch a picture",
}
TOOL_ACTIVITIES = {
    "create_pdf": "Created a PDF",
    "web_search_exa": "Searched the web",
    "web_fetch_exa": "Read a web page",
    "find_images": "Found pictures",
    "fetch_image": "Fetched a picture",
}
SERVER_TITLES = {"web": "Web search", "latex": "PDF creator", "images": "Image search"}


def tool_title(name):
    """Human label for one tool: known names special-cased, otherwise
    underscores to spaces with a capital first letter."""
    bare = str(name).partition(".")[2] or str(name)
    if bare in TOOL_TITLES:
        return TOOL_TITLES[bare]
    words = bare.replace("_", " ")
    return words[:1].upper() + words[1:] if words else bare


def tool_activity(name):
    bare = str(name).partition(".")[2] or str(name)
    return TOOL_ACTIVITIES.get(bare) or "Used " + tool_title(name)


def server_title(name):
    return SERVER_TITLES.get(str(name), str(name))


class McpFlow(QObject):
    """Per-turn MCP state: one discovery plus any number of bounded executions.
    Every public callback fires exactly once on the UI thread unless cancel()ed."""

    changed = Signal()

    def __init__(self, bridge, worker):
        super().__init__(bridge)
        self.bridge = bridge
        self.worker = worker
        self.turn = None
        self.invocations = []   # shared with the loop: chronological activity
        self.registry = ToolRegistry([])
        self.pending = None     # frozen {"tool", "arguments", "reason"} awaiting approval
        self.phase = ""
        self._generation = 0
        self._process = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self._events = []
        self._discover_done = None
        self._exec_done = None
        self._exec_frozen = None
        self._exec_record = None
        self._bindings = {}
        self.discovered = False
        self.discovery_error = ""

    # ---- invocation helpers -------------------------------------------------
    def _open(self, label, summary, kind="harness", arg=""):
        entry = {"label": label, "running": True, "thinking": "", "summary": summary, "error": "",
                 "kind": kind, "t0": time.monotonic()}
        if arg:
            entry["arg"] = arg
        self.invocations.append(entry)
        self.changed.emit()
        return entry

    @staticmethod
    def _key_argument(arguments):
        """The one short string argument worth showing on the tool-call line —
        the search query, the URL. Never long texts (LaTeX sources stay out)."""
        if not isinstance(arguments, dict):
            return ""
        for value in arguments.values():
            if isinstance(value, str) and value.strip() and "\n" not in value and len(value) <= 80:
                return value.strip()[:80]
        return ""

    def _close(self, entry, summary="", error=""):
        if entry is None or not entry.get("running"):
            return
        entry["running"] = False
        entry["ms"] = int((time.monotonic() - entry.get("t0", time.monotonic())) * 1000)
        if error:
            entry["error"] = error
            entry["summary"] = summary or "Failed"
        elif summary:
            entry["summary"] = summary
        self.changed.emit()

    # ---- discovery ----------------------------------------------------------
    def discover(self, turn, invocations, done):
        """One discovery per turn. done(flow) fires exactly once; on failure
        discovery_error is set and the registry stays empty — never fatal."""
        self.turn = turn
        self.invocations = invocations
        self._discover_done = done
        self._generation += 1
        generation = self._generation
        entry = self._open("Checked tools", "Checking configured MCP servers…")

        def work_and_post():
            python = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
            try:
                data, _error = mcp_config.read_config()
                vault = getattr(self.bridge, "vault", None)
                key = mcp_config.cache_key(data, vault)
                cache = getattr(self.bridge, "_mcp_cache", None)
                if (cache and cache.get("key") == key
                        and time.time() - cache.get("at", 0) < 300):
                    result = {"payload": {"tools": list(cache.get("tools") or [])},
                              "generation": generation}
                    QTimer.singleShot(0, self, lambda: self._discovery_ready(result))
                    return
                env = mcp_config.helper_env(data, vault)
                proc = subprocess.run(
                    [python, str(CLIENT)], input="", capture_output=True,
                    timeout=CALL_BUDGET_S, text=True, env=env)
                lines = proc.stdout.splitlines()
                payload = json.loads(lines[0]) if lines else {"tools": []}
                # only successful discoveries are cached: a transport failure
                # must retry next turn rather than stick for five minutes
                if isinstance(payload.get("tools"), list) and not payload.get("error"):
                    self.bridge._mcp_cache = {"key": key, "at": time.time(),
                                              "tools": list(payload["tools"])}
            except Exception:
                payload = {"tools": [], "error": "MCP discovery failed."}
            result = {"payload": payload, "generation": generation}
            QTimer.singleShot(0, self, lambda: self._discovery_ready(result))

        threading.Thread(target=work_and_post, daemon=True).start()
        self._discovery_entry = entry

    def _discovery_ready(self, result):
        if result["generation"] != self._generation or self._discover_done is None:
            return
        payload = result["payload"]
        tools = []
        self._bindings = {}
        for spec in payload.get("tools") or []:
            schema = _strip_schema_meta(normalize_schema(spec.get("input_schema") or {"type": "object"}))
            name = str(spec.get("name", ""))
            try:
                tool = Tool(
                    name=name, description=str(spec.get("description", "")),
                    input_schema=schema, roles=frozenset({"tutor.mcp"}),
                    effect="read", approval=True, retryable=False, result_type="json",
                    available=lambda context=None: True,
                    execute=self._make_execute(name))
                # validate individually: one unsupported schema must not take
                # down every other discovered tool
                ToolRegistry([tool])
                tools.append(tool)
                if isinstance(spec.get("binding"), str):
                    self._bindings[name] = spec["binding"]
            except ValueError:
                continue  # unsupported schemas are omitted individually
        try:
            self.registry = ToolRegistry(tools)
        except ValueError:
            self.registry = ToolRegistry([])
        if not self.registry.names():
            self._close(self._discovery_entry, "No usable MCP tools",
                        "" if not payload.get("error") else "MCP discovery failed.")
            self.discovery_error = "MCP discovery failed." if payload.get("error") else "No usable MCP tools."
        else:
            self._close(self._discovery_entry,
                        "%d tool(s): %s" % (len(self.registry.names()), ", ".join(self.registry.names())))
        self.discovered = bool(self.registry.names())
        done, self._discover_done = self._discover_done, None
        done(self)

    def tools_context(self):
        """Tool descriptions for the loop context — names/schemas only, never
        config or secrets. Entries carry local:true only for the built-in
        latex server, decided by comparing the configured command/args to our
        own interpreter and script paths — never by anything the server says."""
        if not self.discovered:
            return []
        described = self.registry.describe("tutor.mcp")
        try:
            data, _error = mcp_config.read_config()
            local = mcp_config.local_servers(data)
        except Exception:
            local = set()
        for entry in described:
            server = str(entry.get("name", "")).partition(".")[0]
            if server in local:
                entry["local"] = True
        return described


    # ---- approval -----------------------------------------------------------
    def _fingerprint(self, tool):
        # the helper's opaque binding already covers exact config bytes plus the
        # full tool spec; never persist arguments, secrets or raw config
        return self._bindings.get(tool, "")

    def _fingerprint_matches(self, tool):
        fingerprint = self._fingerprint(tool)
        if not fingerprint:
            return False
        settings = _settings()
        return settings.value("mcp/always/" + fingerprint, "") == "1"

    def decide(self, choice):
        if self.phase != "awaiting_approval" or self.pending is None:
            return  # stale approvals are ignored
        if choice not in ("once", "always", "skip"):
            return  # invalid decision strings are ignored entirely
        if choice == "skip":
            frozen = dict(self.pending)
            self.pending = None
            self.phase = ""
            entry = self._open(tool_activity(frozen["tool"]), "",
                               kind="tool", arg=self._key_argument(frozen.get("arguments")))
            self._close(entry, "Declined")
            entry["denied"] = True
            self._exec_finish(None, "Lookup declined by the user.", declined=frozen["tool"])
            return
        if choice == "always":
            fingerprint = self._fingerprint(self.pending["tool"])
            if fingerprint:
                settings = _settings()
                settings.setValue("mcp/always/" + fingerprint, "1")
                # owner index lets server removal delete its always-allow rows
                server = self.pending["tool"].partition(".")[0]
                owners = str(settings.value("mcp/owner/" + server, "") or "").split()
                if fingerprint not in owners:
                    owners.append(fingerprint)
                    settings.setValue("mcp/owner/" + server, " ".join(owners))
                settings.sync()
        self._call()

    @staticmethod
    def reset_always():
        settings = _settings()
        settings.remove("mcp")
        settings.sync()

    def pending_review(self):
        if self.phase == "awaiting_approval" and self.pending is not None:
            return dict(self.pending)
        return None

    # ---- execute ------------------------------------------------------------
    def execute(self, tool, arguments, reason, done, notes_open=False):
        """One external call: review (unless auto-allowed) -> call -> summary ->
        done({"record": ..., "error": ""}) exactly once. notes_open=True forces
        the review card even for always-allowed tools: a hostile web result
        must never push open private notes into an automatic second search."""
        self._exec_done = done
        self._exec_record = None
        if str(tool).split(".")[-1] == "fetch_image":
            # injection guard: the address must literally occur in this turn's
            # search results or the learner's own text — a hostile page can
            # never make the model fetch an arbitrary address silently
            url = str((arguments or {}).get("url", "") or "")
            haystack = ""
            provider = getattr(self, "guard_haystack", None)
            if callable(provider):
                try:
                    haystack = provider() or ""
                except Exception:
                    haystack = ""
            if not url or url not in haystack:
                done({"record": None, "tool": tool,
                      "error": "Use a URL from a search result or the learner's message"})
                return
        self.pending = {"tool": tool, "arguments": arguments, "reason": reason.strip()[:200],
                        "notesOpen": bool(notes_open)}
        if self._fingerprint_matches(tool) and not notes_open:
            entry = self._open(tool_activity(tool), "Calling " + tool_title(tool) + "… — auto-approved as always-allowed",
                               kind="tool", arg=self._key_argument((arguments or {})))
            self._call(entry=entry)
            return
        self.phase = "awaiting_approval"
        self.changed.emit()

    def _make_execute(self, name):
        def execute(arguments, context=None):
            python = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
            call = json.dumps({"tool": name, "binding": self._bindings.get(name, ""),
                               "arguments": arguments}, ensure_ascii=False)
            data, _error = mcp_config.read_config()
            env = mcp_config.helper_env(data, getattr(self.bridge, "vault", None))
            proc = subprocess.run(
                [python, str(CLIENT)], input=call + "\n", capture_output=True,
                timeout=CALL_BUDGET_S, text=True, env=env)
            lines = proc.stdout.splitlines()
            if len(lines) < 2:
                raise RuntimeError("no result")
            payload = json.loads(lines[-1])
            if "error" in payload:
                detail = payload.get("detail")
                if isinstance(detail, str) and detail.strip():
                    # the tool's own redacted explanation travels with the failure
                    # so the model can correct its input and try again
                    raise ToolError(payload["error"] + " " + detail.strip()[:MAX_ERROR_DETAIL])
                raise ToolError(payload["error"])
            out = {"text": payload.get("text", "")}
            if isinstance(payload.get("files"), list) and payload["files"]:
                out["files"] = payload["files"]
            if isinstance(payload.get("images"), list) and payload["images"]:
                out["images"] = payload["images"]
            return out
        return execute

    def _call(self, entry=None):
        if self.pending is None:
            return
        self.phase = "calling"
        frozen = dict(self.pending)
        self.pending = None
        self._exec_frozen = frozen
        if entry is None:
            entry = self._open(tool_activity(frozen["tool"]), "Calling " + tool_title(frozen["tool"]) + "…",
                               kind="tool", arg=self._key_argument(frozen.get("arguments")))
        generation = self._generation

        def work_and_post():
            try:
                ok, result = self.registry.call(
                    frozen["tool"], frozen["arguments"], "tutor.mcp", approved=True)
                payload = {"ok": ok, "result": result, "generation": generation}
            except Exception:
                payload = {"ok": False, "result": "tool execution failed", "generation": generation}
            QTimer.singleShot(0, self, lambda: self._call_ready(entry, frozen, payload))

        threading.Thread(target=work_and_post, daemon=True).start()

    def _call_ready(self, entry, frozen, payload):
        if payload["generation"] != self._generation or self._exec_done is None:
            return
        if not payload["ok"]:
            self._close(entry, "Call failed", str(payload["result"])[:300])
            self._exec_finish(None, str(payload["result"])[:1200])
            return
        result = payload["result"] or {}
        files = result.get("files") if isinstance(result.get("files"), list) else []
        files = [f for f in files if isinstance(f, dict) and f.get("path") and f.get("name")]
        if files:
            # created documents need no condensing model pass: the record is a
            # plain factual line and the PATH never enters it — paths live
            # separately in outcome state and never cross into prompts
            records = []
            for info in files[:2]:
                name = str(info.get("name", ""))[:120]
                pages = info.get("pages")
                pages_text = "%d pages" % pages if isinstance(pages, int) and pages else "PDF"
                records.append({"kind": "file", "title": name,
                                "text": "PDF created: %s, %s." % (name, pages_text),
                                "tool": frozen["tool"], "sources": []})
            self._close(entry, frozen["tool"] + " created " + ", ".join(str(f.get("name",""))[:40] for f in files[:2]))
            kept = [{"name": str(f.get("name", ""))[:120], "path": str(f.get("path", "")),
                     "pages": f.get("pages") if isinstance(f.get("pages"), int) else None,
                     "size": f.get("size") if isinstance(f.get("size"), int) else 0}
                    for f in files[:2]]
            self._exec_finish_files(records, kept)
            return
        images = []
        for item in (result.get("images") or [])[:4]:
            clean = sanitize_image(item)
            if clean:
                images.append(clean)
        frozen["images"] = images
        text = str(result.get("text", ""))[:MAX_RESULT_TEXT]
        if images and not text.strip():
            # image-only results need no condensing model pass
            self._close(entry, frozen["tool"] + " fetched " + str(len(images)) + " image(s)")
            self._exec_finish(None, "", images=images)
            return
        self._close(entry, frozen["tool"] + " returned %d chars" % len(text))
        sources = list(dict.fromkeys(re.findall(r"https?://[^\s)\]\"'<>]+", text)))[:6]
        self._exec_finish({"kind": "external", "title": frozen["tool"], "text": text,
                           "tool": frozen["tool"], "sources": sources}, "")

    def _exec_finish(self, record, error, declined="", images=None):
        done, self._exec_done = self._exec_done, None
        self.phase = ""
        self.changed.emit()
        if done is not None:
            if images is None:
                images = (self._exec_frozen or {}).get("images") or []
            done({"record": record, "error": error, "declined": declined,
                  "tool": (self._exec_frozen or {}).get("tool", ""),
                  "images": images})

    def _exec_finish_files(self, records, files):
        done, self._exec_done = self._exec_done, None
        self.phase = ""
        self.changed.emit()
        if done is not None:
            done({"records": records, "files": files, "error": "",
                  "tool": (self._exec_frozen or {}).get("tool", "")})

    def _on_timeout(self):
        if self._process is not None:
            proc = self._process
            self._process = None
            proc.kill()
            proc.deleteLater()
        entry = getattr(self, "_invocation", None)
        if entry is not None:
            self._close(entry, "Timed out", "The MCP step timed out.")
        if self._exec_done is not None:
            self._exec_finish(None, "The MCP step timed out.")

    # ---- cancel -------------------------------------------------------------
    def cancel(self):
        self._generation += 1
        if self._process is not None:
            proc = self._process
            self._process = None
            if proc.state() != QProcess.NotRunning:
                proc.kill()
            proc.deleteLater()
        self._timer.stop()
        for entry in self.invocations:
            if entry.get("running"):
                entry["running"] = False
                entry["error"] = "Stopped"
                entry["summary"] = "Stopped"
        self.phase = ""
        self.pending = None
        self._discover_done = None
        self._exec_done = None
        self.turn = None
        self.changed.emit()
        self.setParent(None)
