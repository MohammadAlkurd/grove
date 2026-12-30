"""The document library, the chat shelf and linking books into memory."""
import os
import json
import re
import threading
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from desktop.bridge_files import local_paths


class LibraryBridge:
    bookLinkDone = Signal("QVariantMap")

    libraryImported = Signal("QVariantMap")

    shelfImported = Signal("QVariantMap")

    filesChanged = Signal()

    tempFileCreated = Signal("QVariantMap")

    def noteFile(self, info):
        """A created document, recorded live from the step loop: the card
        appears even before the answer starts, and survives a stopped answer."""
        entry = {"name": str(info.get("name", ""))[:120],
                 "path": str(info.get("path", "")),
                 "pages": info.get("pages") if isinstance(info.get("pages"), int) else None}
        if not entry["path"] or any(f["path"] == entry["path"] for f in self._turn_files):
            return
        self._turn_files.append(entry)
        self._known_file_paths.add(entry["path"])
        self.filesChanged.emit()
        if info.get("temporary"):
            # created PDFs join the course material panel as temporary items:
            # the model can read them on later turns like any shelf document
            self.tempFileCreated.emit({
                "path": entry["path"], "title": entry["name"].rsplit(".", 1)[0],
                "count": entry.get("pages") or 1, "kind": "pdf", "outline": [],
                "temporary": True})

    # ---- temporary session files ---------------------------------------------------
    def _session_path_ok(self, path):
        """Slots may only touch files inside the session-files area: never
        library files, never arbitrary paths the model or a page invented."""
        try:
            from desktop import sessionfiles
            root = sessionfiles.root_dir().resolve()
            target = Path(str(path)).resolve()
            return root in target.parents and target.is_file() and not target.is_symlink()
        except (OSError, ValueError):
            return False

    @Slot(str, result=bool)
    def saveTempToLibrary(self, path):
        """Copy one temporary file into the Library (dedupe applies there);
        the temp copy stays until the chat is deleted or the file discarded."""
        if not self._session_path_ok(path):
            return False
        try:
            from desktop import library as lib
            lib.import_file(str(path))
            return True
        except (OSError, ValueError):
            return False

    @Slot(str, result=bool)
    def discardTempFile(self, path):
        if not self._session_path_ok(path):
            return False
        try:
            os.unlink(str(path))
            return True
        except OSError:
            return False

    @Slot(str, result=bool)
    def tempFileExists(self, path):
        try:
            return Path(str(path)).is_file()
        except (OSError, ValueError):
            return False

    def _cleanup_session_orphans(self):
        """Startup sweep: session dirs no chat references any more are deleted.
        References live in chat metadata (shelf entries); anything touched in
        the last day is kept regardless so an active session never loses files."""
        try:
            from desktop import sessionfiles
            sessions = getattr(self, "_sessions", None)
            valid = set()
            if sessions is not None:
                for row in sessions.list_chats():
                    extra = json.dumps(row.get("extra") or {})
                    valid.update(re.findall(r"session-files/(chat-[A-Za-z0-9_-]+)", extra))
            root = sessionfiles.root_dir()
            if not root.is_dir():
                return
            import shutil, time as _time
            for entry in root.iterdir():
                if not entry.is_dir() or entry.name in valid:
                    continue
                try:
                    if _time.time() - entry.stat().st_mtime < 86400:
                        continue
                except OSError:
                    continue
                shutil.rmtree(str(entry), ignore_errors=True)
        except OSError:
            pass

    # ---- library -----------------------------------------------------------------
    @Slot(result="QVariantList")
    def libraryItems(self):
        try:
            from desktop import library as lib
            return lib.list_items()
        except OSError:
            return []

    @Slot("QVariantList", result="QVariantMap")
    def libraryImport(self, urls):
        """Import files chosen in the dialog or dropped onto the page. Copies
        run off the UI thread; the result arrives as libraryImported."""
        paths = local_paths(urls)

        def work():
            from desktop import library as lib
            imported, errors = 0, []
            for path in paths:
                try:
                    lib.import_file(path)
                    imported += 1
                except OSError as error:
                    errors.append(str(error)[:120])
            result = {"imported": imported, "errors": errors}
            QTimer.singleShot(0, self, lambda: self.libraryImported.emit(result))

        threading.Thread(target=work, daemon=True).start()
        return {"busy": True}

    @Slot("QVariantList", result="QVariantMap")
    def shelfImport(self, urls):
        """Import shelf files into the library off the UI thread, then describe
        each as a shelf item (title/count/outline/kind) via shelfImported."""
        paths = local_paths(urls)

        def work():
            from desktop import library as lib
            from desktop import books as bookmod
            items, errors = [], []
            for path in paths:
                try:
                    copied, _dup = lib.import_file(path)
                    info = bookmod.load_info(str(copied))
                    items.append({"path": str(Path(str(copied)).resolve()),
                                  "title": info["title"], "count": info["count"],
                                  "outline": info["outline"][:12],
                                  "kind": "text" if info.get("kind") == "text" else "pdf"})
                except (OSError, bookmod.BookError) as error:
                    errors.append(str(error)[:120])
            result = {"items": items, "errors": errors}
            QTimer.singleShot(0, self, lambda: self.shelfImported.emit(result))

        threading.Thread(target=work, daemon=True).start()
        return {"busy": True}

    @Slot(str, result="QVariantMap")
    def pdfShape(self, url):
        """Page count and per-page aspect ratios for the shelf PDF viewer."""
        from desktop import books as bookmod
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        try:
            return bookmod.page_aspects(path)
        except bookmod.BookError as error:
            return {"error": str(error)}

    @Slot(str, result="QVariantMap")
    def shelfInfo(self, path):
        """Describe a library file as a shelf item without importing it."""
        from desktop import books as bookmod
        try:
            info = bookmod.load_info(path)
            return {"path": str(Path(path).resolve()), "title": info["title"],
                    "count": info["count"], "outline": info["outline"][:12],
                    "kind": "text" if info.get("kind") == "text" else "pdf"}
        except bookmod.BookError as error:
            return {"error": str(error)}

    @Slot(str, result="QVariantMap")
    def libraryRemove(self, path):
        """Move an item to the trash — never unlink. PDFs linked in memory
        report how many notes reference them."""
        from desktop import library as lib
        real = lib.path_inside(path)
        if real is None:
            return {"error": "That file is not inside the library."}
        linked = 0
        if self.memory and str(real).lower().endswith(".pdf"):
            linked = self.memory.count_book_refs(str(real))
        try:
            from PySide6.QtCore import QFile
            if not QFile.moveToTrash(str(real)):
                return {"error": "Could not move the file to the trash."}
        except Exception as error:
            return {"error": str(error)[:120]}
        return {"ok": True, "linked": linked}

    @Slot(str, result=int)
    def libraryLinkCount(self, path):
        if not self.memory:
            return 0
        from desktop import library as lib
        real = lib.path_inside(path)
        return self.memory.count_book_refs(str(real)) if real else 0

    @Slot(str, result=bool)
    def libraryOpen(self, path):
        from desktop import library as lib
        real = lib.path_inside(path)
        if real is None:
            return False
        return QDesktopServices.openUrl(QUrl.fromLocalFile(str(real)))

    @Slot(str, result=bool)
    def libraryShowInFolder(self, path):
        from desktop import library as lib
        real = lib.path_inside(path)
        if real is None:
            return False
        folder = str(real.parent)
        # highlight the file where the platform supports it
        import sys as _sys
        if _sys.platform == "darwin":
            import subprocess
            subprocess.Popen(["open", "-R", str(real)])
            return True
        if _sys.platform.startswith("win"):
            import subprocess
            subprocess.Popen(["explorer", "/select,", str(real)])
            return True
        return QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    @Slot(str, result=bool)
    def textBookEligible(self, url):
        """True when a .txt/.md file is large enough to be used as a paged book."""
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        try:
            p = Path(path)
            return p.is_file() and p.suffix.lower() in {".txt", ".md"} and p.stat().st_size > 6000
        except OSError:
            return False

    @Slot(str, int, bool, result="QVariantMap")
    def bookPage(self, url, page, visual):
        """One physical page preview for the dialog or a one-off attachment."""
        from desktop import books as bookmod
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        try:
            if isinstance(page, bool):
                page = 0
            return bookmod.read_page(path, int(page), visual=bool(visual))
        except bookmod.BookError as error:
            return {"error": str(error)}
        except (TypeError, ValueError):
            return {"error": "That page is outside this book."}

    def _free_title(self, parent, title):
        """`title`, or `title (2)`, `title (3)`… when a sibling already uses it."""
        taken = {child["title"] for child in self.memory.children(parent)}
        title = base = title.strip()
        number = 2
        while title in taken:
            title, number = f"{base} ({number})", number + 1
        return title

    @staticmethod
    def _clean_book_title(path):
        """Memory-node title from a file name: no extension, no '(1)' copy
        junk, no separator noise — the fallback when no model or learner
        title is available."""
        import re
        stem = Path(str(path)).stem
        stem = re.sub(r"\s*[\(\[]\d+[\)\]]\s*$", "", stem)  # trailing (1) / [2]
        stem = re.sub(r"[_\-]+", " ", stem)
        stem = " ".join(stem.split()).strip(" .")
        return (stem or "Linked document")[:80]

    def _find_linked_book(self, path):
        """Existing memory nodes already linking this same book: matched by
        the library copy's realpath, or by size plus streaming sha256 when the
        paths differ. Never raises; worst case is no detection."""
        import hashlib
        if not self.memory:
            return []
        entries = self.memory.book_ref_entries()
        if not entries:
            return []
        try:
            source_real = str(Path(path).resolve())
            source_size = Path(path).stat().st_size
        except OSError:
            return []

        def digest_of(target):
            try:
                digest = hashlib.sha256()
                with open(target, "rb") as handle:
                    while True:
                        block = handle.read(1 << 20)
                        if not block:
                            break
                        digest.update(block)
                return digest.hexdigest()
            except OSError:
                return ""

        matches = []
        source_digest = ""
        for entry in entries:
            ref_path = entry.get("path") or ""
            try:
                if str(Path(ref_path).resolve()) == source_real:
                    matches.append(entry)
                    continue
            except OSError:
                pass
            if entry.get("size") != source_size:
                continue
            if not source_digest:
                source_digest = digest_of(path)
            if source_digest and digest_of(ref_path) == source_digest:
                matches.append(entry)
        return matches

    @Slot(str, str, str, str, int, bool, str, result="QVariantMap")
    def planBookLink(self, url, parent, title, topic, page, visual, vision="unknown"):
        """Preview one note linking this book from `page`; applyBookLink commits it."""
        from desktop import books as bookmod
        if not self.memory:
            return {"error": "Pinned memory is not available."}
        path = QUrl(str(url)).toLocalFile() if QUrl(str(url)).isLocalFile() else str(url)
        parent, title, topic = str(parent), str(title).strip()[:120], str(topic).strip()[:600]
        try:
            info = bookmod.load_info(path)
            if isinstance(page, bool) or not 1 <= page <= info["count"]:
                raise bookmod.BookError("That page is outside this book.")
            stat = bookmod.stat_of(path)
        except bookmod.BookError as error:
            return {"error": str(error)}
        self._book_plan = None
        target = self.memory.inspect_node(parent)
        if not target or target.get("kind") != "folder" or parent.startswith("pin:") or parent == "pinned":
            return {"error": "Choose a memory folder outside the pinned branch."}
        existing = self._find_linked_book(path)
        self._book_already = existing and {"url": str(url), "parent": parent, "page": page,
                                           "existing": existing, "title": existing[0].get("title") or ""}
        if existing:
            return {"already": {"title": existing[0].get("title") or "", "node": existing[0].get("id") or "",
                                "samePage": any(int(e.get("start") or 1) == page for e in existing)}}
        title = self._free_title(parent, title or self._clean_book_title(path))
        outline = ["- {} (page {})".format(e["title"], e["page"]) for e in info["outline"][:30]]
        text = "\n\n".join([topic or "Linked textbook reference.", f"Starts at page {page}."]
                           + (["Outline:\n" + "\n".join(outline)] if outline else []))[:2800]
        ops = [{"op": "create", "id": "new1", "kind": "note", "parent": parent, "title": title, "text": text}]
        head = self.memory.head()
        preview = self.memory.prepare(ops, [parent], head)
        if preview.get("error"):
            return {"error": preview["error"]}

        def sparse(number):
            try:
                return len((bookmod.read_page(path, number, visual=False).get("text") or "").strip()) < 150
            except bookmod.BookError:
                return False
        # slides and scans carry little text per page: they are read as images
        samples = {max(1, min(info["count"], n)) for n in (1, 2, 3, page)}
        visual = info.get("kind") != "text" and (bool(visual) or (
            str(vision) != "no" and sum(map(sparse, samples)) * 2 >= len(samples)))
        self._book_plan = {"ops": ops, "head": preview.get("head", head), "parent": parent,
                           "source": str(Path(path).resolve()), "source_stat": stat,
                           "book": {"start": page, "visual": visual}}
        return {"review": preview.get("review", []), "title": title}

    @Slot(result="QVariantMap")
    def planBookLinkAnother(self):
        """'Link another start page' on an already-linked book: a new node at
        the chosen page reusing the existing node's title and description —
        no new description is needed."""
        import re
        from desktop import books as bookmod
        stashed = getattr(self, "_book_already", None)
        if not stashed or not self.memory:
            return {"error": "There is no earlier link to reuse."}
        existing = stashed.get("existing") or []
        if not existing:
            return {"error": "There is no earlier link to reuse."}
        path = QUrl(str(stashed["url"])).toLocalFile() if QUrl(str(stashed["url"])).isLocalFile() else str(stashed["url"])
        page = int(stashed.get("page") or 1)
        parent = str(stashed.get("parent") or "root")
        try:
            stat = bookmod.stat_of(path)
        except bookmod.BookError as error:
            return {"error": str(error)}
        node = self.memory.inspect_node(existing[0]["id"])
        if not node:
            return {"error": "The earlier note no longer exists."}
        title = self._free_title(parent, str(node.get("title") or existing[0].get("title") or "")[:76])
        body = str(node.get("text") or "")
        line = "Starts at page " + str(page) + "."
        if re.search(r"Starts at page \d+\.", body):
            body = re.sub(r"Starts at page \d+\.", line, body, count=1)
        else:
            body = (body + "\n\n" + line).strip()
        ops = [{"op": "create", "id": "new1", "kind": "note",
                "parent": parent, "title": title, "text": body[:2800]}]
        head = self.memory.head()
        preview = self.memory.prepare(ops, [parent], head)
        if preview.get("error"):
            return {"error": preview["error"]}
        self._book_plan = {"ops": ops, "head": preview.get("head", head), "parent": parent,
                           "source": str(Path(path).resolve()), "source_stat": stat,
                           "book": {"start": page, "visual": bool(existing[0].get("visual"))}}
        return {"review": preview.get("review", []), "title": title}

    @Slot()
    def cancelBookLink(self):
        """Closing the dialog without Apply discards any staged link plan."""
        self._book_plan = None
        self._book_already = None

    @Slot(result="QVariantMap")
    def applyBookLink(self):
        """Apply the pending textbook link after explicit final approval:
        re-validates the head, refuses a changed file, then commits the note
        and the private file mapping in one transaction."""
        from desktop import books as bookmod
        plan = getattr(self, "_book_plan", None)
        if not plan or not self.memory:
            return {"error": "There is no textbook link to apply."}
        if getattr(self, "_book_busy", False):
            return {"busy": True}
        if not bookmod.unchanged(plan["source"], plan["source_stat"]):
            return {"error": "The PDF changed since the link was planned. Plan it again."}
        # copy + commit off the UI thread: large books never freeze the dialog
        self._book_busy = True

        def work():
            # the slow part — copying the book — happens here off the UI
            # thread; the quick memory commit then runs back on the UI thread
            # like every other write, so no sqlite lock crosses threads
            from desktop import library as lib
            copied = {}
            try:
                copy_path, _duplicate = lib.import_file(plan["source"])
                copied["path"] = copy_path
            except (OSError, bookmod.BookError) as error:
                copied["error"] = "Could not copy the PDF into the library: " + str(error)[:140]

            def finish():
                self._book_busy = False
                if "error" in copied:
                    self.bookLinkDone.emit({"error": copied["error"]})
                    return
                stat = bookmod.stat_of(str(copied["path"]))
                book = dict(plan["book"])
                book.update({"path": str(Path(str(copied["path"])).resolve()),
                             "mtime_ns": stat["mtime_ns"], "size": stat["size"]})
                error = self.memory.apply(plan["ops"], [plan["parent"]], plan["head"],
                                          author="user-approved", book=book)
                if error:
                    self.bookLinkDone.emit({"error": error})
                    return
                self._book_plan = None
                self.memoryChanged.emit()
                self.bookLinkDone.emit({"ok": True})
            QTimer.singleShot(0, self, finish)

        threading.Thread(target=work, daemon=True).start()
        return {"busy": True}

    def _library_import_attachments(self, snapshot):
        """Images and text/markdown attachments join the library when the
        message is actually sent. Import failure never blocks sending."""
        # turn["files"] is the list Conversation.qml builds (snapshot.items);
        # tolerate the {items: [...]} shape too
        if isinstance(snapshot, dict):
            items = snapshot.get("items")
        else:
            items = snapshot
        if not items:
            return
        threading.Thread(target=self._import_attachment_items,
                         args=(list(items),), daemon=True).start()

    def _import_attachment_items(self, items):
        from desktop import library as lib
        imported = 0
        for item in items:
            try:
                name = str(item.get("name", ""))
                lower = name.lower()
                path = QUrl(str(item.get("url", ""))).toLocalFile() if item.get("url") else str(item.get("path", ""))
                if path.lower().endswith(".pdf") and path and Path(path).is_file():
                    # a textbook page attachment imports the PDF itself
                    lib.import_file(path)
                    imported += 1
                    continue
                if not lower.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".txt", ".md")):
                    continue
                if path and Path(path).is_file():
                    lib.import_file(path, name)
                    imported += 1
                elif item.get("png"):
                    import base64
                    lib.import_bytes(base64.b64decode(item["png"]), name or "image.png")
                    imported += 1
                elif item.get("text") is not None and lower.endswith((".txt", ".md")):
                    lib.import_bytes(str(item["text"]).encode("utf-8"), name or "notes.txt")
                    imported += 1
            except (OSError, ValueError) as error:
                text = "Could not add a file to the library: " + str(error)[:100]
                QTimer.singleShot(0, self, lambda line=text: self.notice.emit(line))
