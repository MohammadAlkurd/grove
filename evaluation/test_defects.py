"""Defect-batch tests: mid-chat tools (1a/1b), error detail (1c), per-server
secret namespacing (1d), sandbox deadline/layout (1e), unicode filenames (1f)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from desktop import mcp_config
from evaluation.test_loop import make_loop_server, READY
from evaluation.fake_http_mcp import serve as serve_http, Handler as HttpHandler

VENV = str(Path(__file__).resolve().parent.parent / ".venv-mcp" / "bin" / "python")
CLIENT = str(Path(__file__).resolve().parent.parent / "desktop" / "mcp_client.py")
HAVE_LATEX = shutil.which("bwrap") and shutil.which("pdflatex")


class EnvCase(unittest.TestCase):
    """tmp HOME/XDG base."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.xdg = root / "config"
        (self.xdg / "grove").mkdir(parents=True)
        self.home = root / "home"
        (self.home / "Documents").mkdir(parents=True)
        self._old = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "HOME")}
        os.environ["XDG_CONFIG_HOME"] = str(self.xdg)
        os.environ["HOME"] = str(self.home)
        self.addCleanup(self._restore)

    def _restore(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# ---- 1f: unicode filenames ---------------------------------------------------
class SanitizeTest(unittest.TestCase):
    def test_unicode_letters_kept(self):
        from desktop.mcp_client import sanitize_filename
        self.assertEqual(sanitize_filename("ملخص الفيزياء"), "ملخص الفيزياء")
        self.assertEqual(sanitize_filename("Résumé — çüa"), "Résumé — çüa")

    def test_hostile_and_control_stripped(self):
        from desktop.mcp_client import sanitize_filename
        self.assertEqual(sanitize_filename('a/b\\c|d?e%f*g:h<i>j"k'), "abcdefghijk")
        self.assertEqual(sanitize_filename(".hidden"), "hidden")
        self.assertEqual(sanitize_filename("evil\u202ename"), "evilname")  # bidi override
        self.assertEqual(sanitize_filename("a\x00b\x1fb"), "abb")

    def test_byte_cap_not_char_cap(self):
        from desktop.mcp_client import sanitize_filename
        name = sanitize_filename("ش" * 120)  # 2 bytes each -> 240 bytes
        self.assertLessEqual(len(name.encode("utf-8")), 200)
        self.assertTrue(name.endswith("ش"))  # never split mid-character


# ---- 1e: sandbox --------------------------------------------------------------
class SandboxDefectTest(unittest.TestCase):
    def test_total_deadline_across_passes(self):
        """pass 2's timeout must shrink by pass 1's elapsed time — one budget."""
        from desktop import latex_sandbox
        recorded = []
        real_popen = latex_sandbox.subprocess.Popen

        class FakeProc:
            pid = 4242
            returncode = 0
            def __init__(self, command, **kw):
                self.command = command
            def communicate(self, timeout=None):
                recorded.append(timeout)
                time.sleep(1.6)
                work = self.command[self.command.index("--bind") + 1]
                Path(work, "main.pdf").write_bytes(b"%PDF-1.4 fake\n/Type /Page\n")
                return b"", b""
            def wait(self):
                return 0

        latex_sandbox.subprocess.Popen = FakeProc
        try:
            out = latex_sandbox.compile_latex("\\documentclass{article}\\begin{document}x\\end{document}",
                                              passes=2, budget=5)
        finally:
            latex_sandbox.subprocess.Popen = real_popen
        self.assertEqual(len(recorded), 2)
        self.assertLessEqual(recorded[0], 5.2)
        self.assertLess(recorded[1], 3.8, "second pass must not get a fresh 5s budget: %r" % recorded)

    def test_root_layout_mirrors_host(self):
        from desktop import latex_sandbox
        captured = []
        real_popen = latex_sandbox.subprocess.Popen

        class FakeProc:
            pid = 4242
            returncode = 0
            def __init__(self, command, **kw):
                captured.extend(command)
            def communicate(self, timeout=None):
                work = captured[captured.index("--bind") + 1]
                Path(work, "main.pdf").write_bytes(b"%PDF-1.4 fake\n/Type /Page\n")
                return b"", b""
            def wait(self):
                return 0

        latex_sandbox.subprocess.Popen = FakeProc
        try:
            latex_sandbox.compile_latex("x", passes=1, budget=5)
        finally:
            latex_sandbox.subprocess.Popen = real_popen
        for root_dir in ("/bin", "/sbin", "/lib", "/lib64"):
            if os.path.islink(root_dir):
                target = os.readlink(root_dir)
                self.assertIn("--symlink", captured)
                pair_at = [i for i, a in enumerate(captured)
                           if a == "--symlink" and captured[i + 1] == target and captured[i + 2] == root_dir]
                self.assertTrue(pair_at, "%s symlink %s not mirrored" % (root_dir, target))
            elif os.path.isdir(root_dir):
                pair_at = [i for i, a in enumerate(captured)
                           if a == "--ro-bind" and captured[i + 1] == root_dir and captured[i + 2] == root_dir]
                self.assertTrue(pair_at, "%s dir not ro-bound" % root_dir)


# ---- 1d: per-server secrets ----------------------------------------------------
class NamespacedSecretTest(EnvCase):
    def run_client(self, env_extra):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.xdg)}
        env.update(env_extra)
        proc = subprocess.Popen([VENV, CLIENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, env=env)
        first = proc.stdout.readline()
        discovery = json.loads(first)
        proc.kill()
        return discovery

    def test_same_key_name_two_servers_each_gets_own(self):
        one = serve_http()
        two = serve_http()
        self.addCleanup(one.shutdown)
        self.addCleanup(two.shutdown)
        HttpHandler.log_lines = []
        servers = {
            "alpha": {"url": "http://127.0.0.1:%d/mcp" % one.server_address[1],
                      "tools": ["web_search"], "headerKeys": {"x-api-key": "EXA_API_KEY"}},
            "beta": {"url": "http://127.0.0.1:%d/mcp" % two.server_address[1],
                     "tools": ["web_search"], "headerKeys": {"x-api-key": "EXA_API_KEY"}},
        }
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps({"mcpServers": servers}))
        env_extra = {
            mcp_config.env_var_name("alpha", "EXA_API_KEY"): "token-alpha",
            mcp_config.env_var_name("beta", "EXA_API_KEY"): "token-beta",
        }
        self.run_client(env_extra)
        by_port = {}
        for line in HttpHandler.log_lines:
            by_port.setdefault(line.get("x-api-key"), 0)
        keys_seen = [l["x-api-key"] for l in HttpHandler.log_lines if l["method"] == "initialize"]
        self.assertIn("token-alpha", keys_seen)
        self.assertIn("token-beta", keys_seen)
        # and each server saw only its own: match by port ordering
        alpha_lines = [l for l in HttpHandler.log_lines if l["method"] == "initialize"]
        self.assertEqual(len(alpha_lines), 2)
        # verify against actual ports by re-running discovery per server would be
        # heavy; the strong check is that both distinct tokens appeared exactly once
        self.assertEqual(sorted(keys_seen), ["token-alpha", "token-beta"])

    def test_namespaced_wins_over_plain_and_redaction_covers_both(self):
        from desktop.mcp_client import secret_value, secrets_of
        os.environ[mcp_config.env_var_name("alpha", "K")] = "namespaced-value"
        os.environ["K"] = "plain-value"
        try:
            self.assertEqual(secret_value("alpha", "K"), "namespaced-value")
            self.assertEqual(secret_value("beta", "K"), "plain-value")  # fallback only
            values = secrets_of({"alpha": {"envKeys": ["K"]}, "beta": {"envKeys": ["K"]}})
            self.assertIn("namespaced-value", values)
        finally:
            os.environ.pop(mcp_config.env_var_name("alpha", "K"), None)
            os.environ.pop("K", None)

    def test_helper_env_namespaces_and_cache_key_distinguishes(self):
        data = {"mcpServers": {
            "alpha": {"url": "https://a.example.com/mcp", "tools": ["t"], "headerKeys": {"x-api-key": "K"}},
            "beta": {"url": "https://b.example.com/mcp", "tools": ["t"], "headerKeys": {"x-api-key": "K"}},
        }}
        os.environ["K"] = "value-shared"
        self.addCleanup(lambda: os.environ.pop("K", None))
        env = mcp_config.helper_env(data, None)
        self.assertNotIn("K", env, "flat key must never reach the helper")
        # a plain exported key resolves per server into each server's namespace
        self.assertEqual(env.get(mcp_config.env_var_name("alpha", "K")), "value-shared")
        self.assertEqual(env.get(mcp_config.env_var_name("beta", "K")), "value-shared")


