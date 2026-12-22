import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from desktop.vault import Vault, VaultError

TOKEN = "synthetic-token-123"
ACCOUNT = "a" * 32


def make_vault(directory, wallet=False):
    vault = Vault(data_dir=directory / "data", config_dir=directory / "config",
                  secret_tool="/nonexistent/secret-tool", bus_probe=lambda: wallet)
    return vault


class WalletShim:
    def __init__(self, vault, locked=False):
        self.vault = vault
        self.store = {}
        self.locked = locked

    def __enter__(self):
        self.vault.secret_tool = "/usr/bin/secret-tool"
        patcher = mock.patch.object(self.vault, "_wallet_run", side_effect=self.run)
        patcher.start()
        self.addCleanup = patcher.stop
        return self

    def __exit__(self, *args):
        self.addCleanup()

    def run(self, args, stdin_text="", timeout=10):
        if self.locked:
            raise VaultError("The system wallet did not answer.")
        if args[0] == "lookup":
            if "key" not in self.store:
                return ""
            return self.store["key"] + "\n"
        if args[0] == "store":
            self.store["key"] = stdin_text
            return ""
        raise AssertionError(args)


class FakeWalletProcess:
    """Mocks subprocess.run with real secret-tool semantics: lookup miss exits 1 with empty output."""

    def __init__(self):
        self.store = {}

    def run(self, cmd, input="", capture_output=True, text=True, timeout=10):
        import subprocess as sp
        action = cmd[1]
        if action == "lookup":
            if "key" in self.store:
                return sp.CompletedProcess(cmd, 0, stdout=self.store["key"] + "\n", stderr="")
            return sp.CompletedProcess(cmd, 1, stdout="", stderr="")
        if action == "store":
            self.store["key"] = input
            return sp.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(cmd)


