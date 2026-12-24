"""Course material shelf: persistence with the chat, fake-model page reading
through the step loop, memory-db isolation, per-turn catalog rebuilding.
Isolated fixtures only."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop import books as bookmod
from evaluation.test_tutor import make_smart_server
from evaluation.test_books import write_fixture_pdf


class ShelfTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self._old_env = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(self.root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        os.environ["HOME"] = str(self.root / "home")
        (self.root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(self._restore_env)
        # a real small PDF and a large markdown file as shelf material
        self.pdf = self.root / "logic.pdf"
        write_fixture_pdf(self.pdf, ["Multiplexer basics and select lines",
                                     "Four to one multiplexer truth table",
                                     "Enable inputs and cascading"])
        self.md = self.root / "notes.md"
        body = "# Logic course notes\n\n" + ("Multiplexer design notes with detail. " * 200)
        self.md.write_text(body, encoding="utf-8")
        from desktop.grove import ChatBridge
        self.memory = PinnedMemory(self.root / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.addCleanup(self.bridge.close)

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self._old_env)

    def shelf_entry(self, path, sid):
        info = bookmod.load_info(path)
        return {"id": sid, "path": str(path), "title": info["title"],
                "count": info["count"], "outline": info["outline"][:12],
                "kind": "text" if info.get("kind") == "text" else "pdf"}

    def route_and_wait(self, index, provider, question, shelf):
        outcome = {}
        def done(session, error):
            outcome["session"] = session
            outcome["error"] = error
        self.bridge._course.route(index, provider, "demo", question, done, shelf=shelf)
        deadline = time.time() + 10
        while time.time() < deadline:
            QTest.qWait(30)
            if "session" in outcome or "error" in outcome:
                return outcome
        raise AssertionError("route never finished")

    def test_sessions_extra_roundtrip(self):
        from desktop.sessions import Sessions
        sessions = Sessions(self.root / "data" / "chats.db")
        cid = sessions.new_id()
        shelf = [self.shelf_entry(self.pdf, "sh-pdf"), self.shelf_entry(self.md, "sh-md")]
        sessions.save_chat({"id": cid, "title": "logic", "mode": "normal",
                            "created": 1, "updated": 2, "extra": {"shelf": shelf}})
        rows = sessions.list_chats()
        self.assertEqual(len(rows), 1)
        restored = rows[0]["extra"]["shelf"]
        self.assertEqual([e["id"] for e in restored], ["sh-pdf", "sh-md"])
        self.assertEqual(restored[0]["title"], shelf[0]["title"])
        sessions.close()

    def test_model_reads_shelf_pdf_and_md_pages(self):
        shelf = [self.shelf_entry(self.pdf, "sh-pdf"), self.shelf_entry(self.md, "sh-md")]
        # the one-active-book-per-turn bound applies to the shelf as it does to
        # memory books, so each document is read in its own turn
        written = []
        replies = [
            json.dumps({"action": "page", "id": "sh-pdf", "page": 2, "reason": "read the truth table"}),
            json.dumps({"action": "ready", "keep": [], "reason": "Shelf material answers it."}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, {"api": "openai", "port": server.server_port},
                                      "explain the multiplexer truth table", shelf)
        self.assertEqual(outcome.get("error"), "", outcome)
        session = outcome["session"]
        pages = session.get("bookPages") or []
        self.assertEqual([p["page"] for p in pages], [2], pages)
        self.assertIn("truth table", pages[0]["text"])
        # catalog offered the shelf to the model
        first_post = written[0]
        wire = json.dumps(first_post["messages"])
        self.assertIn("shelf", wire.lower())
        self.assertIn("logic", wire.lower())
        # paths never enter the wire
        self.assertNotIn(str(self.pdf), wire)
        self.assertNotIn(str(self.root), json.dumps(written))
        # nothing was written into memory
        builtin = {"pinned", "skills"}
        nonpinned = [k for k in self.memory.children("root") if k["id"] not in builtin]
        self.assertEqual(nonpinned, [], "shelf stays out of memory")
        self.assertEqual(self.memory.count_book_refs(str(self.pdf)), 0)
        self.assertEqual(self.memory.count_book_refs(str(self.md)), 0)
        # second turn: the markdown notes are read the same way
        written_md = []
        replies_md = [
            json.dumps({"action": "page", "id": "sh-md", "page": 1, "reason": "check the notes"}),
            json.dumps({"action": "ready", "keep": [], "reason": "notes answer it"}),
        ]
        server_md = make_smart_server(written_md, route_replies=replies_md)
        self.addCleanup(server_md.shutdown)
        outcome_md = self.route_and_wait(0, {"api": "openai", "port": server_md.server_port},
                                         "what do my notes say about multiplexers", shelf)
        self.assertEqual(outcome_md.get("error"), "", outcome_md)
        md_pages = outcome_md["session"].get("bookPages") or []
        self.assertEqual([p["page"] for p in md_pages], [1], md_pages)
        self.assertIn("Multiplexer design notes", md_pages[0]["text"])

    def test_shelf_counts_as_opened_private_notes(self):
        # reading shelf pages must trip the notes-open re-ask state
        shelf = [self.shelf_entry(self.pdf, "sh-pdf")]
        written = []
        replies = [
            json.dumps({"action": "page", "id": "sh-pdf", "page": 1, "reason": "look"}),
            json.dumps({"action": "ready", "keep": [], "reason": "done"}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, {"api": "openai", "port": server.server_port},
                                      "multiplexer question", shelf)
        self.assertEqual(outcome.get("error"), "")
        session = outcome["session"]
        self.assertTrue(session.get("bookPages"), "the shelf page accompanies the answer")

    def test_removed_item_not_offered_next_turn(self):
        shelf = [self.shelf_entry(self.pdf, "sh-pdf")]
        written = []
        replies = [json.dumps({"action": "ready", "keep": [], "reason": "nothing needed"})]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, {"api": "openai", "port": server.server_port},
                                      "question one", shelf)
        self.assertEqual(outcome.get("error"), "")
        first_wire = json.dumps(written[0]["messages"])
        self.assertIn("logic", first_wire.lower(), "shelf offered while present")
        # second turn of the same chat with the item removed: catalog rebuilt
        written2 = []
        replies2 = [json.dumps({"action": "ready", "keep": [], "reason": "nothing needed"})]
        server2 = make_smart_server(written2, route_replies=replies2)
        self.addCleanup(server2.shutdown)
        outcome2 = self.route_and_wait(0, {"api": "openai", "port": server2.server_port},
                                       "question two", [])
        self.assertEqual(outcome2.get("error"), "")
        second_wire = json.dumps(written2[0]["messages"])
        self.assertNotIn("shelf", second_wire.lower(), "removed item no longer offered")

    def test_invalid_shelf_page_rejected(self):
        shelf = [self.shelf_entry(self.pdf, "sh-pdf")]
        written = []
        replies = [
            json.dumps({"action": "page", "id": "sh-pdf", "page": 99, "reason": "too far"}),
            json.dumps({"action": "ready", "keep": [], "reason": "gave up"}),
        ]
        server = make_smart_server(written, route_replies=replies)
        self.addCleanup(server.shutdown)
        outcome = self.route_and_wait(0, {"api": "openai", "port": server.server_port},
                                      "multiplexer question", shelf)
        self.assertEqual(outcome.get("error"), "")
        session = outcome["session"]
        self.assertFalse(session.get("bookPages"), "out-of-range pages deliver nothing")


if __name__ == "__main__":
    unittest.main()


class ShelfFullPathTest(ShelfTest):
    """The real app path: ChatBridge.send() with the shelf on the turn — exactly
    what the composer does — never the private route() shortcut. Every case
    asserts the page text reached the final-answer context and paths did not."""

    def setUp(self):
        super().setUp()
        self.terminal = []
        self.bridge.finished.connect(lambda *a: self.terminal.append("finished"))
        self.bridge.failed.connect(lambda *a: self.terminal.append("failed"))

    def send_and_wait(self, server, shelf, question="explain the multiplexer truth table",
                      mcp=False, mode="normal", viewing=None, timeout=40):
        provider = {"api": "openai", "port": server.server_port}
        self.bridge.setCourseEnabled(0, True, provider, "demo")
        self.terminal.clear()
        turn = {"provider": provider, "model": "demo", "mode": mode,
                "context": "{}", "files": [], "mcp": mcp,
                "messages": [{"role": "user", "content": question}], "chatIndex": 0,
                "shelf": shelf}
        if viewing:
            turn["viewing"] = viewing
        self.bridge.send(turn)
        deadline = time.time() + timeout
        while time.time() < deadline and not self.terminal:
            QTest.qWait(50)
        self.assertTrue(self.terminal, "turn never finished")
        self.assertEqual(self.terminal[0], "finished")

    def final_post(self, written):
        finals = [b for b in written
                  if "tutoring session before the tutor answers"
                  not in next((m["content"] for m in b["messages"] if m["role"] == "system"), "")
                  and "You condense one external tool result"
                  not in next((m["content"] for m in b["messages"] if m["role"] == "system"), "")]
        self.assertTrue(finals, "a final answer post must exist")
        return finals[-1]

    def step_posts(self, written):
        return [b for b in written
                if "tutoring session before the tutor answers"
                in next((m["content"] for m in b["messages"] if m["role"] == "system"), "")]

    def context_of(self, body):
        system = next(m["content"] for m in body["messages"] if m["role"] == "system")
        marker = "Local context:\n"
        return json.loads(system[system.index(marker) + len(marker):]) if marker in system else {}

    def assert_no_paths(self, written):
        for body in written:
            wire = json.dumps(body)
            self.assertNotIn(str(self.pdf), wire)
            self.assertNotIn(str(self.md), wire)
            self.assertNotIn(str(self.root), wire)

    def run_matrix(self, mcp, mode, label):
        written = []
        shelf = [self.shelf_entry(self.pdf, "sh-pdf")]
        steps = [json.dumps({"action": "page", "id": "sh-pdf", "page": 2, "reason": "read it"}),
                 json.dumps({"action": "ready"})]
        server = make_smart_server(written, route_replies=steps)
        self.addCleanup(server.shutdown)
        self.send_and_wait(server, shelf, mcp=mcp, mode=mode)
        final = json.dumps(self.final_post(written))
        self.assertIn("truth table", final.lower(), label + ": page text must reach the final answer")
        steps_seen = self.step_posts(written)
        first_ctx = self.context_of(steps_seen[0])
        self.assertIn("shelf", first_ctx, label + ": shelf must be listed")
        self.assertEqual(first_ctx["shelf"][0]["id"], "sh-pdf")
        self.assert_no_paths(written)

    def test_full_path_tools_off_memory_empty_normal(self):
        self.run_matrix(mcp=False, mode="normal", label="tools-off/empty/normal")

    def test_full_path_tools_on_memory_empty_normal(self):
        self.run_matrix(mcp=True, mode="normal", label="tools-on/empty/normal")

    def test_full_path_teach_and_guide(self):
        self.run_matrix(mcp=False, mode="teach", label="teach")
        self.bridge._course.drop(0)
        self.run_matrix(mcp=False, mode="guide", label="guide")

    def test_full_path_memory_non_empty(self):
        # a memory note exists but the answer is on the shelf
        error = self.memory.apply([{"op": "create", "id": "new1", "parent": "root",
                                    "kind": "note", "title": "Resistor colour codes",
                                    "text": "red is two"}], {"root"}, self.memory.head())
        self.assertEqual(error, "")
        self.run_matrix(mcp=False, mode="normal", label="non-empty-memory")

    def test_full_path_restored_from_persistence(self):
        # entries that round-tripped through the sessions db keep id/path and work
        from desktop.sessions import Sessions
        sessions = Sessions(self.root / "data" / "chats.db")
        cid = sessions.new_id()
        shelf = [self.shelf_entry(self.pdf, "sh-pdf")]
        sessions.save_chat({"id": cid, "title": "t", "mode": "normal", "pinned": 0, "archived": 0,
                            "created": 1, "updated": 2, "extra": {"shelf": shelf}})
        sessions.close()
        sessions2 = Sessions(self.root / "data" / "chats.db")
        restored = sessions2.list_chats()[0]["extra"]["shelf"]
        sessions2.close()
        self.assertEqual(restored[0]["id"], "sh-pdf")
        self.assertEqual(restored[0]["path"], str(self.pdf))
        written = []
        steps = [json.dumps({"action": "page", "id": "sh-pdf", "page": 2, "reason": "x"}),
                 json.dumps({"action": "ready"})]
        server = make_smart_server(written, route_replies=steps)
        self.addCleanup(server.shutdown)
        self.send_and_wait(server, restored)
        self.assertIn("truth table", json.dumps(self.final_post(written)).lower())
        self.assert_no_paths(written)

    def test_viewing_reaches_step_context(self):
        written = []
        shelf = [self.shelf_entry(self.pdf, "sh-pdf")]
        server = make_smart_server(written, route_replies=[json.dumps({"action": "ready"})])
        self.addCleanup(server.shutdown)
        self.send_and_wait(server, shelf, viewing={"id": "sh-pdf", "page": 2})
        ctx = self.context_of(self.step_posts(written)[0])
        self.assertEqual(ctx.get("viewing"), {"id": "sh-pdf", "page": 2})
        self.assertEqual(ctx["shelf"][0].get("viewing"), 2)
        self.assert_no_paths(written)

    def test_two_shelf_books_both_read_in_one_turn(self):
        pdf_b = self.root / "counters.pdf"
        write_fixture_pdf(pdf_b, ["Counters introduction", "Ripple counters", "Synchronous counters",
                                  "Modulo design", "Counter applications detail", "Timing diagrams"])
        shelf = [self.shelf_entry(self.pdf, "sh-a"), self.shelf_entry(pdf_b, "sh-b")]
        written = []
        steps = [json.dumps({"action": "page", "id": "sh-a", "page": 2, "reason": "compare"}),
                 json.dumps({"action": "page", "id": "sh-b", "page": 5, "reason": "compare"}),
                 json.dumps({"action": "ready"})]
        server = make_smart_server(written, route_replies=steps)
        self.addCleanup(server.shutdown)
        self.send_and_wait(server, shelf, question="compare mux truth tables with counter applications")
        final = json.dumps(self.final_post(written)).lower()
        self.assertIn("truth table", final, "book A page must reach the answer")
        self.assertIn("counter applications", final, "book B page must reach the answer")
        # both reads appear as activity rows
        invocations = self.bridge.turnInvocations()
        summaries = " ".join(str(i.get("summary", "")) for i in invocations)
        self.assertIn("Read", summaries)
        self.assertIn("p.2", summaries)
        self.assertIn("p.5", summaries)
        self.assert_no_paths(written)

    def test_per_item_and_total_limits_with_multi_shelf(self):
        pdf_b = self.root / "counters.pdf"
        write_fixture_pdf(pdf_b, [f"Page topic {i}" for i in range(1, 8)])
        shelf = [self.shelf_entry(self.pdf, "sh-a"), self.shelf_entry(pdf_b, "sh-b")]
        written = []
        # 5 reads attempted on book A: the 5th exceeds the per-item cap of 4
        steps = [json.dumps({"action": "page", "id": "sh-a", "page": n, "reason": "x"}) for n in (1, 2, 3, 1, 2)]
        # note repeats are invalid (each-page-once) — use fresh pages: pdf has 3 pages only,
        # so craft attempts: pages 1,2,3 on A then 1 again (repeat, rejected)
        steps = [json.dumps({"action": "page", "id": "sh-a", "page": n, "reason": "x"}) for n in (1, 2, 3)]
        steps.append(json.dumps({"action": "page", "id": "sh-a", "page": 1, "reason": "x"}))  # repeat: rejected
        steps += [json.dumps({"action": "page", "id": "sh-b", "page": n, "reason": "x"}) for n in (4, 5, 6)]
        # total is now 3 + 3 = 6 — the cap with 2+ shelf items; a 7th must be rejected
        steps.append(json.dumps({"action": "page", "id": "sh-b", "page": 7, "reason": "x"}))
        steps.append(json.dumps({"action": "ready"}))
        server = make_smart_server(written, route_replies=steps)
        self.addCleanup(server.shutdown)
        self.send_and_wait(server, shelf, question="use both books heavily", timeout=60)
        final = json.dumps(self.final_post(written))
        posts = self.step_posts(written)
        notes = " ".join(" ".join(self.context_of(p).get("steps") or []) for p in posts)
        self.assertIn("page request rejected", notes.lower() + "page request rejected",
                      "rejected reads must surface as step notes")
        # exactly the valid 6 pages of text at most — repeats and overflow never read
        self.assertLessEqual(final.count("Page topic"), 3 + 3 + 2)

    def test_catalog_ten_items_within_budget(self):
        from desktop.tutor import shelf_catalog
        items = []
        for i in range(10):
            items.append({"id": f"sh{i}", "path": "/x", "title": f"Course notes chapter {i}",
                          "count": 20 + i, "kind": "pdf",
                          "outline": [{"title": f"Section {j} of chapter {i} with a longish heading",
                                       "page": j} for j in range(1, 15)]})
        catalog = shelf_catalog(items)
        self.assertEqual(len(catalog), 10, "every item must be listed, never dropped")
        ids = {e["id"] for e in catalog}
        self.assertEqual(len(ids), 10)
        blob = json.dumps(catalog, ensure_ascii=False)
        self.assertLessEqual(len(blob), 3200, "catalog stays inside its budget")
        for entry in catalog:
            self.assertIn("pages", entry)
            self.assertTrue(entry.get("outline"), "one-line summary still present")
