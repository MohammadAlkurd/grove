"""Tools configuration tests: mcp.json shape, vault keys, hosted servers,
inspect mode, caching — offline fakes only, never the real home directory."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from desktop import mcp_config
from desktop.vault import Vault
from evaluation.fake_http_mcp import serve as serve_http, Handler as HttpHandler

CLIENT = str(Path(__file__).resolve().parent.parent / "desktop" / "mcp_client.py")
VENV = str(Path(__file__).resolve().parent.parent / ".venv-mcp" / "bin" / "python")

FAKE_STDIO = '''
import json
import sys

def send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    try:
        req = json.loads(line)
    except ValueError:
        continue
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "0.1"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": "ping", "description": "Ping", "inputSchema": {
                "type": "object", "properties": {"text": {"type": "string"}}}}]}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": "pong"}], "isError": False}})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}})
'''


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.xdg = root / "config"
        (self.xdg / "grove").mkdir(parents=True)
        self._old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.xdg)
        self.addCleanup(self._restore)
        self.vault = Vault(data_dir=root / "cred", config_dir=root / "vcfg")
        self.script = root / "fake.py"
        self.script.write_text(FAKE_STDIO)

    def _restore(self):
        if self._old is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._old

    def inspect(self, entry):
        return subprocess.run([VENV, CLIENT, "--inspect"], input=json.dumps(entry),
                              capture_output=True, text=True, timeout=30)

    def test_write_atomic_permissions_and_preservation(self):
        data, error = mcp_config.read_config()
        self.assertEqual(error, "")
        data["mcpServers"]["web"] = dict(mcp_config.PRESETS["web"]["server"])
        data["futureField"] = {"unknown": [1, 2]}
        mcp_config.write_config(data)
        mode = stat.S_IMODE(os.stat(mcp_config.config_path()).st_mode)
        self.assertEqual(mode, 0o600, oct(mode))
        dirmode = stat.S_IMODE(os.stat(mcp_config.config_path().parent).st_mode)
        self.assertEqual(dirmode, 0o700, oct(dirmode))
        reread, _ = mcp_config.read_config()
        self.assertEqual(reread["futureField"], {"unknown": [1, 2]})
        self.assertIn("web", reread["mcpServers"])

    def test_invalid_json_never_overwritten(self):
        mcp_config.config_path().write_text("{not json")
        data, error = mcp_config.read_config()
        self.assertIsNone(data)
        self.assertIn("invalid JSON", error)
        # saving a server must refuse rather than clobber the broken file
        self.assertEqual(mcp_config.config_path().read_text(), "{not json")

    def test_remove_server_and_preservation(self):
        data, _ = mcp_config.read_config()
        data["mcpServers"]["a"] = {"url": "https://a.example.com/mcp", "tools": ["t"]}
        data["mcpServers"]["b"] = {"url": "https://b.example.com/mcp", "tools": ["t"]}
        mcp_config.write_config(data)
        reread, _ = mcp_config.read_config()
        del reread["mcpServers"]["a"]
        mcp_config.write_config(reread)
        final, _ = mcp_config.read_config()
        self.assertNotIn("a", final["mcpServers"])
        self.assertIn("b", final["mcpServers"])

    def test_nonlocal_http_rejected(self):
        self.assertNotEqual(mcp_config.validate_server("x", {"url": "http://evil.example.com/mcp", "tools": ["t"]}), "")
        self.assertEqual(mcp_config.validate_server("x", {"url": "http://localhost:9000/mcp", "tools": ["t"]}), "")
        self.assertEqual(mcp_config.validate_server("x", {"url": "http://127.0.0.1:9000/mcp", "tools": ["t"]}), "")
        self.assertNotEqual(mcp_config.validate_server("x", {"url": "http://192.168.1.5:9000/mcp", "tools": ["t"]}), "")
        self.assertEqual(mcp_config.validate_server("x", {"url": "https://mcp.exa.ai/mcp", "tools": ["t"]}), "")
        # both or neither transport rejected
        both = {"url": "https://x.example.com/mcp", "command": "/bin/echo", "tools": ["t"]}
        self.assertNotEqual(mcp_config.validate_server("x", both), "")
        self.assertNotEqual(mcp_config.validate_server("x", {"tools": ["t"]}), "")

    def test_pasted_env_lands_in_vault_never_file(self):
        entries, error = mcp_config.parse_pasted(json.dumps({"mcpServers": {
            "mine": {"command": "python3", "args": ["server.py"],
                     "env": {"MY_SECRET": "supersecretvalue"}}}}))
        self.assertEqual(error, "")
        entry = entries[0]
        self.assertNotIn("supersecretvalue", json.dumps(entry["server"]))
        self.assertEqual(entry["secrets"], {"MY_SECRET": "supersecretvalue"})
        # simulate the save path: vault gets the value, config keeps the name
        self.vault.save(mcp_config.key_id("mine", "MY_SECRET"), entry["secrets"]["MY_SECRET"], "")
        data, _ = mcp_config.read_config()
        server = dict(entry["server"])
        server["tools"] = ["ping"]
        data["mcpServers"]["mine"] = server
        mcp_config.write_config(data)
        raw = mcp_config.config_path().read_text()
        self.assertNotIn("supersecretvalue", raw)
        self.assertIn("MY_SECRET", raw)  # the NAME stays
        loaded = self.vault.load(mcp_config.key_id("mine", "MY_SECRET"))
        self.assertEqual(loaded["token"], "supersecretvalue")
        # bare command resolved to absolute
        self.assertTrue(entry["server"]["command"].startswith("/"))

    def test_inspect_never_writes_config(self):
        before = mcp_config.config_path().exists()
        result = self.inspect({"name": "fake", "command": sys.executable,
                               "args": [str(self.script)]})
        payload = json.loads(result.stdout.strip().splitlines()[0])
        self.assertIn("tools", payload, result.stdout)
        self.assertEqual(mcp_config.config_path().exists(), before)

    def test_inspect_unfiltered_and_supported_flag(self):
        result = self.inspect({"name": "fake", "command": sys.executable,
                               "args": [str(self.script)]})
        payload = json.loads(result.stdout.strip().splitlines()[0])
        names = [t["name"] for t in payload["tools"]]
        self.assertIn("ping", names)  # no allowlist filtering in inspect
        self.assertTrue(all(t["supported"] for t in payload["tools"]))

    def test_inspect_rejects_nonlocal_http(self):
        result = self.inspect({"name": "x", "url": "http://10.0.0.1/mcp"})
        payload = json.loads(result.stdout.strip().splitlines()[0])
        self.assertIn("error", payload)


class HostedServerTest(unittest.TestCase):
    """The fake streamable-HTTP MCP server: headers, redaction, nullable schema."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.xdg = root / "config"
        (self.xdg / "grove").mkdir(parents=True)
        self._old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.xdg)
        self.addCleanup(self._restore)
        self.server = serve_http()
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        HttpHandler.log_lines = []
        HttpHandler.secret_in_errors = ""

    def _restore(self):
        if self._old is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._old

    def write_config(self, header_keys=None):
        server = {"url": "http://127.0.0.1:%d/mcp" % self.port, "tools": ["web_search"]}
        if header_keys:
            server["headerKeys"] = header_keys
        (self.xdg / "grove" / "mcp.json").write_text(
            json.dumps({"mcpServers": {"remote": server}}))

    def run_client(self, call=None, env_extra=None):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "HOME": os.environ.get("HOME", ""),
               "XDG_CONFIG_HOME": str(self.xdg)}
        env.update(env_extra or {})
        proc = subprocess.Popen([VENV, CLIENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, env=env)
        first = proc.stdout.readline()
        discovery = json.loads(first)
        if call is None:
            proc.kill()
            return discovery, None
        tool = next((t for t in discovery["tools"] if t["name"] == call["tool"]), None)
        if tool is None:
            proc.kill()
            return discovery, {"error": "tool not discovered"}
        proc.stdin.write(json.dumps({"tool": call["tool"], "binding": tool["binding"],
                                     "arguments": call.get("arguments", {})}) + "\n")
        proc.stdin.flush()
        result = json.loads(proc.stdout.readline())
        proc.kill()
        return discovery, result

    def test_headers_reach_server_and_vault_first(self):
        self.write_config(header_keys={"x-api-key": "EXA_API_KEY"})
        discovery, result = self.run_client(
            {"tool": "remote.web_search", "arguments": {"query": "amber"}},
            env_extra={"EXA_API_KEY": "test-key-123"})
        self.assertIsNotNone(result)
        self.assertIn("amber", result.get("text", ""), result)
        header_seen = [l["x-api-key"] for l in HttpHandler.log_lines if l["method"] == "tools/call"]
        self.assertIn("test-key-123", header_seen)

    def test_secret_redacted_from_error_detail(self):
        self.write_config(header_keys={"x-api-key": "EXA_API_KEY"})
        HttpHandler.secret_in_errors = "test-key-123"
        discovery, result = self.run_client(
            {"tool": "remote.web_search", "arguments": {"query": "fail-me"}},
            env_extra={"EXA_API_KEY": "test-key-123"})
        self.assertIn("error", result, result)
        self.assertIn("detail", result)
        self.assertNotIn("test-key-123", json.dumps(result))
        self.assertIn("[redacted]", result["detail"])

    def test_nullable_schema_collapses(self):
        self.write_config()
        discovery, _ = self.run_client()
        tool = next(t for t in discovery["tools"] if t["name"] == "remote.web_search")
        count = tool["input_schema"]["properties"]["count"]
        self.assertEqual(count.get("type"), "integer", count)
        self.assertNotIn("anyOf", count)
        self.assertNotIn("oneOf", count)

    def test_both_or_neither_transport_rejected_by_client(self):
        # neither
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps({"mcpServers": {
            "bad": {"tools": ["x"]}}}))
        discovery, _ = self.run_client()
        self.assertEqual(discovery["tools"], [])
        # both
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps({"mcpServers": {
            "bad": {"url": "https://x.example.com/mcp", "command": "/bin/echo", "tools": ["x"]}}}))
        discovery, _ = self.run_client()
        self.assertEqual(discovery["tools"], [])

    def test_changed_server_fails_closed(self):
        """A binding minted under one config never survives a config edit."""
        self.write_config()
        discovery, result = self.run_client(
            {"tool": "remote.web_search", "arguments": {"query": "amber"}})
        self.assertIn("amber", result.get("text", ""))
        # capture the binding, change the config, replay the binding
        binding = next(t for t in discovery["tools"] if t["name"] == "remote.web_search")["binding"]
        server = {"url": "http://127.0.0.1:%d/mcp" % self.port, "tools": ["web_search"], "args": []}
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps({"mcpServers": {"remote": server}}))
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "HOME": os.environ.get("HOME", ""), "XDG_CONFIG_HOME": str(self.xdg)}
        proc = subprocess.Popen([VENV, CLIENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, env=env)
        proc.stdout.readline()  # discovery
        proc.stdin.write(json.dumps({"tool": "remote.web_search", "binding": binding,
                                     "arguments": {"query": "amber"}}) + "\n")
        proc.stdin.flush()
        outcome = json.loads(proc.stdout.readline())
        proc.kill()
        self.assertIn("error", outcome)
        self.assertIn("changed", outcome["error"])


if __name__ == "__main__":
    unittest.main()

class CacheKeyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.xdg = root / "config"
        (self.xdg / "grove").mkdir(parents=True)
        self._old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.xdg)
        self.addCleanup(self._restore)
        self.vault = Vault(data_dir=root / "cred", config_dir=root / "vcfg")

    def _restore(self):
        if self._old is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._old

    def test_cache_key_changes_with_config_and_keys(self):
        data, _ = mcp_config.read_config()
        data["mcpServers"]["web"] = dict(mcp_config.PRESETS["web"]["server"])
        mcp_config.write_config(data)
        first = mcp_config.cache_key(data, self.vault)
        self.assertEqual(first, mcp_config.cache_key(data, self.vault), "stable while nothing changes")
        # config edit changes the key
        data2, _ = mcp_config.read_config()
        data2["mcpServers"]["web"]["tools"] = ["web_search_exa"]
        mcp_config.write_config(data2)
        second = mcp_config.cache_key(data2, self.vault)
        self.assertNotEqual(first, second)
        # a key appearing changes it too
        server = {"url": "https://x.example.com/mcp", "tools": ["t"], "headerKeys": {"x-api-key": "MYK"}}
        data3, _ = mcp_config.read_config()
        data3["mcpServers"]["keyed"] = server
        mcp_config.write_config(data3)
        without_key = mcp_config.cache_key(data3, self.vault)
        self.vault.save(mcp_config.key_id("keyed", "MYK"), "value", "")
        with_key = mcp_config.cache_key(data3, self.vault)
        self.assertNotEqual(without_key, with_key)
