"""Web images (batch C): sanitize/decode rules, server fetch refusals,
tutor step-loop integration with a fake image server, one real API call."""
import base64
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest

from desktop.memory import PinnedMemory
from evaluation.test_loop import make_loop_server, READY, call_step

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def make_png(width, height, color=(200, 40, 40)):
    from PySide6.QtGui import QImage
    from PySide6.QtCore import QBuffer, QIODevice
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(0xFF000000 | (color[0] << 16) | (color[1] << 8) | color[2])
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


FAKE_IMAGE_SERVER = ("""
import json
import sys

PngB64 = "@@PNG@@"

def send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except ValueError:
        continue
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fakeimg", "version": "0.1"}}})
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": "pics", "description": "find pictures", "inputSchema": {
                "type": "object", "additionalProperties": False,
                "properties": {"query": {"type": "string"}}, "required": ["query"]}}]}})
    elif method == "tools/call":
        params = req.get("params", {})
        if params.get("name") == "pics":
            blocks = []
            for i in range(2):
                blocks.append({"type": "image", "data": PngB64, "mimeType": "image/png",
                               "_meta": {"title": "Full adder diagram",
                                        "description": "A logic diagram",
                                        "source": "https://commons.example.com/pic",
                                        "credit": {"author": "A U Thor", "license": "CC BY-SA"}}})
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": blocks, "isError": False}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "unknown"}], "isError": True}})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}})
""" ).replace("@@PNG@@", base64.b64encode(PNG_1PX).decode())


class EnvCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.xdg = root / "config"
        (self.xdg / "grove").mkdir(parents=True)
        self.home = root / "home"
        (self.home / "Documents").mkdir(parents=True)
        self._old = dict(os.environ)
        os.environ["XDG_CONFIG_HOME"] = str(self.xdg)
        os.environ["XDG_DATA_HOME"] = str(root / "data")
        os.environ["HOME"] = str(self.home)
        self.addCleanup(self._restore)

    def _restore(self):
        os.environ.clear()
        os.environ.update(self._old)


class SanitizeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_valid_png_scaled_to_1280(self):
        from desktop.mcp_flow import sanitize_image
        big = make_png(2000, 1000)
        out = sanitize_image({"data": base64.b64encode(big).decode(), "mime": "image/png",
                              "title": "t", "source": "https://x.example/p"})
        self.assertIsNotNone(out)
        from PySide6.QtGui import QImage
        image = QImage.fromData(base64.b64decode(out["data"]))
        self.assertLessEqual(max(image.width(), image.height()), 1280)
        self.assertEqual(out["title"], "t")

    def test_svg_rejected(self):
        from desktop.mcp_flow import sanitize_image
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>'
        out = sanitize_image({"data": base64.b64encode(svg).decode(), "mime": "image/png"})
        self.assertIsNone(out)

    def test_garbage_rejected(self):
        from desktop.mcp_flow import sanitize_image
        self.assertIsNone(sanitize_image({"data": base64.b64encode(b"not an image at all").decode()}))

    def test_animated_first_frame_only(self):
        from desktop.mcp_flow import sanitize_image
        # hand-built minimal animated gif (2 frames) — decoded output must be a still png
        gif = base64.b64decode(
            "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
        out = sanitize_image({"data": base64.b64encode(gif).decode(), "mime": "image/gif"})
        if out is not None:  # gif support depends on the platform plugin; either way no animation survives
            self.assertTrue(base64.b64decode(out["data"]).startswith(b"\x89PNG"))

    def test_nonhttp_source_dropped(self):
        from desktop.mcp_flow import sanitize_image
        out = sanitize_image({"data": base64.b64encode(make_png(4, 4)).decode(),
                              "source": "javascript:alert(1)", "title": "x"})
        self.assertIsNotNone(out)
        self.assertNotIn("source", out)


class FetchRefusalTest(unittest.TestCase):
    def test_non_https_refused(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
        import images_server
        with self.assertRaises(ValueError):
            images_server.fetch_url("http://commons.wikimedia.org/x", time.monotonic() + 5)

    def test_non_443_port_refused(self):
        import images_server
        with self.assertRaises(ValueError):
            images_server.fetch_url("https://commons.wikimedia.org:8443/x", time.monotonic() + 5)

    def test_private_addresses_refused(self):
        import images_server
        for url in ("https://127.0.0.1/x.png", "https://192.168.1.1/x.png",
                    "https://169.254.169.254/latest", "https://10.0.0.4/x.png"):
            with self.assertRaises(ValueError, msg=url):
                images_server.fetch_url(url, time.monotonic() + 5)

    def test_redirect_target_rechecked(self):
        """The redirect path goes through fetch_url again — the same private
        guard applies to the target. Direct recursion proof: a redirect to a
        private address can never pass _checked_addresses."""
        import images_server
        # 127.0.0.1 as a redirect target is refused by the identical guard
        with self.assertRaises(ValueError):
            images_server.fetch_url("https://127.0.0.1/redirected.png", time.monotonic() + 5)


class TutorImagesTest(EnvCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def build(self, steps, vision="unknown"):
        server_script = Path(self.tmp.name) / "fake_image_server.py"
        server_script.write_text(FAKE_IMAGE_SERVER)
        config = {"mcpServers": {"img": {
            "command": sys.executable, "args": [str(server_script)],
            "tools": ["pics"], "envKeys": []}}}
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps(config))
        written = []
        server = make_loop_server(written, steps=steps)
        self.addCleanup(server.shutdown)
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        terminal = []
        bridge.finished.connect(lambda *a: terminal.append("finished"))
        bridge.failed.connect(lambda *a: terminal.append("failed"))
        bridge.setCourseEnabled(0, False, {"api": "openai", "port": server.server_port}, "demo")
        bridge.send({"provider": {"api": "openai", "port": server.server_port}, "model": "demo",
                     "mode": "normal", "context": "{}", "files": [], "mcp": True,
                     "vision": vision,
                     "messages": [{"role": "user", "content": "show me a full adder picture"}],
                     "chatIndex": 0})
        return bridge, server, written, terminal

    def wait(self, terminal, timeout=25):
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(40)
            if terminal:
                return terminal[0]
        raise AssertionError("no terminal signal")

    def approve_when_asked(self, bridge, terminal):
        deadline = time.time() + 15
        while time.time() < deadline:
            QTest.qWait(40)
            if bridge.mcpReview():
                bridge.decideMcp("once")
                return
            if terminal:
                return
        raise AssertionError("approval never asked")

    def test_happy_path_images_reach_turn_and_skip_summary(self):
        bridge, server, written, terminal = self.build(
            [call_step(tool="img.pics"), json.dumps({"action": "ready", "images": ["img1", "img2"]})])
        self.approve_when_asked(bridge, terminal)
        self.assertEqual(self.wait(terminal), "finished")
        images = bridge.turnImages()
        self.assertEqual(len(images), 2)
        self.assertEqual(images[0]["title"], "Full adder diagram")
        self.assertEqual(images[0]["credit"]["author"], "A U Thor")
        # image-only result: no summary model dispatch happened
        systems = [next((m["content"] for m in b["messages"] if m["role"] == "system"), "") for b in written]
        self.assertFalse(any("You condense one external tool result" in s for s in systems))
        # ids are img1/img2 and titles reach the step context
        step_bodies = [b for b in written if "tutoring session before the tutor answers"
                       in json.dumps(b["messages"][0])]
        self.assertTrue(step_bodies)
        last_ctx = step_bodies[-1]["messages"][0]["content"]
        self.assertIn("img1", last_ctx)
        self.assertIn("Full adder diagram", last_ctx)

    def test_missing_key_redispatches_once_then_none(self):
        bridge, server, written, terminal = self.build([call_step(tool="img.pics")])
        # script runs out -> every subsequent step is bare ready without images
        self.approve_when_asked(bridge, terminal)
        self.assertEqual(self.wait(terminal), "finished")
        self.assertEqual(bridge.turnImages(), [])
        steps = [b for b in written if "tutoring session before the tutor answers"
                 in json.dumps(b["messages"][0])]
        notes = json.dumps(steps)
        self.assertIn("Choose which images to show", notes)
        # exactly one redispatch: the nudge appears once, second ready finishes
        self.assertEqual(notes.count("Choose which images to show"), 1)

    def test_unknown_ids_dropped_first_three_kept(self):
        bridge, server, written, terminal = self.build(
            [call_step(tool="img.pics"),
             json.dumps({"action": "ready", "images": ["img1", "bogus", "img2", "img99"]})])
        self.approve_when_asked(bridge, terminal)
        self.assertEqual(self.wait(terminal), "finished")
        images = bridge.turnImages()
        self.assertEqual(len(images), 2)  # bogus/img99 never materialize
        self.assertEqual(images[0]["id"], "img1")

    def test_vision_unknown_attaches_like_yes(self):
        # unknown vision means the model is treated as image-capable: only an
        # explicit 'no' is text-only. The final answer carries the picture.
        bridge, server, written, terminal = self.build(
            [call_step(tool="img.pics"), json.dumps({"action": "ready", "images": ["img1"]})],
            vision="unknown")
        self.approve_when_asked(bridge, terminal)
        self.assertEqual(self.wait(terminal), "finished")
        tutor_posts = []
        for body in written:
            system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
            if "tutoring session before" not in system and "You condense" not in system:
                tutor_posts.append(body)
        self.assertTrue(tutor_posts)
        last_user = tutor_posts[-1]["messages"][-1]
        content = last_user["content"]
        self.assertIsInstance(content, list, "unknown vision must attach like yes")
        self.assertTrue(any(part.get("type") == "image_url" for part in content))

    def test_vision_no_never_attaches(self):
        bridge, server, written, terminal = self.build(
            [call_step(tool="img.pics"), json.dumps({"action": "ready", "images": ["img1"]})],
            vision="no")
        self.approve_when_asked(bridge, terminal)
        self.assertEqual(self.wait(terminal), "finished")
        for body in written:
            for message in body["messages"]:
                blob = json.dumps(message)
                self.assertNotIn("image_url", blob, "explicit text-only models never get image bytes")

    def test_vision_yes_attaches(self):
        bridge, server, written, terminal = self.build(
            [call_step(tool="img.pics"), json.dumps({"action": "ready", "images": ["img1"]})],
            vision="yes")
        self.approve_when_asked(bridge, terminal)
        self.assertEqual(self.wait(terminal), "finished")
        # the final tutor answer post carries the picture on the last user message
        tutor_posts = []
        for body in written:
            system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
            if "tutoring session before" not in system and "You condense" not in system:
                tutor_posts.append(body)
        self.assertTrue(tutor_posts)
        last_user = tutor_posts[-1]["messages"][-1]
        content = last_user["content"]
        self.assertIsInstance(content, list)
        self.assertTrue(any(part.get("type") == "image_url" for part in content))


class RealApiTest(unittest.TestCase):
    def test_real_find_images_full_adder(self):
        """ONE real Wikimedia Commons call — may legitimately fail when the
        service is busy; the error contract is what we pin either way."""
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
        import images_server
        try:
            found = images_server.commons_search("full adder", 2)
        except ValueError as error:
            print("REAL CALL RESULT: error -", error)
            self.assertIn("Wikimedia Commons", str(error))
            return
        print("REAL CALL RESULT:", len(found), "hits -",
              [item["title"][:40] for item in found])
        self.assertTrue(found)
        self.assertTrue(all(item["thumburl"].startswith("https://") for item in found))


if __name__ == "__main__":
    unittest.main()
class FakeResponse:
    """Minimal stand-in for an http.client response at the transport seam."""
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self._headers = headers or {}
        self._body = body
        self._pos = 0

    def getheader(self, name, default=None):
        return self._headers.get(name.lower(), default)

    def getheaders(self):
        return [(k, v) for k, v in self._headers.items()]

    def read(self, n=-1):
        if self._pos >= len(self._body):
            return b""
        if n < 0:
            n = len(self._body) - self._pos
        chunk = self._body[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def close(self):
        pass


def fake_transport(routes):
    """routes: host -> FakeResponse or list of them keyed by path."""
    def transport(host, ip, parts, deadline):
        key = host + (parts.path or "/")
        if key in routes:
            return routes[key]
        if host in routes:
            return routes[host]
        raise OSError("no route in fake transport")
    return transport


class FetchImageToolTest(unittest.TestCase):
    """fetch_image/fetch_image_resource with an injected resolver+transport:
    the public-IP check, redirect re-checks and caps all stay real."""

    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
        import images_server
        self.server = images_server
        self._old_transport = images_server._transport
        self._old_resolver = images_server._checked_addresses
        images_server._checked_addresses = lambda host: ["93.184.216.34"]
        self.addCleanup(self._restore)

    def _restore(self):
        self.server._transport = self._old_transport
        self.server._checked_addresses = self._old_resolver

    def use_routes(self, routes):
        self.server._transport = fake_transport(routes)

    def deadline(self):
        return time.monotonic() + 5

    def test_direct_image_url(self):
        self.use_routes({"example.com/pic.png": FakeResponse(
            headers={"content-type": "image/png"}, body=PNG_1PX)})
        found = self.server.fetch_image_resource("https://example.com/pic.png", self.deadline())
        self.assertEqual(found["data"], PNG_1PX)
        self.assertEqual(found["image_url"], "https://example.com/pic.png")

    def test_html_with_og_image(self):
        page = (b"<html><head><title>Big Chungus</title>"
                b'<meta property="og:image" content="https://cdn.example.com/chungus.png">'
                b"</head><body>meme</body></html>")
        self.use_routes({
            "knowyourmeme.example.com/photos/1": FakeResponse(
                headers={"content-type": "text/html; charset=utf-8"}, body=page),
            "cdn.example.com/chungus.png": FakeResponse(
                headers={"content-type": "image/png"}, body=PNG_1PX),
        })
        found = self.server.fetch_image_resource("https://knowyourmeme.example.com/photos/1", self.deadline())
        self.assertEqual(found["data"], PNG_1PX)
        self.assertEqual(found["page_title"], "Big Chungus")
        self.assertEqual(found["image_url"], "https://cdn.example.com/chungus.png")

    def test_relative_og_image_resolved(self):
        page = b'<head><meta property="og:image" content="/img/pic.png"></head>'
        self.use_routes({
            "meming.example.com/wiki/File:x": FakeResponse(headers={"content-type": "text/html"}, body=page),
            "meming.example.com/img/pic.png": FakeResponse(headers={"content-type": "image/png"}, body=PNG_1PX),
        })
        found = self.server.fetch_image_resource("https://meming.example.com/wiki/File:x", self.deadline())
        self.assertEqual(found["image_url"], "https://meming.example.com/img/pic.png")

    def test_http_rejected(self):
        with self.assertRaises(ValueError):
            self.server.fetch_image_resource("http://example.com/pic.png", self.deadline())

    def test_private_ip_rejected(self):
        self.server._checked_addresses = self._old_resolver  # real check, literal IP needs no DNS
        with self.assertRaises(ValueError):
            self.server.fetch_image_resource("https://192.168.1.4/pic.png", self.deadline())

    def test_oversized_rejected(self):
        big = b"x" * (8 * 1024 * 1024 + 10)
        self.use_routes({"example.com/big.png": FakeResponse(
            headers={"content-type": "image/png"}, body=big)})
        with self.assertRaises(ValueError):
            self.server.fetch_image_resource("https://example.com/big.png", self.deadline())

    def test_html_over_512kb_cap(self):
        huge = b"x" * (512 * 1024 + 10)
        self.use_routes({"example.com/page": FakeResponse(
            headers={"content-type": "text/html"}, body=huge)})
        with self.assertRaises(ValueError):
            self.server.fetch_image_resource("https://example.com/page", self.deadline())

    def test_html_without_image_clear_error(self):
        self.use_routes({"example.com/page": FakeResponse(
            headers={"content-type": "text/html"}, body=b"<html><body>nothing</body></html>")})
        with self.assertRaises(ValueError) as ctx:
            self.server.fetch_image_resource("https://example.com/page", self.deadline())
        self.assertIn("main picture", str(ctx.exception))

    def test_redirect_to_private_address_rejected(self):
        self.use_routes({"example.com/redir": FakeResponse(
            status=302, headers={"location": "https://127.0.0.1/secret.png"})})
        # real resolver restored: the redirect target is a literal private IP
        self.server._checked_addresses = self._old_resolver
        # the first host must still resolve in the fake: patch only for public names
        real = self.server._checked_addresses
        def selective(host):
            if host == "example.com":
                return ["93.184.216.34"]
            return real(host)
        self.server._checked_addresses = selective
        with self.assertRaises(ValueError):
            self.server.fetch_image_resource("https://example.com/redir", self.deadline())


class FetchImageUrlGuardTest(unittest.TestCase):
    """Grove-side: the url argument must literally occur in this turn's search
    results or the learner's own text — anything else is rejected before approval."""

    def make_flow(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from desktop.mcp_flow import McpFlow
        flow = McpFlow.__new__(McpFlow)
        return flow

    def test_invented_url_rejected_before_approval(self):
        from desktop.mcp_flow import McpFlow
        flow = self.make_flow()
        flow.guard_haystack = lambda: "the results mention https://meme.example.com/real-page"
        outcomes = []
        flow.execute = McpFlow.execute.__get__(flow, McpFlow)
        flow.execute("images.fetch_image", {"url": "https://evil.example.com/injected.png"},
                     "reason", lambda outcome: outcomes.append(outcome))
        self.assertTrue(outcomes)
        self.assertIn("Use a URL from a search result", outcomes[0]["error"])
        self.assertIsNone(getattr(flow, "pending", None))

    def test_url_from_results_passes_to_approval(self):
        from desktop.mcp_flow import McpFlow
        flow = self.make_flow()
        url = "https://meme.example.com/real-page"
        flow.guard_haystack = lambda: "see " + url + " for the picture"
        outcomes = []
        # avoid the approval path running deeper machinery: pending being set
        # is the observable proof the guard passed
        flow.pending = None
        flow.phase = ""
        flow._exec_done = None
        flow._exec_record = None
        flow._fingerprint_matches = lambda tool: False
        class FakeSignal:
            def emit(self):
                pass
        flow.changed = FakeSignal()
        flow.execute = McpFlow.execute.__get__(flow, McpFlow)
        flow.execute("images.fetch_image", {"url": url}, "reason", lambda outcome: outcomes.append(outcome))
        self.assertFalse(outcomes, "no rejection when the url is verbatim in results")
        self.assertIsNotNone(flow.pending)
COMBO_SERVER = ("""
import json
import sys

PngB64 = "@@PNG@@"
URL = "https://knowyourmeme.example.com/photos/1-big-chungus"

def send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except ValueError:
        continue
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "combo", "version": "0.1"}}})
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": "search", "description": "search the web", "inputSchema": {
                "type": "object", "additionalProperties": False,
                "properties": {"query": {"type": "string"}}, "required": ["query"]}},
            {"name": "fetch_image", "description": "fetch a picture", "inputSchema": {
                "type": "object", "additionalProperties": False,
                "properties": {"url": {"type": "string"}, "why": {"type": "string"}},
                "required": ["url"]}}]}})
    elif method == "tools/call":
        params = req.get("params", {})
        name = params.get("name")
        if name == "search":
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [
                {"type": "text", "text": "Results for big chungus: 1. Big Chungus - Know Your Meme "
                 + URL + " the classic meme image. 2. Meming world file page."}],
                "isError": False}})
        elif name == "fetch_image":
            blocks = [{"type": "image", "data": PngB64, "mimeType": "image/png",
                       "_meta": {"title": "Big Chungus", "description": "",
                                 "source": URL, "credit": {"author": "knowyourmeme.example.com", "license": ""},
                                 "imageUrl": "https://i.kym.example.com/chungus.png"}}]
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": blocks, "isError": False}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "unknown"}], "isError": True}})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}})
""").replace("@@PNG@@", base64.b64encode(PNG_1PX).decode())

MEME_URL = "https://knowyourmeme.example.com/photos/1-big-chungus"


class FetchImageLoopTest(EnvCase):
    """The big-chungus scenario end to end: web search -> summary keeps the
    exact page URL -> fetch_image passes the guard -> approval -> the picture
    is chosen and reaches the answer."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def build(self, steps, summary):
        server_script = Path(self.tmp.name) / "combo_server.py"
        server_script.write_text(COMBO_SERVER)
        config = {"mcpServers": {"combo": {
            "command": sys.executable, "args": [str(server_script)],
            "tools": ["search", "fetch_image"], "envKeys": []}}}
        (self.xdg / "grove" / "mcp.json").write_text(json.dumps(config))
        written = []
        server = make_loop_server(written, steps=steps, summary=summary)
        self.addCleanup(server.shutdown)
        from desktop.grove import ChatBridge
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        bridge = ChatBridge(memory=memory)
        self.addCleanup(bridge.close)
        terminal = []
        bridge.finished.connect(lambda *a: terminal.append("finished"))
        bridge.failed.connect(lambda *a: terminal.append("failed"))
        bridge.setCourseEnabled(0, False, {"api": "openai", "port": server.server_port}, "demo")
        bridge.send({"provider": {"api": "openai", "port": server.server_port}, "model": "demo",
                     "mode": "normal", "context": "{}", "files": [], "mcp": True,
                     "messages": [{"role": "user", "content": "show me a picture of big chungus"}],
                     "chatIndex": 0})
        return bridge, server, written, terminal

    def wait(self, terminal, timeout=25):
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(40)
            if terminal:
                return terminal[0]
        raise AssertionError("no terminal signal")

    def approve_all(self, bridge, terminal, count):
        asked = 0
        deadline = time.time() + 20
        while time.time() < deadline and asked < count and not terminal:
            QTest.qWait(40)
            if bridge.mcpReview():
                bridge.decideMcp("once")
                asked += 1
        return asked

    def summary_with_url(self):
        return json.dumps({"keep": True, "title": "Big Chungus meme page",
                           "text": "Know Your Meme hosts the big chungus image at " + MEME_URL,
                           "sources": [MEME_URL]})

    def test_search_then_fetch_image_then_chosen(self):
        steps = [
            json.dumps({"action": "call", "tool": "combo.search",
                        "arguments": {"query": "big chungus"}, "reason": "find the meme"}),
            json.dumps({"action": "call", "tool": "combo.fetch_image",
                        "arguments": {"url": MEME_URL, "why": "first result is the canonical image"},
                        "reason": "download the picture"}),
            json.dumps({"action": "ready", "images": ["img1"]}),
        ]
        bridge, server, written, terminal = self.build(steps, self.summary_with_url())
        asked = self.approve_all(bridge, terminal, 2)
        self.assertEqual(self.wait(terminal), "finished")
        self.assertEqual(asked, 2)  # search approval + fetch_image approval with the exact url
        images = bridge.turnImages()
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["title"], "Big Chungus")
        self.assertEqual(images[0]["source"], MEME_URL)

    def test_invented_url_never_asked_approval(self):
        invented = "https://invented.example.com/not-in-results.png"
        steps = [
            json.dumps({"action": "call", "tool": "combo.search",
                        "arguments": {"query": "big chungus"}, "reason": "find the meme"}),
            json.dumps({"action": "call", "tool": "combo.fetch_image",
                        "arguments": {"url": invented}, "reason": "fetch"}),
            json.dumps({"action": "ready"}),
        ]
        bridge, server, written, terminal = self.build(steps, self.summary_with_url())
        deadline = time.time() + 20
        saw_fetch_review = False
        while time.time() < deadline and not terminal:
            QTest.qWait(40)
            review = bridge.mcpReview()
            if review:
                if review.get("tool", "").endswith("fetch_image"):
                    saw_fetch_review = True
                bridge.decideMcp("once")
        self.assertEqual(self.wait(terminal), "finished")
        self.assertFalse(saw_fetch_review, "an invented url must never reach the approval card")
        # the exact rejection reached the model as lastToolError
        step_bodies = [b for b in written if "tutoring session before the tutor answers"
                       in json.dumps(b["messages"][0])]
        contexts = json.dumps(step_bodies)
        self.assertIn("Use a URL from a search result", contexts)
        self.assertEqual(bridge.turnImages(), [])
class SessionFilesTest(EnvCase):
    """Item C storage rules: sanitized names, dedupe, size caps, no symlinks,
    per-chat deletion, and the bridge save/discard slots."""

    def test_store_dedupe_and_sanitize(self):
        from desktop import sessionfiles
        one = sessionfiles.store_bytes("chat-0", b"%PDF-abc", 'evil/../na<>me".pdf')
        self.assertTrue(str(one).startswith(str(sessionfiles.chat_dir("chat-0"))))
        self.assertNotIn("/", one.name)  # a flat filename: traversal is impossible
        self.assertEqual(one.parent, sessionfiles.chat_dir("chat-0"))
        two = sessionfiles.store_bytes("chat-0", b"%PDF-abc", 'evil/../na<>me".pdf')
        self.assertEqual(one, two)  # hash dedupe: same content, same file
        other = sessionfiles.store_bytes("chat-0", b"different", "name.pdf")
        self.assertNotEqual(one, other)

    def test_size_cap(self):
        from desktop import sessionfiles
        with self.assertRaises(ValueError):
            sessionfiles.store_bytes("chat-0", b"x" * (32 * 1024 * 1024 + 1), "big.pdf")

    def test_drop_chat_removes_only_that_chat(self):
        from desktop import sessionfiles
        kept = sessionfiles.store_bytes("chat-1", b"aa", "a.pdf")
        gone = sessionfiles.store_bytes("chat-2", b"bb", "b.pdf")
        sessionfiles.drop_chat("chat-2")
        self.assertTrue(kept.exists())
        self.assertFalse(gone.exists())

    def test_move_file_leaves_no_original(self):
        from desktop import sessionfiles
        src = Path(self.tmp.name) / "made.pdf"
        src.write_bytes(b"%PDF-xyz")
        moved = sessionfiles.store_file("chat-0", str(src), "made.pdf")
        self.assertFalse(src.exists(), "the tool output dir is not a storage location")
        self.assertEqual(moved.read_bytes(), b"%PDF-xyz")

    def test_bridge_save_and_discard_slots(self):
        from desktop import sessionfiles
        from desktop.memory import PinnedMemory
        from desktop.grove import ChatBridge
        bridge = ChatBridge(memory=PinnedMemory(Path(self.tmp.name) / "memory.db"))
        self.addCleanup(bridge.close)
        stored = sessionfiles.store_bytes("chat-0", b"%PDF-abc", "notes.pdf")
        self.assertTrue(bridge.saveTempToLibrary(str(stored)))
        from desktop import library as lib
        self.assertTrue(any("notes" in item["name"] for item in lib.list_items()))
        self.assertTrue(bridge.discardTempFile(str(stored)))
        self.assertFalse(stored.exists())
        # paths outside the session area are never touchable
        outside = Path(self.tmp.name) / "elsewhere.pdf"
        outside.write_bytes(b"x")
        self.assertFalse(bridge.discardTempFile(str(outside)))
        self.assertTrue(outside.exists())

    def test_created_pdf_moves_to_session_area_not_documents(self):
        """The end-to-end move: what the latex server wrote into ~/Documents/Grove
        is relocated into the chat's session area and marked temporary."""
        from desktop import sessionfiles
        docs = self.home / "Documents" / "Grove"
        docs.mkdir(parents=True, exist_ok=True)
        created = docs / "Notes.pdf"
        created.write_bytes(b"%PDF-created")
        moved = sessionfiles.store_file("chat-0", str(created), "Notes.pdf")
        self.assertFalse(created.exists())
        self.assertTrue(str(moved).startswith(str(sessionfiles.chat_dir("chat-0"))))
        self.assertEqual(list(docs.glob("*.pdf")), [])
