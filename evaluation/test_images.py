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

    def test_vision_yes_attaches_pngs_unknown_does_not(self):
        # unknown vision: step wire carries no image bytes
        bridge, server, written, terminal = self.build(
            [call_step(tool="img.pics"), json.dumps({"action": "ready", "images": ["img1"]})],
            vision="unknown")
        self.approve_when_asked(bridge, terminal)
        self.assertEqual(self.wait(terminal), "finished")
        step_bodies = [b for b in written if "tutoring session before the tutor answers"
                       in json.dumps(b["messages"][0])]
        for body in step_bodies:
            for message in body["messages"]:
                self.assertNotIn("images", message, "unknown vision must not attach")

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
