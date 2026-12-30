"""Opening, saving and copying files and images, and the clipboard."""
import base64
from pathlib import Path

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QSaveFile, QStandardPaths, Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QImage, QImageReader
from PySide6.QtWidgets import QApplication, QFileDialog


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}

# server-side vision input is capped at 1.2M pixels (mm-processor-kwargs
# max_pixels) — anything larger is rescaled there regardless. Doing the same
# rescale here means the wire payload carries only pixels the model can use.
IMAGE_PIXEL_BUDGET = 1200000


def cap_image_pixels(image, budget=IMAGE_PIXEL_BUDGET):
    """Downscale an image only when it exceeds the pixel budget — large phone
    photos and screenshots shrink to what the vision server actually consumes;
    anything already within budget passes through untouched."""
    w, h = image.width(), image.height()
    pixels = w * h
    if pixels <= budget or pixels <= 0:
        return image
    scale = (budget / pixels) ** 0.5
    return image.scaled(max(1, int(w * scale)), max(1, int(h * scale)),
                        Qt.KeepAspectRatio, Qt.SmoothTransformation)


def encode_png(image):
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise ValueError("Could not encode image.")
    return base64.b64encode(data).decode("ascii")


def read_image(path):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError("Could not read the selected image.")
    return encode_png(cap_image_pixels(image))


def local_paths(urls):
    """Local file paths from QUrl objects, URL strings or plain paths."""
    paths = []
    for url in urls:
        qurl = url if isinstance(url, QUrl) else QUrl(str(url))
        path = qurl.toLocalFile() if qurl.isLocalFile() else (str(url) if isinstance(url, str) else "")
        if path:
            paths.append(path)
    return paths


