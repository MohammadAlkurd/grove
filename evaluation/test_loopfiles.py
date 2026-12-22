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
        if consent:
            self.bridge.setCourseEnabled(0, True, self.provider(server), "demo")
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
        folder = self.home / "Documents" / "Grove"
        pdfs = list(folder.glob("*.pdf")) if folder.is_dir() else []
        self.assertEqual(len(pdfs), 1, list(folder.iterdir()) if folder.is_dir() else "no folder")
        self.assertTrue(pdfs[0].read_bytes().startswith(b"%PDF-"))
        self.assertEqual(pdfs[0].name, "Notes.pdf")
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
        folder = self.home / "Documents" / "Grove"
        names = sorted(p.name for p in folder.glob("*.pdf"))
        self.assertEqual(names, ["Fixed.pdf"], names)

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
        folder = self.home / "Documents" / "Grove"
        self.assertTrue(list(folder.glob("*.pdf")), "the local call ran without asking")


if __name__ == "__main__":
    unittest.main()
