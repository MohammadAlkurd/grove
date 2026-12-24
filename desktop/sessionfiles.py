"""Per-chat temporary files: PDFs the model created and pictures it pulled
live here until the learner saves them into the Library or discards them.
Same safety rules as the library — sanitized names, atomic writes, no symlink
following, hash dedupe, size caps — and everything dies with its chat."""
import hashlib
import os
import re
import tempfile
from pathlib import Path

MAX_BYTES = 32 * 1024 * 1024


def root_dir():
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data) / "grove" / "session-files"


def chat_dir(chat_key):
    key = re.sub(r"[^A-Za-z0-9_-]", "", str(chat_key))[:80] or "chat"
    return root_dir() / key


def _safe_name(name):
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", str(name or "file")).strip(". ")[:100]
    return base or "file"


def store_bytes(chat_key, data, name):
    """Write bytes into the chat's temporary area atomically; identical content
    dedupes onto the same name. Returns the path, or raises OSError/ValueError."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("nothing to store")
    if len(data) > MAX_BYTES:
        raise ValueError("file is too large")
    folder = chat_dir(chat_key)
    folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink():
        raise OSError("refusing a symlinked session directory")
    base = _safe_name(name)
    stem, dot, ext = base.rpartition(".")
    digest = hashlib.sha256(bytes(data)).hexdigest()[:12]
    if not dot:
        stem, ext = base, ""
    candidate = stem[:80] + "-" + digest + (("." + ext) if ext else "")
    target = folder / candidate
    if target.exists() and not target.is_symlink():
        return target  # hash dedupe: same content, same file
    fd, tmp = tempfile.mkstemp(dir=str(folder), prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(bytes(data))
        if target.exists() or target.is_symlink():
            os.unlink(tmp)
            if target.is_symlink():
                raise OSError("refusing to replace a symlink")
            return target
        os.replace(tmp, str(target))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def store_file(chat_key, source, name=None):
    """Move an existing file into the temporary area (the original is gone:
    tool output dirs are not a storage location). Returns the new path."""
    source = Path(source)
    data = source.read_bytes()
    stored = store_bytes(chat_key, data, name or source.name)
    try:
        source.unlink()
    except OSError:
        pass
    return stored


def drop_chat(chat_key):
    folder = chat_dir(chat_key)
    if folder.is_dir() and not folder.is_symlink():
        import shutil
        shutil.rmtree(str(folder), ignore_errors=True)


def cleanup_orphans(valid_keys):
    """Startup sweep: session dirs whose chat no longer exists are deleted."""
    root = root_dir()
    if not root.is_dir():
        return
    valid = {re.sub(r"[^A-Za-z0-9_-]", "", str(k))[:80] or "chat" for k in valid_keys}
    for entry in root.iterdir():
        if entry.name not in valid and entry.is_dir():
            import shutil
            shutil.rmtree(str(entry), ignore_errors=True)
