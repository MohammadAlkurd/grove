"""MCP servers: approvals, tool settings, presets and server tests."""
import json
from pathlib import Path

from PySide6.QtCore import QProcess, Signal, Slot

from desktop.qtutil import delete_later
from desktop.mcp_flow import McpFlow, mcp_configured
from desktop import mcp_config


class McpBridge:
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
                                      "description": str(t.get("description", ""))[:300]}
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
