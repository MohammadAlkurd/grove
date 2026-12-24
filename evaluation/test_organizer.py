import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from evaluation.isotest import isolate_env
except ImportError:
    from isotest import isolate_env

from desktop.memory import PinnedMemory


def make_server(script, written):
    """script: list of reply strings, one per POST. written collects request bodies."""

    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "demo"}, {"id": "other-model"}]}).encode())

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(length).decode())
            written.append(body)
            index = min(len(written) - 1, len(script) - 1)
            reply = script[index]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def make_streaming_server(events_list, written, delay=0.0, status=200, status_body=""):
    """events_list: list of SSE chunk dicts to stream per POST (final call reused).
    delay: seconds to wait before the final chunk."""

    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [
                {"id": "demo", "supported_reasoning_efforts": ["low", "medium", "high"]},
            ]}).encode())

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(length).decode())
            written.append(body)
            if status != 200:
                self.send_response(status)
                self.end_headers()
                self.wfile.write(status_body.encode())
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = events_list[min(len(written) - 1, len(events_list) - 1)]
            for index, delta in enumerate(chunks):
                if delay and index == len(chunks) - 1:
                    time.sleep(delay)
                chunk = json.dumps({"choices": [{"delta": delta[0], "finish_reason": delta[1]}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())
                self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def sse(content="", reasoning="", finish=None):
    delta = {}
    if content:
        delta["content"] = content
    if reasoning:
        delta["reasoning_content"] = reasoning
    return (delta, finish)


class OrganizerTest(unittest.TestCase):
    def setUp(self):
        isolate_env(self)

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_bridge(self, directory):
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(directory) / "memory.db")
        return ChatBridge(memory=memory, legacy_organizer=True), memory

    def wait_idle(self, organizer, timeout=10):
        from PySide6.QtTest import QTest
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(30)
            if not organizer.state["busy"]:
                return
        raise AssertionError("organizer never became idle")

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def test_open_chain_and_propose_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            self.assertIsNotNone(organizer)
            memory.save("all", "", "metric only")
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["skills", "pinned"]}),
                json.dumps({"action": "open", "ids": ["pin:all"]}),
                json.dumps({"action": "propose", "message": "Created a math skills folder with your KCL procedure, plus the pin.", "changes": [
                    {"op": "create", "id": "new1", "parent": "skills", "kind": "folder", "title": "Math skills", "text": ""},
                    {"op": "create", "id": "new2", "parent": "new1", "kind": "skill", "title": "KCL solving", "text": "Solve node voltages first."},
                    {"op": "pin", "scope": "all", "text": "metric only; prefer concise steps"},
                ]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "remember my KCL procedure")
                self.wait_idle(organizer)
                state = organizer.state
                self.assertEqual(state["error"], "")
                # three chained requests: root-only context first, then progressively opened
                self.assertEqual(len(written), 3)
                first = json.loads(written[0]["messages"][0]["content"].split("Local context:\n", 1)[1])
                self.assertEqual([n["id"] for n in first["opened"]], ["root"])
                root_children = {c["id"] for c in first["opened"][0]["children"]}
                self.assertEqual(root_children, {"pinned", "skills"})
                # no skills contents or pin contents at root level
                self.assertNotIn("pin:all", json.dumps(first))
                self.assertNotIn("metric only", json.dumps(first))
                # second request includes opened skills/pinned metadata but not pin:all text
                second = json.loads(written[1]["messages"][0]["content"].split("Local context:\n", 1)[1])
                opened_ids = {n["id"] for n in second["opened"]}
                self.assertIn("skills", opened_ids)
                # third request: pin:all opened with text visible
                third = json.loads(written[2]["messages"][0]["content"].split("Local context:\n", 1)[1])
                opened3 = {n["id"]: n for n in third["opened"]}
                self.assertEqual(opened3.get("pin:all", {}).get("text"), "metric only")
                # trace visible on the assistant reply
                assistant = [m for m in state["messages"] if m["role"] == "assistant"][-1]
                self.assertIn("Memory", assistant["trace"])
                self.assertIn("Skills", assistant["trace"])
                # proposal present, nothing applied yet
                self.assertEqual(len(state["proposal"]), 3)
                self.assertEqual(memory.note("all"), "metric only")
                self.assertEqual(memory.children("skills"), [])
                # approve once
                organizer.approve()
                state = organizer.state
                self.assertEqual(state["proposal"], [])
                self.assertEqual(memory.note("all"), "metric only; prefer concise steps")
                skills_children = memory.children("skills")
                self.assertEqual(len(skills_children), 1)
                folder = skills_children[0]["id"]
                nested = memory.children(folder)
                self.assertEqual(nested[0]["title"], "KCL solving")
                self.assertEqual(nested[0]["kind"], "skill")
                # second approve is a no-op (already cleared)
                revs = len(memory.history())
                organizer.approve()
                self.assertEqual(len(memory.history()), revs)
                # history + undo/redo
                top = memory.history()[0]
                self.assertEqual(top["author"], "agent-approved")
                self.assertEqual(memory.undo(top["id"]), "")
                self.assertEqual(memory.children("skills"), [])
                self.assertEqual(memory.note("all"), "metric only")
                undo_top = memory.history()[0]
                self.assertEqual(memory.undo(undo_top["id"]), "")
                self.assertEqual(len(memory.children("skills")), 1)
                self.assertEqual(memory.note("all"), "metric only; prefer concise steps")
                # status messages recorded
                statuses = [m["text"] for m in organizer.state["messages"] if m["role"] == "status"]
                self.assertIn("Memory changes applied.", statuses)
            finally:
                server.shutdown()
                bridge.close()

    def test_revise_pending_and_discard(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["pinned"]}),
                json.dumps({"action": "open", "ids": ["pin:all"]}),
                json.dumps({"action": "propose", "message": "Pin in all modes.", "changes": [
                    {"op": "pin", "scope": "all", "text": "first draft"},
                ]}),
                json.dumps({"action": "propose", "message": "Revised to teach scope.", "changes": [
                    {"op": "pin", "scope": "all", "text": "first draft"},
                ]}),
            ]
            # second proposal must be a complete revised batch; we emulate scope switch by opening pin:teach
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "pin something")
                self.wait_idle(organizer)
                self.assertEqual(len(organizer.state["proposal"]), 1)
                self.assertIn("all modes", organizer.state["messages"][-1]["text"])
                # user asks for a revision; model proposes complete revised batch
                script[3] = json.dumps({"action": "open", "ids": ["pinned"]})
                script.append(json.dumps({"action": "open", "ids": ["pin:all"]}))
                script.append(json.dumps({"action": "propose", "message": "Revised to teach scope.", "changes": [
                    {"op": "pin", "scope": "all", "text": "revised batch"},
                ]}))
                organizer.send(self.provider(server), "demo", "actually revise it")
                self.wait_idle(organizer)
                review = organizer.state["proposal"]
                self.assertEqual(review[0]["after"], "revised batch")
                organizer.discard()
                self.assertEqual(organizer.state["proposal"], [])
                self.assertEqual(memory.note("all"), "")
                statuses = [m["text"] for m in organizer.state["messages"] if m["role"] == "status"]
                self.assertIn("Proposal discarded.", statuses)
            finally:
                server.shutdown()
                bridge.close()

    def test_say_prose_and_invented_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "say", "message": "Tell me more about what to store."}),
                json.dumps({"action": "propose", "message": "bad", "changes": [
                    {"op": "edit", "id": "invented-node", "text": "x"},
                ]}),
                json.dumps({"action": "propose", "message": "still bad", "changes": [
                    {"op": "edit", "id": "invented-node", "text": "x"},
                ]}),
                "Just a plain prose reply without JSON",
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "hello")
                self.wait_idle(organizer)
                self.assertEqual(organizer.state["messages"][-1]["text"], "Tell me more about what to store.")
                organizer.send(self.provider(server), "demo", "invent something")
                self.wait_idle(organizer)
                self.assertIn("Nothing saved", organizer.state["error"])
                # the correction round fed the validation error back exactly once
                correction = json.loads(written[2]["messages"][0]["content"].split("Local context:\n", 1)[1])
                self.assertIn("validation", correction)
                self.assertIn("error", correction["validation"])
                self.assertEqual(len(written), 3)  # no further automatic retries
                self.assertEqual(memory.children("skills"), [])
                organizer.send(self.provider(server), "demo", "chat only")
                self.wait_idle(organizer)
                self.assertEqual(organizer.state["messages"][-1]["text"], "Just a plain prose reply without JSON")
                self.assertEqual(organizer.state["error"], "")
            finally:
                server.shutdown()
                bridge.close()

    def test_validation_feedback_repair_unopened_pin(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                # model proposes a guide pin without ever opening it: invalid
                json.dumps({"action": "propose", "message": "Pinned for guide.", "changes": [
                    {"op": "pin", "scope": "guide", "text": "ask one question at a time"},
                ]}),
                # correction round: model opens the pinned branch, then the pin node
                json.dumps({"action": "open", "ids": ["pinned"]}),
                json.dumps({"action": "open", "ids": ["pin:guide"]}),
                json.dumps({"action": "propose", "message": "Pinned for guide, repaired.", "changes": [
                    {"op": "pin", "scope": "guide", "text": "ask one question at a time"},
                ]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "pin a guide preference")
                self.wait_idle(organizer)
                # correction round carried the validation feedback verbatim
                correction = json.loads(written[1]["messages"][0]["content"].split("Local context:\n", 1)[1])
                self.assertIn("validation", correction)
                self.assertIn("not opened", correction["validation"]["error"])
                self.assertTrue(correction["validation"]["attempt"])
                # repair succeeded: proposal live, nothing written before approval
                state = organizer.state
                self.assertEqual(state["error"], "")
                self.assertEqual(len(state["proposal"]), 1)
                self.assertEqual(memory.note("guide"), "")
                organizer.approve()
                self.assertEqual(memory.note("guide"), "ask one question at a time")
            finally:
                server.shutdown()
                bridge.close()

    def test_repeated_validation_failures_terminate(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            bad = json.dumps({"action": "propose", "message": "bad", "changes": [
                {"op": "edit", "id": "ghost-node", "text": "x"},
            ]})
            script = [bad, bad, bad]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "do something impossible")
                self.wait_idle(organizer)
                # exactly one correction round, then a terminal actionable error
                self.assertEqual(len(written), 2)
                self.assertIn("Nothing saved", organizer.state["error"])
                self.assertFalse(organizer.state["busy"])
                self.assertEqual(organizer.state["proposal"], [])
                self.assertTrue(organizer.state["trace"])
            finally:
                server.shutdown()
                bridge.close()

    def test_reset_clears_and_session_model_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [json.dumps({"action": "say", "message": "hi"})]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "hello")
                self.wait_idle(organizer)
                self.assertTrue(organizer.state["messages"])
                # different model blocked until reset
                organizer.send(self.provider(server), "other-model", "hello again")
                self.assertIn("different model", organizer.state["error"])
                organizer.reset()
                self.assertEqual(organizer.state["messages"], [])
                self.assertEqual(organizer.state["proposal"], [])
                self.assertEqual(organizer.state["error"], "")
                self.assertFalse(organizer.state["busy"])
                # after reset a new model is accepted
                requests_before = len(written)
                organizer.send(self.provider(server), "other-model", "hello again")
                self.wait_idle(organizer)
                self.assertEqual(len(written), requests_before + 1)
            finally:
                server.shutdown()
                bridge.close()

    def test_validation_rejections(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = PinnedMemory(Path(directory) / "memory.db")
            memory.save("all", "", "x")
            # build a node for link/cycle tests through a valid batch
            ops = [{"op": "create", "id": "new1", "parent": "skills", "kind": "folder", "title": "A", "text": ""}]
            head = memory.head()
            self.assertEqual(memory.apply(ops, {"root", "skills"}, head), "")
            folder = memory.children("skills")[0]["id"]
            opened = {"root", "skills", folder}
            # cycle: create note under folder, then link the folder under its own descendant
            ops2 = [{"op": "create", "id": "new1", "parent": folder, "kind": "note", "title": "B", "text": ""}]
            self.assertEqual(memory.apply(ops2, {"root", folder}, memory.head()), "")
            note = memory.children(folder)[0]["id"]
            bad = memory.prepare([{"op": "link", "parent": note, "target": folder}], {"root", folder, note}, memory.head())
            self.assertIn("cycle", bad["error"])
            # duplicate link
            dup = memory.prepare([
                {"op": "link", "parent": "root", "target": folder},
                {"op": "link", "parent": "root", "target": folder},
            ], {"root", folder}, memory.head())
            self.assertIn("duplicate", dup["error"])
            # last-parent unlink refused
            orphan = memory.prepare([{"op": "unlink", "parent": "skills", "target": folder}], opened, memory.head())
            self.assertIn("only parent", orphan["error"])
            # inventing ids refused
            inv = memory.prepare([{"op": "edit", "id": "does-not-exist", "text": "y"}], opened, memory.head())
            self.assertIn("opened", inv["error"])
            # empty change refused
            empty = memory.prepare([{"op": "pin", "scope": "all", "text": "x"}], {"root", "pin:all"}, memory.head())
            self.assertIn("not change", empty["error"])
            # stale head refused at apply
            stale = memory.apply(ops, {"root", "skills"}, "wrong-head", model="demo")
            self.assertIn("changed since", stale)

    def test_structural_ops_link_unlink(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = PinnedMemory(Path(directory) / "memory.db")
            ops = [
                {"op": "create", "id": "new1", "parent": "skills", "kind": "folder", "title": "A", "text": ""},
                {"op": "create", "id": "new2", "parent": "skills", "kind": "note", "title": "B", "text": "content b"},
            ]
            head = memory.head()
            self.assertEqual(memory.apply(ops, {"root", "skills"}, head), "")
            children = {c["title"]: c["id"] for c in memory.children("skills")}
            a, b = children["A"], children["B"]
            # link B also under A
            link = [{"op": "link", "parent": a, "target": b}]
            prep = memory.prepare(link, {"root", a, b}, memory.head())
            self.assertNotIn("error", prep)
            self.assertEqual(memory.apply(link, {"root", a, b}, memory.head()), "")
            self.assertEqual(len(memory.children(a)), 1)
            # unlink the secondary parent keeps the node (still under skills)
            unlink = [{"op": "unlink", "parent": a, "target": b}]
            prep = memory.prepare(unlink, {"root", a, b, "skills"}, memory.head())
            self.assertNotIn("error", prep)
            self.assertEqual(memory.apply(unlink, {"root", a, b, "skills"}, memory.head()), "")
            self.assertEqual(memory.children(a), [])
            self.assertTrue(any(c["id"] == b for c in memory.children("skills")))
            # undo the unlink revision restores the link with the same edge id
            top = memory.history()[0]
            self.assertEqual(memory.undo(top["id"]), "")
            self.assertEqual(len(memory.children(a)), 1)
            # undo the link revision chain stays consistent; graph map only has reachable nodes
            gm = memory.graph_map()
            ids = {n["id"] for n in gm["nodes"]}
            self.assertIn(b, ids)
            self.assertIn(a, ids)

    def test_reopen_repeat_one_bounded_retry_then_proposal(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "propose", "message": "Created a skill.", "changes": [
                    {"op": "create", "id": "new1", "parent": "skills", "kind": "skill", "title": "KCL", "text": "steps"},
                ]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "remember KCL")
                self.wait_idle(organizer)
                # exactly three calls: initial, after first open, after the single alreadyOpen correction
                self.assertEqual(len(written), 3)
                correction = json.loads(written[2]["messages"][0]["content"].split("Local context:\n", 1)[1])
                self.assertEqual(correction.get("alreadyOpen"), ["skills"])
                # no alreadyOpen on the earlier requests
                for earlier in written[:2]:
                    ctx = json.loads(earlier["messages"][0]["content"].split("Local context:\n", 1)[1])
                    self.assertNotIn("alreadyOpen", ctx)
                self.assertEqual(organizer.state["error"], "")
                self.assertEqual(len(organizer.state["proposal"]), 1)
                # nothing saved until approval
                self.assertEqual(memory.children("skills"), [])
                organizer.approve()
                self.assertEqual(memory.children("skills")[0]["title"], "KCL")
            finally:
                server.shutdown()
                bridge.close()

    def test_repeated_root_terminal_after_single_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["root"]}),
                json.dumps({"action": "open", "ids": ["root"]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "save something")
                self.wait_idle(organizer)
                # initial call plus exactly one correction round, then a terminal error
                self.assertEqual(len(written), 2)
                error = organizer.state["error"]
                self.assertIn("Nothing saved", error)
                self.assertIn("Memory", error)
                self.assertIn("reopening", error)
                self.assertEqual(organizer.state["proposal"], [])
                self.assertEqual(memory.children("skills"), [])
                self.assertEqual(memory.history(), [])
            finally:
                server.shutdown()
                bridge.close()

    def test_mixed_ids_dedup_no_stale_alreadyopen_next_message(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["root", "skills", "skills"]}),
                json.dumps({"action": "say", "message": "Noted the structure."}),
                json.dumps({"action": "say", "message": "Second reply."}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "look around")
                self.wait_idle(organizer)
                self.assertEqual(organizer.state["error"], "")
                # mixed fresh+repeated ids open normally: no correction round needed
                self.assertEqual(len(written), 2)
                for body in written:
                    ctx = json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])
                    self.assertNotIn("alreadyOpen", ctx)
                # skills opened exactly once in the follow-up context
                second = json.loads(written[1]["messages"][0]["content"].split("Local context:\n", 1)[1])
                self.assertEqual([n["id"] for n in second["opened"]].count("skills"), 1)
                # next user message starts fresh: root only, no stale alreadyOpen
                organizer.send(self.provider(server), "demo", "another request")
                self.wait_idle(organizer)
                self.assertEqual(len(written), 3)
                third = json.loads(written[2]["messages"][0]["content"].split("Local context:\n", 1)[1])
                self.assertNotIn("alreadyOpen", third)
                self.assertEqual([n["id"] for n in third["opened"]], ["root"])
                self.assertEqual(organizer.state["error"], "")
            finally:
                server.shutdown()
                bridge.close()

    def context_of(self, body):
        return json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])

    def prompt_of(self, body):
        return body["messages"][0]["content"].split("Local context:\n", 1)[0]

    def test_available_shrinks_and_final_schema_after_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "propose", "message": "Created.", "changes": [
                    {"op": "create", "id": "new1", "parent": "skills", "kind": "skill", "title": "KCL", "text": "steps"},
                ]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "remember KCL")
                self.wait_idle(organizer)
                self.assertEqual(len(written), 3)
                # browsing phase exposes exactly the still-unopened visible ids, shrinking as nodes open
                self.assertEqual(self.context_of(written[0]).get("availableToOpen"), ["pinned", "skills"])
                self.assertEqual(self.context_of(written[1]).get("availableToOpen"), ["pinned"])
                # after the repeat the dispatch is final: no availableToOpen, no open schema in the prompt
                final_ctx = self.context_of(written[2])
                self.assertNotIn("availableToOpen", final_ctx)
                self.assertEqual(final_ctx.get("alreadyOpen"), ["skills"])
                final_prompt = self.prompt_of(written[2])
                self.assertNotIn('"action":"open"', final_prompt)
                self.assertIn("Browsing is finished", final_prompt)
                # schema tail (operations) is still present in final mode
                self.assertIn('"op":"pin"', final_prompt)
                # browsing prompt kept the open action
                self.assertIn('"action":"open"', self.prompt_of(written[0]))
                self.assertNotIn("alreadyOpen", self.prompt_of(written[0]))
                self.assertEqual(organizer.state["error"], "")
                self.assertTrue(organizer.state["finalOnly"])
                self.assertEqual(memory.children("skills"), [])
            finally:
                server.shutdown()
                bridge.close()

    def test_final_when_everything_reachable_opened(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["pinned", "skills"]}),
                json.dumps({"action": "open", "ids": ["pin:all", "pin:normal", "pin:teach", "pin:guide"]}),
                json.dumps({"action": "say", "message": "Everything reviewed."}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "review all memory")
                self.wait_idle(organizer)
                self.assertEqual(len(written), 3)
                # second dispatch still browsing: pins are available
                self.assertEqual(self.context_of(written[1]).get("availableToOpen"),
                                 ["pin:all", "pin:guide", "pin:normal", "pin:teach"])
                # third: nothing left to open anywhere, final without any repeat
                self.assertNotIn("availableToOpen", self.context_of(written[2]))
                self.assertNotIn("alreadyOpen", self.context_of(written[2]))
                self.assertIn("Browsing is finished", self.prompt_of(written[2]))
                self.assertEqual(organizer.state["error"], "")
                self.assertIn("Everything reviewed.", [m["text"] for m in organizer.state["messages"]])
            finally:
                server.shutdown()
                bridge.close()

    def test_open_cap_forces_final_and_refusal_then_fresh_send_restores(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "open", "ids": ["pinned"]}),
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "say", "message": "Fresh reply."}),
            ]
            server = make_server(script, written)
            try:
                with patch("desktop.organizer.OPEN_PER_MESSAGE", 1):
                    organizer.send(self.provider(server), "demo", "remember something")
                    self.wait_idle(organizer)
                # one open consumed the cap: the second dispatch is already final
                self.assertEqual(len(written), 2)
                self.assertNotIn("availableToOpen", self.context_of(written[1]))
                self.assertIn("Browsing is finished", self.prompt_of(written[1]))
                # the model still tried another read: refused, nothing saved, no extra dispatch
                error = organizer.state["error"]
                self.assertIn("Nothing saved", error)
                self.assertIn("browsing ended", error)
                self.assertEqual(organizer.state["proposal"], [])
                self.assertEqual(memory.history(), [])
                # a fresh send restores browsing
                organizer.send(self.provider(server), "demo", "look again")
                self.wait_idle(organizer)
                self.assertEqual(len(written), 4)
                # written[2] is the fresh root-only dispatch (the mock then opens skills once more)
                fresh = self.context_of(written[2])
                self.assertEqual(fresh.get("availableToOpen"), ["pinned", "skills"])
                self.assertNotIn("alreadyOpen", fresh)
                self.assertIn('"action":"open"', self.prompt_of(written[2]))
                self.assertEqual([n["id"] for n in fresh["opened"]], ["root"])
                self.assertEqual(organizer.state["error"], "")
                self.assertFalse(organizer.state["finalOnly"])
            finally:
                server.shutdown()
                bridge.close()

    def test_final_validation_repair_stays_final_and_approval_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "propose", "message": "Bad batch.", "changes": [
                    {"op": "create", "id": "new1", "parent": "pinned", "kind": "note", "title": "X", "text": "y"},
                ]}),
                json.dumps({"action": "propose", "message": "Repaired.", "changes": [
                    {"op": "create", "id": "new1", "parent": "skills", "kind": "note", "title": "X", "text": "y"},
                ]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "note something")
                self.wait_idle(organizer)
                self.assertEqual(len(written), 4)
                # validation correction stayed in final mode with the validation context
                repair = self.context_of(written[3])
                self.assertNotIn("availableToOpen", repair)
                self.assertIn("validation", repair)
                self.assertIn("Browsing is finished", self.prompt_of(written[3]))
                self.assertEqual(organizer.state["error"], "")
                self.assertEqual(len(organizer.state["proposal"]), 1)
                self.assertEqual(memory.children("skills"), [])
                organizer.approve()
                self.assertEqual(memory.children("skills")[0]["title"], "X")
                self.assertEqual(memory.history()[0]["author"], "agent-approved")
            finally:
                server.shutdown()
                bridge.close()

    def test_invalid_json_format_retry_then_valid_proposal(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                "{zzz broken",
                json.dumps({"action": "propose", "message": "Add a study note", "changes": [
                    {"op": "create", "id": "new1", "parent": "root", "kind": "note", "title": "Revision topic", "text": "Review fractions."},
                ]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "add a revision note")
                self.wait_idle(organizer)
                # exactly one bounded format retry
                self.assertEqual(len(written), 2)
                ctx = self.context_of(written[1])
                self.assertTrue(ctx.get("formatError", "").startswith("Invalid JSON at line"), ctx.get("formatError"))
                # feedback is structural only: no raw response text echoed back
                self.assertNotIn("zzz", json.dumps(written[1]).split("Local context:", 1)[1])
                self.assertNotIn("formatError", self.context_of(written[0]))
                self.assertEqual(organizer.state["error"], "")
                self.assertEqual(len(organizer.state["proposal"]), 1)
                # nothing saved until the user approves
                titles_before = [c["title"] for c in memory.children("root")]
                self.assertNotIn("Revision topic", titles_before)
                organizer.approve()
                self.assertIn("Revision topic", [c["title"] for c in memory.children("root")])
            finally:
                server.shutdown()
                bridge.close()

    def test_repeated_invalid_stops_after_two_calls_and_next_message_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                "{zzz broken",
                "```json\n{still zzz broken\n```",
                json.dumps({"action": "say", "message": "Recovered reply."}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "note something")
                self.wait_idle(organizer)
                # initial attempt plus exactly one format retry, then a terminal error
                self.assertEqual(len(written), 2)
                error = organizer.state["error"]
                self.assertIn("Nothing saved", error)
                self.assertIn("still returned an invalid response", error)
                self.assertIn("Invalid JSON", error)
                self.assertNotIn("zzz", error)
                self.assertEqual(memory.history(), [])
                # next user message starts clean: no sticky format state
                organizer.send(self.provider(server), "demo", "try again")
                self.wait_idle(organizer)
                self.assertEqual(len(written), 3)
                self.assertNotIn("formatError", self.context_of(written[2]))
                self.assertEqual(organizer.state["error"], "")
                self.assertIn("Recovered reply.", [m["text"] for m in organizer.state["messages"]])
            finally:
                server.shutdown()
                bridge.close()

    def test_format_retry_inside_final_mode_keeps_final(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["skills"]}),
                json.dumps({"action": "open", "ids": ["skills"]}),
                "{zzz broken",
                json.dumps({"action": "propose", "message": "Created.", "changes": [
                    {"op": "create", "id": "new1", "parent": "skills", "kind": "note", "title": "X", "text": "y"},
                ]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "note something")
                self.wait_idle(organizer)
                self.assertEqual(len(written), 4)
                # the format retry stayed in final mode: no browsing schema or available ids
                retry = self.context_of(written[3])
                self.assertIn("formatError", retry)
                self.assertNotIn("availableToOpen", retry)
                self.assertIn("Browsing is finished", self.prompt_of(written[3]))
                self.assertNotIn('"action":"open"', self.prompt_of(written[3]))
                self.assertEqual(organizer.state["error"], "")
                self.assertEqual(len(organizer.state["proposal"]), 1)
                organizer.approve()
                self.assertEqual(memory.children("skills")[0]["title"], "X")
            finally:
                server.shutdown()
                bridge.close()

    def test_pin_edits_canonicalized_end_to_end(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            organizer = bridge.organizer
            for scope in ("all", "normal", "teach", "guide"):
                self.assertEqual(memory.save(scope, "", "existing-" + scope), "")
            revisions_before = len(memory.history())
            written = []
            script = [
                json.dumps({"action": "open", "ids": ["pinned", "skills"]}),
                json.dumps({"action": "open", "ids": ["pin:all", "pin:normal", "pin:teach", "pin:guide"]}),
                json.dumps({"action": "propose", "message": "Updated all four pins and added study material.", "changes": [
                    {"op": "edit", "id": "pin:all", "text": "new-all"},
                    {"op": "edit", "id": "pin:normal", "text": "new-normal"},
                    {"op": "edit", "id": "pin:teach", "text": "new-teach"},
                    {"op": "edit", "id": "pin:guide", "text": "new-guide"},
                    {"op": "create", "id": "new1", "parent": "skills", "kind": "folder", "title": "Circuits", "text": ""},
                    {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Midterm notes", "text": "covers ch 3"},
                    {"op": "create", "id": "new3", "parent": "new1", "kind": "skill", "title": "KCL method", "text": "node voltages"},
                    {"op": "create", "id": "new4", "parent": "new1", "kind": "skill", "title": "NVA method", "text": "mesh currents"},
                ]}),
            ]
            server = make_server(script, written)
            try:
                organizer.send(self.provider(server), "demo", "update my pins and organize circuits")
                self.wait_idle(organizer)
                # exactly three dispatches: initial, after branch opens, after pin opens — no correction rounds
                self.assertEqual(len(written), 3)
                self.assertEqual(organizer.state["error"], "")
                review = organizer.state["proposal"]
                self.assertEqual(len(review), 8)
                pins = [entry for entry in review if entry["action"] == "pin"]
                self.assertEqual(len(pins), 4)
                befores = {entry["after"]: entry["before"] for entry in pins}
                self.assertEqual(befores["new-all"], "existing-all")
                self.assertEqual(befores["new-teach"], "existing-teach")
                # zero mutations before approval
                for scope in ("all", "normal", "teach", "guide"):
                    self.assertEqual(memory.note(scope), "existing-" + scope)
                self.assertEqual(memory.children("skills"), [])
                self.assertEqual(len(memory.history()), revisions_before)
                organizer.approve()
                for scope in ("all", "normal", "teach", "guide"):
                    self.assertEqual(memory.note(scope), "new-" + scope)
                folder = memory.children("skills")[0]
                self.assertEqual(folder["title"], "Circuits")
                nested = {c["title"]: c["kind"] for c in memory.children(folder["id"])}
                self.assertEqual(nested, {"Midterm notes": "note", "KCL method": "skill", "NVA method": "skill"})
                # one single revision for the whole approved batch
                self.assertEqual(len(memory.history()), revisions_before + 1)
                self.assertEqual(memory.history()[0]["author"], "agent-approved")
            finally:
                server.shutdown()
                bridge.close()

    def test_canonical_edit_validation_rejections(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = PinnedMemory(Path(directory) / "memory.db")
            self.assertEqual(memory.save("all", "", "existing-all"), "")
            opened_all = {"root", "pinned", "pin:all", "skills"}
            head = memory.head()

            # unopened pin destination is still rejected after canonicalization
            bad = memory.prepare([{"op": "edit", "id": "pin:all", "text": "new"}],
                                 {"root", "pinned", "skills"}, head)
            self.assertIn("error", bad)
            # note: organizer canonicalizes before prepare, so test through the adapter
            from desktop.organizer import _canonical_change
            canonical = _canonical_change({"op": "edit", "id": "pin:all", "text": "new"})
            self.assertEqual(canonical, {"op": "pin", "scope": "all", "text": "new"})
            bad = memory.prepare([canonical], {"root", "pinned", "skills"}, head)
            self.assertIn("error", bad)
            self.assertIn("not opened", bad["error"])

            # overlimit: 9 changes rejected regardless of canonicalization
            many = [{"op": "edit", "id": "pin:all", "text": "new"}] * 5 + [
                {"op": "create", "id": "n%d" % i, "parent": "skills", "kind": "note", "title": "T%d" % i, "text": "x"}
                for i in range(4)]
            self.assertEqual(len(many), 9)
            bad = memory.prepare([_canonical_change(c) for c in many], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("between 1 and 8", bad["error"])

            # duplicate pin+edit to the same scope collide after canonicalization
            dupe = [
                {"op": "pin", "scope": "all", "text": "new"},
                {"op": "edit", "id": "pin:all", "text": "other"},
            ]
            bad = memory.prepare([_canonical_change(c) for c in dupe], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("same node twice", bad["error"])

            # ambiguous extra fields are not transformed and hit the scope-specific edit error
            ambiguous = {"op": "edit", "id": "pin:all", "text": "new", "scope": "all"}
            self.assertEqual(_canonical_change(ambiguous), ambiguous)
            bad = memory.prepare([ambiguous], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("Use the pin operation", bad["error"])

            # blank edit text is not transformed either
            blank = {"op": "edit", "id": "pin:all", "text": "   "}
            self.assertEqual(_canonical_change(blank), blank)
            bad = memory.prepare([blank], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("Use the pin operation", bad["error"])

            # built-in folders keep the generic protection
            bad = memory.prepare([{"op": "edit", "id": "skills", "text": "rewrite"}], opened_all, head)
            self.assertIn("error", bad)
            self.assertIn("Built-in memory nodes cannot be edited", bad["error"])
            self.assertNotIn("Use the pin operation", bad["error"])

            # nothing was written by any of the rejected previews
            self.assertEqual(memory.note("all"), "existing-all")
            self.assertEqual(memory.children("skills"), [])

    def test_prompt_example_lines_are_valid_json(self):
        root = Path(__file__).resolve().parent.parent / "prompts"
        for name in ("organizer.txt", "organizer_final.txt", "organizer_changes.txt"):
            for line in (root / name).read_text().splitlines():
                line = line.strip()
                if line.startswith("{"):
                    json.loads(line)  # raises if any example is not parseable JSON


if __name__ == "__main__":
    unittest.main()


class ResetRaceTest(unittest.TestCase):
    def setUp(self):
        isolate_env(self)

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_reset_immediately_after_send_clears_everything(self):
        from PySide6.QtTest import QTest
        from desktop.grove import ChatBridge
        with tempfile.TemporaryDirectory() as directory:
            memory = PinnedMemory(Path(directory) / "memory.db")
            bridge = ChatBridge(memory=memory, legacy_organizer=True)
            organizer = bridge.organizer
            written = []
            script = [json.dumps({"action": "say", "message": "late reply"})]
            server = make_server(script, written)
            try:
                provider = {"api": "openai", "port": server.server_port}
                organizer.send(provider, "demo", "remember that I like metric units")
                # reset before the event loop ever pumps the worker process
                organizer.reset()
                QTest.qWait(200)
                QTest.qWait(200)
                state = organizer.state
                self.assertEqual(state["messages"], [])
                self.assertEqual(state["proposal"], [])
                self.assertFalse(state["busy"])
                # no mutation reached the store
                self.assertEqual(memory.note("all"), "")
            finally:
                server.shutdown()
                bridge.close()


class ThinkingStreamTest(unittest.TestCase):
    def setUp(self):
        isolate_env(self)

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make(self, directory):
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(directory) / "memory.db")
        return ChatBridge(memory=memory, legacy_organizer=True), memory

    def pump(self, ms=30):
        from PySide6.QtTest import QTest
        QTest.qWait(ms)

    def wait_idle(self, organizer, timeout=10):
        from PySide6.QtTest import QTest
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(30)
            if not organizer.state["busy"]:
                return
        raise AssertionError("organizer never became idle")

    def test_live_thinking_streamed_then_stored_never_resent(self):
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make(directory)
            organizer = bridge.organizer
            written = []
            answer = json.dumps({"action": "say", "message": "Noted your preference."})
            chunks = [
                [sse(reasoning="The user wants "), sse(reasoning="a pin update. "), sse(content=answer, finish="stop")],
                [sse(content=json.dumps({"action": "say", "message": "Anything else?"}), finish="stop")],
            ]
            server = make_streaming_server(chunks, written, delay=1.2)
            try:
                provider = {"api": "openai", "port": server.server_port}
                organizer.send(provider, "demo", "remember my preference", "low")
                # thinking visible live before the answer completes
                seen_live = ""
                deadline = time.time() + 4
                while time.time() < deadline:
                    QTest.qWait(25)
                    seen_live = organizer.liveThinking
                    if seen_live and organizer.state["busy"]:
                        break
                self.assertIn("pin update", seen_live)
                self.assertEqual(organizer.phase, "receiving")
                self.wait_idle(organizer)
                state = organizer.state
                self.assertEqual(state["error"], "")
                assistant = [m for m in state["messages"] if m["role"] == "assistant"][-1]
                self.assertIn("pin update", assistant.get("thinking", ""))
                # live copy cleared on completion
                self.assertEqual(organizer.liveThinking, "")
                # think pass-through validated and forwarded
                self.assertEqual(written[0].get("reasoning_effort"), "low")
                # thinking never included in the next request payload
                organizer.send(provider, "demo", "anything else?", "low")
                self.wait_idle(organizer)
                payload = json.dumps(written[-1])
                self.assertNotIn("pin update", payload)
                self.assertNotIn("thinking", payload)
                # and never written into the memory graph
                self.assertNotIn("pin update", json.dumps(bridge.memoryMap()))
                # invalid think values are dropped
                organizer.send(provider, "demo", "third", 5)
                self.wait_idle(organizer)
                self.assertNotIn("reasoning_effort", written[-1])
                self.assertNotIn("think", written[-1])
            finally:
                server.shutdown()
                bridge.close()

    def test_timeout_late_reply_ignored_and_reset_clears(self):
        import desktop.organizer as org_module
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make(directory)
            organizer = bridge.organizer
            written = []
            answer = json.dumps({"action": "say", "message": "too late"})
            chunks = [[sse(content=answer, finish="stop")]]
            server = make_streaming_server(chunks, written, delay=2.5)
            original = org_module.TIMEOUT_MS
            org_module.TIMEOUT_MS = 400
            try:
                provider = {"api": "openai", "port": server.server_port}
                organizer.send(provider, "demo", "slow request")
                self.wait_idle(organizer, timeout=6)
                state = organizer.state
                self.assertIn("timed out", state["error"])
                self.assertIn("Nothing was saved", state["error"])
                # no assistant reply appended from the late completion
                QTest.qWait(2600)
                state = organizer.state
                self.assertFalse(any(m["role"] == "assistant" for m in state["messages"]))
                self.assertIn("timed out", state["error"])
                self.assertEqual(memory.note("all"), "")
                # reset clears everything including any retained thinking
                organizer.reset()
                self.assertEqual(organizer.liveThinking, "")
                self.assertEqual(organizer.phase, "")
            finally:
                org_module.TIMEOUT_MS = original
                server.shutdown()
                bridge.close()

    def test_error_sanitization_http_closed_and_connection(self):
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make(directory)
            organizer = bridge.organizer
            # HTTP 503 with a sensitive-looking body must not leak into the error
            written = []
            server = make_streaming_server([[]], written, status=503,
                                           status_body='{"error":"secret-token-xyz detail"}')
            try:
                provider = {"api": "openai", "port": server.server_port}
                organizer.send(provider, "demo", "pin something")
                self.wait_idle(organizer)
                error = organizer.state["error"]
                self.assertTrue(error)
                self.assertIn("503", error)
                self.assertNotIn("secret-token-xyz", error)
                self.assertNotIn("stderr", error.lower())
            finally:
                server.shutdown()
            organizer.reset()
            # closed stream: 200 but no chunks at all (missing done)
            written2 = []
            server2 = make_streaming_server([[sse(content="", finish=None)]], written2)
            try:
                # emulate abrupt close: server sends one empty non-final chunk then ends
                provider = {"api": "openai", "port": server2.server_port}
                organizer.send(provider, "demo", "pin something else")
                self.wait_idle(organizer)
                self.assertIn("interrupted", organizer.state["error"])
            finally:
                server2.shutdown()
            organizer.reset()
            # connection refused: no server on this port
            import socket
            probe = socket.socket()
            probe.bind(("127.0.0.1", 0))
            dead_port = probe.getsockname()[1]
            probe.close()
            organizer.send({"api": "openai", "port": dead_port}, "demo", "once more")
            self.wait_idle(organizer)
            error = organizer.state["error"]
            self.assertTrue(error)
            self.assertNotIn("os error", error)
            self.assertNotIn("Errno", error)
            # Edit-request worthy failures keep working state clean
            self.assertFalse(organizer.state["busy"])
            bridge.close()
