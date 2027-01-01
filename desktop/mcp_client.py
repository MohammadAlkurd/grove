"""Standalone MCP helper — one process per discovery-or-call phase.

Launched only for MCP-opted-in turns, never at ordinary startup. Protocol:
  stdout line 1: {"tools":[{"name","description","input_schema","binding"}]}
  stdin:  one JSON line {"tool":"server.tool","binding":"...","arguments":{...}} or bare EOF
  stdout line 2: {"text","files":[...]} or {"error":safe[,"detail":...]}   (call phase)

  --inspect: stdin is ONE candidate server entry {"name":..., server fields...};
  returns {"tools":[{name,description,supported}]} unfiltered or {"error":safe}.
  It never touches the config file.

Config ~/.config/grove/mcp.json (respects XDG_CONFIG_HOME):
  stdio:  {"mcpServers":{"web":{"command":"/abs/exe","args":[],"tools":["search"],"envKeys":["KEY"]}}}
  hosted: {"mcpServers":{"exa":{"url":"https://...","tools":["search"],"headerKeys":{"x-api-key":"EXA_API_KEY"}}}}
Trusted stdio commands must be absolute; hosted URLs must be https (http only
for localhost). Secrets reach this process only through its own environment —
never the config file, argv or output — and are redacted from everything back.
PDF blobs are written to the user's documents folder here, inside the helper,
so no path ever crosses the model boundary in either direction.
"""
import asyncio
import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from urllib.parse import unquote, urlsplit

try:
    from desktop import mcp_config
except ImportError:  # run as a script from desktop/
    import mcp_config

DISCOVERY_TIMEOUT = 12
CALL_TIMEOUT = 25
MAX_RESULT = 16000
MAX_SCHEMA = 4000
MAX_ERROR_DETAIL = 2000
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_FILES_PER_CALL = 2


def documents_dir():
    """XDG documents dir when declared, else ~/Documents."""
    try:
        dirs = Path.home() / ".config" / "user-dirs.dirs"
        for line in dirs.read_text().splitlines():
            if line.startswith("XDG_DOCUMENTS_DIR="):
                value = line.split("=", 1)[1].strip().strip('"')
                value = value.replace("$HOME", str(Path.home()))
                if value and os.path.isdir(value):
                    return Path(value)
    except OSError:
        pass
    return Path.home() / "Documents"


def load_config():
    """Valid configured servers only, plus the exact config bytes."""
    try:
        raw = mcp_config.config_path().read_bytes()
    except OSError:
        return {}, b""
    data, _error = mcp_config.read_config()
    servers = (data or {}).get("mcpServers") or {}
    return {n: s for n, s in servers.items() if not mcp_config.validate_server(n, s)}, raw


def secret_value(server_name, key):
    """This server's own secret: the namespaced variable first, then a plain
    exported one (same value for everyone by definition)."""
    return os.environ.get(mcp_config.env_var_name(server_name, key)) or os.environ.get(key, "")


def secrets_of(config):
    out = []
    for server_name, server in config.items():
        for key in server.get("envKeys") or []:
            value = secret_value(server_name, key)
            if value:
                out.append(value)
        for key in (server.get("headerKeys") or {}).values():
            value = secret_value(server_name, key)
            if value:
                out.append(value)
    return out


def redact(text, secrets):
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, "[redacted]")
    return text


def redact_data(value, secrets):
    """Recursive redaction BEFORE any JSON escaping: a secret containing quotes
    or backslashes would otherwise survive inside escaped structured output."""
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, list):
        return [redact_data(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: redact_data(item, secrets) for key, item in value.items()}
    return value


def contains_secret(text, secrets):
    return any(secret and secret in text for secret in secrets)


def safe_error(text, secrets):
    text = redact(str(text), secrets)
    low = text.lower()
    if "connection" in low or "refused" in low:
        return "Could not reach the MCP server."
    if "timed out" in low or "timeout" in low:
        return "The MCP server did not respond in time."
    if "no such file" in low or "not found" in low:
        return "The MCP server command is missing."
    return "The MCP server request failed."


def child_env(server_name, server):
    # minimal environment built from scratch: never the helper's own environ,
    # which carries the user's full session including unrelated credentials;
    # the stdio child still receives the plain KEY, resolved for THIS server
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "")}
    for key in server.get("envKeys") or []:
        value = secret_value(server_name, key)
        if value:
            env[key] = value
    return env


