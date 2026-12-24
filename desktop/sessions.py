"""Saved chats: SQLite at ~/.local/share/grove/chats.db (XDG_DATA_HOME
respected). Messages are JSON rows; pictures live in content-addressed blobs
so image data is never duplicated and message rows stay small. A corrupt or
unopenable database never stops the app: sessions falls back to memory-only
mode and the bridge shows a toast."""
import json
import re
import os
import sqlite3
import uuid
from pathlib import Path

SCHEMA_VERSION = 1


def data_dir():
    root = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(root) / "grove"


class Sessions:
    def __init__(self, path=None):
        self.path = Path(path) if path else data_dir() / "chats.db"
        self.db = None
        self.error = ""
        self.memory_only = False
        self.write_error_callback = None  # called once per run on the first write failure
        self._write_error_reported = False
        self._open()

    def _write_failed(self):
        if self._write_error_reported:
            return
        self._write_error_reported = True
        if self.write_error_callback:
            try:
                self.write_error_callback()
            except Exception:
                pass

    def _open(self):
        try:
            folder = self.path.parent
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(folder, 0o700)
            db = sqlite3.connect(str(self.path), timeout=8, check_same_thread=False)
            db.execute("PRAGMA journal_mode=DELETE")  # no WAL: single-process app, fewer files
            db.execute("PRAGMA synchronous=NORMAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version < 1:
                db.executescript(
                    "CREATE TABLE IF NOT EXISTS chats("
                    " id TEXT PRIMARY KEY, title TEXT, mode TEXT, pinned INTEGER,"
                    " archived INTEGER, draft TEXT, created REAL, updated REAL, extra TEXT);"
                    "CREATE TABLE IF NOT EXISTS messages("
                    " chat_id TEXT, position INTEGER, json TEXT,"
                    " PRIMARY KEY(chat_id, position));"
                    "CREATE TABLE IF NOT EXISTS blobs(sha256 TEXT PRIMARY KEY, data BLOB);"
                    "CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, position);")
                db.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
            db.commit()
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            self.db = db
        except (sqlite3.Error, OSError) as err:
            self.error = "Saved chats are unavailable: " + str(err)[:120]
            self.memory_only = True
            self.db = None

    def close(self):
        if self.db is not None:
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None

    def _execute(self, *args):
        if self.db is None:
            return None
        try:
            return self.db.execute(*args)
        except sqlite3.Error:
            return None

    # ---- chats ----------------------------------------------------------------
    def new_id(self):
        return uuid.uuid4().hex

    def list_chats(self):
        """Metadata for every chat, no message bodies."""
        if self.db is None:
            return []
        try:
            rows = self.db.execute(
                "SELECT id, title, mode, pinned, archived, draft, created, updated, extra,"
                " (SELECT COUNT(*) FROM messages WHERE messages.chat_id = chats.id)"
                " FROM chats ORDER BY updated DESC").fetchall()
        except sqlite3.Error:
            return []
        out = []
        for row in rows:
            extra = {}
            try:
                extra = json.loads(row[8] or "{}")
            except ValueError:
                extra = {}
            out.append({"id": row[0], "title": row[1] or "", "mode": row[2] or "normal",
                        "pinned": bool(row[3]), "archived": bool(row[4]),
                        "draft": row[5] or "", "created": row[6] or 0, "updated": row[7] or 0,
                        "extra": extra, "messageCount": row[9] or 0})
        return out

    def save_chat(self, chat):
        """Insert or update one chat's metadata."""
        if self.db is None:
            return
        try:
            self.db.execute(
                "INSERT INTO chats(id, title, mode, pinned, archived, draft, created, updated, extra)"
                " VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET title=excluded.title, mode=excluded.mode,"
                " pinned=excluded.pinned, archived=excluded.archived, draft=excluded.draft,"
                " updated=excluded.updated, extra=excluded.extra",
                (chat["id"], chat.get("title", ""), chat.get("mode", "normal"),
                 1 if chat.get("pinned") else 0, 1 if chat.get("archived") else 0,
                 chat.get("draft", ""), chat.get("created", 0), chat.get("updated", 0),
                 json.dumps(chat.get("extra") or {}, ensure_ascii=False)))
            self.db.commit()
        except (sqlite3.Error, KeyError):
            self._write_failed()

    def delete_chat(self, chat_id):
        if self.db is None:
            return
        try:
            self.db.execute("DELETE FROM chats WHERE id=?", (chat_id,))
            self.db.execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))
            self.db.execute("DELETE FROM blobs WHERE NOT EXISTS("
                            " SELECT 1 FROM messages WHERE json LIKE '%' || blobs.sha256 || '%')")
            self.db.commit()
        except sqlite3.Error:
            self._write_failed()

    def delete_all(self):
        if self.db is None:
            return
        try:
            self.db.executescript("DELETE FROM messages; DELETE FROM chats; DELETE FROM blobs;")
            self.db.commit()
        except sqlite3.Error:
            self._write_failed()

    # ---- messages ---------------------------------------------------------------
    def load_messages(self, chat_id):
        if self.db is None:
            return []
        try:
            rows = self.db.execute(
                "SELECT json FROM messages WHERE chat_id=? ORDER BY position", (chat_id,)).fetchall()
        except sqlite3.Error:
            return []
        out = []
        for row in rows:
            try:
                out.append(json.loads(row[0]))
            except ValueError:
                continue
        return out

    def save_messages(self, chat_id, start_position, messages):
        """Append-or-replace rows starting at a position in ONE transaction —
        a batch write never blocks the UI with per-row commits."""
        if self.db is None or not messages:
            return
        try:
            with self.db:
                for offset, message in enumerate(messages):
                    self.db.execute(
                        "INSERT INTO messages(chat_id, position, json) VALUES(?,?,?)"
                        " ON CONFLICT(chat_id, position) DO UPDATE SET json=excluded.json",
                        (chat_id, start_position + offset,
                         json.dumps(message, ensure_ascii=False)))
        except sqlite3.Error:
            self._write_failed()


    def save_bundle(self, chat_id, start_position, messages, blobs=(), meta=None):
        """Blobs + message rows + optional chat metadata in ONE transaction:
        a crash mid-answer never leaves rows without their pictures."""
        if self.db is None:
            return
        try:
            with self.db:
                for sha256, data in blobs:
                    self.db.execute("INSERT OR IGNORE INTO blobs(sha256, data) VALUES(?,?)",
                                    (sha256, data))
                for offset, message in enumerate(messages):
                    self.db.execute(
                        "INSERT INTO messages(chat_id, position, json) VALUES(?,?,?)"
                        " ON CONFLICT(chat_id, position) DO UPDATE SET json=excluded.json",
                        (chat_id, start_position + offset,
                         json.dumps(message, ensure_ascii=False)))
                if meta:
                    self.db.execute(
                        "INSERT INTO chats(id, title, mode, pinned, archived, draft, created, updated, extra)"
                        " VALUES(?,?,?,?,?,?,?,?,?)"
                        " ON CONFLICT(id) DO UPDATE SET title=excluded.title, mode=excluded.mode,"
                        " pinned=excluded.pinned, archived=excluded.archived, draft=excluded.draft,"
                        " updated=excluded.updated, extra=excluded.extra",
                        (meta["id"], meta.get("title", ""), meta.get("mode", "normal"),
                         1 if meta.get("pinned") else 0, 1 if meta.get("archived") else 0,
                         meta.get("draft", ""), meta.get("created", 0), meta.get("updated", 0),
                         json.dumps(meta.get("extra") or {}, ensure_ascii=False)))
        except sqlite3.Error:
            self._write_failed()


    def search(self, query, limit=50):
        """Title and message-text search for the search dialog. LIKE over the
        stored JSON; a short snippet around the first hit comes back with each
        row, titles-first ordering."""
        if self.db is None or not query.strip():
            return []
        like = "%" + query.strip().replace("%", "\\%").replace("_", "\\_") + "%"
        rows = self._execute(
            "SELECT id, title, updated FROM chats WHERE title LIKE ? ESCAPE '\\' ORDER BY updated DESC LIMIT ?",
            (like, limit))
        found = {}
        if rows:
            for row in rows.fetchall():
                found[row[0]] = {"id": row[0], "title": row[1], "updated": row[2], "snippet": ""}
        rows = self._execute(
            "SELECT chat_id, json FROM messages WHERE json LIKE ? ESCAPE '\\' LIMIT 400",
            (like,))
        if rows:
            needle = query.strip().lower()
            for chat_id, payload in rows.fetchall():
                if chat_id in found and found[chat_id]["snippet"]:
                    continue
                try:
                    body = json.loads(payload).get("body", "") or ""
                except ValueError:
                    continue
                pos = body.lower().find(needle)
                if pos < 0:
                    continue
                if chat_id not in found:
                    meta = self._execute("SELECT title, updated FROM chats WHERE id=?", (chat_id,))
                    meta_row = meta.fetchone() if meta else None
                    if not meta_row:
                        continue
                    found[chat_id] = {"id": chat_id, "title": meta_row[0], "updated": meta_row[1], "snippet": ""}
                start = max(0, pos - 40)
                snippet = body[start:pos + 80]
                snippet = re.sub(r"[#>*`~_\[\]|\\-]", " ", snippet)
                snippet = re.sub(r"\s+", " ", snippet).strip()
                found[chat_id]["snippet"] = ("…" if start else "") + snippet
                if len(found) >= limit:
                    break
        out = sorted(found.values(), key=lambda row: -(row["updated"] or 0))
        return out[:limit]

    def message_count(self, chat_id):
        row = self._execute("SELECT COUNT(*) FROM messages WHERE chat_id=?", (chat_id,))
        return row.fetchone()[0] if row else 0

    # ---- blobs ------------------------------------------------------------------
    def save_blob(self, sha256, data):
        if self.db is None:
            return
        try:
            self.db.execute("INSERT OR IGNORE INTO blobs(sha256, data) VALUES(?,?)", (sha256, data))
            self.db.commit()
        except sqlite3.Error:
            self._write_failed()

    def load_blob(self, sha256):
        row = self._execute("SELECT data FROM blobs WHERE sha256=?", (sha256,))
        found = row.fetchone() if row else None
        return bytes(found[0]) if found else None
