"""MCP server configuration: reading, validating, atomically writing
~/.config/grove/mcp.json and resolving the secrets servers name.

Secrets never live in the file: config entries reference key NAMES only
(envKeys for stdio servers, headerKeys for hosted ones) and values come from
the vault first, then the process environment. They reach the helper process
solely through its own environment — never argv, config, logs or prompts.
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

VENV_PYTHON = Path(__file__).resolve().parent.parent / ".venv-mcp" / "bin" / "python"
CLIENT = Path(__file__).resolve().parent / "mcp_client.py"
LATEX_SERVER = Path(__file__).resolve().parent / "latex_server.py"
IMAGES_SERVER = Path(__file__).resolve().parent / "images_server.py"

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def config_dir():
    root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "grove"


def config_path():
    return config_dir() / "mcp.json"


def valid_url(url):
    if not isinstance(url, str) or not url.strip():
        return False
    match = re.match(r"^(https?)://([^/:]+)(?::\d+)?(/|$)", url.strip())
    if not match:
        return False
    scheme, host = match.group(1), match.group(2).lower().strip("[]")
    if scheme == "https":
        return True
    return host in ("127.0.0.1", "localhost", "::1")


def host_label(server):
    """What the row shows under the server name."""
    if server.get("url"):
        match = re.match(r"^https?://([^/:]+)", server["url"])
        return match.group(1) if match else server["url"]
    return "On this computer"


def validate_server(name, server):
    """Error string, or "" when the entry is usable. Mirrors the strict shape
    the client enforces — better to refuse here than silently drop there."""
    if not isinstance(name, str) or not NAME_RE.match(name or ""):
        return "Names must be 1-40 letters, digits, '-' or '_' and start alphanumeric."
    if not isinstance(server, dict):
        return "Server entry must be an object."
    has_command = isinstance(server.get("command"), str) and bool(server.get("command"))
    has_url = isinstance(server.get("url"), str) and bool(server.get("url"))
    if has_command == has_url:
        return "Give either a command or a URL, not both."
    if has_command:
        if not server["command"].startswith("/"):
            return "Commands must be absolute paths."
        args = server.get("args") or []
        if not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
            return "Arguments must be a list of strings."
        env_keys = server.get("envKeys") or []
        if not (isinstance(env_keys, list) and all(isinstance(k, str) and KEY_RE.match(k) for k in env_keys)):
            return "Key names must look like environment variables."
    else:
        if not valid_url(server["url"]):
            return "Only https URLs (http only on localhost)."
        header_keys = server.get("headerKeys") or {}
        if not (isinstance(header_keys, dict) and all(
                isinstance(h, str) and h and isinstance(k, str) and KEY_RE.match(k)
                for h, k in header_keys.items())):
            return "Header keys must map header names to key names."
    tools = server.get("tools") or []
    if not (isinstance(tools, list) and tools and all(isinstance(t, str) and t for t in tools)):
        return "Pick at least one tool."
    return ""


def read_config():
    """Returns (data, error). data is the full parsed object (unknown fields
    preserved) or None when missing/invalid; error is a user-facing string."""
    try:
        raw = config_path().read_bytes()
    except OSError:
        return {"mcpServers": {}}, ""
    try:
        data = json.loads(raw)
    except ValueError:
        return None, "The tools configuration file is invalid JSON. Fix or remove " + str(config_path())
    if not isinstance(data, dict):
        return None, "The tools configuration file is not a JSON object."
    if not isinstance(data.get("mcpServers"), dict):
        data = dict(data)
        data["mcpServers"] = {}
    return data, ""


def write_config(data):
    """Atomic, 0600 file inside a 0700 directory. Unknown top-level fields are
    the caller's to preserve — pass the object read_config returned."""
    folder = config_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    target = config_path()
    handle = tempfile.NamedTemporaryFile(mode="wb", delete=False, dir=folder, prefix=".mcp-")
    try:
        os.chmod(handle.name, 0o600)
        with handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False).encode())
        os.replace(handle.name, target)
        os.chmod(target, 0o600)
    except Exception:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def key_id(server_name, key):
    return "mcp-%s-%s" % (server_name, key)


def env_var_name(server_name, key):
    """Namespaced environment variable for one server's key — two servers may
    name the same KEY without ever receiving each other's value."""
    return "GROVE_MCP_" + str(server_name).encode().hex().upper() + "__" + key


def keys_for_servers(data, vault):
    """Resolve every key the configured servers name: vault first, then the
    process environment. Returns {(server, KEY_NAME): value}; never raises."""
    out = {}
    servers = (data or {}).get("mcpServers") or {}
    for name, server in servers.items():
        if not isinstance(server, dict):
            continue
        names = list(server.get("envKeys") or [])
        names += list((server.get("headerKeys") or {}).values())
        for key in names:
            if (name, key) in out or not KEY_RE.match(key or ""):
                continue
            value = ""
            if vault is not None:
                try:
                    record = vault.load(key_id(name, key))
                    value = record.get("token", "")
                except Exception:
                    value = ""
            if not value:
                value = os.environ.get(key, "")
            if value:
                out[(name, key)] = value
    return out