def server_headers(server_name, server):
    headers = {}
    for header, key in (server.get("headerKeys") or {}).items():
        value = secret_value(server_name, key)
        if value:
            headers[header] = value
    return headers


def emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def tool_binding(raw_config, spec):
    return hashlib.sha256(
        raw_config + json.dumps(spec, sort_keys=True).encode()).hexdigest()


# ---- PDF file extraction ----------------------------------------------------
def sanitize_filename(name):
    # printable Unicode stays (an Arabic title must not become "document");
    # control and bidi-format characters go, plus path-hostile punctuation
    import unicodedata
    out = []
    for char in str(name or ""):
        if unicodedata.category(char) in ("Cc", "Cf"):
            continue
        if char in "/\\|?%*:<>\"":
            continue
        out.append(char)
    name = "".join(out).strip().strip(".").strip()
    name = re.sub(r"\s+", " ", name)
    encoded = name.encode("utf-8")[:200]  # byte cap, never split mid-character
    while True:
        try:
            return encoded.decode("utf-8").strip()
        except UnicodeDecodeError:
            encoded = encoded[:-1]


def write_pdf(blob, base_name, folder):
    base = sanitize_filename(base_name) or "document"
    if base.lower().endswith(".pdf"):
        base = base[:-4]
    try:
        folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    except OSError:
        return None
    for attempt in range(1, 100):
        suffix = "" if attempt == 1 else "-%d" % attempt
        target = folder / (base + suffix + ".pdf")
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        except FileExistsError:
            continue
        except OSError:
            return None
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(blob)
        except OSError:
            try:
                target.unlink()
            except OSError:
                pass
            return None
        return target
    return None


def pdf_pages(path):
    info = shutil.which("pdfinfo")
    if not info:
        return None
    try:
        result = subprocess.run([info, str(path)], capture_output=True, text=True, timeout=5)
        match = re.search(r"^Pages:\s+(\d+)", result.stdout, re.MULTILINE)
        if match:
            return int(match.group(1))
    except Exception:
        pass
    return None


def extract_files(result, arguments, secrets):
    """Write application/pdf resource blobs to the documents folder. Returns
    (files, leftover_text_parts). Anything opaque or oversized is ignored."""
    files = []
    texts = []
    folder = documents_dir() / "Grove"
    for block in getattr(result, "content", []) or []:
        if getattr(block, "type", "") == "text":
            texts.append(block.text)
            continue
        if getattr(block, "type", "") != "resource":
            continue
        resource = getattr(block, "resource", None)
        if resource is None or getattr(resource, "mimeType", "") != "application/pdf":
            continue
        blob64 = getattr(resource, "blob", "") or ""
        try:
            blob = base64.b64decode(blob64)
        except Exception:
            continue
        if not blob.startswith(b"%PDF-") or len(blob) > MAX_PDF_BYTES:
            continue
        if len(files) >= MAX_FILES_PER_CALL:
            continue
        name = redact(str(arguments.get("title") or "") or unquote(Path(urlsplit(str(resource.uri)).path).stem),
                      secrets) or "document"
        target = write_pdf(blob, name, folder)
        if target is None:
            continue
        files.append({"name": target.name, "path": str(target),
                      "pages": pdf_pages(target), "size": len(blob)})
    return files, texts


IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp", "image/gif")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES_PER_CALL = 4


