"""Local PDF textbook helpers for Grove.

Everything here is local-only: files are opened with QtPdf on the user's
machine, text is extracted in bounded chunks and file paths never appear in
model prompts, history or the memory graph. Pages are physical (1-based PDF
pages); printed labels are exposed separately so the learner can reconcile
them with the book's own numbering.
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


def read_page(path, page, visual=False):
    """One physical 1-based page: capped plain text, printed label, optional PNG.
    Raises BookError for out-of-range or unreadable input."""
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
            image = document.render(page - 1, target)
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
