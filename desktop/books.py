"""Local textbook helpers for Grove: PDFs and plain text/Markdown files.

Everything here is local-only: files are opened on the user's machine, text is
extracted in bounded chunks and file paths never appear in model prompts,
history or the memory graph. PDF pages are physical (1-based); text files are
split into virtual pages of about 3000 characters. Printed labels are exposed
separately so the learner can reconcile them with the book's own numbering.
"""
import base64
import re
from pathlib import Path

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QSize
from PySide6.QtPdf import QPdfDocument, QPdfBookmarkModel

MAX_TEXT = 3500
MAX_EDGE = 1200
OUTLINE_LIMIT = 30


class BookError(Exception):
    pass


def _clean(text):
    text = re.sub(r"[ \t]+", " ", (text or "").replace("\r", "\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


TEXT_SUFFIXES = {".txt", ".md"}
TEXT_TARGET = 3000
TEXT_HARD_MAX = 4000
TEXT_SIZE_CAP = 5 * 1024 * 1024

_chunk_cache = {}



def _chunk(text, target=TEXT_TARGET, hard=TEXT_HARD_MAX):
    """Split plain text/Markdown into virtual pages cut at the whitespace
    character nearest to `target` (either side), never beyond `hard`. A page
    may end mid-sentence; when no whitespace exists at all, cut hard at the
    target offset. Returns (start_offset, page_text) pairs."""
    if not text:
        return [(0, "")]
    pages = []
    pos = 0
    n = len(text)
    while pos < n:
        remaining = n - pos
        if remaining <= hard:
            pages.append((pos, text[pos:].strip()))
            break
        limit = min(remaining, hard)
        window = text[pos:pos + limit]
        target_idx = min(target, len(window) - 1)
        best = None
        for distance in range(0, len(window)):
            for candidate in (target_idx - distance, target_idx + distance):
                if 0 < candidate < len(window) and window[candidate] in " \t\n\r":
                    best = candidate
                    break
            if best is not None:
                break
        cut = best if best is not None else (target_idx or target)
        if cut <= 0:
            cut = min(target, remaining)
        pages.append((pos, text[pos:pos + cut].strip()))
        pos += cut
        while pos < n and text[pos] in " \t\n\r":
            pos += 1
    return pages or [(0, "")]


def chunk_text(text, target=TEXT_TARGET, hard=TEXT_HARD_MAX):
    """Page texts only; see _chunk for the cutting rules."""
    return [page for _start, page in _chunk(text, target, hard)]


def _text_pages(path):
    """Cached chunking keyed by (path, size, mtime): unchanged() invalidates it."""
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        raise BookError("The selected file is not available.")
    if stat.st_size > TEXT_SIZE_CAP:
        raise BookError("Text files larger than 5 MB cannot be used here.")
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key in _chunk_cache:
        return _chunk_cache[key]
    text = path.read_text(encoding="utf-8", errors="replace")
    chunks = _chunk(text)
    pages = [page for _start, page in chunks]
    outline = []
    if path.suffix.lower() == ".md":
        entries = []
        in_fence = False
        linepos = 0
        for line in text.split("\n"):
            if re.match(r"^\s*(`{3,}|~{3,})", line):
                in_fence = not in_fence
            elif not in_fence:
                m = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
                if m:
                    entries.append((linepos, len(m.group(1)), m.group(2)[:120]))
            linepos += len(line) + 1
        for offset, depth, title in entries[:OUTLINE_LIMIT]:
            page = 1
            for idx, (start, _page) in enumerate(chunks):
                if start <= offset:
                    page = idx + 1
                else:
                    break
            outline.append({"title": title, "page": page, "depth": depth})
    if len(_chunk_cache) > 12:
        _chunk_cache.clear()
    _chunk_cache[key] = (pages, outline)
    return _chunk_cache[key]


def _is_text_book(path):
    return Path(path).suffix.lower() in TEXT_SUFFIXES


def _load(path):
    path = Path(path)
    if not path.is_file():
        raise BookError("The selected file is not available.")
    if path.suffix.lower() != ".pdf":
        raise BookError("Only PDF textbooks can be used here.")
    document = QPdfDocument()
    document.load(str(path))  # returns an error enum; status() is authoritative
    if document.status() != QPdfDocument.Status.Ready or document.pageCount() < 1:
        document.close()
        raise BookError("This PDF could not be read. It may be invalid or locked.")
    return document


def stat_of(path):
    try:
        info = Path(path).stat()
        return {"mtime_ns": info.st_mtime_ns, "size": info.st_size}
    except OSError:
        raise BookError("The selected file is not available.")


def unchanged(path, snapshot):
    try:
        now = stat_of(path)
    except BookError:
        return False
    return bool(snapshot) and now["mtime_ns"] == snapshot.get("mtime_ns") and now["size"] == snapshot.get("size")


def outline_of(document):
    """Bounded outline: up to OUTLINE_LIMIT titles with 1-based physical pages."""
    model = QPdfBookmarkModel()
    model.setDocument(document)
    out = []
    root = model.index(0, 0).parent()  # invalid root index

    def walk(parent, depth, budget):
        rows = model.rowCount(parent)
        for row in range(rows):
            if len(out) >= budget:
                return
            index = model.index(row, 0, parent)
            if not index.isValid():
                continue
            title = str(model.data(index, QPdfBookmarkModel.Role.Title) or "").strip()
            page = model.data(index, QPdfBookmarkModel.Role.Page)
            if title and isinstance(page, int) and page >= 0 and depth < 6:
                out.append({"title": title[:120], "page": page + 1})
            if len(out) < budget and depth < 6:
                walk(index, depth + 1, budget)

    walk(root, 0, OUTLINE_LIMIT)
    return out


def headings_fallback(document):
    """No outline: scan bounded first pages for short heading-like first lines."""
    out = []
    for page in range(min(12, document.pageCount())):
        if len(out) >= OUTLINE_LIMIT:
            break
        text = _clean(document.getAllText(page).text())
        for line in text.split("\n")[:6]:
            line = line.strip()
            if 4 <= len(line) <= 90 and not line.endswith((".", ",", ";")):
                if sum(c.isalpha() for c in line) >= 3 and len(line.split()) <= 12:
                    out.append({"title": line[:120], "page": page + 1})
                    break
    return out


def load_info(path):
    """Title/count/outline for the link dialog. Raises BookError on failure."""
    if _is_text_book(path):
        pages, outline = _text_pages(path)
        title = Path(path).stem[:120]
        count = len(pages)
        labels = [str(p) for p in range(1, min(3, count) + 1)]
        return {"title": title, "count": count, "outline": outline,
                "firstLabels": labels, "stat": stat_of(path), "kind": "text"}
    document = _load(path)
    try:
        count = document.pageCount()
        meta = str(document.metaData(QPdfDocument.MetaDataField.Title) or "").strip()
        # some producers embed the absolute file path as the title — never let
        # a path leak through metadata; fall back to the plain stem
        if meta.startswith("/") or meta == str(path) or meta == str(Path(path).resolve()):
            meta = ""
        title = meta[:120] if meta else Path(path).stem[:120]
        outline = outline_of(document) or headings_fallback(document)
        labels = []
        for page in range(min(3, count)):
            label = str(document.pageLabel(page) or "").strip()
            labels.append(label)
        return {"title": title, "count": count, "outline": outline,
                "firstLabels": labels, "stat": stat_of(path)}
    finally:
        document.close()


_render_cache = {}


def page_aspects(path):
    """Per-page width/height ratios for a PDF, for continuous-scroll layout."""
    if _is_text_book(path):
        raise BookError("Text notes have no fixed pages.")
    document = _load(path)
    try:
        count = document.pageCount()
        aspects = []
        for index in range(count):
            size = document.pagePointSize(index)
            width = max(1.0, size.width())
            aspects.append(round(width / max(1.0, size.height()), 4))
        return {"count": count, "aspects": aspects}
    finally:
        document.close()


def _render_opaque(document, index, target):
    """Render one page onto an opaque white image: QPdfDocument renders with a
    transparent background, which composites black in thumbnails and model
    inputs even though pages are meant to be white paper."""
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtCore import Qt
    image = document.render(index, target)
    if image.isNull():
        return image
    flat = QImage(target, QImage.Format_RGB32)
    flat.fill(Qt.white)
    painter = QPainter(flat)
    painter.drawImage(0, 0, image)
    painter.end()
    return flat


def render_page_png(path, page, width):
    """One physical page rendered so its width is `width` px, capped for memory.
    Cached per file state + geometry; raises BookError like read_page."""
    width = max(120, min(2000, int(width)))
    try:
        snapshot = stat_of(path)
    except BookError:
        raise
    key = (str(path), snapshot["mtime_ns"], snapshot["size"], page, width)
    if key in _render_cache:
        return _render_cache[key]
    document = _load(path)
    try:
        count = document.pageCount()
        if isinstance(page, bool) or not isinstance(page, int) or page < 1 or page > count:
            raise BookError("That page is outside this book.")
        size = document.pagePointSize(page - 1)
        scale = width / max(1.0, size.width())
        target = QSize(max(1, int(size.width() * scale)), max(1, int(size.height() * scale)))
        image = _render_opaque(document, page - 1, target)
        if image.isNull():
            raise BookError("The page could not be rendered.")
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.WriteOnly)
        png = ""
        if image.save(buffer, "PNG"):
            png = base64.b64encode(bytes(data)).decode("ascii")
        buffer.close()
        if not png:
            raise BookError("The page could not be rendered.")
        if len(_render_cache) > 60:
            _render_cache.clear()
        _render_cache[key] = png
        return png
    finally:
        document.close()


def parse_pages(value):
    """12, "12", "12-14", "12,13,14" or [12, 13] as ordered unique page numbers; [] if malformed."""
    parts = value if isinstance(value, list) else str(value).split(",") if isinstance(value, str) else [value]
    pages = []
    for part in parts:
        if isinstance(part, float) and part.is_integer():
            part = int(part)
        match = re.fullmatch(r"\s*(\d{1,6})\s*(?:[-–]\s*(\d{1,6})\s*)?", str(part))
        if isinstance(part, bool) or not match:
            return []
        first, last = int(match[1]), int(match[2] or match[1])
        if last < first:
            return []
        pages.extend(range(first, min(last, first + 19) + 1))
    return list(dict.fromkeys(pages))


def read_page(path, page, visual=False):
    """One physical 1-based page: capped plain text, printed label, optional PNG.
    Raises BookError for out-of-range or unreadable input."""
    if _is_text_book(path):
        pages, _outline = _text_pages(path)
        count = len(pages)
        if isinstance(page, bool) or not isinstance(page, int) or page < 1 or page > count:
            raise BookError("That page is outside this book.")
        return {"page": page, "label": str(page), "text": pages[page - 1],
                "count": count}
    document = _load(path)
    try:
        count = document.pageCount()
        if isinstance(page, bool) or not isinstance(page, int) or page < 1 or page > count:
            raise BookError("That page is outside this book.")
        text = _clean(document.getAllText(page - 1).text())[:MAX_TEXT]
        label = str(document.pageLabel(page - 1) or "").strip() or str(page)
        result = {"page": page, "label": label, "text": text, "count": count}
        if visual:
            size = document.pagePointSize(page - 1)
            scale = MAX_EDGE / max(1.0, max(size.width(), size.height()))
            target = QSize(max(1, int(size.width() * scale)), max(1, int(size.height() * scale)))
            image = _render_opaque(document, page - 1, target)
            if not image.isNull():
                data = QByteArray()
                buffer = QBuffer(data)
                buffer.open(QIODevice.WriteOnly)
                if image.save(buffer, "PNG"):
                    result["png"] = base64.b64encode(bytes(data)).decode("ascii")
                buffer.close()
        return result
    finally:
        document.close()
