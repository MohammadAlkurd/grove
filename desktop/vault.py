import json
import os
import re
import secrets
import subprocess
from pathlib import Path

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # optional dependency; vault fails closed without it
    AESGCM = None

CLOUDS = {"gemini", "openrouter", "cloudflare", "openai", "anthropic"}
SERVICE = "org.freedesktop.secrets"
SECRET_TOOL = "/usr/bin/secret-tool"
MCP_KEY_ID = re.compile(r"^mcp-[A-Za-z0-9][A-Za-z0-9_-]{0,39}-[A-Za-z_][A-Za-z0-9_]{0,63}$")


class VaultError(Exception):
    pass


class Vault:
    def __init__(self, data_dir=None, config_dir=None, secret_tool=SECRET_TOOL, bus_probe=None):
        self.data_dir = Path(data_dir) if data_dir else Path.home() / ".local/share/grove/credentials"
        self.config_dir = Path(config_dir) if config_dir else Path.home() / ".config/grove"
        self.secret_tool = secret_tool
        self._bus_probe = bus_probe
        self._wallet_state = None

    @staticmethod
    def valid_id(record_id):
        # strict shapes only: anything else must never become a filename here
        return record_id in CLOUDS or bool(MCP_KEY_ID.match(record_id or ""))

    def record_path(self, cloud):
        return self.data_dir / f"{cloud}.vault"

    def has(self, cloud):
        return self.valid_id(cloud) and self.record_path(cloud).is_file()

    def _all_records(self):
        if not self.data_dir.is_dir():
            return []
        return sorted(path.stem for path in self.data_dir.glob("*.vault") if self.valid_id(path.stem))

    def saved_clouds(self):
        if not self.data_dir.is_dir():
            return []
        return sorted(path.stem for path in self.data_dir.glob("*.vault") if path.stem in CLOUDS)

    def record_backend(self, cloud):
        try:
            with self.record_path(cloud).open("rb") as handle:
                header = handle.readline()
        except OSError:
            return ""
        for backend in (b"wallet", b"file"):
            if header == b"grove-vault v1 " + backend + b"\n":
                return backend.decode()
        return ""

    def wallet_available(self):
        if self._wallet_state is not None:
            return self._wallet_state
        if AESGCM is None or not Path(self.secret_tool).is_file():
            self._wallet_state = False
            return False
        probe = self._bus_probe or self._dbus_probe
        try:
            self._wallet_state = bool(probe())
        except Exception:
            self._wallet_state = False
        return self._wallet_state

    @staticmethod
    def _dbus_probe():
        from PySide6.QtDBus import QDBusConnection
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected() or not bus.interface():
            return False
        reply = bus.interface().isServiceRegistered(SERVICE)
        return reply.isValid() and bool(reply.value())

    def _wallet_run(self, args, stdin_text="", timeout=10):
        result = subprocess.run(
            [self.secret_tool, *args],
            input=stdin_text, capture_output=True, text=True, timeout=timeout)
        if args[0] == "lookup" and result.returncode == 1 and not result.stdout and not result.stderr:
            return ""
        if result.returncode != 0:
            raise VaultError("The system wallet did not answer.")
        return result.stdout

    def _wallet_lookup(self):
        try:
            output = self._wallet_run(["lookup", "application", "grove", "purpose", "vault-key"])
        except (subprocess.SubprocessError, OSError) as error:
            raise VaultError("The system wallet is locked or unavailable.") from error
        return output.strip()

    def _wallet_store(self, hexkey):
        try:
            self._wallet_run(
                ["store", "--label=Grove vault key", "application", "grove", "purpose", "vault-key"],
                stdin_text=hexkey)
        except (subprocess.SubprocessError, OSError) as error:
            raise VaultError("Could not store the vault key in the system wallet.") from error

    def _key_file(self):
        return self.config_dir / "device.key"

    def _file_key(self):
        path = self._key_file()
        try:
            text = path.read_text().strip()
        except OSError as error:
            raise VaultError("The vault key file is missing.") from error
        if len(text) != 64:
            raise VaultError("The vault key file is invalid.")
        return bytes.fromhex(text)

    def _create_file_key(self):
        self.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.config_dir, 0o700)
        path = self._key_file()
        key = secrets.token_bytes(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            descriptor = os.open(path, flags, 0o600)
        except FileExistsError:
            return self._file_key()
        with os.fdopen(descriptor, "w") as handle:
            handle.write(key.hex())
        return key

    def _key(self, backend, create):
        if AESGCM is None:
            raise VaultError("Credential encryption support is not installed.")
        if backend == "wallet":
            if not self.wallet_available():
                raise VaultError("The system wallet is unavailable; saved credentials stay locked.")
            existing = self._wallet_lookup()
            if existing:
                try:
                    return bytes.fromhex(existing)
                except ValueError as error:
                    raise VaultError("The wallet vault key is invalid.") from error
            if not create:
                raise VaultError("The wallet has no vault key.")
            key = secrets.token_bytes(32)
            self._wallet_store(key.hex())
            return key
        if create and not self._key_file().exists():
            return self._create_file_key()
        return self._file_key()

    def load(self, cloud):
        if not self.valid_id(cloud) or not self.has(cloud):
            return {}
        path = self.record_path(cloud)
        try:
            blob = path.read_bytes()
        except OSError as error:
            raise VaultError("Could not read the saved credential.") from error
        newline = blob.find(b"\n")
        if newline < 0:
            raise VaultError("The saved credential is damaged. Use Forget and connect again.")
        header = blob[:newline + 1]
        backend = self.record_backend(cloud)
        if not backend:
            raise VaultError("The saved credential is damaged. Use Forget and connect again.")
        body = blob[newline + 1:]
        if len(body) < 13:
            raise VaultError("The saved credential is damaged. Use Forget and connect again.")
        nonce, ciphertext = body[:12], body[12:]
        key = self._key(backend, create=False)
        try:
            plain = AESGCM(key).decrypt(nonce, ciphertext, header + cloud.encode())
            record = json.loads(plain.decode())
        except Exception as error:
            raise VaultError("Could not unlock the saved credential. Use Forget and connect again.") from error
        if not isinstance(record, dict) or not isinstance(record.get("token"), str):
            raise VaultError("The saved credential is damaged. Use Forget and connect again.")
        return {"token": record.get("token", ""), "account": record.get("account", "")}

    def save(self, cloud, token, account):
        if not self.valid_id(cloud):
            raise VaultError("Unknown credential id.")
        token = token.strip()
        if not token:
            raise VaultError("Enter a token first.")
        existing = self.has(cloud)
        if existing:
            self.load(cloud)  # never overwrite a record that cannot be decrypted
        backends = {self.record_backend(name) for name in self._all_records()}
        backends.discard("")
        if "wallet" in backends:
            backend = "wallet"
            if not self.wallet_available():
                raise VaultError("The system wallet is unavailable; saved credentials stay locked.")
        elif "file" in backends:
            backend = "file"
        else:
            backend = "wallet" if self.wallet_available() else "file"
        key = self._key(backend, create=not self._all_records())
        header = f"grove-vault v1 {backend}\n".encode()
        nonce = secrets.token_bytes(12)
        payload = json.dumps({"token": token, "account": account.strip()}).encode()
        ciphertext = AESGCM(key).encrypt(nonce, payload, header + cloud.encode())
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.data_dir, 0o700)
        target = self.record_path(cloud)
        import tempfile
        handle = tempfile.NamedTemporaryFile(mode="wb", delete=False, dir=self.data_dir, prefix=".tmp-")
        try:
            os.chmod(handle.name, 0o600)
            with handle:
                handle.write(header + nonce + ciphertext)
            os.replace(handle.name, target)
            os.chmod(target, 0o600)
        except Exception:
            try:
                os.unlink(handle.name)
            except OSError:
                pass
            raise

    def forget(self, cloud):
        if not self.valid_id(cloud):
            return
        try:
            self.record_path(cloud).unlink()
        except FileNotFoundError:
            return
        except OSError as error:
            raise VaultError("Could not remove the saved credential.") from error