def extract_images(result, secrets):
    """Image content blocks from ANY server: png/jpeg/webp/gif up to 8 MB,
    at most 4 per call. Metadata passes through redacted; a source link only
    survives when it is http(s)."""
    images = []
    for block in getattr(result, "content", []) or []:
        if len(images) >= MAX_IMAGES_PER_CALL:
            break
        if getattr(block, "type", "") != "image":
            continue
        mime = getattr(block, "mimeType", "") or ""
        if mime not in IMAGE_MIMES:
            continue
        try:
            data = base64.b64decode(getattr(block, "data", "") or "")
        except Exception:
            continue
        if not data or len(data) > MAX_IMAGE_BYTES:
            continue
        meta = getattr(block, "meta", None) or getattr(block, "_meta", None) or {}
        if not isinstance(meta, dict):
            meta = {}
        out = {"data": base64.b64encode(data).decode(), "mime": mime}
        for key in ("title", "description"):
            value = meta.get(key)
            if isinstance(value, str) and value.strip():
                out[key] = redact(value, secrets)[:300]
        credit = meta.get("credit")
        if isinstance(credit, dict):
            clean_credit = {}
            for key in ("author", "license"):
                value = credit.get(key)
                if isinstance(value, str) and value.strip():
                    clean_credit[key] = redact(value, secrets)[:160]
            if clean_credit:
                out["credit"] = clean_credit
        source = meta.get("source")
        if isinstance(source, str) and source.startswith(("http://", "https://")):
            out["source"] = source[:500]
        images.append(out)
    return images


async def connect_server(name, server, stack):
    """Connect one server inside this task's exit stack. Returns a session or
    raises; the caller decides what failure means."""
    from mcp import ClientSession
    if server.get("url"):
        from mcp.client.streamable_http import streamablehttp_client
        headers = server_headers(name, server)
        async with asyncio.timeout(DISCOVERY_TIMEOUT):
            read, write, _ = await stack.enter_async_context(
                streamablehttp_client(server["url"], headers=headers or None))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
        return session
    command = shutil.which(server.get("command") or "") or server.get("command", "")
    if not command.startswith("/"):
        raise ValueError("not an absolute command")
    from mcp import StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(
        command=command, args=list(server.get("args") or []),
        env=child_env(name, server))
    async with asyncio.timeout(DISCOVERY_TIMEOUT):
        read, write = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
    return session


async def discover(config, raw_config, secrets, stack):
    """Connect every configured server and collect allowlisted tools. Returns
    (tools, sessions, failed), where failed maps server name to a safe error."""
    tools_out = []
    sessions = {}
    failed = {}
    for name, server in config.items():
        try:
            session = await connect_server(name, server, stack)
            async with asyncio.timeout(DISCOVERY_TIMEOUT):
                listing = await session.list_tools()
            sessions[name] = session
            allowed = list(server.get("tools") or [])
            if "create_pdf" in allowed and mcp_config.is_builtin_latex(server):
                allowed.append("edit_pdf")  # configs saved before edit_pdf existed list only create_pdf
            for tool in listing.tools:
                if tool.name not in allowed:
                    continue  # configured allowlist only, exact names
                schema = tool.inputSchema if isinstance(tool.inputSchema, dict) else {}
                description = (tool.description or "")[:600]
                # discovery metadata is untrusted server output: a tool that
                # leaks a configured secret never becomes visible at all
                if contains_secret(json.dumps(schema) + description, secrets):
                    continue
                encoded = json.dumps(schema)
                if len(encoded) > MAX_SCHEMA:
                    continue  # oversize schemas skipped individually, never truncated
                spec = {"name": name + "." + tool.name, "description": description,
                        "input_schema": schema}
                spec["binding"] = tool_binding(raw_config, dict(spec))
                tools_out.append(spec)
            if not any(t["name"].startswith(name + ".") for t in tools_out):
                failed[name] = "none of its allowed tools are usable"
        except Exception as error:
            failed[name] = safe_error(f"{type(error).__name__}: {error}", secrets)
    return tools_out, sessions, failed


