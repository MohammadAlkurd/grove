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
import json
import os
import re
import sys
from contextlib import AsyncExitStack
from pathlib import Path

DISCOVERY_TIMEOUT = 12
CALL_TIMEOUT = 25
MAX_RESULT = 16000
MAX_SCHEMA = 4000
MAX_ERROR_DETAIL = 1500
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_FILES_PER_CALL = 2


def config_path():
    root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "grove" / "mcp.json"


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


def valid_url(url):
    if not isinstance(url, str) or not url:
        return False
    match = re.match(r"^(https?)://([^/:]+)(?::\d+)?(/|$)", url)
    if not match:
        return False
    scheme, host = match.group(1), match.group(2).lower().strip("[]")
    if scheme == "https":
        return True
    return host in ("127.0.0.1", "localhost", "::1")


def load_config():
    try:
        raw = config_path().read_bytes()
    except OSError:
        return {}, b""
    try:
        data = json.loads(raw)
    except ValueError:
        return {}, raw
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers"), dict):
        return {}, raw
    servers = {}
    for name, server in data["mcpServers"].items():
        # strict shape: dotted server names would collide with the server.tool
        # namespace, and malformed lists must never become substring allowlists
        if not isinstance(name, str) or not name or "." in name:
            continue
        if not isinstance(server, dict):
            continue
        has_command = isinstance(server.get("command"), str) and bool(server.get("command"))
        has_url = isinstance(server.get("url"), str) and bool(server.get("url"))
        if has_command == has_url:
            continue  # exactly one transport: both or neither is rejected
        tools = server.get("tools") or []
        if not (isinstance(tools, list) and all(isinstance(t, str) and t for t in tools)) or not tools:
            continue
        if has_command:
            args, env_keys = server.get("args") or [], server.get("envKeys") or []
            if not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
                continue
            if not (isinstance(env_keys, list) and all(isinstance(k, str) for k in env_keys)):
                continue
        if has_url:
            if not valid_url(server["url"]):
                continue
            header_keys = server.get("headerKeys") or {}
            if not (isinstance(header_keys, dict) and all(
                    isinstance(h, str) and isinstance(k, str) and h and k for h, k in header_keys.items())):
                continue
        servers[name] = server
    return servers, raw


def env_var_name(server_name, key):
    """Namespaced per-server variable the helper receives secrets through —
    two servers naming the same KEY never receive each other's value."""
    return "GROVE_MCP_" + str(server_name).encode().hex().upper() + "__" + key


def secret_value(server_name, key):
    """This server's own secret: the namespaced variable first, then a plain
    exported one (same value for everyone by definition)."""
    return os.environ.get(env_var_name(server_name, key)) or os.environ.get(key, "")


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


def normalize_schema(schema):
    """Collapse anyOf/oneOf of exactly [X, {"type":"null"}] (nullable marker) to
    X, recursively. Anything else unsupported is left as-is and later omitted."""
    if not isinstance(schema, dict):
        return schema
    out = dict(schema)
    for union in ("anyOf", "oneOf"):
        variants = out.get(union)
        if isinstance(variants, list) and len(variants) == 2:
            nulls = [v for v in variants if isinstance(v, dict) and v.get("type") == "null" and len(v) == 1]
            others = [v for v in variants if v not in nulls]
            if len(nulls) == 1 and len(others) == 1 and isinstance(others[0], dict):
                collapsed = dict(others[0])
                for key, value in out.items():
                    if key != union and key not in collapsed:
                        collapsed[key] = value
                return normalize_schema(collapsed)
    for key, value in out.items():
        if key == "properties" and isinstance(value, dict):
            out[key] = {k: normalize_schema(v) for k, v in value.items()}
        elif key == "items":
            out[key] = normalize_schema(value)
    return out


def _supported_shape(schema, depth=0):
    """Mirror of the app's supported schema subset, for --inspect reporting."""
    if depth > 4 or not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    if kind not in {"string", "integer", "number", "boolean", "null", "array", "object"}:
        return False
    allowed = {"type", "description", "properties", "required", "items", "enum",
               "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum",
               "additionalProperties"}
    if not set(schema.keys()) <= allowed:
        return False
    if kind == "object":
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            return False
        return all(_supported_shape(sub, depth + 1) for sub in properties.values())
    if kind == "array":
        items = schema.get("items")
        return items is None or _supported_shape(items, depth + 1)
    return True


def _strip_meta(schema):
    """Mirror of the app's meta stripping ($schema/title/default) so inspect
    reports the same support verdict as the flow."""
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key in ("$schema", "title", "default"):
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {k: _strip_meta(v) for k, v in value.items()}
        elif key == "items":
            out[key] = _strip_meta(value)
        else:
            out[key] = value
    return out


def inspect_supported(schema):
    return _supported_shape(_strip_meta(normalize_schema(schema)))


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
    info = shutil_which("pdfinfo")
    if not info:
        return None
    try:
        import subprocess
        result = subprocess.run([info, str(path)], capture_output=True, text=True, timeout=5)
        match = re.search(r"^Pages:\s+(\d+)", result.stdout, re.MULTILINE)
        if match:
            return int(match.group(1))
    except Exception:
        pass
    return None


def shutil_which(binary):
    for folder in os.environ.get("PATH", "/usr/bin:/bin").split(":"):
        candidate = Path(folder) / binary
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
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
        name = arguments.get("title") or getattr(resource, "name", "") or "document"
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
    command = server.get("command", "")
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
    (tools, sessions); unreachable or invalid servers are simply absent."""
    tools_out = []
    sessions = {}
    for name, server in config.items():
        try:
            session = await connect_server(name, server, stack)
            async with asyncio.timeout(DISCOVERY_TIMEOUT):
                listing = await session.list_tools()
            sessions[name] = session
            for tool in listing.tools:
                if tool.name not in (server.get("tools") or []):
                    continue  # configured allowlist only, exact names
                schema = normalize_schema(tool.inputSchema if isinstance(tool.inputSchema, dict) else {})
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
        except Exception:
            continue
    return tools_out, sessions


async def run():
    config, raw_config = load_config()
    secrets = secrets_of(config)
    try:
        from mcp import ClientSession, StdioServerParameters  # noqa: F401
    except ImportError:
        emit({"tools": [], "error": "MCP support is not installed."})
        return
    async with AsyncExitStack() as stack:
        tools_out, sessions = await discover(config, raw_config, secrets, stack)
        emit({"tools": tools_out})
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
        except asyncio.TimeoutError:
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
    if not isinstance(name, str) or not name or "." in name:
        emit({"error": "Server names must be nonempty and contain no dots."})
        return
    secrets = []
    for key in server.get("envKeys") or []:
        value = secret_value(name, key)
        if value:
            secrets.append(value)
    for key in (server.get("headerKeys") or {}).values():
        value = secret_value(name, key)
        if value:
            secrets.append(value)
    has_command = isinstance(server.get("command"), str) and bool(server.get("command"))
    has_url = isinstance(server.get("url"), str) and bool(server.get("url"))
    if has_command == has_url:
        emit({"error": "Give either a command or a URL, not both."})
        return
    if has_url and not valid_url(server["url"]):
        emit({"error": "Only https URLs (http only on localhost)."})
        return
    try:
        from mcp import ClientSession  # noqa: F401
    except ImportError:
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
                tools.append({"name": tool.name, "description": description,
                              "supported": inspect_supported(schema)})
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
