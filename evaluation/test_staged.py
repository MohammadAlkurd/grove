"""Staged organizer harness tests: mandatory planning, batched execution with
cumulative staging, bounded retry/replan/pause, corrections and atomic approval.
All fixtures are isolated temporary databases and mock servers."""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from evaluation.isotest import isolate_env
except ImportError:
    from isotest import isolate_env

from desktop.memory import PinnedMemory


def make_server(script, written):
    class Mock(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "demo"}]}).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            written.append(body)
            reply = script[min(len(written) - 1, len(script) - 1)]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]})
            self.wfile.write(("data: " + chunk + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


PLAN2 = json.dumps({"action": "plan", "tasks": [
    {"id": "T1", "title": "Create course folder", "depends": []},
    {"id": "T2", "title": "Add reference note", "depends": ["T1"]}]})
PROP1 = json.dumps({"action": "propose", "message": "folder", "changes": [
    {"op": "create", "id": "new1", "parent": "root", "kind": "folder", "title": "Vela-9", "text": ""}]})
PROP2 = json.dumps({"action": "propose", "message": "note", "changes": [
    {"op": "create", "id": "new2", "parent": "new1", "kind": "note", "title": "Reference", "text": "flicker"}]})
BADPROP = json.dumps({"action": "propose", "message": "bad", "changes": [
    {"op": "create", "id": "new2", "parent": "never-opened", "kind": "note", "title": "X", "text": "y"}]})


class StagedTest(unittest.TestCase):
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
        return ChatBridge(memory=memory), memory  # production default: staged

    def test_study_skills_preview_is_optional_and_preserves_edits(self):
        from desktop.skills import STUDY_SKILLS

        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            self.addCleanup(bridge.close)
            organizer = bridge.organizer
            existing = next(iter(STUDY_SKILLS)).upper()
            self.assertEqual(memory.apply([
                {"op": "create", "id": "new1", "parent": "skills", "kind": "skill",
                 "title": existing, "text": "My own method."}
            ], {"skills"}, memory.head()), "")
            head = memory.head()
            organizer.reviewStudySkills()
            self.assertEqual(len(organizer.state["proposal"]), 2)
            organizer.discard()
            self.assertEqual(memory.head(), head)
            organizer.reset()
            organizer.reviewStudySkills()
            self.assertEqual(memory.head(), head)
            organizer.approve()
            saved = {n["title"]: memory.inspect_node(n["id"])["text"] for n in memory.children("skills")}
            self.assertEqual(saved.pop(existing), "My own method.")
            self.assertEqual(saved, dict(list(STUDY_SKILLS.items())[1:]))
            organizer.reset()
            organizer.reviewStudySkills()
            self.assertFalse(organizer.state["proposal"])

    def test_study_skills_draft_cannot_overwrite_a_newer_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, memory = self.make_bridge(directory)
            self.addCleanup(bridge.close)
            bridge.organizer.reviewStudySkills()
            self.assertEqual(memory.save("all", "", "New preference"), "")
            bridge.organizer.approve()
            self.assertTrue(bridge.organizer.state["error"])
            self.assertFalse(memory.children("skills"))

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

    def context_of(self, body):
        return json.loads(body["messages"][0]["content"].split("Local context:\n", 1)[1])


    def system_of(self, body):
        return next((m["content"] for m in body["messages"] if m["role"] == "system"), "")

    def drive(self, script, requests=("go",), memory_setup=None, intent=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        bridge, memory = self.make_bridge(directory.name)
        organizer = bridge.organizer
        if intent:
            from desktop.grove import WORKER
            from desktop.organizer import Organizer
            organizer = Organizer(bridge, memory, WORKER, intent=intent)
        written = []
        server = make_server(list(script), written)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(bridge.close)
        self._server = server
        if memory_setup:
            memory_setup(memory)
        for request in requests:
            organizer.send(self.provider(server), "demo", request)
            self.wait_idle(organizer)
        return organizer, memory, written

    def test_interpreted_preferences_need_only_one_change_per_target(self):
        from unittest.mock import patch
        from desktop.intent import Intent
        request = "Keep future hints brief whenever Guied is selected. Give examples in teaching sessions."
        rules = {"guide": "Keep hints brief.", "teach": "Give examples."}
        steps = [json.dumps({"action": "propose", "message": "Update style", "changes": [
            {"op": "pin", "scope": scope, "text": rule}]}) for scope, rule in rules.items()]
        with patch.dict(os.environ, GROVE_BATCH_SIZE="1"):
            organizer, memory, written = self.drive(
                steps, [request], intent=Intent(scopes=tuple(rules)),
                memory_setup=lambda db: db.save("all", "", "Use metric units."))
        self.assertEqual(len(written), 2)
        for scope, body in zip(rules, written):
            context = self.context_of(body)
            self.assertEqual(context["pinScopes"], [scope])
            self.assertEqual({tool["name"] for tool in context["tools"]}, {"propose", "say"})
            self.assertEqual([n["id"] for n in context["opened"]], ["pin:" + scope])
            self.assertEqual(memory.note(scope), "")
        self.assertEqual(len(organizer.state["proposal"]), 2)
        organizer.approve()
        self.assertEqual(memory.note("all"), "Use metric units.")
        self.assertEqual({scope: memory.note(scope) for scope in rules}, rules)


    def test_explicit_all_chat_preference_opens_only_its_target_before_planning(self):
        plan = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "Preference", "depends": []}]})
        proposal = json.dumps({"action": "propose", "message": "Update response style", "changes": [
            {"op": "pin", "scope": "all", "text": "Use concise answers and metric units."}]})

        def seed(memory):
            self.assertEqual(memory.save("all", "", "Use concise answers."), "")
            self.assertEqual(memory.save("teach", "", "Private teaching preference."), "")

        organizer, memory, written = self.drive([plan, proposal],
            ["Remember that I prefer metric units in all chats. How do I turn on Teach mode?"], memory_setup=seed)
        self.assertEqual(len(written), 2)
        self.assertEqual([n["id"] for n in self.context_of(written[0])["opened"]], ["root", "pinned", "pin:all"])
        self.assertNotIn("Private teaching preference.", str(written))
        self.assertEqual(len(organizer.state["proposal"]), 1)
        self.assertEqual(memory.note("all"), "Use concise answers.")
        organizer.approve()
        self.assertEqual(memory.note("all"), "Use concise answers and metric units.")

    def test_plain_prose_is_never_a_memory_write_success(self):
        organizer, memory, written = self.drive(["Note added to memory."])
        self.assertEqual(memory.history(), [])
        self.assertEqual(organizer.state["proposal"], [])
        self.assertGreaterEqual(len(written), 2, "prose should be corrected back into the action protocol")
        assistant_text = "\n".join(m["text"] for m in organizer.state["messages"] if m["role"] == "assistant")
        self.assertNotIn("Note added to memory.", assistant_text)

    def test_preference_addition_preserves_existing_pin_through_review(self):
        plan = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "Preference", "depends": []}]})

        def propose(text):
            return json.dumps({"action": "propose", "message": "Update style", "changes": [
                {"op": "pin", "scope": "all", "text": text}]})

        def seed(memory):
            self.assertEqual(memory.save("all", "", "Use metric units."), "")

        combined = "Use metric units.\nUse concise answers."
        addition = "Remember that I prefer concise answers in all chats."
        for request, answer, apply in [
                ("Remember that I prefer short and concise answers in all chats.", "Use concise answers.", True),
                ("Remember that I prefer short and concise answers in all chats.", combined, False),
                ("How can I view and reset my preferences? " + addition, "Use concise answers.", True),
                ("What's the best way to view, edit, and reset my preferences? " + addition, "Use concise answers.", True),
                (addition + " How do I change and reset my preferences?", "Use concise answers.", True),
                ("Don't change or reset my preferences. " + addition, "Use concise answers.", True)]:
            with self.subTest(request=request, answer=answer):
                organizer, memory, written = self.drive(
                    [plan, propose(answer)], [request],
                    memory_setup=seed)
                self.assertEqual(len(written), 2)
                self.assertEqual(memory.note("all"), "Use metric units.")
                self.assertEqual(organizer.state["proposal"][0]["after"], combined)
                if apply:
                    organizer.approve()
                    self.assertEqual(memory.note("all"), combined)
                else:
                    organizer.discard()
                    self.assertEqual(memory.note("all"), "Use metric units.")

        rule = "List assumptions, then update the answer if the learner corrects one."
        open_pins = json.dumps({"action": "open", "ids": ["pinned"]})
        open_all = json.dumps({"action": "open", "ids": ["pin:all"]})
        organizer, memory, _ = self.drive(
            [open_pins, open_all, plan, propose(rule)],
            ["Remember my preference is to list assumptions, then update the answer if I correct one."],
            memory_setup=seed)
        self.assertEqual(organizer.state["proposal"][0]["after"], "Use metric units.\n" + rule)
        organizer.approve()
        self.assertEqual(memory.note("all"), "Use metric units.\n" + rule)

        for request in ("Change my saved preference for metric units to imperial units in all chats.",
                        "Update my saved preference to say I prefer imperial units in all chats.",
                        "Correct that I prefer imperial units in all chats."):
            with self.subTest(request=request):
                organizer, memory, written = self.drive(
                    [plan, propose("Use imperial units.")], [request], memory_setup=seed)
                self.assertEqual(len(written), 2)
                self.assertEqual(organizer.state["proposal"][0]["after"], "Use imperial units.")
                organizer.discard()
                self.assertEqual(memory.note("all"), "Use metric units.")

        reset = "Reset my preferences and remember that I prefer concise answers in all chats."
        for transition in (" and remember", " but remember", ", but please remember",
                           ", then remember", " and then remember"):
            with self.subTest(transition=transition):
                request = reset.replace(" and remember", transition)
                organizer, memory, written = self.drive([], [request], memory_setup=seed)
                self.assertEqual(written, [])
                self.assertEqual(memory.note("all"), "Use metric units.")
                self.assertEqual(organizer.state["proposal"][0]["before"], "Use metric units.")
                organizer.approve()
                self.assertEqual(memory.note("all"), "I prefer concise answers in all chats")

        # A qualified rule that needs interpretation still gets full planner validation.
        request = reset.replace("concise answers", "concise answers and examples")
        for copied in ("Use metric units. Prefer concise answers.", request, ""):
            with self.subTest(copied=copied):
                organizer, memory, written = self.drive(
                    [plan, propose(copied), propose("Be concise and use examples.")],
                    [request], memory_setup=seed)
                self.assertIn("reset", self.context_of(written[-1])["lastResult"]["error"])
                self.assertEqual(organizer.state["proposal"][0]["after"], "Be concise and use examples.")
                organizer.discard()
                self.assertEqual(memory.note("all"), "Use metric units.")

    def test_reset_after_a_protected_preference_replaces_only_the_requested_pin(self):
        def seed(memory):
            self.assertEqual(memory.save("normal", "", "Use metric units."), "")
            self.assertEqual(memory.save("teach", "", "Start with an example."), "")

        plan = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Set Normal preference", "depends": []}]})
        propose = json.dumps({"action": "propose", "message": "Update Normal", "changes": [
            {"op": "pin", "scope": "normal", "text": "Use concise answers."}]})
        for transition, separator in (("but please", ". Remember"), ("but", " and remember"),
                                      ("but can you", " and remember")):
            request = (f"Don't change Teach preferences {transition} reset my Normal preferences"
                       f"{separator} that I prefer concise answers in Normal mode.")
            with self.subTest(transition=transition):
                organizer, memory, _ = self.drive([plan, propose], [request], memory_setup=seed)
                self.assertEqual([p["after"] for p in organizer.state["proposal"]], ["Use concise answers."])
                self.assertEqual(memory.note("normal"), "Use metric units.")
                organizer.approve()
                self.assertEqual(memory.note("normal"), "Use concise answers.")
                self.assertEqual(memory.note("teach"), "Start with an example.")

    def test_additive_update_keeps_the_existing_rule(self):
        from desktop.intent import Intent
        organizer, memory, written = self.drive(
            [], ["Update my Guide preferences to also use hints."],
            intent=Intent(scopes=("guide",), pin_actions=(("guide", "add"),)),
            memory_setup=lambda memory: memory.save("guide", "", "Use metric units."))
        self.assertEqual(written, [])
        self.assertEqual(memory.note("guide"), "Use metric units.")
        organizer.approve()
        self.assertEqual(memory.note("guide"), "Use metric units.\nalso use hints")

    def test_single_rule_replacement_shows_the_planner_the_other_rules(self):
        from desktop.intent import Intent
        before = "Use metric units. Give the answer."
        after = "Use metric units. Give hints."
        proposal = json.dumps({"action": "propose", "message": "Change one rule", "changes": [
            {"op": "pin", "scope": "guide", "text": after}]})
        organizer, memory, written = self.drive(
            [proposal], ["Replace my Guide rule about answers with hints. Keep my other rules."],
            intent=Intent(scopes=("guide",), pin_actions=(("guide", "replace"),)),
            memory_setup=lambda db: db.save("guide", "", before))
        self.assertEqual(self.context_of(written[0])["opened"][0]["text"], before)
        self.assertEqual(memory.note("guide"), before)
        organizer.approve()
        self.assertEqual(memory.note("guide"), after)

    def test_mode_qualified_edit_replaces_the_existing_preference(self):
        for prefix, rule in (("Update the Guide mode preference to say ", "I prefer hints, not full answers"),
                             ("Please change my guided mode preference to ", "I want hints instead of answers")):
            with self.subTest(rule=rule):
                organizer, memory, written = self.drive(
                    [], [prefix + rule + "."],
                    memory_setup=lambda memory: memory.save("guide", "", "Give full answers."))
                self.assertEqual(written, [])
                self.assertEqual([p["after"] for p in organizer.state["proposal"]], [rule])
                self.assertEqual(memory.note("guide"), "Give full answers.")
                organizer.approve()
                self.assertEqual(memory.note("guide"), rule)
                self.assertEqual(memory.note("all"), "")

    def test_named_clear_and_imperative_replacement_preserve_other_pins(self):
        def seed(memory):
            self.assertEqual(memory.save("guide", "", "Give the answer."), "")
            self.assertEqual(memory.save("teach", "", "Use diagrams."), "")

        for request, expected in [
                ("Clear my guided mode preferences.", ""),
                ("Reset all preferences in Guide mode.", ""),
                ("Replace my Guide preferences with hints only.", "hints only"),
                ("Update my Guide preference to ask one question.", "ask one question")]:
            with self.subTest(request=request):
                organizer, memory, written = self.drive([], [request], memory_setup=seed)
                self.assertEqual(written, [])
                self.assertEqual(memory.note("guide"), "Give the answer.")
                self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["Guide"])
                organizer.approve()
                self.assertEqual(memory.note("guide"), expected)
                self.assertEqual(memory.note("teach"), "Use diagrams.")

    def test_record_only_request_keeps_preferences_out_of_the_plan_and_review(self):
        from desktop.intent import Intent
        plan = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Set up coursework", "depends": []}]})
        organizer, memory, written = self.drive(
            [plan, PROP1], ["Create a Vela-9 folder."], intent=Intent(records="write"),
            memory_setup=lambda db: db.save("all", "", "Use metric units."))
        self.assertEqual(len(written), 2)
        for request in written:
            context = self.context_of(request)
            self.assertEqual(context["pinScopes"], [])
            self.assertNotIn("Use metric units.", str(context))
        self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["Vela-9"])
        organizer.approve()
        self.assertEqual(memory.note("all"), "Use metric units.")
        self.assertEqual(sum(n["title"] == "Vela-9" for n in memory.children("root")), 1)

    def test_joined_record_command_and_preference_share_one_revision(self):
        one = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Set up coursework", "depends": []}]})
        for request, expected in [
                ("Remember that I prefer hints in Guide mode and create a folder called Vela-9.",
                 "Be concise.\nI prefer hints in Guide mode"),
                ("Make a folder called Vela-9, then clear my Guide preferences.", "")]:
            with self.subTest(request=request):
                organizer, memory, written = self.drive([one, PROP1], [request],
                    memory_setup=lambda m: m.save("guide", "", "Be concise."))
                self.assertEqual(len(written), 2)
                self.assertNotIn("Guide", self.context_of(written[0])["original"])
                self.assertEqual(self.context_of(written[1])["pinScopes"], [])
                self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["Vela-9", "Guide"])
                before = len(memory.history())
                organizer.approve()
                self.assertEqual(len(memory.history()), before + 1)
                self.assertEqual(memory.note("guide"), expected)
                self.assertEqual(sum(n["title"] == "Vela-9" for n in memory.children("root")), 1)

    def test_record_id_is_not_a_task_dependency(self):
        invalid = PLAN2.replace('"depends": []', '"depends": ["pin:all"]')
        organizer, memory, written = self.drive([invalid, PLAN2, PROP1, PROP2])
        error = self.context_of(written[1])["lastResult"]["error"]
        self.assertIn("T1", error)
        self.assertIn("[]", error)
        self.assertEqual(len(organizer.state["proposal"]), 2)
        organizer.discard()
        self.assertEqual(memory.history(), [])

    def test_all_preferences_in_guide_only_targets_guide(self):
        def seed(memory):
            self.assertEqual(memory.save("all", "", "Use metric units."), "")
            self.assertEqual(memory.save("guide", "", "Show full solutions."), "")

        request = "Reset all preferences in Guide mode and remember that I prefer short answers."
        organizer, memory, written = self.drive([], [request], memory_setup=seed)
        self.assertEqual(written, [])
        self.assertEqual(len(organizer.state["tasks"]), 1)
        self.assertEqual(organizer.state["proposal"][0]["before"], "Show full solutions.")
        self.assertEqual(memory.note("guide"), "Show full solutions.")
        organizer.approve()
        self.assertEqual(memory.note("guide"), "I prefer short answers")
        self.assertEqual(memory.note("all"), "Use metric units.")

    def test_scoped_reset_preserves_an_addition_to_a_different_pin(self):
        from desktop.intent import Intent

        def seed(memory):
            self.assertEqual(memory.save("all", "", "Use metric units."), "")
            self.assertEqual(memory.save("guide", "", "Show the solution."), "")

        shared = "I prefer concise answers in all chats"
        guide = "I prefer only hints in Guide mode"
        question = f"Remember that {shared}, but reset my Guide preferences and remember that {guide}."
        organizer, memory, written = self.drive([], [question], memory_setup=seed)
        self.assertEqual(written, [])
        combined = "Use metric units.\n" + shared
        self.assertEqual([p["after"] for p in organizer.state["proposal"]], [combined, guide])
        self.assertEqual(memory.note("all"), "Use metric units.")
        self.assertEqual(memory.note("guide"), "Show the solution.")
        organizer.approve()
        self.assertEqual(memory.note("all"), combined)
        self.assertEqual(memory.note("guide"), guide)
        self.assertEqual(memory.note("teach"), "")

        # Some classifiers count the same preference as a course note too.
        organizer, memory, written = self.drive(
            [], [question], memory_setup=seed, intent=Intent(scopes=("all", "guide"), records="write"))
        self.assertEqual(written, [])
        self.assertEqual([p["after"] for p in organizer.state["proposal"]], [combined, guide])
        head = memory.head()
        organizer.discard()
        self.assertEqual(memory.head(), head)
        self.assertEqual(memory.note("guide"), "Show the solution.")

        organizer, memory, _ = self.drive([], [question], memory_setup=seed)
        self.assertEqual(memory.save("all", memory.note("all"), "Other edit"), "")
        organizer.approve()
        self.assertTrue(organizer.state["error"])
        self.assertEqual(memory.note("all"), "Other edit")
        self.assertEqual(memory.note("guide"), "Show the solution.")

    def test_explicit_pin_change_leaves_only_the_folder_for_the_planner(self):
        request = ("Reset my Guide preferences and remember that I prefer short answers in Guide mode. "
                   "Create a folder called Vela-9.")
        plan = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Set up a new workspace", "depends": []}]})
        replace = json.dumps({"action": "propose", "message": "Replace Guide", "changes": [
            {"op": "pin", "scope": "guide", "text": "Use short answers."}]})
        invalid_parent = PROP1.replace('"root"', '"pin:guide"')
        organizer, memory, written = self.drive(
            [plan, invalid_parent, PROP1], [request],
            memory_setup=lambda memory: memory.save("guide", "", "Be detailed."))
        prompt = written[0]["messages"][-1]["content"]
        self.assertIn("Create a folder called Vela-9.", prompt)
        for body in written:
            context = self.context_of(body)
            self.assertEqual(context["original"], "Create a folder called Vela-9.")
            self.assertEqual(context["pinScopes"], [])
            self.assertEqual([node["id"] for node in context["opened"]], ["root"])
            self.assertNotIn("pinned", context.get("availableToOpen", []))
            self.assertNotIn("short answers", body["messages"][-1]["content"])
        self.assertIn('parent "root"', self.context_of(written[-1])["lastResult"]["error"])
        self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["Vela-9", "Guide"])
        self.assertEqual(memory.note("guide"), "Be detailed.")
        self.assertNotIn("Vela-9", [item["title"] for item in memory.children("root")])
        organizer.approve()
        self.assertEqual(memory.note("guide"), "I prefer short answers in Guide mode")
        self.assertIn("Vela-9", [item["title"] for item in memory.children("root")])

        organizer, memory, written = self.drive([plan, replace, PROP1], [request])
        self.assertIn("already handled", self.context_of(written[-1])["lastResult"]["error"])
        self.assertEqual(len(organizer.state["proposal"]), 2)
        organizer.discard()
        self.assertEqual(memory.history(), [])

    def test_clear_guide_and_add_a_preference_across_every_mode(self):
        def seed(memory):
            self.assertEqual(memory.save("all", "", "Use metric units."), "")
            self.assertEqual(memory.save("guide", "", "Show full solutions."), "")

        request = "Reset my Guide preferences and remember that I prefer concise answers across every mode."
        organizer, memory, written = self.drive([], [request], memory_setup=seed)
        self.assertEqual(written, [])
        combined = "Use metric units.\nI prefer concise answers across every mode"
        self.assertEqual([p["after"] for p in organizer.state["proposal"]], ["(cleared)", combined])
        self.assertEqual(memory.note("guide"), "Show full solutions.")
        organizer.approve()
        self.assertEqual(memory.note("guide"), "")
        self.assertEqual(memory.note("all"), combined)

        # A fresh Guide pin needs no write or extra approval step.
        organizer, memory, written = self.drive([], [request])
        self.assertEqual(written, [])
        self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["All modes"])
        organizer.discard()
        self.assertEqual(memory.note("all"), "")

    def test_scoped_reset_rejects_misrouted_operations_before_review(self):
        request = "Reset my Guide preferences, then save that I like succinct explanations and examples."
        plan = json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "Style", "depends": []}]})
        correct = json.dumps({"action": "propose", "message": "Revised style", "changes": [
            {"op": "pin", "scope": "guide", "text": "Explain briefly and use examples."}]})
        crossed = correct.replace("Explain briefly", "Explain briefly in every chat")
        organizer, memory, written = self.drive([plan, crossed, correct], [request])
        self.assertEqual(self.context_of(written[1])["pinScopes"], ["guide"])
        self.assertIn("other modes", self.context_of(written[2])["lastResult"]["error"])
        self.assertEqual([item["title"] for item in organizer.state["proposal"]], ["Guide"])
        self.assertEqual(memory.note("guide"), "")
        organizer.approve()
        self.assertEqual(memory.note("guide"), "Explain briefly and use examples.")
        self.assertEqual(memory.note("all"), "")

    def test_mixed_reset_keeps_independent_writes_regardless_of_plan_wording(self):
        request = ("Reset my preferences, then remember that I prefer concise answers in all chats. "
                   "Create a Vela-9 folder with a Reference note inside it saying flicker.")
        plan = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Organize Vela-9", "depends": []},
            {"id": "T2", "title": "Record the observation", "depends": ["T1"]}]})
        replan = json.dumps({"action": "replan", "reason": "Revise the remaining task"})
        organizer, memory, written = self.drive(
            [plan, PROP1, replan, PLAN2, PROP2], [request],
            memory_setup=lambda memory: memory.save("all", "", "Use metric units."))
        self.assertEqual(self.context_of(written[-1])["current"], ["T2"])
        self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["Vela-9", "Reference", "All modes"])
        self.assertEqual(memory.note("all"), "Use metric units.")
        organizer.approve()
        self.assertEqual(memory.note("all"), "I prefer concise answers in all chats")
        folder = next(item for item in memory.children("root") if item["title"] == "Vela-9")
        note, = memory.children(folder["id"])
        self.assertEqual(memory.inspect_node(note["id"])["text"], "flicker")

    def test_mixed_record_plan_requires_the_child_under_the_staged_parent(self):
        request = ("Remember that I prefer hints in Guide mode. "
                   "Make a folder named Vela-9 with a note titled Reference inside it saying flicker.")
        short = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Set up the whole course", "depends": []}]})
        # The staged folder's ID is chosen by the model, independent of the task ID.
        folder = PROP1.replace("new1", "new4")
        wrong = PROP2.replace("new1", "root")
        child = PROP2.replace("new1", "new4")
        organizer, memory, written = self.drive([short, PLAN2, folder, wrong, child], [request])
        self.assertIn("2 task", self.context_of(written[1])["lastResult"]["error"])
        self.assertIn("new4", self.context_of(written[-1])["lastResult"]["error"])
        self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["Vela-9", "Reference", "Guide"])
        self.assertEqual(organizer.state["proposal"][1]["destination"], "Vela-9")
        organizer.discard()
        self.assertEqual(memory.history(), [])

    def test_mixed_reset_retains_folder_and_requires_the_requested_pin(self):
        request = ("Create a folder called Vela-9. Reset my Guide preferences and remember "
                   "that I prefer short answers and examples.")
        first = {"id": "T1", "title": "Organize the course", "depends": []}
        second = {"id": "T2", "title": "Adjust tutoring style", "depends": []}
        plan = json.dumps({"action": "plan", "tasks": [first, second]})
        shorter = json.dumps({"action": "plan", "tasks": [first]})
        open_all = json.dumps({"action": "open", "ids": ["pin:all"]})
        guide = json.dumps({"action": "propose", "message": "Adjust style", "changes": [
            {"op": "pin", "scope": "guide", "text": "Keep it brief."}]})
        shared = guide.replace('"guide"', '"all"')
        for script in ([shorter, PROP1, plan, guide], [plan, PROP1, open_all, shared, plan, guide]):
            with self.subTest(script=script):
                organizer, memory, written = self.drive(script, [request],
                    memory_setup=lambda m: m.save("all", "", "Use metric units."))
                self.assertEqual(len(written), len(script))
                self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["Vela-9", "Guide"])
                self.assertEqual(memory.note("guide"), "")
                organizer.approve()
                self.assertEqual(memory.note("guide"), "Keep it brief.")
                self.assertEqual(memory.note("all"), "Use metric units.")
                self.assertEqual(sum(n["title"] == "Vela-9" for n in memory.children("root")), 1)

    def test_repeated_pin_proposal_replans_without_losing_the_staged_preference(self):
        first = {"id": "T1", "title": "Set response preference", "depends": []}
        duplicate = {"id": "T2", "title": "Update all-mode pin", "depends": ["T1"]}
        plan = json.dumps({"action": "plan", "tasks": [first, duplicate]})
        proposal = json.dumps({"action": "propose", "message": "Update preference", "changes": [
            {"op": "pin", "scope": "all", "text": "Use concise answers and metric units."}]})
        corrected = json.dumps({"action": "plan", "tasks": [first]})
        organizer, memory, written = self.drive([plan, proposal, proposal, corrected],
            ["Remember that I prefer concise answers and metric units in all chats."])
        context = self.context_of(written[3])
        self.assertTrue(context["lastResult"]["replanRequired"])
        self.assertIn("T2", context["lastResult"]["error"])
        self.assertIn("T1", context["lastResult"]["error"])
        self.assertEqual(len(written), 4)
        self.assertEqual(len(organizer.state["proposal"]), 1)
        self.assertEqual(memory.note("all"), "")
        organizer.approve()
        self.assertEqual(memory.note("all"), "Use concise answers and metric units.")

    def test_all_chats_preference_does_not_spread_to_individual_modes(self):
        first = {"id": "T1", "title": "Set all-mode preference", "depends": []}
        extra = {"id": "T2", "title": "Set mode preference", "depends": ["T1"]}
        plan = json.dumps({"action": "plan", "tasks": [first, extra]})
        corrected = json.dumps({"action": "plan", "tasks": [first]})
        shared = json.dumps({"action": "propose", "message": "All modes", "changes": [
            {"op": "pin", "scope": "all", "text": "Use concise answers."}]})
        opened = json.dumps({"action": "open", "ids": ["pin:teach"]})
        teach = json.dumps({"action": "propose", "message": "Teach", "changes": [
            {"op": "pin", "scope": "teach", "text": "Use concise answers."}]})
        question = "Remember that I prefer short and concise answers in all chats."
        organizer, memory, written = self.drive([plan, shared, opened, teach, corrected], [question])
        self.assertEqual(len(organizer.state["proposal"]), 1)
        self.assertTrue(self.context_of(written[-1])["lastResult"]["replanRequired"])
        organizer.approve()
        self.assertEqual(memory.note("all"), "Use concise answers.")
        self.assertEqual(memory.note("teach"), "")

        organizer, memory, _ = self.drive([plan, shared, teach],
            [question + " Also save this in Teach mode."])
        self.assertEqual(len(organizer.state["proposal"]), 2)
        organizer.approve()
        self.assertEqual(memory.note("teach"), "Use concise answers.")

        third = {"id": "T3", "title": "Apply to other modes", "depends": ["T2"]}
        overplanned = json.dumps({"action": "plan", "tasks": [first, extra, third]})
        guide = json.dumps({"action": "propose", "message": "Guide", "changes": [
            {"op": "pin", "scope": "guide", "text": "Give only hints."}]})
        organizer, memory, written = self.drive([overplanned, shared, guide, opened, teach, plan],
            [question + " In guided mode, remember that I prefer only hints."])
        self.assertEqual([n["id"] for n in self.context_of(written[0])["opened"]],
                         ["root", "pinned", "pin:all", "pin:guide"])
        self.assertTrue(self.context_of(written[-1])["lastResult"]["replanRequired"])
        self.assertEqual(len(organizer.state["proposal"]), 2)
        organizer.approve()
        self.assertEqual(memory.note("all"), "Use concise answers.")
        self.assertEqual(memory.note("guide"), "Give only hints.")
        self.assertEqual(memory.note("teach"), "")

        organizer, memory, _ = self.drive([plan, shared, guide],
            [question + " Never give direct answers in Guide mode."])
        self.assertEqual(len(organizer.state["proposal"]), 2)
        organizer.approve()
        self.assertEqual(memory.note("guide"), "Give only hints.")

    def test_future_task_feedback_reaches_the_next_proposal(self):
        combined = json.loads(PROP1)
        combined["changes"].extend(json.loads(PROP2)["changes"])
        organizer, memory, written = self.drive([PLAN2, json.dumps(combined), PROP1, PROP2])
        correction = self.context_of(written[2])["lastResult"]["error"]
        self.assertIn("2 changes for 1 current task", correction)
        self.assertIn("T1", correction)
        self.assertEqual(len(organizer.state["proposal"]), 2)
        self.assertEqual(memory.history(), [])

    def test_proposal_message_cannot_claim_an_unapproved_write(self):
        proposal = json.loads(PROP2)
        proposal["message"] = "I've saved the changes."
        organizer, memory, _ = self.drive([PLAN2, PROP1, json.dumps(proposal)])
        self.assertEqual(len(organizer.state["proposal"]), 2)
        self.assertEqual(memory.history(), [])
        reply = organizer.state["messages"][-1]["text"]
        self.assertNotIn(proposal["message"], reply)
        self.assertIn("Apply", reply)

    def test_model_mismatch_does_not_reopen_discarded_request(self):
        organizer, memory, written = self.drive([PLAN2, PROP1, PROP2])
        self.assertTrue(organizer.state["proposal"])
        organizer.discard()
        provider = self.provider(self._server)
        organizer.send(provider, "other", "new request")
        self.assertIn("different model", organizer.state["error"])
        self.assertFalse(organizer.state["retryable"])
        self.assertFalse(organizer.resume(provider, "demo"))
        self.assertEqual(len(written), 3)
        self.assertEqual(memory.history(), [])

    def test_stale_retry_refreshes_error_without_contacting_provider(self):
        organizer, memory, written = self.drive([""])
        self.assertTrue(organizer.state["retryable"])
        self.assertEqual(memory.save("all", "", "New preference"), "")
        updates = []
        organizer.changed.connect(lambda: updates.append(organizer.state))
        self.assertFalse(organizer.resume(self.provider(self._server), "demo"))
        self.assertTrue(updates)
        self.assertIn("Memory changed", updates[-1]["error"])
        self.assertFalse(updates[-1]["retryable"])
        self.assertEqual(len(written), 1)

    def test_retry_honors_explicit_default_thinking(self):
        organizer, _, written = self.drive(["", PLAN2, PROP1, PROP2], requests=())
        provider = self.provider(self._server)
        organizer.send(provider, "demo", "Add the note", think=False)
        self.wait_idle(organizer)
        self.assertIs(written[0]["chat_template_kwargs"]["enable_thinking"], False)
        self.assertNotIn("reasoning_effort", written[0])
        self.assertTrue(organizer.resume(provider, "demo", None))
        self.wait_idle(organizer)
        self.assertTrue(organizer.state["proposal"])
        for body in written[1:]:
            self.assertNotIn("reasoning_effort", body)
            self.assertNotIn("chat_template_kwargs", body)

    def test_plan_tool_unavailable_during_execution(self):
        # execution-phase plan changes must go through the explicit replan
        # action: the plan tool itself is not even registered for that role
        script = [PLAN2, PROP1]
        organizer, memory, written = self.drive(script)
        registry = organizer._registry()
        ok, error = registry.call("plan", {"tasks": [
            {"id": "T1", "title": "x", "depends": []}]}, "organizer.execute")
        self.assertFalse(ok)
        self.assertIn("not available", error)
        ok, _ = registry.call("plan", {"tasks": [
            {"id": "T1", "title": "x", "depends": []}]}, "organizer.plan")
        self.assertTrue(ok)
        # execution-phase schema descriptions offer replan, not plan
        names = [d["name"] for d in registry.describe("organizer.execute")]
        self.assertIn("replan", names)
        self.assertNotIn("plan", names)

    def test_call_cap_bounds_runaway(self):
        # model always re-plans: the harness must bound total calls and pause
        script = [json.dumps({"action": "plan", "tasks": [{"id": "T1", "title": "a", "depends": []}]})] + [
            json.dumps({"action": "replan", "reason": "again"})] * 40
        organizer, memory, written = self.drive(script)
        self.assertLessEqual(len(written), 35)
        self.assertTrue(organizer.state["paused"] or organizer.state["error"])
        self.assertEqual(memory.history(), [])


if __name__ == "__main__":
    unittest.main()
