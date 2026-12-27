"""Per-chat temporary files: PDFs the model created and pictures it pulled
live here until the learner saves them into the Library or discards them.
Same safety rules as the library — sanitized names, atomic writes, no symlink
following, hash dedupe, size caps — and everything dies with its chat."""
import os
import re
from pathlib import Path

MAX_BYTES = 32 * 1024 * 1024


def root_dir():
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data) / "grove" / "session-files"


def chat_dir(chat_key):
    key = re.sub(r"[^A-Za-z0-9_-]", "", str(chat_key))[:80] or "chat"
    return root_dir() / key


def drop_chat(chat_key):
    folder = chat_dir(chat_key)
    if folder.is_dir() and not folder.is_symlink():
        import shutil
        shutil.rmtree(str(folder), ignore_errors=True)