class VaultTest(unittest.TestCase):
    def test_file_backend_roundtrip_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = make_vault(Path(directory))
            assert not vault.wallet_available()
            vault.save("cloudflare", TOKEN, ACCOUNT)
            record = vault.load("cloudflare")
            self.assertEqual(record, {"token": TOKEN, "account": ACCOUNT})
            mode = stat.S_IMODE(os.stat(vault.record_path("cloudflare")).st_mode)
            self.assertEqual(mode, 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(vault.data_dir).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(vault._key_file()).st_mode), 0o600)
            raw = vault.record_path("cloudflare").read_bytes()
            self.assertNotIn(TOKEN.encode(), raw)
            self.assertNotIn(ACCOUNT.encode(), raw)
            self.assertTrue(raw.startswith(b"grove-vault v1 file\n"))
            self.assertNotIn(TOKEN, vault._key_file().read_text())

    def test_restart_separate_instance_restores(self):
        with tempfile.TemporaryDirectory() as directory:
            first = make_vault(Path(directory))
            first.save("gemini", TOKEN, "")
            second = make_vault(Path(directory))
            self.assertEqual(second.load("gemini")["token"], TOKEN)

    def test_missing_record_empty_and_tamper_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = make_vault(Path(directory))
            self.assertEqual(vault.load("gemini"), {})
            vault.save("openrouter", TOKEN, "")
            path = vault.record_path("openrouter")
            blob = bytearray(path.read_bytes())
            blob[-1] ^= 1
            path.write_bytes(bytes(blob))
            damaged = path.read_bytes()
            with self.assertRaises(VaultError):
                vault.load("openrouter")
            with self.assertRaises(VaultError):
                vault.save("openrouter", "other", "")
            self.assertEqual(path.read_bytes(), damaged)  # never replaced

    def test_lost_key_never_replaces_record(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = make_vault(Path(directory))
            vault.save("gemini", TOKEN, "")
            vault._key_file().unlink()
            with self.assertRaises(VaultError):
                vault.load("gemini")
            with self.assertRaises(VaultError):
                vault.save("gemini", "replacement", "")
            with self.assertRaises(VaultError):
                vault.save("openrouter", TOKEN, "")  # no new key while records exist
            self.assertFalse(vault.has("openrouter"))
            self.assertTrue(vault.record_path("gemini").is_file())

    def test_forget_allows_locked_vault(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = make_vault(Path(directory), wallet=True)
            with WalletShim(vault) as shim:
                vault.save("gemini", TOKEN, "")
                self.assertTrue(vault.record_path("gemini").read_bytes().startswith(b"grove-vault v1 wallet\n"))
                shim.locked = True
                with self.assertRaises(VaultError):
                    vault.load("gemini")
                vault.forget("gemini")
                self.assertFalse(vault.has("gemini"))

    def test_wallet_roundtrip_and_no_downgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = make_vault(Path(directory), wallet=True)
            with WalletShim(vault) as shim:
                vault.save("cloudflare", TOKEN, ACCOUNT)
                self.assertFalse(vault._key_file().exists())
                self.assertEqual(vault.load("cloudflare")["account"], ACCOUNT)
                shim.locked = True
                vault._wallet_state = True
                with self.assertRaises(VaultError):
                    vault.load("cloudflare")
                with self.assertRaises(VaultError):
                    vault.save("cloudflare", TOKEN, ACCOUNT)
                self.assertFalse(vault._key_file().exists())

    def test_records_isolated_per_cloud(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = make_vault(Path(directory))
            vault.save("gemini", "gemini-token", "")
            vault.save("openrouter", "openrouter-token", "")
            self.assertEqual(vault.load("gemini")["token"], "gemini-token")
            self.assertEqual(vault.load("openrouter")["token"], "openrouter-token")
            vault.forget("gemini")
            self.assertEqual(vault.load("gemini"), {})
            self.assertEqual(vault.load("openrouter")["token"], "openrouter-token")

    def test_no_key_material_in_files(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = make_vault(Path(directory))
            vault.save("cloudflare", TOKEN, ACCOUNT)
            for path in Path(directory).rglob("*"):
                if path.is_file():
                    content = path.read_bytes()
                    self.assertNotIn(TOKEN.encode(), content)
                    self.assertNotIn(ACCOUNT.encode(), content)


class WalletSubprocessTest(unittest.TestCase):
    def make(self, directory):
        return Vault(data_dir=Path(directory) / "data", config_dir=Path(directory) / "config",
                     secret_tool="/usr/bin/secret-tool", bus_probe=lambda: True)

    def test_empty_lookup_miss_first_save_creates_key(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = self.make(directory)
            fake = FakeWalletProcess()
            with mock.patch("desktop.vault.subprocess.run", side_effect=fake.run):
                vault.save("gemini", TOKEN, "")
                self.assertIn("key", fake.store)  # key created exactly once on first save
                self.assertEqual(vault.load("gemini")["token"], TOKEN)

    def test_missing_key_second_provider_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = self.make(directory)
            fake = FakeWalletProcess()
            with mock.patch("desktop.vault.subprocess.run", side_effect=fake.run):
                vault.save("gemini", TOKEN, "")
                fake.store.clear()  # key lost from wallet
                with self.assertRaises(VaultError):
                    vault.save("openrouter", TOKEN, "")
                self.assertFalse(vault.has("openrouter"))
                self.assertTrue(vault.record_path("gemini").read_bytes().startswith(b"grove-vault v1 wallet"))
                with self.assertRaises(VaultError):
                    vault.load("gemini")

    def test_lookup_other_errors_raise(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = self.make(directory)
            import subprocess as sp

            def locked(cmd, input="", capture_output=True, text=True, timeout=10):
                return sp.CompletedProcess(cmd, 2, stdout="", stderr="locked")

            with mock.patch("desktop.vault.subprocess.run", side_effect=locked):
                with self.assertRaises(VaultError):
                    vault.save("gemini", TOKEN, "")


class BridgeVaultTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_bridge(self, directory, wallet=False):
        from desktop.grove import ChatBridge
        vault = make_vault(Path(directory), wallet=wallet)
        return ChatBridge(vault=vault), vault

    def settle(self, bridge, timeout=5):
        from PySide6.QtTest import QTest
        deadline = time.time() + timeout
        while time.time() < deadline:
            QTest.qWait(20)
            if bridge._vault_pending == 0 and not bridge._vault_inbox:
                return
        raise AssertionError("vault task did not settle")

    def capture(self, bridge):
        events = []
        bridge.credentialsChanged.connect(lambda cloud, error: events.append((cloud, error)))
        return events

    def test_save_restart_restores_session(self):
        import time
        with tempfile.TemporaryDirectory() as directory:
            bridge, vault = self.make_bridge(directory)
            events = self.capture(bridge)
            bridge.connectProvider("cloudflare", TOKEN, ACCOUNT, True)
            self.settle(bridge)
            self.assertIn(("cloudflare", ""), events)
            self.assertEqual(bridge._session_keys.get("cloudflare"), TOKEN)
            self.assertEqual(bridge._cf_account, ACCOUNT)
            self.assertTrue(bridge.isSaved("cloudflare"))
            raw = vault.record_path("cloudflare").read_bytes()
            self.assertNotIn(TOKEN.encode(), raw)
            bridge.close()
            second, _vault2 = self.make_bridge(directory)
            self.settle(second)
            self.assertEqual(second._session_keys.get("cloudflare"), TOKEN)
            self.assertEqual(second._cf_account, ACCOUNT)
            second.close()

    def test_opt_out_session_only_and_existing_record_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, vault = self.make_bridge(directory)
            events = self.capture(bridge)
            bridge.connectProvider("gemini", TOKEN, "", False)
            self.settle(bridge)
            self.assertEqual(bridge._session_keys.get("gemini"), TOKEN)
            self.assertFalse(vault.has("gemini"))
            vault.save("gemini", "other-token", "")
            events.clear()
            bridge.connectProvider("gemini", TOKEN, "", False)
            self.settle(bridge)
            self.assertTrue(any("Forget it" in error for _cloud, error in events))
            bridge.close()

    def test_forget_removes_record_and_session(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, vault = self.make_bridge(directory)
            bridge.connectProvider("openrouter", TOKEN, "", True)
            self.settle(bridge)
            self.assertTrue(vault.has("openrouter"))
            events = self.capture(bridge)
            bridge.forgetProvider("openrouter")
            self.settle(bridge)
            self.assertFalse(vault.has("openrouter"))
            self.assertFalse(bridge.hasSessionKey("openrouter"))
            self.assertIn(("openrouter", ""), events)
            bridge.close()

    def test_no_credentials_in_prefs_or_signals(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge, vault = self.make_bridge(directory)
            bridge.connectProvider("gemini", TOKEN, "", True)
            self.settle(bridge)
            for path in Path(directory).rglob("*"):
                if path.is_file():
                    self.assertNotIn(TOKEN.encode(), path.read_bytes())
            bridge.close()

    def test_isolated_bridge_without_vault_session_only(self):
        from desktop.grove import ChatBridge
        bridge = ChatBridge()
        events = self.capture(bridge)
        bridge.connectProvider("gemini", TOKEN, "", True)
        self.assertIn(("gemini", ""), events)  # synchronous session connect
        self.assertEqual(bridge._session_keys.get("gemini"), TOKEN)
        self.assertFalse(bridge.isSaved("gemini"))
        bridge.close()


if __name__ == "__main__":
    unittest.main()