async def run():
    config, raw_config = load_config()
    secrets = secrets_of(config)
    if importlib.util.find_spec("mcp") is None:
        emit({"tools": [], "error": "MCP support is not installed."})
        return
    async with AsyncExitStack() as stack:
        tools_out, sessions, failed = await discover(config, raw_config, secrets, stack)
        emit({"tools": tools_out, "failed": failed})
        line = sys.stdin.readline().strip()
        if not line:
            return  # EOF: discovery-only phase, sessions close with the stack
        try:
            call = json.loads(line)
            full = call.get("tool", "")
            binding = call.get("binding", "")
            server_name, _, tool_name = full.partition(".")
            session = sessions.get(server_name)
            if not tool_name or session is None:
                emit({"error": "Unknown or unavailable tool."})
                return
            # fail closed: the approval is valid only for the exact tool spec
            # discovered under the exact config bytes this process loaded
            fresh = next((t for t in tools_out if t["name"] == full), None)
            if fresh is None or not binding or binding != fresh["binding"]:
                emit({"error": "The tool or its configuration changed since approval."})
                return
            arguments = call.get("arguments")
            if not isinstance(arguments, dict):
                arguments = {}
            async with asyncio.timeout(CALL_TIMEOUT):
                result = await session.call_tool(tool_name, arguments)
            if getattr(result, "isError", False):
                detail = ""
                for block in getattr(result, "content", []) or []:
                    if getattr(block, "type", "") == "text":
                        detail += block.text
                # tool failures are the tool's own message — redacted, bounded —
                # because fixing the cause is the whole point of retrying
                clean = redact(detail or "tool reported an error", secrets)[:MAX_ERROR_DETAIL]
                emit({"error": "The tool reported an error.", "detail": clean})
                return
            files, texts = extract_files(result, arguments, secrets)
            parts = []
            structured = getattr(result, "structuredContent", None)
            if structured:
                parts.append(json.dumps(redact_data(structured, secrets), ensure_ascii=False))
            parts.extend(texts)
            # binary/image blocks are ignored entirely; PDFs became files above
            text = redact("\n".join(part for part in parts if part), secrets)[:MAX_RESULT]
            payload = {"text": text}
            if files:
                payload["files"] = files
            images = extract_images(result, secrets)
            if images:
                payload["images"] = images
            emit(payload)
        except TimeoutError:
            emit({"error": "The MCP server did not respond in time."})
        except Exception as error:
            emit({"error": safe_error(error, secrets)})


async def inspect_one():
    """--inspect: one candidate server entry on stdin, unfiltered tool listing.
    Never reads or writes the config file."""
    try:
        entry = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        emit({"error": "Invalid server definition."})
        return
    name = entry.get("name")
    server = {key: value for key, value in entry.items() if key != "name"}
    secrets = secrets_of({name: server})
    problem = mcp_config.validate_server(name, dict(server, tools=["any"]))
    if problem:
        emit({"error": problem})
        return
    if importlib.util.find_spec("mcp") is None:
        emit({"error": "MCP support is not installed."})
        return
    try:
        async with AsyncExitStack() as stack:
            session = await connect_server(name, server, stack)
            async with asyncio.timeout(DISCOVERY_TIMEOUT):
                listing = await session.list_tools()
            tools = []
            for tool in listing.tools:
                schema = tool.inputSchema if isinstance(tool.inputSchema, dict) else {}
                description = (tool.description or "")[:600]
                if contains_secret(json.dumps(schema) + description, secrets):
                    continue
                tools.append({"name": tool.name, "description": description})
            emit({"tools": tools})
    except Exception as error:
        emit({"error": safe_error(error, secrets)})


def main():
    try:
        if "--inspect" in sys.argv[1:]:
            asyncio.run(inspect_one())
        else:
            asyncio.run(run())
    except Exception as error:
        try:
            emit({"error": safe_error(error, secrets_of(load_config()[0]))})
        except Exception:
            pass


if __name__ == "__main__":
    main()
