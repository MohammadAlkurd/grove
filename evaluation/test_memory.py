import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from desktop.memory import PinnedMemory

NOTE_ALL = "Prefer metric units."
NOTE_TEACH = "Use short worked examples."


class MemoryStoreTest(unittest.TestCase):
    def make(self, directory):
        return PinnedMemory(Path(directory) / "memory.db")

    def test_save_restart_and_scoping(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            self.assertEqual(store.save("all", "", NOTE_ALL), "")
            self.assertEqual(store.save("teach", "", NOTE_TEACH), "")
            fresh = self.make(directory)
            self.assertEqual(fresh.note("all"), NOTE_ALL)
            self.assertEqual(fresh.note("teach"), NOTE_TEACH)
            teach = fresh.context("teach")
            self.assertEqual(teach, {"all": NOTE_ALL, "teach": NOTE_TEACH})
            guide = fresh.context("guide")
            self.assertEqual(guide, {"all": NOTE_ALL})
            self.assertNotIn("teach", guide)
            self.assertEqual(fresh.context("normal"), {"all": NOTE_ALL})
            mode = stat.S_IMODE(os.stat(fresh.path).st_mode)
            self.assertEqual(mode, 0o600)

    def test_stale_baseline_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            self.assertEqual(store.save("all", "", NOTE_ALL), "")
            error = store.save("all", "wrong baseline", "replacement")
            self.assertIn("changed", error)
            self.assertEqual(store.note("all"), NOTE_ALL)
            self.assertEqual(store.save("all", NOTE_ALL, "replacement"), "")
            self.assertEqual(store.note("all"), "replacement")

    def test_clear_and_limit_and_unrelated_scope_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            store.save("all", "", NOTE_ALL)
            store.save("guide", "", "Guide note")
            self.assertIn("1200", store.save("all", NOTE_ALL, "x" * 1201))
            self.assertEqual(store.save("all", NOTE_ALL, ""), "")
            self.assertEqual(store.note("all"), "")
            self.assertEqual(store.note("guide"), "Guide note")
            self.assertNotIn("all", store.context("teach"))

    def test_corrupt_legacy_fails_closed_without_clobber(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "pinned.json"
            legacy.write_text("not json{")
            store = self.make(directory)
            self.assertIn("damaged", store.error)
            self.assertEqual(store.note("all"), "")
            self.assertEqual(store.context("teach"), {})
            self.assertIn("damaged", store.save("all", "", NOTE_ALL))
            # never rewritten or deleted, no db left behind
            self.assertEqual(legacy.read_text(), "not json{")
            self.assertFalse((Path(directory) / "memory.db").exists())
            legacy.write_text(json.dumps(["not", "a", "dict"]))
            store = self.make(directory)
            self.assertIn("damaged", store.error)
            # valid legacy imports once as a single revision with multi-note changes
            legacy.write_text(json.dumps({"all": NOTE_ALL, "teach": NOTE_TEACH}))
            store = self.make(directory)
            self.assertEqual(store.error, "")
            self.assertEqual(store.note("all"), NOTE_ALL)
            history = store.history()
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["author"], "import")
            self.assertEqual(len(history[0]["changes"]), 2)
            # original bytes untouched
            self.assertEqual(json.loads(legacy.read_text()), {"all": NOTE_ALL, "teach": NOTE_TEACH})

    def test_no_reimport_after_clear_and_device_id_stable(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "pinned.json"
            legacy.write_text(json.dumps({"all": NOTE_ALL}))
            store = self.make(directory)
            self.assertEqual(len(store.history()), 1)
            db = sqlite3.connect(str(Path(directory) / "memory.db"))
            device = db.execute("SELECT value FROM metadata WHERE key='device'").fetchone()[0]
            parents = db.execute("SELECT COUNT(*) FROM revision_parents").fetchone()[0]
            db.close()
            self.assertTrue(device)
            self.assertEqual(parents, 0)  # first revision has no parent
            self.assertEqual(store.save("all", NOTE_ALL, ""), "")  # clear the note
            fresh = self.make(directory)
            # no repeated import even though the pin was cleared and legacy still exists
            self.assertEqual(fresh.note("all"), "")
            self.assertEqual(len(fresh.history()), 2)
            db = sqlite3.connect(str(Path(directory) / "memory.db"))
            self.assertEqual(db.execute("SELECT value FROM metadata WHERE key='device'").fetchone()[0], device)
            heads = db.execute("SELECT parent_id FROM revision_parents").fetchall()
            db.close()
            self.assertTrue(heads)  # later revisions chain to their parent

    def test_noop_and_stale_across_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            self.assertEqual(store.save("all", "", NOTE_ALL), "")
            count = len(store.history())
            self.assertEqual(store.save("all", NOTE_ALL, NOTE_ALL), "")  # no-op, no revision
            self.assertEqual(len(store.history()), count)
            other = self.make(directory)
            self.assertEqual(other.save("all", NOTE_ALL, "other write"), "")
            error = store.save("all", NOTE_ALL, "stale write")
            self.assertIn("changed", error)
            self.assertEqual(store.note("all"), "other write")

    def test_undo_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            store.save("all", "", NOTE_ALL)
            store.save("teach", "", NOTE_TEACH)
            history = store.history()
            teach_rev, all_rev = history[0], history[1]
            # undoing the older all-note revision is stale-blocked? no: unrelated node, allowed
            self.assertEqual(store.undo(all_rev["id"]), "")
            self.assertEqual(store.note("all"), "")
            self.assertEqual(store.note("teach"), NOTE_TEACH)
            # inverse is a new revision referencing the reverted one
            latest = store.history()[0]
            self.assertTrue(latest["summary"].startswith("Undo:"))
            self.assertEqual(latest["reverts"], all_rev["id"])
            # undo of undo restores
            self.assertEqual(store.undo(latest["id"]), "")
            self.assertEqual(store.note("all"), NOTE_ALL)
            # now the original teach undo is stale-blocked because teach unchanged is fine,
            # but re-undoing the same all revision is stale after newer changes
            stale = store.undo(all_rev["id"])
            self.assertIn("newer", stale)
            self.assertIn("unknown", store.undo("no-such-revision"))

    def test_undo_same_node_stale_after_later_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            store.save("all", "", NOTE_ALL)
            first = store.history()[0]["id"]
            store.save("all", NOTE_ALL, "second version")
            self.assertIn("newer", store.undo(first))
            # undoing the latest is fine
            latest = store.history()[0]
            self.assertEqual(store.undo(latest["id"]), "")
            self.assertEqual(store.note("all"), NOTE_ALL)

    def test_agent_attribution(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            store.save("all", "", NOTE_ALL, author="agent-approved", model="demo/model")
            latest = store.history()[0]
            self.assertEqual(latest["author"], "agent-approved")
            self.assertEqual(latest["model"], "demo/model")

    def test_children_seeded_graph(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            root = {child["id"]: child for child in store.children("root")}
            self.assertEqual(set(root), {"pinned", "skills"})
            pinned = store.children("pinned")
            self.assertEqual([child["id"] for child in pinned], ["pin:all", "pin:normal", "pin:teach", "pin:guide"])
            self.assertEqual(store.children("skills"), [])
            store.save("teach", "", NOTE_TEACH)
            pin = {child["id"]: child for child in store.children("pinned")}
            self.assertEqual(pin["pin:teach"]["content"], NOTE_TEACH)
            self.assertEqual(pin["pin:teach"]["kind"], "pin")

    def test_missing_device_metadata_fails_closed(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            self.assertEqual(store.error, "")
            db = sqlite3.connect(str(Path(directory) / "memory.db"))
            db.execute("DELETE FROM metadata WHERE key='device'")
            db.commit()
            db.close()
            broken = self.make(directory)
            self.assertIn("damaged", broken.error)
            self.assertEqual(broken.note("all"), "")

    def test_import_all_or_none_on_invalid_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "pinned.json"
            legacy.write_text(json.dumps({"all": NOTE_ALL, "bogus-scope": "x"}))
            store = self.make(directory)
            self.assertIn("damaged", store.error)
            # nothing imported partially, no database left behind
            self.assertFalse((Path(directory) / "memory.db").exists())
            self.assertEqual(store.history(), [])
            self.assertEqual(store.note("all"), "")
            # fixing the legacy file allows a clean one-shot import
            legacy.write_text(json.dumps({"all": NOTE_ALL, "bogus-scope": None}))
            store = self.make(directory)
            self.assertIn("damaged", store.error)  # non-string values rejected too
            legacy.write_text(json.dumps({"all": NOTE_ALL, "teach": NOTE_TEACH}))
            store = self.make(directory)
            self.assertEqual(store.error, "")
            history = store.history()
            self.assertEqual(len(history), 1)
            self.assertEqual(len(history[0]["changes"]), 2)

    def test_unsupported_version_fails_closed(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            store.save("all", "", NOTE_ALL)
            db = sqlite3.connect(str(Path(directory) / "memory.db"))
            db.execute("PRAGMA user_version=99")
            db.close()
            broken = self.make(directory)
            self.assertIn("unsupported", broken.error)
            self.assertEqual(broken.note("all"), "")
            self.assertIn("unsupported", broken.save("all", "", "x"))


class BridgePinTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_bridge(self, directory):
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(directory) / "memory.db")
        return ChatBridge(memory=memory), memory

    def wait_pin(self, bridge, events, timeout=8):
        from PySide6.QtTest import QTest
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(30)
            if events:
                return events[0]
        raise AssertionError("pinProposal never emitted")

    def test_pinned_slots_and_context(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            self.assertEqual(bridge.savePin("all", "", NOTE_ALL), "")
            self.assertEqual(bridge.savePin("teach", "", NOTE_TEACH), "")
            self.assertEqual(bridge.pinnedNote("all"), NOTE_ALL)
            self.assertEqual(bridge.pinnedContext("teach"), {"all": NOTE_ALL, "teach": NOTE_TEACH})
            self.assertEqual(bridge.pinnedContext("guide"), {"all": NOTE_ALL})
            self.assertEqual(bridge.pinnedContext("normal"), {"all": NOTE_ALL})
            bridge.close()

    def test_propose_request_shape_and_no_autowrite(self):
        """proposePin against a recording mock worker: scoped note only, no history, no write before approval."""
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            bridge.savePin("all", "", NOTE_ALL)
            bridge.savePin("teach", "", NOTE_TEACH)
            events = []
            bridge.pinProposal.connect(lambda text, error: events.append((text, error)))
            written = []
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
            import threading

            class Mock(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())

                def do_POST(self):
                    length = int(self.headers["Content-Length"])
                    body = self.rfile.read(length).decode()
                    written.append(json.loads(body))
                    reply = json.dumps({"text": NOTE_TEACH + " Also prefer diagrams."})
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    first = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
                    self.wfile.write(b"data: " + first.encode() + b"\n\n")

            server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                bridge.proposePin({"api": "openai", "port": server.server_port}, "demo", "teach", "add diagram preference")
                text, error = self.wait_pin(bridge, events)
                self.assertEqual(error, "")
                self.assertIn("diagrams", text)
                self.assertEqual(len(written), 1)
                turn = written[0]
                self.assertEqual(len(turn["messages"]), 2)  # system + request only, no history
                system = turn["messages"][0]
                self.assertEqual(system["role"], "system")
                self.assertIn("Propose one edit", system["content"])
                context = json.loads(system["content"].split("Local context:\n", 1)[1])
                self.assertEqual(context, {"scope": "teach", "original": NOTE_TEACH})
                self.assertEqual(turn["messages"][-1], {"role": "user", "content": "add diagram preference"})
                # nothing written before approval
                self.assertEqual(memory.note("teach"), NOTE_TEACH)
                # applying persists and leaves unrelated scopes unchanged
                self.assertEqual(memory.save("teach", NOTE_TEACH, text), "")
                self.assertEqual(memory.note("teach"), text)
                self.assertEqual(memory.note("all"), NOTE_ALL)
            finally:
                server.shutdown()
                bridge.close()

    def test_malformed_proposal_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            events = []
            bridge.pinProposal.connect(lambda text, error: events.append((text, error)))
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
            import threading

            class Bad(BaseHTTPRequestHandler):
                reply = "not json at all"

                def log_message(self, *args):
                    pass

                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())

                def do_POST(self):
                    length = int(self.headers["Content-Length"])
                    self.rfile.read(length)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    first = json.dumps({"choices": [{"delta": {"content": self.reply}, "finish_reason": "stop"}]})
                    self.wfile.write(b"data: " + first.encode() + b"\n\n")

            for bad_reply in ["not json at all", json.dumps({"text": "ok", "extra": 1}), json.dumps({"wrong": "shape"})]:
                Bad.reply = bad_reply
                server = ThreadingHTTPServer(("127.0.0.1", 0), Bad)
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    events.clear()
                    bridge.proposePin({"api": "openai", "port": server.server_port}, "demo", "all", "change something")
                    text, error = self.wait_pin(bridge, events)
                    self.assertEqual(text, "")
                    self.assertIn("valid proposal", error)
                    self.assertEqual(memory.note("all"), "")
                finally:
                    server.shutdown()
            Bad.reply = json.dumps({"text": "x" * 1201})
            server = ThreadingHTTPServer(("127.0.0.1", 0), Bad)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                events.clear()
                bridge.proposePin({"api": "openai", "port": server.server_port}, "demo", "all", "change something")
                text, error = self.wait_pin(bridge, events)
                self.assertEqual(text, "")
                self.assertIn("too long", error)
                self.assertNotIn("x" * 100, error)
            finally:
                server.shutdown()
            bridge.close()

    def run_pin_case(self, directory, reply_events, status=200, body_marker=None):
        bridge, memory = self.make_bridge(directory)
        events = []
        bridge.pinProposal.connect(lambda text, error: events.append((text, error)))
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        class Case(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                self.rfile.read(length)
                if status != 200:
                    self.send_response(status)
                    self.end_headers()
                    self.wfile.write(b'{"error": "REMOTE_SECRET_DETAIL"}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for content, finish in reply_events:
                    chunk = json.dumps({"choices": [{"delta": {"content": content}, "finish_reason": finish}]})
                    self.wfile.write(("data: " + chunk + "\n\n").encode())
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Case)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            bridge.proposePin({"api": "openai", "port": server.server_port}, "demo", "all", "Say bazinga before starting a math solution")
            text, error = self.wait_pin(bridge, events)
        finally:
            server.shutdown()
            bridge.close()
        return text, error, memory

    def test_fenced_bazinga_proposal_exact(self):
        with tempfile.TemporaryDirectory() as directory:
            fenced = "```json\n" + json.dumps({"text": "Say bazinga before starting a math solution."}) + "\n```"
            text, error, memory = self.run_pin_case(directory, [(fenced, "stop")])
            self.assertEqual(error, "")
            self.assertEqual(text, "Say bazinga before starting a math solution.")
            self.assertEqual(memory.note("all"), "")  # no write before approval

    def test_bare_json_still_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            bare = json.dumps({"text": "Prefer concise answers."})
            text, error, memory = self.run_pin_case(directory, [(bare, "stop")])
            self.assertEqual(error, "")
            self.assertEqual(text, "Prefer concise answers.")
            self.assertEqual(memory.note("all"), "")

    def test_unchanged_original_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            # empty -> empty must never reach review as an Apply removal
            text, error, memory = self.run_pin_case(directory, [(json.dumps({"text": ""}), "stop")])
            self.assertEqual(text, "")
            self.assertIn("matches the current note", error)

    def test_fenced_with_extra_prose_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            prose = "```json\n" + json.dumps({"text": "Some note."}) + "\n```\nHere is your edit!"
            text, error, memory = self.run_pin_case(directory, [(prose, "stop")])
            self.assertEqual(text, "")
            self.assertIn("valid proposal", error)

    def test_http_status_safe_error(self):
        with tempfile.TemporaryDirectory() as directory:
            text, error, memory = self.run_pin_case(directory, [], status=503)
            self.assertEqual(text, "")
            self.assertTrue(error)
            self.assertNotIn("REMOTE_SECRET_DETAIL", error)
            self.assertEqual(memory.note("all"), "")

    def test_length_completion_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            partial = json.dumps({"text": "incomplete"})[:20]
            text, error, memory = self.run_pin_case(directory, [(partial, "length")])
            self.assertEqual(text, "")
            self.assertIn("output limit", error)


if __name__ == "__main__":
    unittest.main()


class GraphValidationRegressionTest(unittest.TestCase):
    def make(self, directory):
        return PinnedMemory(Path(directory) / "memory.db")

    def _store_with_folder(self, directory):
        store = self.make(directory)
        ops = [{"op": "create", "id": "new1", "parent": "skills", "kind": "folder", "title": "Folder", "text": ""}]
        err = store.apply(ops, {"root", "skills"}, store.head())
        assert err == "", err
        folder = store.children("skills")[0]["id"]
        return store, folder

    def assertRejected(self, store, ops, opened, needle=None):
        result = store.prepare(ops, opened, store.head())
        self.assertIn("error", result)
        self.assertNotIn("review", result)
        if needle:
            self.assertIn(needle, result["error"])

    def test_conflicting_link_unlink_same_pair_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store, folder = self._store_with_folder(directory)
            # give folder a second parent first so the unlink is otherwise legal
            ops = [{"op": "link", "parent": "root", "target": folder}]
            self.assertEqual(store.apply(ops, {"root", "skills", folder}, store.head()), "")
            opened = {"root", "skills", folder}
            ops = [
                {"op": "unlink", "parent": "skills", "target": folder},
                {"op": "link", "parent": "skills", "target": folder},
            ]
            self.assertRejected(store, ops, opened, "conflicting")

    def test_unlink_newly_created_edge_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            opened = {"root", "skills"}
            ops = [
                {"op": "create", "id": "new1", "parent": "skills", "kind": "note", "title": "Note", "text": "body"},
                {"op": "unlink", "parent": "skills", "target": "new1"},
            ]
            self.assertRejected(store, ops, opened)

    def test_multiple_writes_same_node_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            ops = [
                {"op": "pin", "scope": "all", "text": "one"},
                {"op": "pin", "scope": "all", "text": "two"},
            ]
            self.assertRejected(store, ops, {"root", "pin:all"}, "twice")

    def test_nonstring_typed_fields_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            opened = {"root", "skills"}
            bad_title = [{"op": "create", "id": "new1", "parent": "skills", "kind": "note", "title": ["x"], "text": ""}]
            self.assertRejected(store, bad_title, opened)
            bad_text = [{"op": "create", "id": "new1", "parent": "skills", "kind": "note", "title": "T", "text": 42}]
            self.assertRejected(store, bad_text, opened)
            bad_kind = [{"op": "create", "id": "new1", "parent": "skills", "kind": ["note"], "title": "T", "text": ""}]
            self.assertRejected(store, bad_kind, opened)

    def test_invalid_temp_id_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            ops = [{"op": "create", "id": "anything", "parent": "skills", "kind": "note", "title": "T", "text": ""}]
            self.assertRejected(store, ops, {"root", "skills"})

    def test_duplicate_sibling_titles_incl_pending_creates(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make(directory)
            ops = [
                {"op": "create", "id": "new1", "parent": "skills", "kind": "note", "title": "Same", "text": ""},
                {"op": "create", "id": "new2", "parent": "skills", "kind": "note", "title": "Same", "text": ""},
            ]
            self.assertRejected(store, ops, {"root", "skills"}, "already exists")

    def test_history_labels_created_node_after_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            store, folder = self._store_with_folder(directory)
            ops = [{"op": "create", "id": "new1", "parent": folder, "kind": "note", "title": "Lesson", "text": "first"}]
            self.assertEqual(store.apply(ops, {"root", "skills", folder}, store.head()), "")
            note = [c for c in store.children(folder) if c["title"] == "Lesson"][0]["id"]
            ops = [{"op": "edit", "id": note, "text": "second"}]
            self.assertEqual(store.apply(ops, {"root", "skills", folder, note}, store.head()), "")
            history = store.history()
            create_rows = [ch for rev in history for ch in rev["changes"]
                           if ch["title"].startswith('Create "Lesson"')]
            self.assertEqual(len(create_rows), 1, "creation row mislabeled or lost: %r" % history)
            self.assertEqual(create_rows[0]["after"], "first",
                             "creation snapshot must keep initial text after later edits")

    def test_structural_undo_move_at_head(self):
        with tempfile.TemporaryDirectory() as directory:
            store, folder = self._store_with_folder(directory)
            opened = {"root", "skills", folder}
            ops = [{"op": "create", "id": "new1", "parent": folder, "kind": "note", "title": "Note", "text": "x"}]
            self.assertEqual(store.apply(ops, opened, store.head()), "")
            note = [c for c in store.children(folder) if c["title"] == "Note"][0]["id"]
            # move: link first (so the unlink is legal), then unlink the old parent
            ops = [
                {"op": "link", "parent": "skills", "target": note},
                {"op": "unlink", "parent": folder, "target": note},
            ]
            err = store.apply(ops, {"root", "skills", folder, note}, store.head())
            self.assertEqual(err, "")
            self.assertIn(note, [c["id"] for c in store.children("skills")])
            move_rev = store.history()[0]["id"]
            self.assertEqual(store.undo(move_rev), "")
            self.assertIn(note, [c["id"] for c in store.children(folder)])
            self.assertNotIn(note, [c["id"] for c in store.children("skills")])
            # undo of undo re-applies the move
            redo_rev = store.history()[0]["id"]
            self.assertEqual(store.undo(redo_rev), "")
            self.assertIn(note, [c["id"] for c in store.children("skills")])

    def test_structural_undo_rejected_when_not_head(self):
        with tempfile.TemporaryDirectory() as directory:
            store, folder = self._store_with_folder(directory)
            ops = [{"op": "create", "id": "new1", "parent": folder, "kind": "note", "title": "Note", "text": "x"}]
            self.assertEqual(store.apply(ops, {"root", "skills", folder}, store.head()), "")
            create_rev = store.history()[0]["id"]
            self.assertEqual(store.save("all", "", "pin text"), "")
            self.assertNotEqual(store.undo(create_rev), "")
            # the creation is intact: nothing was half-undone
            self.assertEqual(len(store.children(folder)), 1)