def helper_env(data, vault):
    """The exact environment the helper process runs with: a minimal base plus
    only the keys configured servers name — never the user's full session."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
    }
    if os.environ.get("XDG_CONFIG_HOME"):
        env["XDG_CONFIG_HOME"] = os.environ["XDG_CONFIG_HOME"]
    if os.environ.get("XDG_DATA_HOME"):
        env["XDG_DATA_HOME"] = os.environ["XDG_DATA_HOME"]
    for (server_name, key), value in keys_for_servers(data, vault).items():
        env[env_var_name(server_name, key)] = value
    return env


def cache_key(data, vault):
    """sha256 of the exact config bytes plus which named keys resolve —
    a config or key change is never served from cache."""
    try:
        raw = config_path().read_bytes()
    except OSError:
        raw = b""
    keys = keys_for_servers(data, vault)
    digest = hashlib.sha256(raw)
    for server_name, key in sorted(keys):
        digest.update(b"\x00" + server_name.encode() + b"\x01" + key.encode() + b"\x02")
    return digest.hexdigest()


def images_spec():
    return {"command": str(VENV_PYTHON), "args": [str(IMAGES_SERVER)],
            "tools": ["find_images", "fetch_image"]}


def is_builtin_images(server):
    if not isinstance(server, dict) or not server.get("command"):
        return False
    try:
        command = os.path.realpath(server.get("command", ""))
        args = server.get("args") or []
        script = os.path.realpath(args[0]) if args else ""
        return (command == os.path.realpath(str(VENV_PYTHON))
                and script == os.path.realpath(str(IMAGES_SERVER)) and len(args) == 1)
    except (OSError, IndexError):
        return False


def latex_spec():
    """The built-in PDF creator preset entry."""
    return {
        "command": str(VENV_PYTHON),
        "args": [str(LATEX_SERVER)],
        "tools": ["create_pdf"],
    }


def is_builtin_latex(server):
    """True only when command/args literally are our own interpreter and
    script paths — never anything the server says about itself."""
    if not isinstance(server, dict) or not server.get("command"):
        return False
    try:
        command = os.path.realpath(server.get("command", ""))
        own_python = os.path.realpath(str(VENV_PYTHON))
        args = server.get("args") or []
        script = os.path.realpath(args[0]) if args else ""
        own_script = os.path.realpath(str(LATEX_SERVER))
        return command == own_python and script == own_script and len(args) == 1
    except (OSError, IndexError):
        return False


def local_servers(data):
    """Names of configured servers that are the built-in local latex server."""
    out = set()
    for name, server in ((data or {}).get("mcpServers") or {}).items():
        if is_builtin_latex(server):
            out.add(name)
    return out


PRESETS = {
    "web": {
        "name": "web",
        "server": {"url": "https://mcp.exa.ai/mcp", "tools": ["web_search_exa", "web_fetch_exa"]},
        "title": "Web search",
        "text": "Searches go to Exa. No account needed; free use is rate limited.",
    },
    "latex": {
        "name": "latex",
        "server": latex_spec(),
        "title": "PDF creator",
        "text": "Creates PDFs with LaTeX on this computer. No internet access.",
    },
    "images": {
        "name": "images",
        "server": images_spec(),
        "title": "Image search",
        "text": "Finds pictures on Wikimedia Commons and on any web page. No account needed.",
    },
}


def parse_pasted(text):
    """Parse pasted JSON in the common {"mcpServers":{...}} shape (or a bare
    server map). Returns (entries, error) where entries is a list of dicts:
    {"name", "server", "secrets": {key: value}} — literal env/header values
    become vault-bound secrets and only the key NAME stays in the server."""
    try:
        data = json.loads(text)
    except ValueError:
        return [], "That is not valid JSON."
    if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
        servers = data["mcpServers"]
    elif isinstance(data, dict):
        servers = data
    else:
        return [], "Expected an object with server entries."
    entries = []
    for name, raw in servers.items():
        if not isinstance(raw, dict):
            return [], "Server '%s' is not an object." % name
        server = {}
        secrets_out = {}
        command = raw.get("command")
        url = raw.get("url")
        if isinstance(command, str) and command:
            resolved = command if command.startswith("/") else shutil.which(command)
            if not resolved:
                return [], "Could not find the program '%s' on this computer." % command
            server["command"] = resolved
            if isinstance(raw.get("args"), list):
                server["args"] = [str(a) for a in raw["args"]]
        elif isinstance(url, str) and url:
            server["url"] = url
        else:
            return [], "Server '%s' has neither a command nor a URL." % name
        # literal env values are secrets: keep only the key name in config
        env = raw.get("env") or {}
        if isinstance(env, dict):
            keys = []
            for key, value in env.items():
                if not KEY_RE.match(key or ""):
                    continue
                keys.append(key)
                if isinstance(value, str) and value:
                    secrets_out[key] = value
            if keys:
                server["envKeys"] = keys
        headers = raw.get("headers") or {}
        if isinstance(headers, dict) and "url" in server:
            header_keys = {}
            for header, value in headers.items():
                if not isinstance(header, str) or not isinstance(value, str) or not value:
                    continue
                key = re.sub(r"[^A-Za-z0-9_]", "_", header).upper()
                if not KEY_RE.match(key):
                    continue
                header_keys[header] = key
                secrets_out[key] = value
            if header_keys:
                server["headerKeys"] = header_keys
        # a pasted tools list is honored; empty means everything offered
        if isinstance(raw.get("tools"), list):
            server["tools"] = [str(t) for t in raw["tools"] if isinstance(t, str) and t]
        entries.append({"name": str(name), "server": server, "secrets": secrets_out})
    if not entries:
        return [], "No servers found in that JSON."
    return entries, ""
