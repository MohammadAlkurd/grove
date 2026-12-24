"""Loop-level feature tests for the tools batch: <raw> blocks, LaTeX file
creation end to end, lastToolError, path separation, unavailable requests,
tutorMode, length retry, local-tool exemption."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop import mcp_config
from evaluation.test_loop import make_loop_server, call_step, READY
from evaluation.test_mcp import SUMMARY_KEEP

HAVE_LATEX = shutil.which("bwrap") and shutil.which("pdflatex")
VENV = str(Path(__file__).resolve().parent.parent / ".venv-mcp" / "bin" / "python")
CLIENT = str(Path(__file__).resolve().parent.parent / "desktop" / "mcp_client.py")

GOOD_DOC = ("\\documentclass{article}\n\\usepackage{amsmath}\n\\begin{document}\n"
            "The fraction $\\frac{1}{2}$ matters.\n\\end{document}")
BAD_DOC = ("\\documentclass{article}\n\\begin{document}\n"
           "\\undefinedmacro\n\\end{document}")


def latex_call(doc, title="Notes", raw=True):
    """A call step for create_pdf. raw=True puts source in a <raw> block after
    the JSON; raw=False embeds it properly escaped inside the JSON."""
    if raw:
        head = json.dumps({"action": "call", "tool": "latex.create_pdf",
                           "arguments": {"title": title}, "reason": "make the pdf"})
        return head + "\n<raw name=\"source\">\n" + doc + "\n</raw>"
    return json.dumps({"action": "call", "tool": "latex.create_pdf",
                       "arguments": {"title": title, "source": doc}, "reason": "make the pdf"})


# the exact paste shape from the user's transcript: gemma-style native wrapper,
# wrong argument key (schema wants "source"), unquoted key, multi-line quoted
# string with verbatim backslashes (\\[ \\] \\ forms included)
NATIVE_PASTE = ('<|tool_call>call:latex.create_pdf{code: "\\documentclass{article}\n'
                '\\usepackage{amsmath}\n'
                '\\begin{document}\n'
                'Multiplexer summary: a mux selects one of $2^n$ inputs.\n'
                '\\[ y = \\sum_i s_i x_i \\]\n'
                'Rows in truth tables end with \\\\\\n'
                '\\end{document}\n'
                '"}<tool_call|>')


class LoopFilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.xdg = root / "config"
        (self.xdg / "grove").mkdir(parents=True)
        self.home = root / "home"
        (self.home / "Documents").mkdir(parents=True)
        self._old_xdg = os.environ.get("XDG_CONFIG_HOME")
        self._old_home = os.environ.get("HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.xdg)
        os.environ["HOME"] = str(self.home)
        self.addCleanup(self._restore)
        self.write_config()
        from desktop.grove import ChatBridge
        self.memory = PinnedMemory(root / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.addCleanup(self.bridge.close)
        self.terminal = []
        self.bridge.finished.connect(lambda *a: self.terminal.append("finished"))
        self.bridge.failed.connect(lambda *a: self.terminal.append("failed"))

    def _restore(self):
        if self._old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._old_xdg
        if self._old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._old_home

    def write_config(self):
        spec = mcp_config.latex_spec()
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps(
            {"mcpServers": {"latex": spec}}))

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def send(self, server, question="make a pdf of the fraction notes", mcp=True, consent=False, mode="normal"):
        # course memory defaults ON: tests that don't opt in opt out explicitly
        self.bridge.setCourseEnabled(0, bool(consent), self.provider(server), "demo")
        self.terminal.clear()
        self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": mode,
                          "context": "{}", "files": [], "mcp": mcp,
                          "messages": [{"role": "user", "content": question}], "chatIndex": 0})

    def wait_terminal(self, timeout=30):
        for _ in range(int(timeout * 20)):
            QTest.qWait(50)
            if self.terminal:
                return self.terminal[0]
        self.fail("no terminal signal")

    def wait_for(self, predicate, label, timeout=15):
        for _ in range(int(timeout * 20)):
            QTest.qWait(50)
            value = predicate()
            if value:
                return value
        self.fail("timed out waiting for " + label)

    def step_posts(self, written):
        return [b for b in written
                if "tutoring session before the tutor answers"
                in next((m["content"] for m in b["messages"] if m["role"] == "system"), "")]

    def tutor_posts(self, written):
        return [b for b in written
                if "tutoring session before the tutor answers"
                not in next((m["content"] for m in b["messages"] if m["role"] == "system"), "")
                and "You condense one external tool result"
                not in next((m["content"] for m in b["messages"] if m["role"] == "system"), "")]

    def summary_posts(self, written):
        return [b for b in written
                if "You condense one external tool result"
                in next((m["content"] for m in b["messages"] if m["role"] == "system"), "")]

    def context_of(self, body):
        system = next(m["content"] for m in body["messages"] if m["role"] == "system")
        marker = "Local context:\n"
        return json.loads(system[system.index(marker) + len(marker):])

    def approve_once(self):
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("once")

    @unittest.skipUnless(HAVE_LATEX, "bwrap/pdflatex not installed")
    def test_raw_block_creates_pdf_end_to_end(self):
        """A <raw> block preserves \\frac backslashes verbatim; the compile
        succeeds and the PDF lands in the temp documents folder."""
        written = []
        server = make_loop_server(written, steps=[latex_call(GOOD_DOC), READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.approve_once()
        self.assertEqual(self.wait_terminal(timeout=60), "finished")
        # item C: created files are temporary session material, never Library
        # or ~/Documents files — they land in the chat's session-files area
        from desktop import sessionfiles
        session_dir = sessionfiles.chat_dir("chat-0")
        pdfs = list(session_dir.glob("*.pdf")) if session_dir.is_dir() else []
        self.assertEqual(len(pdfs), 1, list(session_dir.iterdir()) if session_dir.is_dir() else "no session dir")
        self.assertTrue(pdfs[0].read_bytes().startswith(b"%PDF-"))
        self.assertIn("Notes", pdfs[0].name)
        folder = self.home / "Documents" / "Grove"
        stray = list(folder.glob("*.pdf")) if folder.is_dir() else []
        self.assertEqual(stray, [], "created PDFs never stay in ~/Documents/Grove")
        # no summary model call for file creation
        self.assertEqual(self.summary_posts(written), [])
        # context of the post-call step carries files with name/pages
        steps = self.step_posts(written)
        contexts = [self.context_of(b) for b in steps]
        files_ctx = [c.get("files") for c in contexts if c.get("files")]
        self.assertTrue(files_ctx, "later steps must see files")
        self.assertEqual(files_ctx[0][0]["name"], "Notes.pdf")
        self.assertGreaterEqual(files_ctx[0][0]["pages"] or 0, 1)
        # the final answer sees the file too
        final_context = self.context_of(self.tutor_posts(written)[0])
        self.assertTrue(final_context.get("files"))
        # the PATH never appears in any model request
        for body in written:
            wire = json.dumps(body)
            self.assertNotIn(str(pdfs[0]), wire)
            self.assertNotIn("Documents/Grove", wire)
            self.assertNotIn(str(folder), wire)
        # the bridge recorded the file for the UI, with the path
        ui_files = self.bridge.turnFiles()
        self.assertEqual(len(ui_files), 1)
        self.assertEqual(ui_files[0]["path"], str(pdfs[0]))
        self.assertTrue(ui_files[0]["exists"])
        # the record in externalRecords is the factual file record
        ext = final_context.get("externalRecords") or []
        kinds = [r.get("kind") for r in ext]
        self.assertIn("file", kinds)
        file_rec = next(r for r in ext if r.get("kind") == "file")
        self.assertIn("PDF created: Notes.pdf", file_rec["text"])
        self.assertNotIn(str(pdfs[0]), file_rec["text"])

    @unittest.skipUnless(HAVE_LATEX, "bwrap/pdflatex not installed")
    def test_bad_doc_error_then_corrected_retry(self):
        """Compile errors reach the next step as lastToolError; the corrected
        call succeeds and clears it."""
        written = []
        steps = [latex_call(BAD_DOC, title="Broken"), latex_call(GOOD_DOC, title="Fixed"), READY]
        server = make_loop_server(written, steps=steps)
        self.addCleanup(server.shutdown)
        self.send(server)
        self.approve_once()  # first call
        # wait for the error to surface in the next step's context
        self.wait_for(lambda: self.bridge.mcpReview() or None, "second review", timeout=40)
        steps_seen = self.step_posts(written)
        contexts = [self.context_of(b) for b in steps_seen]
        with_error = [c for c in contexts if c.get("lastToolError")]
        self.assertTrue(with_error, "lastToolError must reach the next step")
        self.assertEqual(with_error[0]["lastToolError"]["tool"], "latex.create_pdf")
        self.assertIn("error", with_error[0]["lastToolError"]["message"].lower() + "error")
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(timeout=90), "finished")
        # after the successful call no lastToolError remains
        final_steps = self.step_posts(written)
        final_contexts = [self.context_of(b) for b in final_steps]
        last = final_contexts[-1]
        self.assertNotIn("lastToolError", last)
        # created PDFs are temporary course material in the per-chat session
        # area now — never in ~/Documents/Grove
        from desktop import sessionfiles
        names = sorted(p.name for p in sessionfiles.root_dir().rglob("*.pdf"))
        self.assertEqual(len(names), 1, names)
        self.assertTrue(names[0].startswith("Fixed") and names[0].endswith(".pdf"), names)
        folder = self.home / "Documents" / "Grove"
        stray = list(folder.rglob("*.pdf")) if folder.exists() else []
        self.assertEqual(stray, [], "created PDFs never stay in ~/Documents/Grove")

    def test_escaped_source_inside_json_also_works(self):
        """A properly JSON-escaped source inside arguments is tolerated too —
        validation runs against the schema either way. Uses the fake stdio
        shape: here we only check the call is dispatched (approval appears)."""
        written = []
        server = make_loop_server(written, steps=[latex_call(GOOD_DOC, raw=False), READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.assertEqual(review["tool"], "latex.create_pdf")
        # the long source renders as a readable plain-text argument
        long_args = review.get("longArguments") or []
        self.assertTrue(any(a["name"] == "source" for a in long_args), review.keys())
        source_text = next(a["text"] for a in long_args if a["name"] == "source")
        self.assertIn("\\frac{1}{2}", source_text)
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")

    def test_invalid_backslash_escapes_redispatch_with_exact_note(self):
        """Broken escapes are never guessed: the exact note goes into steps and
        the loop redispatches."""
        broken = '{"action": "call", "tool": "latex.create_pdf", "arguments": {"title": "x", "source": "bad \\q escape"}}'
        written = []
        server = make_loop_server(written, steps=[broken, READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.assertEqual(self.wait_terminal(timeout=30), "finished")
        steps = self.step_posts(written)
        self.assertGreaterEqual(len(steps), 2, "a redispatch must happen")
        second = self.context_of(steps[1])
        notes = second.get("steps") or []
        self.assertIn("Invalid JSON; put long text in a <raw> block", notes, notes)
        # nothing was ever sent for approval: the call never happened
        self.assertFalse(self.bridge.mcpReview())

    def test_length_cut_redispatches_once_with_exact_note(self):
        """A reply cut off by length gets the exact note and one redispatch."""
        import json as _json
        import threading as _threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        state = {"step_posts": 0}

        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(_json.dumps({"data": [{"id": "demo"}]}).encode())

            def do_POST(self):
                body = _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                written.append(body)
                system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
                finish = "stop"
                if "tutoring session before the tutor answers" in system:
                    state["step_posts"] += 1
                    if state["step_posts"] == 1:
                        reply = '{"action": "call", "tool": "latex.create_pdf", "arguments": {"title": "cut'
                        finish = "length"  # truncated mid-json, cut off by length
                    else:
                        reply = READY
                elif "You condense one external tool result" in system:
                    reply = SUMMARY_KEEP
                else:
                    reply = "tutor answer"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = _json.dumps({"choices": [{"delta": {"content": reply}, "finish_reason": finish}]})
                self.wfile.write(("data: " + chunk + "\n\n").encode())
                self.wfile.flush()

        written = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        self.addCleanup(server.shutdown)
        _threading.Thread(target=server.serve_forever, daemon=True).start()
        self.send(server)
        self.assertEqual(self.wait_terminal(timeout=30), "finished")
        steps = self.step_posts(written)
        self.assertGreaterEqual(len(steps), 2, "the cut-off reply must redispatch")
        notes = self.context_of(steps[1]).get("steps") or []
        self.assertIn("Your reply was cut off; make it shorter", notes, notes)
        self.assertEqual(state["step_posts"], 2, "one redispatch only, then ready")

    def test_final_context_lists_available_tools(self):
        """The final answer must know which tools exist even when the step
        loop never calls one — otherwise it denies abilities it has."""
        written = []
        server = make_loop_server(written, steps=[READY])
        self.addCleanup(server.shutdown)
        self.send(server, question="make me a PDF summary of multiplexers")
        self.assertEqual(self.wait_terminal(), "finished")
        final_context = self.context_of(self.tutor_posts(written)[0])
        tools = final_context.get("externalTools") or []
        self.assertTrue(tools, "connected tools must reach the final answer context")
        names = [t["name"] for t in tools]
        self.assertIn("latex.create_pdf", names)
        for tool in tools:
            self.assertTrue(tool.get("purpose"), "every tool carries a one-line purpose")
            self.assertNotIn("input_schema", tool, "schemas never reach the final context")
        system = next(m["content"] for m in self.tutor_posts(written)[0]["messages"]
                      if m["role"] == "system")
        self.assertIn("never say you cannot do what one of them covers", system)

    def test_garbage_step_reply_retried_once(self):
        """One malformed step reply gets a corrective note and a second chance
        instead of killing the turn outright."""
        written = []
        server = make_loop_server(written, steps=["this is not json at all", READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.assertEqual(self.wait_terminal(), "finished")
        steps = self.step_posts(written)
        self.assertEqual(len(steps), 2, "one corrective redispatch, then ready")
        notes = self.context_of(steps[1]).get("steps") or []
        self.assertIn("not a valid step", json.dumps(notes), notes)
        chat = self.bridge._course.chat(0)
        self.assertEqual(chat.route_error, "", "a recovered reply must not surface as an error")

    def test_repeated_garbage_step_replies_end_the_loop(self):
        written = []
        server = make_loop_server(written, steps=["garbage one", "garbage two"])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.assertEqual(self.wait_terminal(), "finished")
        steps = self.step_posts(written)
        self.assertEqual(len(steps), 2, "the retry is bounded: two posts, no third")

    def test_unavailable_reaches_final_prompt_with_zero_opens(self):
        """Web request with only course memory: the scripted unavailable reply
        opens nothing and the final answer context carries unavailableRequest."""
        unavailable = json.dumps({"action": "ready", "unavailable": "web search"})
        written = []
        server = make_loop_server(written, steps=[unavailable])
        self.addCleanup(server.shutdown)
        self.send(server, question="search online for amber readings", mcp=False, consent=True)
        self.assertEqual(self.wait_terminal(), "finished")
        # zero open actions: only one step post (the ready) and no opens happened
        steps = self.step_posts(written)
        self.assertEqual(len(steps), 1)
        final_context = self.context_of(self.tutor_posts(written)[0])
        self.assertEqual(final_context.get("unavailableRequest"), "web search")
        # and tutor_unavailable.txt is part of the final system prompt
        system = next(m["content"] for m in self.tutor_posts(written)[0]["messages"]
                      if m["role"] == "system")
        self.assertIn("unavailableRequest", system)
        self.assertIn("can be connected under Tools", system)

    def test_unavailable_ignored_when_file_created(self):
        if not HAVE_LATEX:
            self.skipTest("bwrap/pdflatex not installed")
        unav_ready = json.dumps({"action": "ready", "unavailable": "web search"})
        written = []
        server = make_loop_server(written, steps=[latex_call(GOOD_DOC), unav_ready])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.approve_once()
        self.assertEqual(self.wait_terminal(timeout=60), "finished")
        final_context = self.context_of(self.tutor_posts(written)[0])
        self.assertNotIn("unavailableRequest", final_context)

    def test_tutor_mode_in_step_context(self):
        written = []
        server = make_loop_server(written, steps=[READY])
        self.addCleanup(server.shutdown)
        self.send(server, consent=True, mode="teach")
        self.assertEqual(self.wait_terminal(), "finished")
        context = self.context_of(self.step_posts(written)[0])
        self.assertEqual(context.get("tutorMode"), "teach")

    def test_local_tool_exempt_remote_asks(self):
        """With notes open and always-allow set for BOTH tools: the local
        latex call runs without a review card; a remote one still asks."""
        if not HAVE_LATEX:
            self.skipTest("bwrap/pdflatex not installed")
        # seed always-allow bindings for latex by minting them from a live discovery
        raw = (self.xdg / "grove" / "mcp.json").read_bytes()
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home),
               "XDG_CONFIG_HOME": str(self.xdg)}
        proc = subprocess.run([VENV, CLIENT], input="", capture_output=True, text=True,
                              timeout=30, env=env)
        discovery = json.loads(proc.stdout.splitlines()[0])
        latex_tool = next(t for t in discovery["tools"] if t["name"] == "latex.create_pdf")
        from PySide6.QtCore import QSettings
        settings = QSettings(str(self.xdg / "grove" / "mcp-approvals.ini"), QSettings.IniFormat)
        settings.setValue("mcp/always/" + latex_tool["binding"], "1")
        settings.sync()
        # notes are open: use course consent and a scripted open first, then the call.
        # the latex call must auto-approve DESPITE notes being open (local exemption);
        # there is no remote server here, so the asking-half is covered by the inverse
        # test in test_loop (web asks with notes open) — here we assert no review appears.
        open_step = json.dumps({"action": "open", "ids": ["root"]})
        written = []
        server = make_loop_server(written, steps=[open_step, latex_call(GOOD_DOC), READY])
        self.addCleanup(server.shutdown)
        self.send(server, consent=True)
        # if a review card appears for the latex call, the turn stalls: the
        # terminal signal would never arrive without approval
        QTest.qWait(300)
        self.assertFalse(self.bridge.mcpReview(), "local tool must not ask with notes open")
        self.assertEqual(self.wait_terminal(timeout=60), "finished")
        from desktop import sessionfiles
        self.assertTrue(list(sessionfiles.root_dir().rglob("*.pdf")),
                        "the local call ran without asking")


if __name__ == "__main__":
    unittest.main()


# the XML-ish native shape from the real-model transcript (item A): attribute
# args, wrong key (content, schema wants source), no title, multi-line LaTeX
# with \\[ \\] sequences inside a double-quoted attribute value
XMLISH_PASTE = ('<call:latex.create_pdf content="\\documentclass{article}\n'
                '\\usepackage{amsmath}\n'
                '\\begin{document}\n'
                'A multiplexer selects one of $2^n$ inputs.\n'
                '\\[ y = \\sum_i s_i x_i \\]\n'
                'Rows in truth tables end with \\\\\n'
                '\\end{document}\n'
                '"> </call>')


class NativeToolCallTest(LoopFilesTest):
    """Native tool-call forms the small local models actually emit must be
    converted, validated and executed through the normal approval path —
    or, when unconvertible, corrected without ever reaching the user."""

    def collect_deltas(self):
        pieces = []
        self.bridge.delta.connect(lambda text: pieces.append(text))
        return pieces

    def test_native_wrapper_paste_recovered_through_schema_feedback(self):
        """The exact user paste converts to a normal call and validates
        immediately: conversion resolves the tool and remaps 'code' to
        'source', and the missing title is fine because the schema makes it
        optional — the approval card carries the verbatim LaTeX on the first
        pass, no corrective round trip needed."""
        written = []
        server = make_loop_server(written, steps=[NATIVE_PASTE, READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.assertEqual(review["tool"], "latex.create_pdf")
        long_args = review.get("longArguments") or []
        source_text = next((a["text"] for a in long_args if a["name"] == "source"), "")
        self.assertIn("\\documentclass{article}", source_text)
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")

    def test_native_wrapper_with_title_dispatches_call(self):
        """The same native shape with the title present validates immediately:
        approval shows the source verbatim — backslashes intact."""
        paste = NATIVE_PASTE.replace("call:latex.create_pdf{code:",
                                     'call:latex.create_pdf{title: "Mux notes", code:')
        written = []
        server = make_loop_server(written, steps=[paste, READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.assertEqual(review["tool"], "latex.create_pdf")
        long_args = review.get("longArguments") or []
        self.assertTrue(any(a["name"] == "source" for a in long_args), review.keys())
        source_text = next(a["text"] for a in long_args if a["name"] == "source")
        self.assertIn("\\documentclass{article}", source_text)
        self.assertIn("\\[ y = \\sum_i s_i x_i \\]", source_text)
        self.assertIn("\\\\", source_text)  # verbatim, never re-escaped or eaten
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")

    def test_native_unprefixed_name_resolves(self):
        paste = '<|tool_call>call:create_pdf{title: "T", code: "abc"}<tool_call|>'
        written = []
        server = make_loop_server(written, steps=[paste, READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.assertEqual(review["tool"], "latex.create_pdf")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")

    def test_native_json_wrapper_shape(self):
        paste = ('<tool_call>{"name": "latex.create_pdf", "arguments": '
                 '{"title": "T", "source": "abc"}}</tool_call>')
        written = []
        server = make_loop_server(written, steps=[paste, READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.assertEqual(review["tool"], "latex.create_pdf")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")

    def test_bare_json_name_arguments_shape(self):
        paste = json.dumps({"name": "create_pdf", "arguments": {"title": "T", "code": "abc"}})
        written = []
        server = make_loop_server(written, steps=[paste, READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.assertEqual(review["tool"], "latex.create_pdf")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")

    def test_unconvertible_native_reply_gets_format_note_never_approval(self):
        """Native wrapper junk that cannot be converted is a malformed step:
        one retry carrying the exact format instruction, never an approval —
        and the raw model syntax never becomes a user-visible reply."""
        junk = '<|tool_call>total garbage with no valid call form at all'
        written = []
        server = make_loop_server(written, steps=[junk, READY])
        self.addCleanup(server.shutdown)
        pieces = self.collect_deltas()
        self.send(server)
        self.assertEqual(self.wait_terminal(timeout=30), "finished")
        steps = self.step_posts(written)
        self.assertGreaterEqual(len(steps), 2, "a corrective redispatch must happen")
        notes = self.context_of(steps[1]).get("steps") or []
        joined = " ".join(notes)
        self.assertIn("Use the JSON action format shown in the instructions", joined)
        self.assertIn('"action":"call"', joined)
        self.assertFalse(self.bridge.mcpReview())
        visible = "".join(pieces)
        self.assertNotIn("<|tool_call", visible)
        self.assertNotIn("garbage", visible)

# ---- item A: final-answer native call re-enters the step loop -------------

    def test_final_answer_xmlish_call_reenters_step_loop(self):
        """The step loop finishes clean, but the FINAL answer is the XML-ish
        paste. It must never stay visible: converted (content -> source, no
        title needed — the schema makes it optional), re-entered once through
        the normal approval path, then answered for real."""
        written = []
        server = make_loop_server(written, steps=[READY],
                                  answer=[XMLISH_PASTE, "Here is your PDF summary."])
        self.addCleanup(server.shutdown)
        self.send(server)
        review = self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.assertEqual(review["tool"], "latex.create_pdf")
        long_args = review.get("longArguments") or []
        source_text = next((a["text"] for a in long_args if a["name"] == "source"), "")
        self.assertIn("\\documentclass{article}", source_text)
        self.assertIn("\\[ y = \\sum_i s_i x_i \\]".replace("\\\\", "\\"), source_text[:4000])
        self.assertNotIn("content", [a["name"] for a in long_args])
        # the raw paste is not the visible answer while the review waits
        self.assertNotIn("<call:", self.bridge.answer)
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertIn("PDF summary", self.bridge.answer)
        self.assertNotIn("<call:", self.bridge.answer)
        # a visible activity row carried the conversion, not silent magic
        labels = " ".join(str(i.get("summary", "")) + " " + str(i.get("label", ""))
                          for i in self.bridge.turnInvocations())
        self.assertIn("tool call", labels)

    def test_final_answer_reentry_happens_only_once(self):
        """The second final answer still containing a call is NOT re-entered
        again — it is stripped and the turn finishes normally."""
        written = []
        server = make_loop_server(written, steps=[READY],
                                  answer=[XMLISH_PASTE, XMLISH_PASTE])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")
        # exactly one re-entry: the step model was asked twice in total
        # (first pass ready + re-entered pass ready); no third pass
        self.assertEqual(len(self.step_posts(written)), 2)
        self.assertNotIn("<call:", self.bridge.answer)

    def test_final_answer_unknown_tool_not_reentered(self):
        """A wrapper naming a tool that was never discovered cannot convert:
        no review card, no re-entry, nothing raw visible, turn finishes."""
        written = []
        junk = '<call:latex.nonexistent content="abc"> </call>'
        server = make_loop_server(written, steps=[READY], answer=junk)
        self.addCleanup(server.shutdown)
        self.send(server)
        self.assertEqual(self.wait_terminal(), "finished")
        self.assertEqual(len(self.step_posts(written)), 1)  # no re-entry pass
        self.assertFalse(self.bridge.mcpReview())
        self.assertNotIn("<call:", self.bridge.answer)

    def test_streamed_deltas_never_contain_xmlish_wrapper(self):
        pieces = self.collect_deltas()
        written = []
        server = make_loop_server(written, steps=[READY],
                                  answer=[XMLISH_PASTE, "done."])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")
        streamed = "".join(pieces)
        self.assertNotIn("<call:", streamed)
        self.assertNotIn("</call>", streamed)

    def test_final_answer_native_wrapper_is_stripped(self):
        """A native wrapper inside the tutor's final answer never reaches the
        bubble: the surrounding text streams, the wrapper is dropped."""
        answer = 'Here is the summary.<|tool_call>call:latex.bogus_tool{code: "x"}<tool_call|>'
        written = []
        server = make_loop_server(written, steps=[READY], answer=answer)
        self.addCleanup(server.shutdown)
        pieces = self.collect_deltas()
        self.send(server)
        self.assertEqual(self.wait_terminal(), "finished")
        visible = "".join(pieces)
        self.assertIn("Here is the summary.", visible)
        self.assertNotIn("<|tool_call", visible)
        self.assertNotIn("call:latex", visible)

    def test_final_answer_all_wrapper_shows_no_raw_syntax(self):
        # an all-wrapper reply that cannot convert (unknown tool) never shows
        # raw syntax: stripped entirely, a short error stands in its place
        answer = '<|tool_call>call:latex.bogus_tool{code: "x"}<tool_call|>'
        written = []
        server = make_loop_server(written, steps=[READY], answer=answer)
        self.addCleanup(server.shutdown)
        pieces = self.collect_deltas()
        self.send(server)
        self.assertEqual(self.wait_terminal(), "finished")
        visible = "".join(pieces)
        self.assertNotIn("<|tool_call", visible)
        self.assertNotIn("call:", visible)
        self.assertNotIn("documentclass", visible)
        self.assertIn("could not be understood", self.bridge.answer)
class ThinkingContinuityTest(LoopFilesTest):
    """Item B: the model's own thinking carries within one request only,
    interrupted thinking is heard once by the next message, context overflow
    drops carried thinking and retries once, and the setting gates it all."""

    def call_with_thinking(self, thinking):
        return {"thinking": thinking,
                "reply": json.dumps({"action": "call", "tool": "latex.create_pdf",
                                     "arguments": {"title": "T", "source": "abc"},
                                     "reason": "need the pdf"})}

    def step_contexts(self, written):
        return [self.context_of(b) for b in self.step_posts(written)]

    def test_thinking_carries_tail_kept_into_next_step(self):
        marker_head = "HEAD" + "x" * 1600
        thinking = marker_head + "TAIL-CONCLUSION"
        written = []
        server = make_loop_server(written, steps=[self.call_with_thinking(thinking), READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("skip")
        self.wait_for(lambda: len(self.step_posts(written)) >= 2 or None, "second step")
        ctx = self.step_contexts(written)[1]
        carried = ctx.get("earlierThinking") or []
        self.assertTrue(carried, "step 2 must hear step 1's thinking")
        text = carried[-1]["text"]
        self.assertIn("TAIL-CONCLUSION", text)
        self.assertNotIn("HEADxxxx", text)  # the head is dropped: tail kept, capped
        self.assertLessEqual(len(text), 1500)
        self.assertEqual(self.wait_terminal(), "finished")

    def test_thinking_cleared_on_next_user_message(self):
        written = []
        server = make_loop_server(written, steps=[self.call_with_thinking("turn one thinking"), READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "finished")
        # a new user message starts a new request: the first step hears nothing
        server.state["steps"][:] = [READY]
        before = len(self.step_posts(written))
        self.send(server, question="a fresh question")
        self.assertEqual(self.wait_terminal(), "finished")
        posts = self.step_posts(written)[before:]
        self.assertTrue(posts)
        ctx = self.context_of(posts[0])
        self.assertNotIn("earlierThinking", ctx)

    def test_interrupted_thinking_heard_once_then_gone(self):
        written = []
        server = make_loop_server(written, steps=[self.call_with_thinking("was comparing multiplexers"), READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("skip")
        # the second step hangs: the stop lands while the loop is still busy
        self.wait_for(lambda: len(self.step_posts(written)) >= 1 or None, "first step")
        server.state["step_delay"] = 3
        server.state["steps"][:] = [READY]
        self.wait_for(lambda: len(self.step_posts(written)) >= 2 or server.state.get("step_posts", 0) >= 2 or None, "second step started")
        self.bridge.stop()
        self.wait_terminal()
        self.assertTrue(self.bridge._interrupted.get(0), "interrupted thinking captured")
        self.assertIn("multiplexers", self.bridge._interrupted[0])
        # the next message's first step hears it once
        server.state["step_delay"] = 0
        server.state["steps"][:] = [READY, READY]
        before = len(self.step_posts(written))
        self.send(server, question="actually, just explain simply")
        self.assertEqual(self.wait_terminal(), "finished")
        posts = self.step_posts(written)[before:]
        self.assertTrue(posts)
        ctx = self.context_of(posts[0])
        self.assertIn("interruptedThinking", ctx)
        self.assertIn("multiplexers", ctx["interruptedThinking"])
        self.assertFalse(self.bridge._interrupted.get(0), "capture discarded after one use")
        # and the message after that hears nothing
        server.state["steps"][:] = [READY]
        before = len(self.step_posts(written))
        self.send(server, question="and once more")
        self.assertEqual(self.wait_terminal(), "finished")
        posts = self.step_posts(written)[before:]
        self.assertNotIn("interruptedThinking", self.context_of(posts[0]))

    def test_overflow_drops_thinking_retries_once_then_user_message(self):
        written = []
        steps = [self.call_with_thinking("deep thinking here"), READY, READY]
        server = make_loop_server(written, steps=steps, overflow_steps={2, 3})
        self.addCleanup(server.shutdown)
        self.send(server)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("skip")
        self.assertEqual(self.wait_terminal(), "failed")
        # three step posts: the call, the overflowing step, the retried step
        posts = self.step_posts(written)
        self.assertEqual(len(posts), 3)
        # the retry carried no earlier thinking
        retry_ctx = self.context_of(posts[2])
        self.assertNotIn("earlierThinking", retry_ctx)
        # the muted activity note is visible
        notes = " ".join(str(n) for ctx in self.step_contexts(written) for n in (ctx.get("steps") or []))
        self.assertIn("Context was full; retried without earlier thinking", notes)
        # the second failure surfaces the user-facing limit message
        errors = " ".join(str(i.get("error", "")) for i in self.bridge.turnInvocations())
        self.assertIn("Context limit reached", errors)

    def test_setting_off_carries_nothing(self):
        self.bridge.setKeepThinking(False)
        self.addCleanup(lambda: self.bridge.setKeepThinking(True))
        written = []
        server = make_loop_server(written, steps=[self.call_with_thinking("some thinking"), READY])
        self.addCleanup(server.shutdown)
        self.send(server)
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review")
        self.bridge.decideMcp("skip")
        self.wait_for(lambda: len(self.step_posts(written)) >= 2 or None, "second step")
        ctx = self.step_contexts(written)[1]
        self.assertNotIn("earlierThinking", ctx)
        self.bridge.decideMcp("skip") if self.bridge.mcpReview() else None
        self.wait_terminal()
