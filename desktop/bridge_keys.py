"""Cloud provider keys: the vault, session keys and model lookups."""
import re

from PySide6.QtCore import Property, QRunnable, QThreadPool, Signal, Slot

from desktop import agent as agentmod
from desktop.vault import VaultError


class ProviderKeys:
    catalogReady = Signal(int, "QVariantList", str)

    credentialsChanged = Signal(str, str)

    vaultTaskDone = Signal()

    vaultBusyChanged = Signal()

    def _change_pending(self, delta):
        self._vault_pending = max(0, self._vault_pending + delta)
        self.vaultBusyChanged.emit()

    def _run_vault_task(self, op, cloud, action):
        self._change_pending(1)

        bridge = self

        class Task(QRunnable):
            def run(self):
                result, error = None, ""
                try:
                    result = action()
                except VaultError as vault_error:
                    error = str(vault_error)
                except Exception:
                    error = "Credential operation failed."
                bridge._vault_inbox.append((op, cloud, result, error))
                bridge.vaultTaskDone.emit()

        QThreadPool.globalInstance().start(Task())

    def _handle_vault_task(self):
        while self._vault_inbox:
            op, cloud, result, error = self._vault_inbox.pop(0)
            self._change_pending(-1)
            if op in {"save", "restore"} and not error and result:
                self._connect_session(cloud, result.get("token", ""), result.get("account", ""))
            self.credentialsChanged.emit(cloud, error)

    def _restore_saved(self, cloud):
        def action():
            return self.vault.load(cloud)
        self._run_vault_task("restore", cloud, action)

    def _connect_session(self, cloud, token, account):
        self.setSessionKey(cloud, "")
        if cloud == "cloudflare":
            self._cf_account = account
        self.setSessionKey(cloud, token)

    @Property(bool, notify=vaultBusyChanged)
    def vaultBusy(self):
        return self._vault_pending > 0

    @Slot(result=bool)
    def vaultUsesFileBackend(self):
        if not self.vault:
            return False
        backends = {self.vault.record_backend(name) for name in self.vault.saved_clouds()}
        backends.discard("")
        if backends:
            return backends == {"file"}
        return not self.vault.wallet_available()

    @Slot(str, result=bool)
    def isSaved(self, cloud):
        return bool(self.vault) and self.vault.has(self._cloud_name(cloud))

    @Slot(str, str, str, bool)
    def connectProvider(self, cloud, token, account, remember):
        cloud = self._cloud_name(cloud)
        if not cloud:
            return
        token = token.strip()
        account = account.strip()
        if not token:
            self.credentialsChanged.emit(cloud, "Enter a session key first.")
            return
        if cloud == "cloudflare" and not re.fullmatch(r"[a-fA-F0-9]{32}", account):
            self.credentialsChanged.emit(cloud, "Enter the 32-digit hexadecimal Cloudflare Account ID and a token.")
            return
        if self._vault_pending:
            self.credentialsChanged.emit(cloud, "A credential operation is still running.")
            return
        remember = bool(remember) and bool(self.vault)
        if not remember:
            if self.vault and self.vault.has(cloud):
                self.credentialsChanged.emit(
                    cloud, "A saved credential exists on this device. Forget it before connecting for this session only.")
                return
            self._connect_session(cloud, token, account)
            self.credentialsChanged.emit(cloud, "")
            return

        def action():
            self.vault.save(cloud, token, account)
            return {"token": token, "account": account}

        self._run_vault_task("save", cloud, action)

    @Slot(str)
    def forgetProvider(self, cloud):
        cloud = self._cloud_name(cloud)
        if not cloud:
            return
        if self._vault_pending:
            self.credentialsChanged.emit(cloud, "A credential operation is still running.")
            return
        self.setSessionKey(cloud, "")
        if self.vault and self.vault.has(cloud):

            def action():
                self.vault.forget(cloud)
                return None

            self._run_vault_task("forget", cloud, action)
            return
        self.credentialsChanged.emit(cloud, "")

    @staticmethod
    def _cloud_name(value):
        value = str(value or "").strip().lower()
        return value if value in {"gemini", "openrouter", "cloudflare", "openai", "anthropic"} else ""

    @Slot(str, result=bool)
    def hasSessionKey(self, cloud):
        return self._cloud_name(cloud) in self._session_keys

    @Slot(str, str)
    def setSessionKey(self, cloud, value):
        cloud = self._cloud_name(cloud)
        if not cloud:
            return
        organizer = getattr(self, "_organizer", None)
        if organizer is not None and getattr(organizer, "_session_cloud", "") == cloud:
            organizer.stop()
        # the credential in-flight work relied on is gone: cancel BOTH the loop
        # and any pending discovery/review/call, emit exactly one failure and
        # never start an answer — even when both were active at once
        disconnect_failure = ""
        if self._mcp_flow is not None and (self._mcp_flow.turn or {}).get("provider", {}).get("cloud") == cloud:
            flow = self._mcp_flow
            self._mcp_flow = None
            flow.cancel()
            self.mcpActivityChanged.emit()
            disconnect_failure = "The provider connection changed during lookup."
        if self._agent is not None and self._agent.turn["provider"].get("cloud") == cloud:
            self._agent.stop()
            self._agent = None
            disconnect_failure = "The provider connection changed during lookup."
        if disconnect_failure:
            self._close_turn_invocation("", "Provider disconnected")
            self.failed.emit(disconnect_failure)
        value = value.strip()
        if value:
            self._session_keys[cloud] = value
            return
        self._session_keys.pop(cloud, None)
        if cloud == "cloudflare":
            self._cf_account = ""
        for call, call_cloud in list(self.lookups.items()):
            if call_cloud == cloud:
                call.stop()

    def _provider(self, provider):
        provider = dict(provider)
        provider.pop("token", None)
        provider.pop("account_id", None)
        cloud = self._cloud_name(provider.get("cloud"))
        if cloud:
            provider = {"api": provider.get("api"), "cloud": cloud, "port": provider.get("port", 0)}
            if cloud in self._session_keys:
                provider["token"] = self._session_keys[cloud]
            if cloud == "cloudflare" and self._cf_account:
                provider["account_id"] = self._cf_account
        return provider

    @Slot("QVariantMap", str, result=int)
    def lookup(self, provider, model):
        provider = self._provider(provider)
        call = agentmod.Call(self, {"provider": provider, "model": model}, models=True)
        self.lookups[call] = provider.get("cloud")
        key = next(self.lookup_ids)

        def done(error):
            if self.lookups.pop(call, False) is False:
                return  # Grove closed meanwhile
            models = call.events.popleft() if call.events and not error else []
            self.catalogReady.emit(key, models, error[:200])
            call.deleteLater()

        call.ended.connect(done)
        call.start()
        return key