class FilesBridge:
    @staticmethod
    def _documents_grove():
        from desktop.mcp_client import documents_dir
        return documents_dir() / "Grove"

    def _file_openable(self, path):
        """Open targets must sit exactly where Grove itself writes documents —
        inside the Grove output folder, a regular non-symlink pdf — never
        arbitrary text a message or the model claims is a file. Session-
        recorded paths are the common case; the folder rule is what protects
        paths persisted in older messages."""
        try:
            candidate = Path(str(path))
            folder = self._documents_grove()
            inside_output = True
            try:
                candidate.resolve().relative_to(folder.resolve())
            except (ValueError, OSError):
                inside_output = False
            inside_session = False
            try:
                from desktop import sessionfiles
                candidate.resolve().relative_to(sessionfiles.root_dir().resolve())
                inside_session = True
            except (ValueError, OSError):
                inside_session = False
            if not inside_output and not inside_session:
                return False
            if inside_output and candidate.parent.resolve() != folder.resolve():
                return False  # top level of the output folder only, no nesting tricks
            if candidate.is_symlink() or not candidate.is_file():
                return False
            return candidate.suffix.lower() == ".pdf"
        except (OSError, ValueError):
            return False

    @Slot(str, result=bool)
    def openFile(self, path):
        path = str(path)
        if not self._file_openable(path):
            return False
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(path)))

    @Slot(str, result=bool)
    def showFileInFolder(self, path):
        path = str(path)
        if not self._file_openable(path):
            return False
        folder = str(Path(path).parent)
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(folder)))

    @Slot(str, str, result=QUrl)
    def downloadDestination(self, name, suffix):
        """Qt Quick's fallback dialog only pre-fills names of existing files.
        The widget save dialog can suggest a new name without creating it."""
        from desktop.mcp_client import sanitize_filename
        if suffix not in ("pdf", "png"):
            return QUrl()
        stem = name[:-(len(suffix) + 1)] if name.lower().endswith("." + suffix) else name
        stem = sanitize_filename(stem) or ("document" if suffix == "pdf" else "picture")
        folder = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        if not folder or not Path(folder).is_dir():
            folder = str(Path.home())
        dialog = QFileDialog(None, "Download", folder, f"{suffix.upper()} files (*.{suffix})")
        dialog.setAcceptMode(QFileDialog.AcceptSave)
        dialog.setDefaultSuffix(suffix)
        dialog.selectFile(f"{stem}.{suffix}")
        if dialog.exec() != QFileDialog.Accepted:
            return QUrl()
        return dialog.selectedUrls()[0]

    @Slot(str, "QUrl", result=bool)
    def saveFileCopy(self, path, url):
        """Copy a created document to a learner-chosen location. The target
        must be a new local .pdf — never the source itself, never an
        existing file the dialog did not confirm."""
        path = str(path)
        if not self._file_openable(path):
            return False
        try:
            if not url.isLocalFile():
                return False
            target = Path(url.toLocalFile())
        except Exception:
            return False
        if target.suffix.lower() != ".pdf":
            return False
        try:
            import shutil as _shutil
            if target.resolve() == Path(path).resolve():
                return False
            _shutil.copyfile(path, str(target))
            return True
        except OSError:
            return False

    @Slot(str, "QUrl", result=bool)
    def downloadFile(self, path, url):
        """Copy a created/fetched file to a learner-chosen download location.
        Same source rules as opening; the target must be local, keep the
        source's extension family, and never be the source itself."""
        path = str(path)
        if not self._file_openable(path) and not self._session_path_ok(path):
            return False
        try:
            if not url.isLocalFile():
                return False
            target = Path(url.toLocalFile())
        except Exception:
            return False
        source_suffix = Path(path).suffix.lower()
        if source_suffix not in (".pdf", ".png", ".jpg", ".jpeg"):
            return False
        if target.suffix.lower() != source_suffix:
            return False
        try:
            import shutil as _shutil
            if target.resolve() == Path(path).resolve():
                return False
            _shutil.copyfile(path, str(target))
            return True
        except OSError:
            return False

    @Slot(str, "QUrl", result=bool)
    def saveImageCopy(self, data64, url):
        """Write one answer picture's bytes to a learner-chosen location —
        a plain download, never a Library import. Target must be a local
        .png; the payload must decode and stay within the image size caps."""
        import base64 as _b64
        try:
            if not url.isLocalFile():
                return False
            target = Path(url.toLocalFile())
        except Exception:
            return False
        if target.suffix.lower() != ".png":
            return False
        try:
            data = _b64.b64decode(str(data64), validate=True)
        except ValueError:
            return False
        if not data or len(data) > 8 * 1024 * 1024 or not data.startswith(b"\x89PNG"):
            return False
        try:
            target.write_bytes(data)
            return True
        except OSError:
            return False

    @Slot(str, result=bool)
    def copyImage(self, data64):
        image = QImage.fromData(QByteArray.fromBase64(str(data64).encode()))
        if image.isNull():
            return False
        QApplication.clipboard().setImage(image)
        return True

    @Slot(str, result=bool)
    def fileExists(self, path):
        return self._file_openable(str(path))

    @Slot(QUrl, str, result=bool)
    def saveCode(self, url, text):
        if not url.isLocalFile():
            return False
        path = Path(url.toLocalFile())
        if path.suffix.lower() != ".txt":
            return False
        try:
            output = QSaveFile(str(path))
            if not output.open(QIODevice.WriteOnly):
                return False
            output.write(text.encode("utf-8"))
            return output.commit()
        except OSError:
            return False

    @Slot("QVariantList", result="QVariantMap")
    def snapshotFiles(self, files):
        items = []
        try:
            for item in files:
                copied = dict(item)
                url = QUrl(copied.get("url", ""))
                if url.scheme().lower() in {"http", "https"}:
                    raise ValueError("Select a local file.")
                if "png" not in copied:
                    if not url.isLocalFile():
                        raise ValueError("Select a local file.")
                    path = Path(url.toLocalFile())
                    if not path.is_file():
                        raise ValueError("Select a local file.")
                    if path.suffix.lower() in IMAGE_SUFFIXES:
                        copied["png"] = read_image(path)
                items.append(copied)
            return {"items": items}
        except (OSError, TypeError, ValueError) as error:
            return {"error": str(error)}

    @Slot(result="QVariantMap")
    def clipboardImages(self):
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        if not mime:
            return {}
        if mime.hasUrls():
            urls = [url.toString(QUrl.FullyEncoded) for url in mime.urls()
                    if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_SUFFIXES]
            if urls:
                return {"urls": urls}

        # Some Wayland sources offer encoded image bytes rather than Qt's image type.
        formats = [fmt for fmt in mime.formats() if fmt.startswith("image/") and fmt != "image/svg+xml"]
        if not mime.hasImage() and not formats:
            return {}
        image = clipboard.image()
        for fmt in formats:
            if not image.isNull():
                break
            image = QImage.fromData(mime.data(fmt))
        if image.isNull():
            return {"error": "Could not read the copied image."}
        try:
            preview = image.scaled(72, 72, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            return {"image": {
                "name": f"Pasted image {next(self.paste_ids)}.png",
                "url": "data:image/png;base64," + encode_png(preview),
                "png": encode_png(cap_image_pixels(image)),
            }}
        except ValueError as error:
            return {"error": str(error)}