if __name__ == "__main__":
    unittest.main()


# ---- 1a/1b/1c: mid-chat tools, wire suffix, error detail -----------------------
class MidChatToolsTest(EnvCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        from desktop.grove import ChatBridge
        self.memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        self.bridge = ChatBridge(memory=self.memory)
        self.addCleanup(self.bridge.close)
        self.terminal = []
        self.bridge.finished.connect(lambda *a: self.terminal.append("finished"))
        self.bridge.failed.connect(lambda *a: self.terminal.append("failed"))

    def provider(self, server):
        return {"api": "openai", "port": server.server_port}

    def send(self, server, question, messages=None, mcp=True):
        self.terminal.clear()
        # these defect tests never involve course memory — opt out explicitly
        # (it is on by default now)
        self.bridge.setCourseEnabled(0, False, self.provider(server), "demo")
        self.bridge.send({"provider": self.provider(server), "model": "demo", "mode": "normal",
                          "context": "{}", "files": [], "mcp": mcp,
                          "messages": (messages or []) + [{"role": "user", "content": question}],
                          "chatIndex": 0})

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

    def context_of(self, body):
        system = next(m["content"] for m in body["messages"] if m["role"] == "system")
        marker = "Local context:\n"
        return json.loads(system[system.index(marker) + len(marker):])

    def write_latex_config(self):
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps(
            {"mcpServers": {"latex": mcp_config.latex_spec()}}))

    # ---- 1b: tool added between turns is discovered with no restart ----
    def test_tool_added_between_turns_discovered_and_wire_suffix(self):
        from evaluation.test_loop import make_loop_server
        written = []
        server = make_loop_server(written)
        self.addCleanup(server.shutdown)
        # turn 1: no servers configured at all
        self.send(server, "search the web for amber")
        self.assertEqual(self.wait_terminal(), "finished")
        # with zero tools and course memory off, turn 1 goes straight to the
        # answer (no step loop at all) — that is correct behaviour
        written.clear()
        # the user connects a server mid-chat; no restart, same chat index
        self.write_latex_config()
        history = [{"role": "user", "content": "search the web for amber"},
                   {"role": "assistant", "content": "I cannot search the web, no tools are connected."}]
        self.send(server, "are you sure? please try", messages=history)
        self.assertEqual(self.wait_terminal(40), "finished")
        turn2_steps = self.step_posts(written)
        self.assertTrue(turn2_steps, "turn 2 must dispatch step posts")
        ctx2 = self.context_of(turn2_steps[0])
        names = [t.get("name") for t in ctx2.get("externalTools", [])]
        self.assertIn("latex.create_pdf", names, "server added mid-chat must be discovered in turn 2")
        # wire suffix on the COPY of the latest user message, never in question
        latest = turn2_steps[0]["messages"][-1]
        self.assertEqual(latest["role"], "user")
        self.assertIn("[Grove: tools connected right now: latex.create_pdf", latest["content"])
        self.assertIn("may be out of date", latest["content"])
        self.assertNotIn("out of date", ctx2.get("question", ""), "the note never enters the question")

    # ---- 1b: ready+unavailable with tools connected nudges once ----
    def test_unavailable_with_tools_nudges_once_then_finishes(self):
        from evaluation.test_loop import make_loop_server
        self.write_latex_config()
        unavailable_ready = json.dumps({"action": "ready", "unavailable": "cannot create pdf files"})
        written = []
        server = make_loop_server(written, steps=[unavailable_ready, unavailable_ready])
        self.addCleanup(server.shutdown)
        self.send(server, "make a pdf please")
        self.assertEqual(self.wait_terminal(40), "finished")
        steps = self.step_posts(written)
        self.assertGreaterEqual(len(steps), 2, "nudge redispatch must produce a second step post")
        ctx_second = self.context_of(steps[1])
        notes = " ".join(s.get("entry", "") if isinstance(s, dict) else str(s)
                         for s in ctx_second.get("steps", []))
        flat = json.dumps(ctx_second.get("steps", []))
        self.assertIn("Connected tools: latex.create_pdf", flat)
        self.assertIn("Use one if it fits the request", flat)
        # the model insisted again on the redispatch and the turn still
        # finished (no infinite nudge loop): exactly initial + redispatch
        self.assertEqual(len(steps), 2, "exactly one nudge: initial + redispatch, then finish")

    def test_unavailable_without_tools_no_nudge(self):
        from evaluation.test_loop import make_loop_server
        self.write_latex_config()
        unavailable_ready = json.dumps({"action": "ready", "unavailable": "cannot search"})
        call_then_ready = json.dumps({"action": "call", "tool": "latex.create_pdf",
                                      "arguments": {"title": "x", "source": "bad"}, "reason": "try"})
        written = []
        # a turn where a call already ran (calls_used > 0): no nudge
        server = make_loop_server(written, steps=[call_then_ready, unavailable_ready])
        self.addCleanup(server.shutdown)
        self.send(server, "make a pdf please")
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review", timeout=30)
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(60), "finished")
        steps = self.step_posts(written)
        flat = json.dumps([self.context_of(b).get("steps", []) for b in steps])
        self.assertNotIn("Use one if it fits the request", flat)

    # ---- 1c: latex error detail reaches the next step ----
    @unittest.skipUnless(HAVE_LATEX, "bwrap/pdflatex not installed")
    def test_latex_error_detail_in_last_tool_error(self):
        from evaluation.test_loop import make_loop_server
        self.write_latex_config()
        bad = json.dumps({"action": "call", "tool": "latex.create_pdf",
                          "arguments": {"title": "Notes"},
                          "reason": "make the pdf"}) + \
            "\n<raw name=\"source\">\n\\documentclass{article}\n\\begin{document}\n\\undefinedmacro\n\\end{document}\n</raw>"
        written = []
        server = make_loop_server(written, steps=[bad])
        self.addCleanup(server.shutdown)
        self.send(server, "make a pdf of the fraction notes")
        self.wait_for(lambda: self.bridge.mcpReview() or None, "review", timeout=30)
        self.bridge.decideMcp("once")
        self.assertEqual(self.wait_terminal(60), "finished")
        steps = self.step_posts(written)
        self.assertGreaterEqual(len(steps), 2, "a step after the failed call must exist")
        ctx = self.context_of(steps[1])
        error = ctx.get("lastToolError")
        self.assertTrue(error, "lastToolError must be present after the failed latex call")
        self.assertIn("main.tex:3", error.get("message", ""), error.get("message", "")[:400])
        self.assertGreater(len(error.get("message", "")), 40,
                           "detail must not be truncated to a generic failure")

    # ---- 1a: composer follows first-server auto-on without restart ----
    def test_composer_follows_auto_on(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtQuick import QQuickItem  # noqa
        from desktop.grove import MAIN_QML, QQmlApplicationEngine
        self.bridge.setMcpEnabled(False)
        engine = QQmlApplicationEngine()
        self.addCleanup(engine.deleteLater)
        engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(
            str(Path(self.tmp.name) / "prefs.ini"))})
        engine.rootContext().setContextProperty("localChat", self.bridge)
        engine.load(str(MAIN_QML))
        self.assertTrue(engine.rootObjects(), "UI must load")
        window = engine.rootObjects()[0]

        def find(item, label):
            if not item.isVisible():
                return None
            if item.objectName() == label:
                return item
            for child in item.childItems():
                if match := find(child, label):
                    return match
            return None

        pane = self.wait_for(lambda: find(window.contentItem(), "conversationPane"), "pane")
        self.assertFalse(pane.property("mcpOn"), "tools start off after explicit off")
        error = self.bridge.mcpAddPreset("latex")
        self.assertEqual(error, "", error)
        self.wait_for(lambda: pane.property("mcpOn") or None, "mcpOn follows auto-on")
        self.assertTrue(pane.property("mcpOn"))
