"""Unified agent harness: planner guide, native tool loop, bounded page reads,
staged memory, JSON fallback. A scripted OpenAI-compatible server plays the model."""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")
from PySide6.QtWidgets import QApplication  # noqa: E402

from desktop.memory import PinnedMemory  # noqa: E402

APP = QApplication.instance() or QApplication([])


def make_server(script, written):
    """script items: {"text": str, "think": str} or {"call": (name, args), "think": str}."""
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
            step = script.pop(0) if script else {"text": "done"}
            deltas = []
            if step.get("think"):
                deltas.append({"reasoning_content": step["think"]})
            if "call" in step:
                name, args = step["call"]
                deltas.append({"tool_calls": [{"index": 0, "id": "x", "function": {
                    "name": name, "arguments": json.dumps(args)}}]})
            else:
                deltas.append({"content": step["text"]})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for i, delta in enumerate(deltas):
                last = i == len(deltas) - 1
                chunk = {"choices": [{"delta": delta, "finish_reason": "stop" if last else None}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


class AgentTest(unittest.TestCase):
    def setUp(self):
        from desktop.grove import ChatBridge
        self.tmp = tempfile.TemporaryDirectory()
        self.memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.written, self.result, self.errors, self.text = [], [], [], []
        self.bridge.finished.connect(lambda r, _parts: self.result.append(r))
        self.bridge.failed.connect(self.errors.append)
        self.bridge.delta.connect(self.text.append)
        self.bridge.streamReset.connect(self.text.clear)

    def tearDown(self):
        self.bridge.close()
        self.stop_server()
        self.tmp.cleanup()

    def stop_server(self):
        if getattr(self, "server", None):
            self.server.shutdown()
            self.server.server_close()

    def run_turn(self, script, question="hi", mode="normal", native=True, shelf=None, course=False, guide="",
                 expect_error=False):
        self.stop_server()
        self.server = make_server(list(script), self.written)
        self.bridge.setCourseEnabled(0, course, {}, "demo")
        self.bridge.send({"provider": {"api": "openai", "port": self.server.server_port}, "model": "demo",
                          "mode": mode, "context": "{}", "files": [], "nativeTools": native,
                          "shelf": shelf or [], "chatIndex": 0,
                          "guide": guide, "messages": [{"role": "user", "content": question}]})
        deadline = time.time() + 20
        while not (self.result or self.errors) and time.time() < deadline:
            APP.processEvents()
            time.sleep(0.01)
        if expect_error:
            return self.errors
        self.assertFalse(self.errors, self.errors)
        self.assertTrue(self.result, "turn never finished")
        return "".join(self.text)

    def system(self, body):
        return body["messages"][0]["content"]

    def test_planner_guides_agent_and_sees_mode(self):
        answer = self.run_turn([{"text": "GUIDE: ask one question", "think": "PLANNER-SECRET"},
                                {"text": "What do you notice?"}], mode="guide")
        self.assertEqual(answer, "What do you notice?")
        plan, step = self.written
        self.assertIn("Grove's planner", self.system(plan))
        self.assertIn("Guide:", self.system(plan))
        self.assertNotIn("tools", plan)
        self.assertIn("GUIDE: ask one question", self.system(step))
        self.assertNotIn("PLANNER-SECRET", json.dumps(step))

    def test_planner_splits_request_into_parts(self):
        self.run_turn([{"text": "Write the summary.\n---\nMake a PDF of the summary."}, {"text": "Summary"}])
        self.assertEqual(self.result[0]["nextGuides"], ["Make a PDF of the summary."])
        self.assertIn("do not do them yourself:\nMake a PDF", self.system(self.written[1]))
        self.result.clear()
        self.written.clear()
        self.run_turn([{"text": "PDF done"}], guide="Make a PDF of the summary.")
        self.assertEqual(len(self.written), 1)  # no planner call for a later part
        self.assertIn("Make a PDF of the summary.", self.system(self.written[0]))
        self.assertEqual(self.result[0]["nextGuides"], [])

    def test_long_document_read_in_bounded_groups(self):
        book = Path(self.tmp.name) / "chapter4.txt"
        book.write_text(" ".join(f"Page{n:02d}topic " + "word " * 590 for n in range(1, 11)))
        shelf = [{"id": "sh1", "path": str(book), "title": "Chapter 4", "count": 10, "kind": "text"}]
        script = [{"text": "Read the whole chapter in groups."},
                  {"call": ("read_document", {"document": "sh1", "first_page": 1, "last_page": 10}),
                   "think": "start at page 1"},
                  {"call": ("read_document", {"document": "sh1", "first_page": 5, "last_page": 10})},
                  {"call": ("read_document", {"document": "sh1", "first_page": 9, "last_page": 10})},
                  {"text": "Summary [Page 1]"}]
        answer = self.run_turn(script, "summarise chapter 4", shelf=shelf)
        self.assertEqual(answer, "Summary [Page 1]")
        first_result = self.written[2]["messages"][-1]
        self.assertEqual(first_result["role"], "tool")
        self.assertIn("pages 1-4 of", first_result["content"])
        self.assertIn("read pages 5-8 next", first_result["content"])
        calls = self.written[2]["messages"][-2]["tool_calls"]
        self.assertEqual(calls[0]["id"], first_result["tool_call_id"])
        self.assertIn("start at page 1", self.system(self.written[2]))
        final = self.written[-1]["messages"]
        self.assertEqual([m["role"] for m in final[1:]], ["user"] + ["assistant", "tool"] * 3)
        self.assertIn("pages 9-10 of", final[-1]["content"])

    def test_memory_change_is_staged_until_apply(self):
        script = [{"text": "save the note"},
                  {"call": ("memory_read", {"ids": ["root"]})},
                  {"call": ("memory_change", {"changes": [{"op": "create", "id": "new1", "parent": "root",
                                                          "kind": "note", "title": "Exam", "text": "Friday"}]})},
                  {"text": "Staged; click Apply."}]
        self.run_turn(script, "remember my exam is Friday", course=True)
        self.assertIn("Staged for review", self.written[3]["messages"][-1]["content"])
        titles = lambda: [n["title"] for n in self.memory.children("root")]
        self.assertNotIn("Exam", titles())
        self.assertEqual(self.bridge.courseState(0)["capture"]["status"], "pending_approval")
        self.bridge.approveCapture(0)
        self.assertIn("Exam", titles())

    def test_invalid_arguments_return_to_model(self):
        script = [{"text": "plan"}, {"call": ("memory_read", {"ids": "root"})}, {"text": "ok"}]
        self.run_turn(script, course=True)
        self.assertIn("Invalid arguments", self.written[2]["messages"][-1]["content"])

    def test_repeated_failed_call_is_refused_once_then_ends_turn(self):
        bad = {"call": ("memory_read", {"ids": "root"})}
        errors = self.run_turn([{"text": "plan"}, bad, bad, bad], course=True, expect_error=True)
        warning = self.written[3]["messages"][-1]["content"]
        self.assertIn("Sending it again ends the turn. The error was: Invalid arguments", warning)
        self.assertEqual(len(self.written), 4)
        self.assertIn("kept repeating a memory_read call that failed: Invalid arguments", errors[0])

    def test_json_fallback_calls_tool_without_showing_json(self):
        book = Path(self.tmp.name) / "notes.txt"
        book.write_text("Alpha beta gamma")
        shelf = [{"id": "sh1", "path": str(book), "title": "Notes", "count": 1, "kind": "text"}]
        call = json.dumps({"tool": "read_document", "arguments": {"document": "sh1", "first_page": 1}})
        answer = self.run_turn([{"text": "plan"}, {"text": call}, {"text": "Alpha."}],
                               native=False, shelf=shelf)
        self.assertEqual(answer, "Alpha.")
        self.assertNotIn("tools", self.written[1])
        self.assertIn('"tool": "<name>"', self.system(self.written[1]))
        self.assertIn("Alpha beta gamma", self.written[2]["messages"][-1]["content"])

    def test_memory_tab_uses_same_loop_with_memory_prompt(self):
        self.server = make_server([{"text": "plan"},
                                   {"call": ("memory_change", {"changes": [{"op": "create", "id": "new1",
                                    "parent": "root", "kind": "note", "title": "Goal", "text": "A"}]})},
                                   {"text": "Review it."}], self.written)
        chat = self.bridge.organizer
        chat.send({"api": "openai", "port": self.server.server_port}, "demo", "save goal A", None, True)
        deadline = time.time() + 20
        while chat.state["busy"] and time.time() < deadline:
            APP.processEvents()
            time.sleep(0.01)
        self.assertIn("This chat is focused on the learner's saved memory", self.system(self.written[1]))
        self.assertIn("Staged for review", self.written[2]["messages"][-1]["content"])
        self.assertEqual(chat.state["messages"][-1]["text"], "Review it.")
        self.assertTrue(chat.state["proposal"])
        self.assertNotIn("Goal", [n["title"] for n in self.memory.children("root")])
        chat.approve()
        self.assertIn("Goal", [n["title"] for n in self.memory.children("root")])


class TextCallTest(unittest.TestCase):
    def test_json_block_inside_prose(self):
        from desktop.agent import Agent
        text = ('Here it is.\n```json\n{"tool": "make_pdf", "arguments": {"source": "\\\\section{A}"}}\n```\n'
                "I have created the PDF. [Download](#)")
        call = Agent._text_call(SimpleNamespace(tools={"make_pdf": {}}), text)
        self.assertEqual(call, {"name": "make_pdf", "arguments": {"source": "\\section{A}"}})

    def test_text_call_reads_json_after_prose(self):
        from desktop.agent import Agent
        text = 'I will check notes first.\n\n{"tool": "memory_read", "arguments": {"ids": ["root"]}}'
        call = Agent._text_call(SimpleNamespace(tools={"memory_read": {}}), text)
        self.assertEqual(call, {"name": "memory_read", "arguments": {"ids": ["root"]}})

    def test_text_call_keeps_invalid_json_escapes(self):
        from desktop.agent import Agent
        text = '{"tool": "edit_pdf", "arguments": {"find": "\\solution{x}", "replace": "\\\\textbf{x} \\usepackage"}}'
        call = Agent._text_call(SimpleNamespace(tools={"edit_pdf": {}}), text)
        self.assertEqual(call["arguments"], {"find": "\\solution{x}", "replace": "\\textbf{x} \\usepackage"})
        text = '{"tool": "edit_pdf", "arguments": {"find": "\\solution", "replace": "\\textbf{a}\\nb\\t1"}}'
        call = Agent._text_call(SimpleNamespace(tools={"edit_pdf": {}}), text)
        self.assertEqual(call["arguments"]["replace"], "\\textbf{a}\nb\t1")

    def test_text_call_reads_glm_arg_tags(self):
        from desktop.agent import Agent
        text = ("<tool_call>latex_create_pdf<arg_key>source</arg_key><arg_value>\\section{A} & \\(x<y\\)"
                "</arg_value><arg_key>pages</arg_key><arg_value>2</arg_value></tool_call>")
        call = Agent._text_call(SimpleNamespace(tools={"latex_create_pdf": {}}), text)
        self.assertEqual(call, {"name": "latex_create_pdf", "arguments": {"source": "\\section{A} & \\(x<y\\)",
                                                                          "pages": 2}})

    def test_text_call_keeps_glm_string_values_as_text(self):
        from desktop.agent import Agent
        spec = {"input_schema": {"properties": {"find": {"type": "string"}, "replace": {"type": "string"}}}}
        text = "<tool_call>edit_pdf<arg_key>find</arg_key><arg_value>2025</arg_value><arg_key>replace</arg_key><arg_value>2026</arg_value></tool_call>"
        call = Agent._text_call(SimpleNamespace(tools={"edit_pdf": spec}), text)
        self.assertEqual(call["arguments"], {"find": "2025", "replace": "2026"})

    def test_text_call_reads_qwen_function_tags(self):
        from desktop.agent import Agent
        text = ("<tool_call>\n<function=edit_pdf>\n<parameter=find>\n\\section*{A}\n</parameter>\n"
                "<parameter=replace>\nx<y\n\n</parameter>\n</function>\n</tool_call>")
        call = Agent._text_call(SimpleNamespace(tools={"edit_pdf": {}}), text)
        self.assertEqual(call, {"name": "edit_pdf", "arguments": {"find": "\\section*{A}", "replace": "x<y\n"}})

    def test_text_call_reads_other_model_formats(self):
        from desktop.agent import Agent
        args = {"document": "notes", "page": 3}
        agent = SimpleNamespace(tools={"read_document": {}, "memory_read": {}})
        for text in (
            '<think>x</think><tool_call>{"name": "read_document", "arguments": {"document": "notes", "page": 3}}</tool_call>',
            '[TOOL_CALLS] [{"name": "read_document", "arguments": {"document": "notes", "page": 3}}]',
            '[TOOL_CALLS]read_document[ARGS]{"document": "notes", "page": 3}',
            '<|python_tag|>{"name": "read_document", "parameters": {"document": "notes", "page": 3}}',
            '[read_document(document="notes", page=3)]',
            '<function=read_document>{"document": "notes", "page": 3}</function>',
            '<|tool_call_begin|>functions.read_document:0<|tool_call_argument_begin|>{"document": "notes", "page": 3}<|tool_call_end|>',
            '<invoke name="read_document"><parameter name="document">notes</parameter><parameter name="page">3</parameter></invoke>',
            '<｜tool▁call▁begin｜>read_document<｜tool▁sep｜>{"document": "notes", "page": 3}<｜tool▁call▁end｜>',
            '<|channel|>commentary to=functions.read_document <|constrain|>json<|message|>{"document": "notes", "page": 3}<|call|>',
            '<tool_call>\n<function={"tool": "read_document", "arguments": {"document": "notes", "page": 3}}\n}',
        ):
            self.assertEqual(Agent._text_call(agent, text), {"name": "read_document", "arguments": args}, text)
        two = {"name": "read_document", "arguments": {"document": "a"}}
        self.assertEqual(Agent._text_call(agent, '[read_document(document="a"), memory_read(ids=["x"])]'), two)
        self.assertEqual(Agent._text_call(agent, '<function=read_document><parameter=document>a</parameter></function>'
                                                 '<function=read_document><parameter=document>b</parameter></function>'), two)
        tag = {"name": "read_document", "arguments": {"document": "</function>", "page": 3}}
        self.assertEqual(Agent._text_call(agent, '<function=read_document><parameter=document></function></parameter>'
                                                 '<parameter=page>3</parameter></function>'), tag)
        note = {"name": "memory_read", "arguments": {"text": "<think>keep</think>"}}
        self.assertEqual(Agent._text_call(agent, '<think>plan</think><tool_call>{"name": "memory_read", "arguments": '
                                                 '{"text": "<think>keep</think>"}}</tool_call>'), note)
        for text in ("You could use read_document() to check page 3.", "The read_document tool: it needs a page.",
                     'I used `memory_read`, which returned {"ids": 1} entries.'):
            self.assertIsNone(Agent._text_call(agent, text), text)

    def test_text_call_keeps_single_quoted_latex(self):
        from desktop.agent import Agent
        text = "<|tool_call>call:make_pdf{source: '\\section*{A}\n\\(a \\mid b\\) it\\'s Fermat's\nThe 'why': x',title: 'T'}<tool_call|>"
        call = Agent._text_call(SimpleNamespace(tools={"make_pdf": {}}), text)
        self.assertEqual(call["arguments"], {"source": "\\section*{A}\n\\(a \\mid b\\) it's Fermat's\nThe 'why': x", "title": "T"})
        call = Agent._text_call(SimpleNamespace(tools={"make_pdf": {}}), "call:make_pdf{'title': 'T', 'n': 'x'}")
        self.assertEqual(call["arguments"], {"title": "T", "n": "x"})
        call = Agent._text_call(SimpleNamespace(tools={"f": {}}), "call:f{c:[{id:'w',text:'it's'}],s:['x', 'y']}")
        self.assertEqual(call["arguments"], {"c": [{"id": "w", "text": "it's"}], "s": ["x", "y"]})
        call = Agent._text_call(SimpleNamespace(tools={"f": {}}),
                                "call:f{src: '\\texttt{['yes']}', s: ['x', 2, 'y'], 'max-tokens': 3}")
        self.assertEqual(call["arguments"], {"src": "\\texttt{['yes']}", "s": ["x", 2, "y"], "max-tokens": 3})

        terms = ", ".join(f"'t{i}'" for i in range(200))
        call = Agent._text_call(SimpleNamespace(tools={"f": {}}), "call:f{src: 'Terms: " + terms + "', t: 'a\\'b', u: 'c'}")
        self.assertEqual(call["arguments"], {"src": "Terms: " + terms, "t": "a'b", "u": "c"})


class MemoryOutlineTest(unittest.TestCase):
    def test_tree_shows_each_record_under_its_folder_with_its_first_line(self):
        from desktop.grove import ChatBridge, memory_outline
        with tempfile.TemporaryDirectory() as tmp:
            bridge = ChatBridge(memory=PinnedMemory(Path(tmp) / "memory.db"))
            try:
                self.assertEqual(memory_outline(bridge.memoryMap()), [])
                bridge.changeMemory({"op": "create", "id": "m", "parent": "root", "kind": "folder",
                                     "title": "Math", "text": "Discrete math course"})
                math = next(n["id"] for n in bridge.memoryMap()["nodes"] if n["title"] == "Math")
                bridge.changeMemory({"op": "create", "id": "s", "parent": math, "kind": "note",
                                     "title": "Syllabus", "text": "Sections 4.1-4.5\nSkip 4.6"})
                bridge.changeMemory({"op": "create", "id": "k", "parent": "skills", "kind": "skill",
                                     "title": "Study guides", "text": "1. Open the syllabus first."})
                syllabus = next(n["id"] for n in bridge.memoryMap()["nodes"] if n["title"] == "Syllabus")
                bridge.changeMemory({"op": "link", "parent": "skills", "target": syllabus})
                lines = memory_outline(bridge.memory.graph_map(about=True))
            finally:
                bridge.close()
        self.assertEqual([line.split(": ", 1)[1] for line in lines], [
            'folder "Math" — Discrete math course',
            'note "Syllabus" — Sections 4.1-4.5 …',
            'folder "Skills"',
            'skill "Study guides" — 1. Open the syllabus first.',
            'note "Syllabus" (listed above)'])
        self.assertTrue(lines[1].startswith("  - ") and lines[3].startswith("  - "))

    def test_rename_keeps_text_rejects_sibling_clash_and_undoes(self):
        from desktop.grove import ChatBridge
        with tempfile.TemporaryDirectory() as tmp:
            bridge = ChatBridge(memory=PinnedMemory(Path(tmp) / "memory.db"))
            try:
                for title in ("Math", "Physics"):
                    bridge.changeMemory({"op": "create", "id": "x", "parent": "root", "kind": "folder",
                                         "title": title, "text": "notes"})
                math = next(n["id"] for n in bridge.memoryMap()["nodes"] if n["title"] == "Math")
                self.assertIn("already exists", bridge.changeMemory({"op": "edit", "id": math, "title": "Physics"}))
                self.assertEqual(bridge.changeMemory({"op": "edit", "id": math, "title": " Discrete math "}), "")
                node = bridge.memoryNode(math)
                self.assertEqual((node["title"], node["text"]), ("Discrete math", "notes"))
                latest = bridge.memory.history()[0]
                self.assertEqual(latest["changes"], [{"title": 'Rename "Math"', "before": "Math",
                                                      "after": "Discrete math"}])
                physics = next(n["id"] for n in bridge.memoryMap()["nodes"] if n["title"] == "Physics")
                self.assertIn("changed since", bridge.changeMemory({"op": "edit", "id": physics, "title": "Math",
                                                                    "originalTitle": "Old"}))
                self.assertEqual(bridge.changeMemory({"op": "edit", "id": physics, "title": "Math"}), "")
                self.assertIn("now named", bridge.memory.undo(latest["id"]))
                self.assertEqual(bridge.memory.undo(bridge.memory.history()[0]["id"]), "")
                self.assertEqual(bridge.memory.undo(latest["id"]), "")
                self.assertEqual(bridge.memoryNode(math)["title"], "Math")
            finally:
                bridge.close()

    def test_related_records_link_both_ways_and_large_trees_list_folders(self):
        from desktop.grove import ChatBridge, memory_outline
        from desktop.agent import MemoryTools
        with tempfile.TemporaryDirectory() as tmp:
            bridge = ChatBridge(memory=PinnedMemory(Path(tmp) / "memory.db"))
            try:
                ids = {}
                for kind, title, parent in [("folder", "Math", "root"), ("note", "Syllabus", "Math"),
                                            ("skill", "Study guides", "skills"), ("note", "Loose", "root")]:
                    bridge.changeMemory({"op": "create", "id": "x", "parent": ids.get(parent, parent),
                                         "kind": kind, "title": title, "text": ""})
                    ids[title] = next(n["id"] for n in bridge.memoryMap()["nodes"] if n["title"] == title)
                self.assertEqual(bridge.changeMemory({"op": "link", "parent": ids["Syllabus"],
                                                      "target": ids["Study guides"]}), "")
                reverse = bridge.changeMemory({"op": "link", "parent": ids["Study guides"], "target": ids["Syllabus"]})
                tools, results = MemoryTools(bridge.memory, lambda *_: None), []
                read, change = (spec["run"] for spec in tools.tools())
                done = lambda result, **_: results.append(result)  # noqa: E731
                listed_link = {"changes": [{"op": "link", "parent": ids["Loose"], "target": ids["Study guides"]}]}
                change(listed_link, done)
                read({"ids": ["skills"]}, done)  # lists the skill without opening it
                change(listed_link, done)
                skill = bridge.memory.inspect_node(ids["Study guides"])
                syllabus = bridge.memory.inspect_node(ids["Syllabus"])
                graph = bridge.memory.graph_map(about=True)
                full, folders = memory_outline(graph), memory_outline(graph, limit=4)
            finally:
                bridge.close()
        self.assertEqual([c["title"] for c in syllabus["children"]], ["Study guides"])
        self.assertEqual([p["title"] for p in skill["parents"]], ["Skills", "Syllabus"])
        self.assertIn("already linked the other way", reverse)
        self.assertIn("was not in any memory_read result", results[0])
        self.assertTrue(results[2].startswith("Staged"), results[2])
        self.assertEqual(len(full), 6)
        self.assertEqual([line.split(": ", 1)[-1] for line in folders], [
            'folder "Math" (1 inside)', 'folder "Skills" (1 inside)',
            '(Only folders are listed. memory_read "root" or a folder shows what is inside.)'])


if __name__ == "__main__":
    unittest.main()
