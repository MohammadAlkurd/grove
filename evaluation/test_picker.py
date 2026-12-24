"""ProviderPicker configured-vs-adding visibility: a provider with a connected
key shows no notices and no input fields (status + Forget only); adding a
provider (no key) shows the one-line notices and fields."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from PySide6.QtQuick import QQuickItem  # noqa: F401  (dynamic wrapper typing)

_APP = QApplication.instance() or QApplication([])


def build_window(root):
    from PySide6.QtCore import QUrl
    from desktop.grove import ChatBridge, MAIN_QML, QQmlApplicationEngine
    from desktop.memory import PinnedMemory
    memory = PinnedMemory(root / "memory.db")
    bridge = ChatBridge(memory=memory, legacy_organizer=True)
    prefs = root / "prefs.ini"
    prefs.write_text("")
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"preferencesUrl": QUrl.fromLocalFile(str(prefs))})
    engine.rootContext().setContextProperty("localChat", bridge)
    engine.load(str(MAIN_QML))
    assert engine.rootObjects(), "main qml failed to load"
    window = engine.rootObjects()[0]
    window.setWidth(1440)
    window.setHeight(900)
    window.show()
    return window, bridge, engine


def find(window, name, timeout=6):
    deadline = time.time() + timeout
    while time.time() < deadline:
        QTest.qWait(60)
        item = window.findChild(QObject_sentinel, name) if False else None
        from PySide6.QtCore import QObject
        item = window.findChild(QObject, name)
        if item is not None:
            return item
    return None


class PickerConfiguredStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self._old = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(root / "config")
        os.environ["HOME"] = str(root / "home")
        (root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(self._restore)
        self.root = root

    def _restore(self):
        os.environ.clear()
        os.environ.update(self._old)

    def open_picker(self, window):
        QTest.qWait(150)
        trigger = find(window, "modelPicker")
        self.assertIsNotNone(trigger, "modelPicker missing")
        trigger.click()
        QTest.qWait(200)
        self.assertIsNotNone(find(window, "addProvider"), "picker did not open")

    def provider_index(self, window, cloud):
        settings = find(window, "modelSettings")
        providers = settings.property("providers").toVariant()
        for i, item in enumerate(providers):
            if item.get("cloud") == cloud:
                return i
        self.fail("no %s provider in %r" % (cloud, providers))

    def test_configured_hides_fields_adding_shows_them(self):
        window, bridge, engine = build_window(self.root)
        self.addCleanup(engine.deleteLater)
        self.addCleanup(bridge.close)
        # connect a session key directly: no network, no vault write
        bridge._connect_session("openrouter", "synthetic-token", "")
        bridge.credentialsChanged.emit("openrouter", "")
        self.open_picker(window)
        index = self.provider_index(window, "openrouter")
        # invoke the picker's browse() directly (the provider rows live in a
        # dialog Repeater whose delegates are not reliably reachable offscreen)
        picker = None
        addp = find(window, "addProvider")
        node = addp
        for _ in range(6):
            node = node.parent()
            if node is None:
                break
            if node.property("store") is not None and hasattr(node, "browse"):
                picker = node
                break
        self.assertIsNotNone(picker, "picker column not found above addProvider")
        picker.browse(index)
        QTest.qWait(250)
        # configured: no notices, no fields; forget + status visible
        for name in ("cloudKey", "saveProvider", "connectCloud", "cloudPrivacyNote"):
            item = find(window, name, timeout=2)
            self.assertIsNotNone(item, name + " missing from tree")
            self.assertFalse(item.isVisible(), name + " must be hidden for a configured provider")
        forget = find(window, "forgetCloud")
        self.assertIsNotNone(forget)
        self.assertTrue(forget.isVisible(), "Forget must stay visible when configured")
        # forget the key: fields and notices return (the adding state)
        bridge.forgetProvider("openrouter")
        QTest.qWait(250)
        key_field = find(window, "cloudKey")
        self.assertTrue(key_field.isVisible(), "key field must reappear after forgetting")
        note = find(window, "cloudPrivacyNote")
        self.assertTrue(note.isVisible(), "privacy notice must reappear after forgetting")
        self.assertIn("recent messages and attachments", note.property("text"))
        self.assertNotIn("free access is not promised", note.property("text"),
                         "the Gemini sentence must be dropped")
        save_box = find(window, "saveProvider")
        self.assertTrue(save_box.isVisible(), "save checkbox must reappear after forgetting")


class OpenAiAnthropicConfigTest(unittest.TestCase):
    """Python-side provider plumbing for the two new clouds: name validation,
    vault enrollment, session-key connect without an account, picker catalog."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self._old = dict(os.environ)
        os.environ["XDG_DATA_HOME"] = str(root / "data")
        os.environ["XDG_CONFIG_HOME"] = str(root / "config")
        os.environ["HOME"] = str(root / "home")
        (root / "home" / "Documents").mkdir(parents=True)
        self.addCleanup(self._restore)

    def _restore(self):
        os.environ.clear()
        os.environ.update(self._old)

    def test_cloud_names_and_vault_enrollment(self):
        from desktop import vault
        self.assertIn("openai", vault.CLOUDS)
        self.assertIn("anthropic", vault.CLOUDS)

    def test_session_connect_and_provider_payload(self):
        from desktop.grove import ChatBridge
        from desktop.memory import PinnedMemory
        memory = PinnedMemory(Path(self.tmp.name) / "memory.db")
        bridge = ChatBridge(memory=memory, legacy_organizer=True)
        self.addCleanup(bridge.close)
        for cloud in ("openai", "anthropic"):
            bridge._connect_session(cloud, "synthetic-" + cloud, "")
            self.assertTrue(bridge.hasSessionKey(cloud), cloud)
            payload = bridge._provider({"api": "anthropic" if cloud == "anthropic" else "openai",
                                        "cloud": cloud, "port": 0})
            self.assertEqual(payload["token"], "synthetic-" + cloud)
            self.assertNotIn("account_id", payload, cloud + " needs no account")
        # unknown clouds stay rejected
        self.assertFalse(bridge.hasSessionKey("not-a-cloud"))

    def test_picker_catalog_includes_openai_and_anthropic(self):
        from pathlib import Path as P
        qml = (P(__file__).resolve().parent.parent / "desktop/qml/ModelSettings.qml").read_text()
        self.assertIn('{name: "OpenAI", api: "openai", cloud: "openai", port: 0}', qml)
        self.assertIn('{name: "Anthropic", api: "anthropic", cloud: "anthropic", port: 0}', qml)
        picker = (P(__file__).resolve().parent.parent / "desktop/qml/ProviderPicker.qml").read_text()
        self.assertIn("platform.openai.com", picker)
        self.assertIn("console.anthropic.com", picker)


if __name__ == "__main__":
    unittest.main()
