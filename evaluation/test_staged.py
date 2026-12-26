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

    def drive(self, script, requests=("go",), memory_setup=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        bridge, memory = self.make_bridge(directory.name)
        organizer = bridge.organizer
        written = []
        server = make_server(list(script), written)
        self.addCleanup(server.shutdown)
        self.addCleanup(bridge.close)
        self._server = server
        if memory_setup:
            memory_setup(memory)
        for request in requests:
            organizer.send(self.provider(server), "demo", request)
            self.wait_idle(organizer)
        return organizer, memory, written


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
                (addition, "Use concise answers.", True),
                (addition, combined, False),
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
        copied_pin = "Use metric units. Prefer concise answers in all chats."
        for request, copied in ((reset, None), (reset, copied_pin), (reset, reset),
                                (reset.replace(" and remember", " but remember"), copied_pin),
                                (reset.replace(" and remember", ", but please remember"), copied_pin),
                                (reset.replace(" and remember", ", then remember"), ""),
                                (reset.replace(" and remember", ", then remember"), copied_pin),
                                (reset.replace(" and remember", " and then remember"), copied_pin)):
            with self.subTest(request=request, copied=copied):
                steps = []
                if copied is not None:
                    steps.append(propose(copied))
                steps.append(propose("Use concise answers."))
                organizer, memory, written = self.drive(steps, [request], memory_setup=seed)
                self.assertEqual(len(written), len(steps))
                self.assertEqual(memory.note("all"), "Use metric units.")
                self.assertEqual(organizer.state["proposal"][0]["before"], "Use metric units.")
                self.assertEqual(organizer.state["proposal"][0]["after"], "Use concise answers.")
                if copied is not None:
                    self.assertIn("reset", self.context_of(written[1])["lastResult"]["error"])
                    organizer.discard()
                    self.assertEqual(memory.note("all"), "Use metric units.")
                else:
                    organizer.approve()
                    self.assertEqual(memory.note("all"), "Use concise answers.")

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

    def test_mode_qualified_edit_replaces_the_existing_preference(self):
        proposal = json.dumps({"action": "propose", "message": "Update Guide", "changes": [
            {"op": "pin", "scope": "guide", "text": "Give hints only."}]})
        for request in ("Update the Guide mode preference to say I prefer hints, not full answers.",
                        "Please change my guided mode preference to I want hints instead of answers."):
            with self.subTest(request=request):
                empty = proposal.replace("Give hints only.", "")
                organizer, memory, written = self.drive(
                    [empty, proposal], [request],
                    memory_setup=lambda memory: memory.save("guide", "", "Give full answers."))
                self.assertEqual(self.context_of(written[0])["currentPins"], {"T1": "guide"})
                self.assertEqual([p["after"] for p in organizer.state["proposal"]], ["Give hints only."])
                self.assertEqual(memory.note("guide"), "Give full answers.")
                organizer.approve()
                self.assertEqual(memory.note("guide"), "Give hints only.")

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

        proposal = json.dumps({"action": "propose", "message": "Replace Guide", "changes": [
            {"op": "pin", "scope": "guide", "text": "Use short answers."}]})
        echoed = proposal.replace("Use short answers.", "Reset all preferences. Prefer short answers.")
        request = "Reset all preferences in Guide mode and remember that I prefer short answers."
        organizer, memory, written = self.drive([echoed, proposal], [request], memory_setup=seed)
        self.assertEqual(len(organizer.state["tasks"]), 1)
        self.assertEqual(self.context_of(written[0])["currentPins"], {"T1": "guide"})
        self.assertEqual({t["name"] for t in self.context_of(written[0])["tools"]}, {"propose", "say"})
        self.assertIn("reset", self.context_of(written[-1])["lastResult"]["error"])
        self.assertEqual([n["id"] for n in self.context_of(written[0])["opened"]], ["root", "pinned", "pin:guide"])
        for body in written:
            self.assertEqual(self.context_of(body)["opened"][-1]["text"], "")
        self.assertEqual(organizer.state["proposal"][0]["before"], "Show full solutions.")
        self.assertNotIn("pin:all", written[0]["messages"][-1]["content"])
        self.assertEqual(memory.note("guide"), "Show full solutions.")
        organizer.approve()
        self.assertEqual(memory.note("guide"), "Use short answers.")
        self.assertEqual(memory.note("all"), "Use metric units.")

    def test_scoped_reset_preserves_an_addition_to_a_different_pin(self):
        def seed(memory):
            self.assertEqual(memory.save("all", "", "Use metric units."), "")
            self.assertEqual(memory.save("guide", "", "Show the solution."), "")

        def propose(scope, text):
            return json.dumps({"action": "propose", "message": "Update " + scope, "changes": [
                {"op": "pin", "scope": scope, "text": text}]})

        shared = propose("all", "Use concise answers.")
        copied = propose("guide", "Show the solution. Give only hints.")
        guide = propose("guide", "Give only hints.")
        question = ("Remember that I prefer concise answers in all chats, but reset my Guide preferences "
                    "and remember that I prefer only hints in Guide mode.")
        organizer, memory, written = self.drive([shared, copied, guide], [question], memory_setup=seed)
        self.assertEqual(self.context_of(written[0])["original"], question)
        for body in written:
            opened = {n["id"]: n["text"] for n in self.context_of(body)["opened"]}
            self.assertEqual(opened["pin:guide"], "")
            self.assertEqual(opened["pin:all"], "Use metric units.")
        self.assertEqual(self.context_of(written[0])["currentPins"], {"T1": "all"})
        self.assertEqual(self.context_of(written[-1])["currentPins"], {"T2": "guide"})
        self.assertIn('"I prefer concise answers in all chats"', written[0]["messages"][-1]["content"])
        self.assertIn('"I prefer only hints in Guide mode"', written[-1]["messages"][-1]["content"])
        combined = "Use metric units.\nUse concise answers."
        self.assertEqual([p["after"] for p in organizer.state["proposal"]], [combined, "Give only hints."])
        self.assertIn("reset", self.context_of(written[-1])["lastResult"]["error"])
        self.assertEqual(memory.note("all"), "Use metric units.")
        self.assertEqual(memory.note("guide"), "Show the solution.")
        organizer.approve()
        self.assertEqual(memory.note("all"), combined)
        self.assertEqual(memory.note("guide"), "Give only hints.")

    def test_pin_hint_preserves_a_separate_folder_request(self):
        request = ("Reset my Guide preferences and remember that I prefer short answers in Guide mode. "
                   "Create a folder called Vela-9.")
        plan = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Replace pin:guide", "depends": []},
            {"id": "T2", "title": "Create Vela-9 folder", "depends": ["T1"]}]})
        replace = json.dumps({"action": "propose", "message": "Replace Guide", "changes": [
            {"op": "pin", "scope": "guide", "text": "Use short answers."}]})
        invalid_parent = PROP1.replace('"root"', '"pin:guide"')
        organizer, memory, written = self.drive(
            [plan, replace, invalid_parent, PROP1], [request],
            memory_setup=lambda memory: memory.save("guide", "", "Be detailed."))
        prompt = written[0]["messages"][-1]["content"]
        self.assertIn("Create a folder called Vela-9.", prompt)
        self.assertNotIn('"id": "T1"', prompt)
        self.assertIn("other requested writes", prompt)
        self.assertNotIn("pin:guide", written[-1]["messages"][-1]["content"])
        self.assertIn("Create Vela-9 folder", written[-1]["messages"][-1]["content"])
        self.assertIn('parent "root"', self.context_of(written[-1])["lastResult"]["error"])
        self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["Guide", "Vela-9"])
        self.assertEqual(memory.note("guide"), "Be detailed.")
        self.assertNotIn("Vela-9", [item["title"] for item in memory.children("root")])
        organizer.approve()
        self.assertEqual(memory.note("guide"), "Use short answers.")
        self.assertIn("Vela-9", [item["title"] for item in memory.children("root")])

    def test_clear_guide_and_add_a_preference_across_every_mode(self):
        def seed(memory):
            self.assertEqual(memory.save("all", "", "Use metric units."), "")
            self.assertEqual(memory.save("guide", "", "Show full solutions."), "")

        clear = json.dumps({"action": "propose", "message": "Clear Guide", "changes": [
            {"op": "pin", "scope": "guide", "text": ""}]})
        add = json.dumps({"action": "propose", "message": "Update All modes", "changes": [
            {"op": "pin", "scope": "all", "text": "Use concise answers."}]})
        request = "Reset my Guide preferences and remember that I prefer concise answers across every mode."
        misplaced = clear.replace('"text": ""', '"text": "Use concise answers across every mode."')
        organizer, memory, written = self.drive([misplaced, clear, add], [request], memory_setup=seed)
        self.assertEqual([n["id"] for n in self.context_of(written[0])["opened"]],
                         ["root", "pinned", "pin:guide", "pin:all"])
        self.assertEqual(self.context_of(written[0])["currentPins"], {"T1": "guide"})
        self.assertIn("different pin", self.context_of(written[1])["lastResult"]["error"])
        combined = "Use metric units.\nUse concise answers."
        self.assertEqual([p["after"] for p in organizer.state["proposal"]], ["(cleared)", combined])
        self.assertEqual(memory.note("guide"), "Show full solutions.")
        organizer.approve()
        self.assertEqual(memory.note("guide"), "")
        self.assertEqual(memory.note("all"), combined)

        # A fresh Guide pin needs no write or extra approval step.
        organizer, memory, written = self.drive([add], [request])
        self.assertEqual(len(written), 1)
        self.assertEqual(self.context_of(written[0])["currentPins"], {"T1": "all"})
        organizer.discard()
        self.assertEqual(memory.note("all"), "")

    def test_scoped_reset_rejects_misrouted_operations_before_review(self):
        request = "Reset my Guide preferences, then save that I like succinct explanations."
        correct = json.dumps({"action": "propose", "message": "Revised style", "changes": [
            {"op": "pin", "scope": "guide", "text": "Keep explanations brief."}]})
        for wrong in (PROP1, correct.replace('"guide"', '"all"')):
            with self.subTest(wrong=wrong):
                organizer, memory, written = self.drive([wrong, correct], [request])
                self.assertEqual(len(written), 2)
                self.assertEqual(self.context_of(written[0])["currentPins"], {"T1": "guide"})
                self.assertEqual([item["title"] for item in organizer.state["proposal"]], ["Guide"])
                self.assertEqual(memory.note("guide"), "")
                organizer.approve()
                self.assertEqual(memory.note("guide"), "Keep explanations brief.")
                self.assertEqual(memory.note("all"), "")

    def test_mixed_reset_keeps_independent_writes_regardless_of_plan_wording(self):
        request = ("Reset my preferences, then remember that I prefer concise answers in all chats. "
                   "Create a Vela-9 folder with a Reference note inside it saying flicker.")
        plan = json.dumps({"action": "plan", "tasks": [
            {"id": "T1", "title": "Keep it brief", "depends": []},
            {"id": "T2", "title": "Organize Vela-9", "depends": []},
            {"id": "T3", "title": "Record the observation", "depends": ["T2"]}]})
        proposal = json.dumps({"action": "propose", "message": "Update style", "changes": [
            {"op": "pin", "scope": "all", "text": "Use concise answers."}]})
        duplicate = proposal.replace("Use concise answers.", "Keep replies brief.")
        revised = plan.replace("Keep it brief", "Short responses everywhere")
        organizer, memory, written = self.drive(
            [plan, proposal, duplicate, revised, PROP1, PROP2], [request],
            memory_setup=lambda memory: memory.save("all", "", "Use metric units."))
        self.assertTrue(self.context_of(written[3])["lastResult"]["replanRequired"])
        self.assertEqual([p["title"] for p in organizer.state["proposal"]], ["All modes", "Vela-9", "Reference"])
        self.assertEqual(memory.note("all"), "Use metric units.")
        organizer.approve()
        self.assertEqual(memory.note("all"), "Use concise answers.")
        folder = next(item for item in memory.children("root") if item["title"] == "Vela-9")
        note, = memory.children(folder["id"])
        self.assertEqual(memory.inspect_node(note["id"])["text"], "flicker")

    def test_mixed_reset_retains_folder_and_requires_the_requested_pin(self):
        request = ("Create a folder called Vela-9. Reset my Guide preferences and remember "
                   "that I prefer short answers.")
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
        question = "Remember that I prefer concise answers in all chats."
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
