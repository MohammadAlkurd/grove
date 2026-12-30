import json
import os
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

SCOPES = ("all", "normal", "teach", "guide")
LIMIT = 1200
SCHEMA_VERSION = 1

ROOT = "root"
PINNED = "pinned"
SKILLS = "skills"
SCOPE_NODES = {scope: "pin:" + scope for scope in SCOPES}
SCOPE_TITLES = {"all": "All modes", "normal": "Normal", "teach": "Teach", "guide": "Guide"}

SCHEMA = [
    "CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE nodes(id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
        content TEXT NOT NULL, last_revision TEXT REFERENCES revisions(id))""",
    """CREATE TABLE edges(id TEXT PRIMARY KEY, parent TEXT NOT NULL REFERENCES nodes(id),
        child TEXT NOT NULL REFERENCES nodes(id), UNIQUE(parent,child), CHECK(parent<>child))""",
    """CREATE TABLE revisions(id TEXT PRIMARY KEY, device_id TEXT NOT NULL, created_at TEXT NOT NULL,
        author TEXT NOT NULL, model TEXT NOT NULL, summary TEXT NOT NULL,
        reverts TEXT REFERENCES revisions(id))""",
    """CREATE TABLE revision_parents(revision_id TEXT REFERENCES revisions(id),
        parent_id TEXT REFERENCES revisions(id), PRIMARY KEY(revision_id,parent_id))""",
    """CREATE TABLE changes(revision_id TEXT REFERENCES revisions(id),
        node_id TEXT REFERENCES nodes(id), before_text TEXT NOT NULL, after_text TEXT NOT NULL,
        PRIMARY KEY(revision_id,node_id))""",
    """CREATE TABLE graph_changes(revision_id TEXT REFERENCES revisions(id), edge_id TEXT,
        parent TEXT REFERENCES nodes(id), child TEXT REFERENCES nodes(id), added INTEGER,
        PRIMARY KEY(revision_id,edge_id))""",
    """CREATE TABLE node_creations(node_id TEXT PRIMARY KEY, revision_id TEXT,
        edge_id TEXT, initial_text TEXT)""",
    """CREATE TABLE book_refs(node_id TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
        path TEXT NOT NULL, mtime_ns INTEGER, size INTEGER, start INTEGER, visual INTEGER)""",
    """CREATE TABLE title_changes(revision_id TEXT REFERENCES revisions(id),
        node_id TEXT REFERENCES nodes(id), before_title TEXT NOT NULL, after_title TEXT NOT NULL,
        PRIMARY KEY(revision_id,node_id))""",
]

BUILTIN = {ROOT, PINNED, SKILLS} | set(SCOPE_NODES.values())
CREATE_KINDS = ("folder", "note", "skill")
TITLE_LIMIT = 80
CONTENT_LIMIT = 3000


class MemoryError(Exception):
    pass


def _now():
    return datetime.now(UTC).isoformat()


class PinnedMemory:
    """Versioned local SQLite memory graph. No network; fails closed and never crashes the app."""

    def __init__(self, path=None):
        self.path = Path(path) if path else Path.home() / ".local/share/grove/memory.db"
        self.legacy = self.path.with_name("pinned.json")
        self.error = ""
        try:
            self._init()
        except MemoryError as error:
            self.error = str(error)
        except (OSError, sqlite3.Error):
            self.error = "Memory storage is unavailable."

    def _connect(self):
        db = sqlite3.connect(str(self.path))
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _read_legacy(self):
        try:
            blob = self.legacy.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError) as error:
            raise MemoryError("Could not read the existing pinned notes for import.") from error
        try:
            data = json.loads(blob)
        except ValueError as error:
            raise MemoryError("Existing pinned notes are damaged; fix or remove pinned.json.") from error
        if not isinstance(data, dict):
            raise MemoryError("Existing pinned notes are damaged; fix or remove pinned.json.")
        notes = {}
        for scope, value in data.items():
            if scope not in SCOPES or not isinstance(value, str) or len(value) > LIMIT:
                raise MemoryError("Existing pinned notes are damaged; fix or remove pinned.json.")
            if value.strip():
                notes[scope] = value.strip()
        return notes

    def _init(self):
        if self.path.exists():
            try:
                db = self._connect()
                try:
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if version != SCHEMA_VERSION:
                        raise MemoryError("Memory storage uses an unsupported version.")
                    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if not {"metadata", "nodes", "edges", "revisions", "revision_parents", "changes"} <= tables:
                        raise MemoryError("Memory storage is damaged.")
                    meta = dict(db.execute("SELECT key,value FROM metadata"))
                    if not meta.get("device") or "head" not in meta:
                        raise MemoryError("Memory storage is damaged.")
                    for additive in ("graph_changes", "node_creations", "book_refs", "title_changes"):
                        if additive not in tables:
                            db.execute("BEGIN IMMEDIATE")
                            db.execute(next(s for s in SCHEMA if s.startswith(f"CREATE TABLE {additive}(")))
                            db.commit()
                finally:
                    db.close()
            except sqlite3.Error as error:
                raise MemoryError("Memory storage is damaged.") from error
            return
        created = False
        try:
            if not self.path.parent.exists():
                self.path.parent.mkdir(mode=0o700, parents=True)
            descriptor = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            created = True
            notes = self._read_legacy()
            device = str(uuid.uuid4())
            db = self._connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                for statement in SCHEMA:
                    db.execute(statement)
                db.execute("PRAGMA user_version=" + str(SCHEMA_VERSION))
                db.execute("INSERT INTO metadata VALUES('device',?)", (device,))
                db.execute("INSERT INTO metadata VALUES('head','')")
                folders = [(ROOT, "folder", "Memory"), (PINNED, "folder", "Pinned memory"), (SKILLS, "folder", "Skills")]
                for node_id, kind, title in folders:
                    db.execute("INSERT INTO nodes VALUES(?,?,?,?,NULL)", (node_id, kind, title, ""))
                for scope in SCOPES:
                    db.execute("INSERT INTO nodes VALUES(?,?,?,?,NULL)",
                               (SCOPE_NODES[scope], "pin", SCOPE_TITLES[scope], ""))
                db.execute("INSERT INTO edges VALUES(?,?,?)", (str(uuid.uuid4()), ROOT, PINNED))
                db.execute("INSERT INTO edges VALUES(?,?,?)", (str(uuid.uuid4()), ROOT, SKILLS))
                for scope in SCOPES:
                    db.execute("INSERT INTO edges VALUES(?,?,?)", (str(uuid.uuid4()), PINNED, SCOPE_NODES[scope]))
                if notes:
                    updates = {SCOPE_NODES[scope]: text for scope, text in notes.items()}
                    self._commit(db, updates, "import", "", "Imported existing pinned notes")
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
        except MemoryError:
            if created:
                try:
                    self.path.unlink()
                except OSError:
                    pass
            raise
        except (OSError, sqlite3.Error) as error:
            if created:
                try:
                    self.path.unlink()
                except OSError:
                    pass
            raise MemoryError("Memory storage could not be initialized.") from error

    def _commit(self, db, updates, author, model, summary, reverts=None, creates=None, edge_deltas=None, titles=None):
        renames = {}
        for node_id, after in (titles or {}).items():
            row = db.execute("SELECT title FROM nodes WHERE id=?", (node_id,)).fetchone()
            if row is not None and row[0] != after:
                renames[node_id] = (row[0], after)
        changes = {}
        for node_id, after in updates.items():
            row = db.execute("SELECT content FROM nodes WHERE id=?", (node_id,)).fetchone()
            if row is None:
                raise MemoryError("Memory storage is missing a pinned node.")
            if row[0] != after:
                changes[node_id] = (row[0], after)
        if not changes and not renames and not creates and not edge_deltas:
            return None
        meta = dict(db.execute("SELECT key,value FROM metadata"))
        if not meta.get("device") or "head" not in meta:
            raise MemoryError("Memory storage is damaged.")
        head, device = meta["head"], meta["device"]
        revision = str(uuid.uuid4())
        db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?)",
                   (revision, device, _now(), author, model or "", summary, reverts))
        if head:
            db.execute("INSERT INTO revision_parents VALUES(?,?)", (revision, head))
        for node_id, (before, after) in changes.items():
            db.execute("INSERT INTO changes VALUES(?,?,?,?)", (revision, node_id, before, after))
            db.execute("UPDATE nodes SET content=?, last_revision=? WHERE id=?", (after, revision, node_id))
        for node_id, (before, after) in renames.items():
            db.execute("INSERT INTO title_changes VALUES(?,?,?,?)", (revision, node_id, before, after))
            db.execute("UPDATE nodes SET title=?, last_revision=? WHERE id=?", (after, revision, node_id))
        for created in creates or []:
            db.execute("INSERT INTO nodes VALUES(?,?,?,?,?)",
                       (created["id"], created["kind"], created["title"], created["content"], revision))
        for delta in edge_deltas or []:
            if delta["added"] and delta.get("creation"):
                db.execute("INSERT OR IGNORE INTO node_creations VALUES(?,?,?,?)",
                           (delta["child"], revision, delta["id"],
                            next((c["content"] for c in (creates or []) if c["id"] == delta["child"]), "")))
        for delta in edge_deltas or []:
            db.execute("INSERT INTO graph_changes VALUES(?,?,?,?,?)",
                       (revision, delta["id"], delta["parent"], delta["child"], 1 if delta["added"] else 0))
            if delta["added"]:
                db.execute("INSERT INTO edges VALUES(?,?,?)", (delta["id"], delta["parent"], delta["child"]))
            else:
                db.execute("DELETE FROM edges WHERE id=?", (delta["id"],))
        db.execute("UPDATE metadata SET value=? WHERE key='head'", (revision,))
        return revision

    def _broken(self):
        return bool(self.error)

    def note(self, scope):
        if scope not in SCOPES or self._broken():
            return ""
        try:
            db = self._connect()
            try:
                row = db.execute("SELECT content FROM nodes WHERE id=?", (SCOPE_NODES[scope],)).fetchone()
                return row[0] if row else ""
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return ""

    def context(self, mode):
        if self._broken():
            return {}
        result = {}
        try:
            db = self._connect()
            try:
                rows = dict(db.execute("SELECT id, content FROM nodes WHERE kind='pin'"))
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return {}
        all_note = rows.get(SCOPE_NODES["all"], "")
        if all_note:
            result["all"] = all_note
        if mode in SCOPES[1:]:
            scoped = rows.get(SCOPE_NODES[mode], "")
            if scoped:
                result[mode] = scoped
        return result

    def save(self, scope, original, text, *, author="user", model=""):
        if scope not in SCOPES:
            return "Unknown memory scope."
        if self._broken():
            return self.error
        text = (text or "").strip()
        if len(text) > LIMIT:
            return f"Pinned notes are limited to {LIMIT} characters."
        node = SCOPE_NODES[scope]
        try:
            db = self._connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT content FROM nodes WHERE id=?", (node,)).fetchone()
                if row is None:
                    db.rollback()
                    return "Memory storage is damaged."
                current = row[0]
                if current != (original or "").strip():
                    db.rollback()
                    return "The note changed since you started editing. Reload it before saving."
                if current == text:
                    db.rollback()
                    return ""
                title = SCOPE_TITLES[scope]
                if not text:
                    summary = f"Cleared {title} note"
                elif not current:
                    summary = f"Added {title} note"
                else:
                    summary = f"Edited {title} note"
                self._commit(db, {node: text}, author, model, summary)
                db.commit()
                return ""
            except MemoryError as error:
                db.rollback()
                return str(error)
            except sqlite3.Error:
                db.rollback()
                return "Could not save the pinned note."
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return "Could not save the pinned note."

    def history(self):
        if self._broken():
            return []
        try:
            db = self._connect()
            try:
                revisions = db.execute(
                    "SELECT id, created_at, author, model, summary, reverts FROM revisions ORDER BY rowid DESC LIMIT 50"
                ).fetchall()
                result = []
                head_row = db.execute("SELECT value FROM metadata WHERE key='head'").fetchone()
                current_head = head_row[0] if head_row else ""
                for rev_id, created, author, model, summary, reverts in revisions:
                    changes = []
                    undoable = True
                    rows = db.execute(
                        """SELECT c.before_text, c.after_text, n.title, n.last_revision
                           FROM changes c JOIN nodes n ON n.id=c.node_id WHERE c.revision_id=?""",
                        (rev_id,)).fetchall()
                    renames = db.execute(
                        """SELECT t.before_title, t.after_title, n.last_revision
                           FROM title_changes t JOIN nodes n ON n.id=t.node_id WHERE t.revision_id=?""",
                        (rev_id,)).fetchall()
                    for before, after, title, last in rows + [(b, a, f'Rename "{b}"', last) for b, a, last in renames]:
                        changes.append({"title": title, "before": before, "after": after})
                        if last != rev_id:
                            undoable = False
                    structural = db.execute(
                        """SELECT g.child, g.added, pn.title, cn.title
                           FROM graph_changes g
                           JOIN nodes pn ON pn.id=g.parent JOIN nodes cn ON cn.id=g.child
                           WHERE g.revision_id=? ORDER BY g.rowid""",
                        (rev_id,)).fetchall()
                    for child, added, ptitle, ctitle in structural:
                        if added:
                            label = f'Link "{ctitle}" under "{ptitle}"'
                            after_text = ""
                            creation = db.execute(
                                "SELECT initial_text FROM node_creations WHERE node_id=? AND revision_id=?",
                                (child, rev_id)).fetchone()
                            if creation is not None:
                                label = f'Create "{ctitle}" in "{ptitle}"'
                                after_text = creation[0]
                            changes.append({"title": label, "before": "", "after": after_text})
                        else:
                            changes.append({"title": f'Removed link "{ctitle}" under "{ptitle}"', "before": "", "after": "(removed)"})
                    if structural and rev_id != current_head:
                        undoable = False
                    result.append({
                        "id": rev_id, "createdAt": created, "summary": summary,
                        "author": author, "model": model, "reverts": reverts or "",
                        "changes": changes, "canUndo": undoable and bool(rows or renames or structural),
                    })
                return result
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return []

    def undo(self, revision_id):
        if self._broken():
            return self.error
        try:
            db = self._connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT summary FROM revisions WHERE id=?", (revision_id,)).fetchone()
                if row is None:
                    db.rollback()
                    return "That memory revision is unknown."
                changes = db.execute(
                    "SELECT node_id, before_text FROM changes WHERE revision_id=?", (revision_id,)).fetchall()
                renames = db.execute(
                    "SELECT node_id, before_title FROM title_changes WHERE revision_id=?", (revision_id,)).fetchall()
                structural = db.execute(
                    "SELECT edge_id, parent, child, added FROM graph_changes WHERE revision_id=? ORDER BY rowid",
                    (revision_id,)).fetchall()
                if not changes and not renames and not structural:
                    db.rollback()
                    return "That memory revision has no changes to undo."
                for node_id, title in renames:
                    if db.execute("""SELECT 1 FROM edges e JOIN edges s ON s.parent=e.parent
                                     JOIN nodes n ON n.id=s.child WHERE e.child=? AND s.child<>? AND n.title=?""",
                                  (node_id, node_id, title)).fetchone():
                        db.rollback()
                        return f'Another record in the same folder is now named "{title}". Rename it first.'
                for node_id, _before in changes + renames:
                    last = db.execute("SELECT last_revision FROM nodes WHERE id=?", (node_id,)).fetchone()
                    if last is None or last[0] != revision_id:
                        db.rollback()
                        return "A newer revision touched this note. Review its history before making changes."
                reverse_deltas = []
                if structural:
                    head = db.execute("SELECT value FROM metadata WHERE key='head'").fetchone()[0]
                    if head != revision_id:
                        db.rollback()
                        return "A newer revision touched this note. Review its history before making changes."
                    created_here = {row[0] for row in db.execute(
                        "SELECT node_id FROM node_creations WHERE revision_id=?", (revision_id,))}
                    current = {row[0]: (row[1], row[2]) for row in db.execute("SELECT id, parent, child FROM edges")}
                    final = dict(current)
                    inverse = []
                    for edge_id, parent, child, added in reversed(structural):
                        if added:
                            if edge_id not in current:
                                db.rollback()
                                return "A newer revision touched this note. Review its history before making changes."
                            final.pop(edge_id, None)
                            inverse.append({"id": edge_id, "parent": parent, "child": child, "added": False})
                        else:
                            if edge_id in current:
                                db.rollback()
                                return "A newer revision touched this note. Review its history before making changes."
                            final[edge_id] = (parent, child)
                            inverse.append({"id": edge_id, "parent": parent, "child": child, "added": True})
                    for delta in inverse:
                        if delta["added"] or delta["child"] in created_here:
                            continue
                        remaining = sum(1 for p, c in final.values() if c == delta["child"])
                        if remaining == 0:
                            db.rollback()
                            return "Undoing this would detach a note. Review its history before making changes."
                    reverse_deltas = inverse
                updates = {node_id: before for node_id, before in changes}
                self._commit(db, updates, "user", "", "Undo: " + row[0], reverts=revision_id,
                             edge_deltas=reverse_deltas, titles=dict(renames))
                db.commit()
                return ""
            except MemoryError as error:
                db.rollback()
                return str(error)
            except sqlite3.Error:
                db.rollback()
                return "Could not undo the memory change."
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return "Could not undo the memory change."

    def head(self):
        if self._broken():
            return ""
        try:
            db = self._connect()
            try:
                row = db.execute("SELECT value FROM metadata WHERE key='head'").fetchone()
                return row[0] if row else ""
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return ""

    def inspect_node(self, node_id):
        if self._broken():
            return None
        try:
            db = self._connect()
            try:
                row = db.execute("SELECT id, kind, title, content FROM nodes WHERE id=?", (str(node_id),)).fetchone()
                if row is None:
                    return None
                children = db.execute(
                    """SELECT n.id, n.title, n.kind FROM edges e JOIN nodes n ON n.id=e.child
                       WHERE e.parent=? ORDER BY n.rowid""", (row[0],)).fetchall()
                parents = db.execute(
                    """SELECT n.id, n.title, n.kind FROM edges e JOIN nodes n ON n.id=e.parent
                       WHERE e.child=? ORDER BY n.rowid""", (row[0],)).fetchall()
                return {"id": row[0], "kind": row[1], "title": row[2], "text": row[3],
                        "children": [{"id": c[0], "title": c[1], "kind": c[2]} for c in children],
                        "parents": [{"id": p[0], "title": p[1], "kind": p[2]} for p in parents]}
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return None

    def graph_map(self, *, about=False):
        """Local graph of reachable nodes; with about, each node also has the first line of its text."""
        if self._broken():
            return {"nodes": [], "edges": []}
        try:
            db = self._connect()
            try:
                rows = db.execute(
                    """WITH RECURSIVE reach(id) AS (
                         SELECT 'root' UNION
                         SELECT e.child FROM edges e JOIN reach r ON e.parent=r.id)
                       SELECT n.id, n.title, n.kind,
                              CASE WHEN ? THEN substr(ltrim(n.content), 1, 300) END
                       FROM nodes n JOIN reach r ON n.id=r.id""", (about,)).fetchall()
                edges = db.execute(
                    """WITH RECURSIVE reach(id) AS (
                         SELECT 'root' UNION
                         SELECT e.child FROM edges e JOIN reach r ON e.parent=r.id)
                       SELECT e.parent, e.child FROM edges e
                       WHERE e.parent IN (SELECT id FROM reach) AND e.child IN (SELECT id FROM reach)""").fetchall()
                nodes = []
                for node_id, title, kind, text in rows:
                    node = {"id": node_id, "title": title, "kind": kind}
                    lines = (text or "").strip().splitlines()
                    if lines:  # mark a cut line or hidden text so a partial line is not read as the whole record
                        more = len(lines[0]) > 120 or len(lines) > 1 or len(text) >= 300
                        node["about"] = lines[0][:120].rstrip() + (" …" if more else "")
                    nodes.append(node)
                return {"nodes": nodes,
                        "edges": [{"parent": e[0], "child": e[1]} for e in edges]}
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return {"nodes": [], "edges": []}

    def _snapshot(self, db):
        nodes = {row[0]: {"kind": row[1], "title": row[2], "content": row[3]}
                 for row in db.execute("SELECT id, kind, title, content FROM nodes")}
        edges = {row[0]: (row[1], row[2]) for row in db.execute("SELECT id, parent, child FROM edges")}
        return nodes, edges

    def _validate_ops(self, db, ops, opened):
        """Validate proposal ops against an in-transaction snapshot. Returns normalized plan or raises MemoryError."""
        if not isinstance(ops, list) or not 1 <= len(ops) <= 8:
            raise MemoryError("The proposal must contain between 1 and 8 changes.")
        nodes, edges = self._snapshot(db)
        edge_pairs = set(edges.values())
        known = set(opened or []) | {ROOT}
        listed = {node for pair in edges.values() if known & set(pair) for node in pair}  # shown by memory_read
        seen_new = {}
        seen_ops = set()
        updates = {}
        titles = {}
        creates = []
        edge_deltas = []
        review = []

        def resolve(ref):
            if isinstance(ref, str) and ref in seen_new:
                return seen_new[ref]
            return ref

        def is_open(ref):
            return ref in known or ref in seen_new.values()

        def check_destination(parent, title):
            if parent == PINNED or parent in SCOPE_NODES.values():
                scope = "all, normal, teach or guide" if parent == PINNED else parent.removeprefix("pin:")
                raise MemoryError(f'{parent} cannot contain new records. Use parent "root" for a top-level '
                                  'record or the requested folder ID for a nested record. '
                                  f'Only preferences use the pin operation with scope {scope} and full text.')
            if any(nodes[child]["title"] == title for p, child in edge_pairs if p == parent):
                raise MemoryError("A node with that title already exists there.")

        def ancestors(start, pairs):
                            # walk upward via parent links
            result = set()
            stack = [start]
            while stack:
                current = stack.pop()
                for p, c in pairs:
                    if c == current and p not in result:
                        result.add(p)
                        stack.append(p)
            return result

        future_links = {}
        for future in ops:
            if isinstance(future, dict) and future.get("op") == "link" and isinstance(future.get("target"), str):
                future_links[future["target"]] = future_links.get(future["target"], 0) + 1
        moved_nodes = {op["target"] for op in ops if isinstance(op, dict) and op.get("op") == "unlink"
                       and isinstance(op.get("target"), str) and op["target"] in future_links}
        creation_edges = set()
        batch_edges = {}  # (parent, child) -> edge_id, including pre-existing and batch-created
        for edge_id, pair in edges.items():
            batch_edges[pair] = edge_id
        written_nodes = set()
        batch_linked = set()
        batch_unlinked = set()
        for op in ops:
            if not isinstance(op, dict):
                raise MemoryError("Every proposed change must be an object.")
            if not isinstance(op.get("op"), str):
                raise MemoryError("Every proposed change needs an op field.")
            key = json.dumps(op, sort_keys=True)
            if key in seen_ops:
                raise MemoryError("The proposal contains a duplicate change.")
            seen_ops.add(key)
            kind = op["op"]
            if kind == "pin":
                scope = op.get("scope")
                text = op.get("text")
                if scope not in SCOPES or not isinstance(text, str):
                    raise MemoryError("The proposal contains an invalid pin change.")
                node = SCOPE_NODES[scope]
                if node not in known:
                    step = node if PINNED in known else f"{PINNED}, then {node}"
                    raise MemoryError(f"The pin destination was not opened first. Open {step} before proposing the change.")
                text = text.strip()
                if len(text) > LIMIT:
                    raise MemoryError("Pinned notes are limited to 1200 characters.")
                if node in written_nodes:
                    raise MemoryError("The proposal writes the same node twice.")
                before = updates.get(node, nodes[node]["content"])
                if before == text:
                    raise MemoryError("The proposal does not change anything.")
                updates[node] = text
                written_nodes.add(node)
                review.append({"action": "pin", "label": f"Pin ({SCOPE_TITLES[scope]})",
                               "title": SCOPE_TITLES[scope], "before": before, "after": text or "(cleared)"})
            elif kind == "create":
                temp = op.get("id")
                parent = resolve(op.get("parent"))
                nkind = op.get("kind")
                title = op.get("title")
                text = op.get("text", "")
                if not isinstance(temp, str) or not temp.strip() or len(temp) > 60:
                    raise MemoryError("A new node needs a short id, e.g. \"wikipedia_lookups\".")
                if temp in seen_new or temp in nodes:
                    raise MemoryError("The new id %r is already used. Pick another id." % temp)
                if nkind not in CREATE_KINDS:
                    raise MemoryError("A new node's kind must be folder, note or skill.")
                if not isinstance(title, str) or not title.strip() or len(title.strip()) > TITLE_LIMIT:
                    raise MemoryError("A new node needs a title of 1-%d characters." % TITLE_LIMIT)
                if not isinstance(text, str) or len(text) > CONTENT_LIMIT:
                    raise MemoryError("A new node's text must be a string of at most %d characters." % CONTENT_LIMIT)
                if not isinstance(parent, str):
                    raise MemoryError("A new node needs a parent id.")
                if not is_open(parent):
                    shown = str(parent)[:60]
                    raise MemoryError("A new node's destination %r was not opened first. Use the exact opened parent id (root is the Memory root), not its title." % shown)
                if parent not in nodes:
                    raise MemoryError("A new node's destination does not exist.")
                title = title.strip()
                check_destination(parent, title)
                canonical = str(uuid.uuid4())
                seen_new[temp] = canonical
                edge_id = str(uuid.uuid4())
                nodes[canonical] = {"id": canonical, "kind": nkind, "title": title, "content": text}
                creates.append(nodes[canonical])
                creation_edges.add(edge_id)
                edge_deltas.append({"id": edge_id, "parent": parent, "child": canonical, "added": True, "creation": True})
                edge_pairs.add((parent, canonical))
                batch_edges[(parent, canonical)] = edge_id
                parent_title = nodes[parent]["title"]
                review.append({"action": "create", "label": f'Create {nkind} "{title}" in "{parent_title}"',
                               "title": title, "before": "", "after": text or "(empty)", "destination": parent_title})
            elif kind == "edit":
                node = resolve(op.get("id"))
                text, title = op.get("text"), op.get("title")
                if (not isinstance(node, str) or text is None and title is None
                        or text is not None and (not isinstance(text, str) or len(text) > CONTENT_LIMIT)
                        or title is not None and (not isinstance(title, str) or not 0 < len(title.strip()) <= TITLE_LIMIT)):
                    raise MemoryError("An edit needs the record id and a new title (1-%d characters), new text, "
                                      "or both." % TITLE_LIMIT)
                if node in SCOPE_NODES.values():
                    raise MemoryError("Use the pin operation with scope all, normal, teach or guide and full replacement text, not edit. Do not create substitute notes.")
                if node in BUILTIN:
                    raise MemoryError("Built-in memory nodes cannot be edited this way.")
                if node in seen_new.values():
                    raise MemoryError("Put the complete text in the create operation. Edit only existing opened records.")
                if node not in nodes or not is_open(node):
                    raise MemoryError("An edit target was not opened first.")
                if node in written_nodes:
                    raise MemoryError("The proposal writes the same node twice.")
                before, old = updates.get(node, nodes[node]["content"]), nodes[node]["title"]
                text, title = before if text is None else text, old if title is None else title.strip()
                if before == text and old == title:
                    if node in moved_nodes:
                        continue  # a redundant edit inside a structural move changes nothing
                    raise MemoryError("The proposal does not change anything.")
                if old != title:
                    parents = {p for p, c in edge_pairs if c == node}
                    if any(nodes[c]["title"] == title for p, c in edge_pairs if p in parents and c != node):
                        raise MemoryError("A node with that title already exists there.")
                    titles[node] = nodes[node]["title"] = title
                if before != text:
                    updates[node] = text
                written_nodes.add(node)
                label = (f'Edit "{old}"' if old == title else f'Rename "{old}" to "{title}"'
                         + (" and edit it" if before != text else ""))
                review.append({"action": "edit", "label": label, "title": title,
                               "before": before if before != text else old, "after": text if before != text else title})
            elif kind in ("link", "unlink"):
                raw_target = op.get("target")
                if kind == "link" and isinstance(raw_target, str):
                    future_links[raw_target] = max(0, future_links.get(raw_target, 0) - 1)
                parent = resolve(op.get("parent"))
                target = resolve(op.get("target"))
                if not isinstance(parent, str) or not isinstance(target, str) or parent == target:
                    raise MemoryError('A link change needs "parent" (the record to link under) and a different "target".')
                if not (is_open(parent) or parent in listed):
                    shown = str(parent)[:60]
                    pending_ids = seen_new.values()
                    creation_note = " Creation already includes its parent link." if target in pending_ids or parent in pending_ids else ""
                    raise MemoryError("The link parent %r was not in any memory_read result. Use its exact id, not its title." % shown + creation_note)
                if not (is_open(target) or target in listed):
                    shown = str(target)[:60]
                    raise MemoryError("The link target %r was not in any memory_read result. Use its exact id, not its title." % shown)
                if target in BUILTIN:
                    raise MemoryError("Built-in memory nodes cannot be linked elsewhere.")
                if parent not in nodes or target not in nodes:
                    raise MemoryError("A link endpoint does not exist.")
                pair = (parent, target)
                ptitle = nodes[parent]["title"]
                ttitle = nodes[target]["title"]
                if kind == "link":
                    if pair in batch_unlinked:
                        raise MemoryError("The proposal contains conflicting link changes.")
                    if pair in edge_pairs:
                        raise MemoryError("That link already exists.")
                    if (target, parent) in batch_linked:
                        raise MemoryError("This proposal links those records both ways. Keep only one of the two "
                                          "links: memory_read lists both children and parents.")
                    if (target, parent) in edge_pairs:
                        raise MemoryError("Those records are already linked the other way, which is enough: "
                                          "memory_read lists both children and parents.")
                    if target in ancestors(parent, edge_pairs) or parent == target:
                        raise MemoryError("That link would create a cycle.")
                    check_destination(parent, ttitle)
                    edge_id = str(uuid.uuid4())
                    edge_deltas.append({"id": edge_id, "parent": parent, "child": target, "added": True})
                    edge_pairs.add(pair)
                    batch_edges[pair] = edge_id
                    batch_linked.add(pair)
                    review.append({"action": "link", "label": f'Link "{ttitle}" under "{ptitle}"',
                                   "title": ttitle, "before": "", "after": ptitle})
                else:
                    if pair in batch_linked:
                        raise MemoryError("The proposal contains conflicting link changes.")
                    if pair not in edge_pairs:
                        raise MemoryError("That link does not exist.")
                    if target in BUILTIN:
                        raise MemoryError("Built-in memory structure cannot be changed.")
                    remaining = (sum(1 for p, c in edge_pairs if c == target) - 1
                                 + (future_links.get(raw_target, 0) if isinstance(raw_target, str) else 0))
                    if remaining == 0:
                        raise MemoryError("A node cannot lose its only parent.")
                    edge_id = batch_edges.get(pair)
                    if edge_id is None:
                        raise MemoryError("That link does not exist.")
                    if edge_id in creation_edges:
                        raise MemoryError("A new node's initial parent link cannot be removed in the same proposal. Create it directly in the final destination instead.")
                    edge_deltas.append({"id": edge_id, "parent": parent, "child": target, "added": False})
                    edge_pairs.discard(pair)
                    batch_unlinked.add(pair)
                    review.append({"action": "unlink", "label": f'Remove link "{ttitle}" under "{ptitle}"',
                                   "title": ttitle, "before": ptitle, "after": "(removed)"})
            elif kind == "delete":
                node = resolve(op.get("id"))
                if node not in nodes or node in BUILTIN or node in seen_new.values():
                    raise MemoryError("That node cannot be deleted.")
                if not is_open(node):
                    raise MemoryError("Open the node before deleting it.")
                for pair in [pair for pair in edge_pairs if pair[1] == node]:
                    edge_deltas.append({"id": batch_edges[pair], "parent": pair[0], "child": node, "added": False})
                    edge_pairs.discard(pair)
                review.append({"action": "delete", "label": f'Delete "{nodes[node]["title"]}"',
                               "title": nodes[node]["title"], "before": nodes[node]["content"], "after": "(deleted)"})
            else:
                raise MemoryError("The proposal contains an unknown change.")
        if not updates and not titles and not creates and not edge_deltas:
            raise MemoryError("The proposal does not change anything.")
        return {"updates": updates, "titles": titles, "creates": creates, "edge_deltas": edge_deltas, "review": review}

    def prepare(self, ops, opened, head):
        """Validate proposal ops without committing. Returns {review, head} or {'error': ...}."""
        if self._broken():
            return {"error": self.error}
        try:
            db = self._connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT value FROM metadata WHERE key='head'").fetchone()
                current = current[0] if current else ""
                if current != (head or ""):
                    db.rollback()
                    return {"error": "Memory changed since this proposal was drafted. Start a new review."}
                try:
                    plan = self._validate_ops(db, ops, opened)
                except MemoryError as error:
                    db.rollback()
                    return {"error": str(error)}
                db.rollback()  # never commit preview mutations
                return {"review": plan["review"], "head": current}
            except sqlite3.Error:
                db.rollback()
                return {"error": "Memory storage is unavailable."}
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return {"error": "Memory storage is unavailable."}

    def apply(self, ops, opened, head, author="agent-approved", model="", *, book=None):
        """Re-validate inside the write transaction and commit exactly the validated ops.
        book is a UI-only link plan ({path,mtime_ns,size,start,visual}) — never a
        model-originated operation: it attaches a private file mapping to exactly
        one newly created node inside the same transaction. The path lives only
        in the private table, never in note content."""
        if self._broken():
            return self.error
        try:
            db = self._connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT value FROM metadata WHERE key='head'").fetchone()
                current = current[0] if current else ""
                if current != (head or ""):
                    db.rollback()
                    return "Memory changed since this proposal was drafted. Start a new review."
                try:
                    plan = self._validate_ops(db, ops, opened)
                except MemoryError as error:
                    db.rollback()
                    return str(error)
                if book is not None and len(plan["creates"]) != 1:
                    db.rollback()
                    return "A textbook link requires exactly one new memory note."
                count = len(plan["review"])
                summary = "Memory chat: " + (plan["review"][0]["label"] if count == 1 else f"{count} changes")
                self._commit(db, plan["updates"], author, model, summary,
                             creates=plan["creates"], edge_deltas=plan["edge_deltas"], titles=plan["titles"])
                if book is not None:
                    node_id = plan["creates"][0]["id"]
                    db.execute("INSERT INTO book_refs VALUES(?,?,?,?,?,?)",
                               (node_id, str(book.get("path", "")), int(book.get("mtime_ns") or 0),
                                int(book.get("size") or 0), int(book.get("start") or 1),
                                1 if book.get("visual") else 0))
                db.commit()
                return ""
            except MemoryError as error:
                db.rollback()
                return str(error)
            except sqlite3.Error:
                db.rollback()
                return "Could not save the memory changes."
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return "Could not save the memory changes."


    def book_ref_entries(self):
        """Every linked-textbook mapping with its node title, for duplicate
        detection when linking. Local use only: paths never enter prompts."""
        if self._broken():
            return []
        try:
            db = self._connect()
            try:
                rows = db.execute(
                    """WITH RECURSIVE reach(id) AS (
                         SELECT 'root' UNION
                         SELECT e.child FROM edges e JOIN reach r ON e.parent=r.id)
                       SELECT b.node_id, n.title, b.path, b.start, b.size, b.mtime_ns
                       FROM book_refs b JOIN nodes n ON n.id=b.node_id
                       WHERE b.node_id IN (SELECT id FROM reach)""").fetchall()
                return [{"id": row[0], "title": row[1], "path": row[2],
                         "start": row[3], "size": row[4], "mtime_ns": row[5]} for row in rows]
            except sqlite3.Error:
                return []
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return []

    def count_book_refs(self, path):
        """How many memory notes link to this exact file path."""
        if self._broken():
            return 0
        try:
            db = self._connect()
            try:
                row = db.execute("SELECT COUNT(*) FROM book_refs WHERE path=?", (str(path),)).fetchone()
                return int(row[0]) if row else 0
            except sqlite3.Error:
                return 0
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return 0

    def children(self, node_id):
        if self._broken():
            return []
        try:
            db = self._connect()
            try:
                rows = db.execute(
                    """SELECT n.id, n.title, n.kind, n.content FROM edges e
                       JOIN nodes n ON n.id=e.child WHERE e.parent=? ORDER BY n.rowid""",
                    (node_id,)).fetchall()
                return [{"id": row[0], "title": row[1], "kind": row[2], "content": row[3]} for row in rows]
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return []
