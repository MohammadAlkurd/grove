"""The library is real files on disk — no database. Imported files are
copied into ~/Documents/Grove/Library/{PDFs,Images,Text}; PDFs the tutor
creates live directly in ~/Documents/Grove and are listed as "Created".
Copies dedupe by size+sha256 inside their folder, never follow symlinks
and rename atomically so a crash never leaves half a file."""
import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from desktop.mcp_client import documents_dir, sanitize_filename

KINDS = ("PDFs", "Images", "Text")
CHUNK = 1024 * 256


def grove_folder():
    return documents_dir() / "Grove"


def library_root():
    return grove_folder() / "Library"


def folder_for(kind):
    return library_root() / kind


def kind_for_file(name):
    lower = str(name).lower()
    if lower.endswith(".pdf"):
        return "PDFs"
    if lower.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")):
        return "Images"
    return "Text"


def ensure_folders():
    for kind in KINDS:
        folder_for(kind).mkdir(parents=True, exist_ok=True)


def _hash_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _find_duplicate(folder, size, digest, exclude=None):
    try:
        for entry in folder.iterdir():
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
                if exclude is not None and entry == exclude:
                    continue
                if entry.stat().st_size == size and _hash_file(entry) == digest:
                    return entry
            except OSError:
                continue
    except OSError:
        pass
    return None


def _free_name(folder, stem, suffix):
    candidate = folder / (stem + suffix)
    counter = 2
    while candidate.exists() or candidate.is_symlink():
        candidate = folder / ("%s-%d%s" % (stem, counter, suffix))
        counter += 1
    return candidate


def import_bytes(data, name, kind=None):
    """Copy bytes into the library. Returns (path, duplicate_bool)."""
    ensure_folders()
    kind = kind or kind_for_file(name)
    folder = folder_for(kind)
    clean = sanitize_filename(name) or "file"
    stem, dot, suffix = clean.rpartition(".")
    if not dot or len(suffix) > 8:
        stem, suffix = clean, (suffix and "." + suffix) or ""
    else:
        suffix = "." + suffix
    digest = hashlib.sha256(data).hexdigest()
    duplicate = _find_duplicate(folder, len(data), digest)
    if duplicate is not None:
        return duplicate, True
    target = _free_name(folder, stem, suffix)
    fd, temp = tempfile.mkstemp(dir=str(folder), prefix=".import-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, target)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return target, False


def import_file(path, name=None):
    """Copy a file in — the SOURCE's symlink is never followed: we resolve it
    once and copy the bytes of the real file. Streams in chunks so a large
    book never loads fully into memory; the copy is hashed while writing and
    dedupes against same-size files already in the folder."""
    source = Path(path)
    if not source.exists():
        raise OSError("File not found: " + str(path)[:120])
    real = Path(os.path.realpath(str(source)))
    if not real.is_file():
        raise OSError("Not a regular file: " + str(path)[:120])
    ensure_folders()
    kind = kind_for_file(name or source.name)
    folder = folder_for(kind)
    clean = sanitize_filename(name or source.name) or "file"
    stem, dot, suffix = clean.rpartition(".")
    if not dot or len(suffix) > 8:
        stem, suffix = clean, (suffix and "." + suffix) or ""
    else:
        suffix = "." + suffix
    digest = hashlib.sha256()
    size = 0
    fd, temp = tempfile.mkstemp(dir=str(folder), prefix=".import-")
    try:
        with open(real, "rb") as reader, os.fdopen(fd, "wb") as writer:
            while True:
                block = reader.read(CHUNK)
                if not block:
                    break
                digest.update(block)
                writer.write(block)
                size += len(block)
        duplicate = _find_duplicate(folder, size, digest.hexdigest(), exclude=Path(temp))
        if duplicate is not None:
            os.unlink(temp)
            return duplicate, True
        target = _free_name(folder, stem, suffix)
        os.replace(temp, target)
        return target, False
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def list_items():
    """Newest first; each item {name, path, size, mtime, kind} with kind in
    PDFs/Images/Text/Created. Symlinks and non-files are never listed."""
    out = []
    try:
        for kind in KINDS:
            folder = folder_for(kind)
            if not folder.is_dir():
                continue
            for entry in folder.iterdir():
                try:
                    if entry.is_symlink() or not entry.is_file():
                        continue
                    stat = entry.stat()
                    out.append({"name": entry.name, "path": str(entry), "size": stat.st_size,
                                "mtime": stat.st_mtime, "kind": kind})
                except OSError:
                    continue
    except OSError:
        pass
    grove = grove_folder()
    try:
        if grove.is_dir():
            for entry in grove.iterdir():
                try:
                    if entry.is_symlink() or not entry.is_file():
                        continue
                    if not entry.name.lower().endswith(".pdf"):
                        continue
                    stat = entry.stat()
                    out.append({"name": entry.name, "path": str(entry), "size": stat.st_size,
                                "mtime": stat.st_mtime, "kind": "Created"})
                except OSError:
                    continue
    except OSError:
        pass
    out.sort(key=lambda item: -item["mtime"])
    return out


def path_inside(path):
    """Resolve and accept only regular non-symlink files inside the library
    folders or created-PDFs directly in the Grove documents folder."""
    try:
        real = Path(os.path.realpath(str(path)))
    except OSError:
        return None
    root = library_root()
    grove = grove_folder()
    ok = False
    try:
        real.relative_to(root)
        ok = True
    except ValueError:
        try:
            real.relative_to(grove)
            # created PDFs live directly in the grove folder, not in subfolders
            ok = real.parent == grove and real.suffix.lower() == ".pdf"
        except ValueError:
            ok = False
    if not ok:
        return None
    try:
        if Path(path).is_symlink():
            return None
        if not real.is_file():
            return None
    except OSError:
        return None
    return real
