import json
import re

from PySide6.QtCore import QObject, QProcess, QTimer, Signal, Slot, Property

from desktop.memory import SCOPE_NODES
from desktop.staged import validate_plan, ready_batch, plan_finished, apply_replan, batch_size
from desktop.tools import Tool, ToolRegistry
from desktop.tutor import (preference_directives, preference_edit_match, preference_pin_rules,
                           preference_reset_match, preference_reset_tasks, preference_scopes,
                           requested_creates)

OPEN_PER_ROUND = 4
OPEN_PER_MESSAGE = 7
HISTORY_MESSAGES = 12
TIMEOUT_MS = 250_000
CALL_CAP = 30
# Only the approval handler can confirm a write. Models sometimes describe a
# proposal as already saved even when the validated operations are correct.
REVIEW_MESSAGE = "Review the proposed memory changes and choose Apply to save them."


_PIN_SCOPES = {node: scope for scope, node in SCOPE_NODES.items()}


def _without_pins(node):
    if not node:
        return node
    visible = dict(node)
    visible["children"] = [c for c in node.get("children", [])
                           if c["id"] != "pinned" and not c["id"].startswith("pin:")]
    return visible


def _canonical_change(change):
    # A model may address a preference by its opened node ID rather than its scope.
    if (isinstance(change, dict) and change.keys() == {"op", "id", "text"}
            and change["op"] == "edit" and isinstance(change["id"], str)
            and change["id"] in _PIN_SCOPES and isinstance(change["text"], str)
            and change["text"].strip()):
        return {"op": "pin", "scope": _PIN_SCOPES[change["id"]], "text": change["text"]}
    return change


def _preserve_pin(change, opened):
    """Small models may supply just the addition even when asked for a full pin."""
    if not isinstance(change, dict) or change.get("op") != "pin":
        return change
    scope, text = change.get("scope"), change.get("text")
    if not isinstance(scope, str) or not isinstance(text, str):
        return change  # prepare reports malformed operations
    before = opened.get(SCOPE_NODES.get(scope), {}).get("text", "")
    text = text.strip()
    if not before or before in text:
        return change
    # A full replacement may continue the last sentence with "and ...".
    if text.startswith(before.removesuffix(".") + " and "):
        return change
    return {**change, "text": before + "\n" + text}


class Organizer(QObject):
    """Conversational memory editor session. Python-owned, in-process only, never auto-applies."""

    changed = Signal()
    progressChanged = Signal()

    def __init__(self, bridge, memory, worker_path, staged=True, ops_filter=None, exclude_pins=False, intent=None):
        super().__init__(bridge)
        self._bridge = bridge
        self._memory = memory
        self._worker = worker_path
        self._staged_mode = staged
        self._ops_filter = ops_filter
        self._exclude_pins = exclude_pins or (intent is not None and not intent.scopes)
        self._intent = intent
        self._tasks = []
        self._staged_ops = []
        self._staged_review = []
        self._current = []
        self._original = ""
        self._record_request = ""
        self._pin_changes = []
        self._retry_pending = False
        self._corrections = []
        self._handoff = None
        self._last_result = None
        self._replan_used = False
        self._task_retried = False
        self._call_count = 0
        self._explicit_replans = 0
        self._reads_exhausted = False
        self._correction_active = False
        self._paused = False
        self._agent_phase = "plan"
        self._process = None
        self._generation = 0
        self._messages = []
        self._opened = {}
        self._open_calls = 0
        self._final_only = False
        self._busy = False
        self._error = ""
        self._pending_ops = None
        self._pending_opened = []
        self._pending_head = ""
        self._pending_review = []
        self._session_key = ""
        self._session_cloud = ""
        self._session_label = ""
        self._send_head = ""
        self._validation = None
        self._corrected = False
        self._format_retried = False
        self._live_thinking = ""
        self._invocations = []
        self._phase = ""
        self._send_think = None
        self._send_native_tools = False
        self._native_fallback = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    def _snapshot(self):
        trace = []
        for node in self._opened.values():
            trace.append(node["title"])
        return {
            "messages": list(self._messages),
            "busy": self._busy,
            "proposal": list(self._pending_review),
            "error": self._error,
            "trace": trace,
            "sessionLabel": self._session_label,
            "revising": bool(self._validation) and self._busy,
            "validationError": (self._validation or {}).get("error", ""),
            "finalOnly": self._final_only,
            "tasks": [{k: t[k] for k in ("id", "title", "depends", "status")} for t in self._tasks],
            "current": list(self._current),
            "paused": self._paused,
            "handoff": self._handoff,
            "stagedCount": len(self._staged_ops),
            "lastResultText": self._result_text(),
            "retryable": self.can_resume(),
        }

    @Property("QVariantMap", notify=changed)
    def state(self):
        return self._snapshot()

    @Property(str, notify=progressChanged)
    def liveThinking(self):
        return self._live_thinking

    @Property("QVariantList", notify=progressChanged)
    def invocations(self):
        return [dict(entry) for entry in self._invocations]

    @Property(str, notify=progressChanged)
    def phase(self):
        return self._phase

    def _progress(self):
        self.progressChanged.emit()

    def _emit(self):
        self.changed.emit()

    def _append(self, role, text, trace=None, thinking=""):
        entry = {"role": role, "text": text, "trace": list(trace or [])}
        if thinking:
            # provider-supplied thinking is kept in memory only; it is never
            # sent back (history below whitelists role/text), logged or persisted
            entry["thinking"] = thinking[:65536]
        self._messages.append(entry)
        return entry

    def _key_for(self, provider, model):
        injected = self._bridge._provider(dict(provider))
        return json.dumps([
            injected.get("api"), injected.get("port"), injected.get("cloud"),
            injected.get("account_id", ""), model,
        ]), injected

    @Slot()
    def reviewStudySkills(self):
        """Preview only missing starter skills through the ordinary Apply/Discard flow."""
        if self._busy or self._messages or not self._memory or self._ops_filter:
            return
        from desktop.skills import STUDY_SKILLS
        head = self._memory.head()
        folder = self._memory.inspect_node("skills")
        if not folder:
            self._error = "The Skills folder is unavailable."
            self._emit()
            return
        existing = {child["title"].casefold() for child in folder["children"]}
        changes = [
            {"op": "create", "parent": "skills", "kind": "skill", "id": f"new{number}",
             "title": title, "text": text}
            for number, (title, text) in enumerate(STUDY_SKILLS.items(), 1)
            if title.casefold() not in existing
        ]
        self._error = ""
        if not changes:
            self._append("status", "The Skills folder already contains all three study skill titles.")
        else:
            preview = self._memory.prepare(changes, ["skills"], head)
            if preview.get("error"):
                self._error = preview["error"]
            else:
                self._pending_ops = changes
                self._pending_opened = ["skills"]
                self._pending_head = head
                self._pending_review = preview["review"]
                self._append("status", "Apply to make these skills available in chats with course memory enabled.")
        self._emit()

    @Slot("QVariantMap", str, str)
    @Slot("QVariantMap", str, str, "QVariant")
    @Slot("QVariantMap", str, str, "QVariant", bool)
    def send(self, provider, model, request, think=None, native_tools=False):
        provider = dict(provider)
        request = str(request).strip()
        if self._busy or not request:
            return
        self._retry_pending = False
        key, injected = self._key_for(provider, model)
        if injected.get("cloud") and not injected.get("token"):
            self._error = "Connect the cloud provider before using the memory chat."
            self._emit()
            return
        if self._session_key and self._session_key != key:
            self._error = "This memory chat belongs to a different model. Start a new session to use another one."
            self._emit()
            return
        if not self._session_key:
            self._session_key = key
            self._session_cloud = injected.get("cloud") or ""
            self._session_label = (injected.get("cloud") or provider.get("name") or "local") + " · " + model
        self._error = ""
        self._append("user", request)
        self._record_request = ""
        self._pin_changes = []
        if self._staged_mode and self._paused and self._original:
            # typed correction: resume the paused request. Memory moving under a
            # paused plan makes the staged work unverifiable — reject as stale.
            if self._memory and self._memory.head() != self._send_head:
                self._error = ("Memory changed while the plan was paused. Nothing was saved; "
                               "start the request again.")
                self._paused = False
                self._clear_staged()
                self._emit()
                return
            # corrections take precedence: force a replanning round while
            # retaining the original request and unaffected completed work
            self._corrections.append(request)
            self._paused = False
            self._correction_active = True
            self._agent_phase = "plan"
            self._task_retried = False
            self._replan_used = False
            self._call_count = 0
            self._explicit_replans = 0
        else:
            self._opened = {}
            self._open_calls = 0
            self._final_only = False
            # a fresh request supersedes any completed but unapplied proposal:
            # it can never be accidentally applied afterwards
            self._pending_ops = None
            self._pending_opened = []
            self._pending_head = ""
            self._pending_review = []
            if self._staged_mode:
                self._tasks = []
                self._staged_ops = []
                self._staged_review = []
                self._current = []
                self._original = request
                self._corrections = []
                self._handoff = None
                self._last_result = None
                self._replan_used = False
                self._task_retried = False
                self._call_count = 0
                self._explicit_replans = 0
                self._reads_exhausted = False
                self._correction_active = False
                self._paused = False
                self._agent_phase = "plan"
        self._validation = None
        self._corrected = False
        self._format_retried = False
        self._live_thinking = ""
        self._invocations = []
        self._phase = ""
        self._send_think = think if isinstance(think, (bool, str)) else None
        self._send_native_tools = bool(native_tools)
        self._send_head = self._memory.head() if self._memory else ""
        self._progress()
        self._dispatch(provider, model)

    def _adding_preference(self, scope=None):
        if self._intent and self._intent.pin_actions and not self._corrections:
            actions = dict(self._intent.pin_actions)
            if scope is None:
                return all(action == "add" for action in actions.values())
            return actions.get(scope) == "add"
        request = "\n".join([self._original, *self._corrections])
        if preference_reset_match(request, scope=scope):
            return False
        directives = preference_directives(request)
        if preference_edit_match(directives, scope=scope) or re.search(
                r"\b(?:change|replace|edit|remove|delete|forget|instead|no longer)\b"
                r"|\bclear\s+(?:my|the|all|preferences?|pins?)\b", directives, re.I):
            return False
        if self._intent and scope in self._intent.scopes:
            return True
        return bool(re.search(r"\b(?:remember|add|save|store|record|prefers?)\b", request, re.I))

    def _preference_scopes(self):
        from desktop.tutor import _response_preference_request
        if self._record_request or self._corrections:
            return ()
        if self._intent:
            return self._intent.scopes
        return preference_scopes(self._original) if _response_preference_request(self._original) else ()

    def _preference_resets(self, scopes):
        if self._intent and self._intent.pin_actions and not self._corrections:
            resets = {"clear": "Clear", "reset": "Replace"}
            return {scope: resets[action] for scope, action in self._intent.pin_actions
                    if scope in scopes and action in resets}
        return preference_reset_tasks(self._original, scopes)

    def _prepare_preferences(self):
        """Open explicit targets and stage complete, independent rules without a model rewrite."""
        if not self._staged_mode or self._exclude_pins or self._ops_filter:
            return False
        scopes = self._preference_scopes()
        targets = [SCOPE_NODES[scope] for scope in scopes]
        if not targets:
            return False
        registry = self._registry()
        for ids in (["pinned"], targets):
            ok, result = registry.call("open", {"ids": ids}, "organizer.plan")
            if not ok or "error" in result:
                return False

        resets = self._preference_resets(scopes)
        parsed = preference_pin_rules(self._original, scopes, resets)
        if parsed and self._intent and self._intent.pin_actions:
            # Only use the direct path if the extracted text agrees with
            # every requested operation. Otherwise let the planner propose it.
            if any(action == "replace" or bool(parsed[0][scope]) == (action == "clear")
                   for scope, action in self._intent.pin_actions):
                parsed = None
        if parsed is None:
            # The request still needs interpretation, but the classifier has
            # already identified every destination. Only the text is missing.
            if self._intent and self._intent.records != "write":
                tasks = [{"id": f"T{i}", "title": "Update " + target, "depends": []}
                         for i, target in enumerate(targets, 1)]
                ok, result = registry.call("plan", {"tasks": tasks}, "organizer.plan")
                if ok and "error" not in result:
                    for task, scope in zip(self._tasks, scopes):
                        task["scope"] = scope
            return False
        rules, self._record_request = parsed
        # A model may count a preference itself as a record write. When
        # every clause is already bound to a pin, there is no record left
        # to plan. A separate record still needs its own write intent.
        if self._intent and self._record_request and self._intent.records != "write":
            self._record_request = ""
            return False
        # Only the learner's own rule goes into the preview. Rewriting these
        # across multiple calls can reverse the meaning or mix the scopes.
        for scope in scopes:
            before = self._opened[SCOPE_NODES[scope]]["text"]
            text = rules[scope].strip()
            if text and scope not in resets and before and self._adding_preference(scope):
                if text in before.splitlines():
                    continue
                text = before + "\n" + text
            if text == before:
                continue
            self._pin_changes.append({"op": "pin", "scope": scope, "text": text})
        if self._record_request:
            # The planner owns the other records and their dependencies. Bind
            # these pins once, after its last replan, in the same atomic preview.
            return False
        self._review_preferences()
        return True

    def _review_preferences(self):
        changes = self._staged_ops + self._pin_changes
        if not changes:
            self._error = "The requested preferences are already set."
            return
        preview = self._memory.prepare(changes, list(self._opened), self._send_head)
        if "error" in preview:
            self._error = preview["error"]
            return
        for change in self._pin_changes:
            scope = change["scope"]
            self._tasks.append({
                "id": f"T{len(self._tasks) + 1}", "title": "Update " + SCOPE_NODES[scope],
                "depends": [], "status": "done", "changes": [change],
            })
        self._staged_ops = changes
        self._staged_review = preview["review"]
        self._offer_review()

    def _pin_batch(self):
        if self._corrections or self._staged_phase() != "execute":
            return ()
        return tuple(task["scope"] for task in self._tasks if task["id"] in self._current and "scope" in task)

    def _planner_nodes(self):
        pins = self._pin_batch()
        if pins:
            return [self._opened[SCOPE_NODES[scope]] for scope in pins]
        if self._record_request:
            return [_without_pins(node) for node in self._opened.values()
                    if node["id"] != "pinned" and node["id"] not in _PIN_SCOPES]
        return self._opened.values()

    def _record_hint(self):
        kinds = requested_creates(self._record_request)
        if self._staged_phase() == "plan":
            count = f"Plan exactly {len(kinds)} task(s) for {', '.join(kinds)}." if kinds else "Plan one task per record."
            return (count + ' Each create includes its parent and full text. Default parent is "root". '
                    'T1 always has "depends": [].')
        current = {task["id"]: task["title"] for task in self._tasks if task["id"] in self._current}
        hint = (f"Submit exactly {len(current)} change(s) for these tasks only: "
                f"{json.dumps(current, ensure_ascii=False)}.")
        if len(kinds) == 2 and len(current) == 1:
            if self._staged_ops:
                parent = self._staged_ops[0]["id"]
                hint += f' The folder is staged. Create only the {kinds[1]} with parent "{parent}".'
            else:
                hint += f' Create just the folder with empty text now. The {kinds[1]} is a later task.'
        return hint

    def _preference_hint(self, scopes, resets):
        """Keep the scope of a reset visible beside the request on each model call."""
        if not scopes:
            return ""
        if self._staged_phase() == "plan":
            if self._tasks:
                return "Revise only the tasks list. Keep completed tasks unchanged."
            # A complete-looking JSON plan encourages the model to copy only
            # the pin tasks, dropping independent writes such as a new folder.
            changes = {SCOPE_NODES[scope]: resets.get(scope, "Update") for scope in scopes}
            return ("Plan one write per preference target: " + json.dumps(changes) + ". "
                    "Each pin task includes its new text. Include all other requested writes as separate tasks. "
                    "Each create includes its parent link. Each task has only id, title and depends.")
        current = [task for task in self._tasks if task["id"] in self._current]
        staged = {op["scope"] for op in self._staged_ops if op["op"] == "pin"}
        if staged.issuperset(scopes):
            return ('All requested pins are already staged. Propose only the current tasks: '
                    + json.dumps([task["title"] for task in current]) + '. Use parent "root" for a top-level record or '
                    'the requested folder ID for a nested record. Pins cannot be parents.')
        remaining = {SCOPE_NODES[scope]: resets.get(scope, "Update") for scope in scopes if scope not in staged}
        return ("Remaining preference targets: " + json.dumps(remaining)
                + ". For Update, return the full text including unrelated rules on the same pin. "
                "For Replace, write only the new rules. Use empty text for Clear. Keep independent records separate.")

    def _dispatch(self, provider, model, repeated=None, format_error=None):
        # the previous call ended when its reply was handled; close it before
        # opening the next so no intermediate entry stays forever running
        self._close_invocation(self._result_text() or "Done")
        if self._memory and "root" not in self._opened:
            root = self._memory.inspect_node("root")
            if root:
                self._opened["root"] = _without_pins(root) if self._exclude_pins else root
                if self._intent and not self._intent.scopes and requested_creates(self._original):
                    self._record_request = self._original
                elif self._prepare_preferences():
                    self._emit()
                    self._progress()
                    return
        if self._staged_mode:
            role = "Plan" if self._staged_phase() == "plan" else "Execute"
        else:
            role = "Final" if self._final_only else "Browse"
        count = sum(1 for entry in self._invocations if entry["label"].startswith(role)) + 1
        self._invocations.append({"label": role + " " + str(count), "running": True,
                                  "thinking": "", "summary": "Waiting for the model…", "error": ""})
        self._progress()
        key, injected = self._key_for(provider, model)
        if key != self._session_key or (injected.get("cloud") and not injected.get("token")):
            self._busy = False
            self._error = ("This memory chat no longer matches the connected model. "
                           "Start a new session to continue.")
            self._emit()
            return
        available = sorted({child["id"]
                            for node in self._planner_nodes()
                            for child in node["children"]
                            if child["id"] not in self._opened})
        read_available = (bool(available) and self._open_calls < OPEN_PER_MESSAGE
                          and not (self._staged_mode and self._reads_exhausted))
        if self._staged_mode:
            phase = self._staged_phase()
            pin_batch = self._pin_batch()
            scopes = () if self._exclude_pins or self._ops_filter else pin_batch or self._preference_scopes()
            resets = self._preference_resets(scopes)
            # A model can paraphrase the old rule even when told to remove it.
            # Start full replacements blank on the wire only. Review and
            # validation still use the original record and its revision.
            opened = [dict(node, text="") if _PIN_SCOPES.get(node["id"]) in resets else node
                      for node in self._planner_nodes()]
            context = {
                "original": self._record_request or self._original,
                "opened": opened,
                "tools": self._registry().describe("organizer." + phase),
            }
            if self._corrections:
                context["corrections"] = list(self._corrections)
            if scopes or self._record_request or self._exclude_pins:
                context["pinScopes"] = list(scopes)
            if pin_batch:
                context["pinOnly"] = True
            if self._tasks:
                context["tasks"] = [{k: t[k] for k in ("id", "title", "depends", "status")}
                                    for t in self._tasks]
                context["current"] = list(self._current)
                # Dependent tasks can reference temporary new1-style IDs.
                context["staged"] = {t["id"]: list(t["changes"])
                                     for t in self._tasks if t.get("changes")}
            if self._handoff:
                context["handoff"] = self._handoff
            if self._last_result:
                context["lastResult"] = self._last_result
            if read_available:
                context["availableToOpen"] = available
            if format_error:
                context["formatError"] = format_error
            if self._validation:
                context["validation"] = self._validation
        else:
            self._final_only = (self._final_only or bool(repeated) or not available
                                or self._open_calls >= OPEN_PER_MESSAGE)
            context = {
                "opened": list(self._opened.values()),
                "pending": self._pending_review or None,
            }
            if not self._final_only:
                context["availableToOpen"] = available
            if repeated:
                context["alreadyOpen"] = repeated
            if format_error:
                context["formatError"] = format_error
            if self._validation:
                context["validation"] = self._validation
        history = self._messages[-HISTORY_MESSAGES:]
        messages = []
        for entry in history:
            if entry["role"] in ("user", "assistant"):
                messages.append({"role": entry["role"], "content": entry["text"]})
            elif entry["role"] == "status":
                messages.append({"role": "user", "content": "[status] " + entry["text"]})
        while messages and messages[-1]["role"] != "user":
            messages.pop()
        if not messages:
            return
        if self._staged_mode:
            mode = "agentplan" if self._staged_phase() == "plan" else "agentexecute"
            if self._record_request:
                messages[-1]["content"] = self._record_request
            hint = self._record_hint() if self._record_request else self._preference_hint(scopes, resets)
            if hint:
                messages[-1]["content"] += f"\n\n[Grove: {hint}]"
        else:
            mode = "organizerfinal" if self._final_only else "organizer"
        turn = {
            "provider": injected,
            "model": model,
            "mode": mode,
            "context": json.dumps(context, ensure_ascii=False),
            "messages": messages,
        }
        if self._staged_mode and read_available:
            turn["read"] = True
        if self._send_native_tools and not self._native_fallback:
            turn["native_tools"] = True
        if self._send_think is not None:
            turn["think"] = self._send_think
        self._generation += 1
        generation = self._generation
        self._call_count += 1
        process = QProcess(self)
        self._process = process
        self._busy = True
        self._phase = "format" if format_error else "waiting"
        events = []
        self._emit()
        self._progress()

        def drain():
            if generation != self._generation or process is not self._process:
                return
            while process.canReadLine():
                line = bytes(process.readLine()).decode("utf-8", errors="replace")
                try:
                    event = json.loads(line)
                except ValueError:
                    events.append({"invalid": True})
                    continue
                if not isinstance(event, dict):
                    events.append({"invalid": True})
                    continue
                events.append(event)
                thinking = event.get("thinking", "")
                if isinstance(thinking, str) and thinking:
                    room = 65536 - len(self._live_thinking)
                    if room > 0:
                        self._live_thinking += thinking[:room]
                    current = self._invocations[-1] if self._invocations else None
                    if current is not None and current.get("running"):
                        room = 65536 - len(current["thinking"])
                        if room > 0:
                            current["thinking"] += thinking[:room]
                    self._progress()
                if event.get("text") or (isinstance(thinking, str) and thinking):
                    self._phase = "receiving"
                self._progress()

        def done():
            drain()
            if generation != self._generation or process is not self._process:
                process.deleteLater()
                return
            self._process = None
            self._timer.stop()
            self._busy = False
            self._handle_reply(process, provider, model, events)
            self._emit()
            self._progress()
            process.deleteLater()

        process.finished.connect(done)
        process.errorOccurred.connect(lambda error: done() if error == QProcess.FailedToStart else None)
        process.readyReadStandardOutput.connect(drain)
        self._timer.start(TIMEOUT_MS)
        process.start(str(self._worker), [])
        process.write(json.dumps(turn, ensure_ascii=False).encode("utf-8"))
        process.closeWriteChannel()

    def _on_timeout(self):
        process = self._process
        self._generation += 1
        self._process = None
        if process and process.state() != QProcess.NotRunning:
            process.kill()
        if self._busy:
            self._busy = False
            self._fail("The memory chat timed out waiting for the model. "
                       "Nothing was saved; try again or use a smaller request.")
            self._emit()
            self._progress()

    def _result_text(self):
        if not self._last_result:
            return ""
        parts = []
        if "opened" in self._last_result:
            parts.append("Opened: " + ", ".join(self._last_result["opened"]))
        if "tasks" in self._last_result:
            parts.append("Plan accepted with %d task(s)" % self._last_result["tasks"])
        if "staged" in self._last_result:
            parts.append("%d change(s) staged and validated" % self._last_result["staged"])
        if "replanning" in self._last_result:
            parts.append("Replanning")
        return "; ".join(parts)

    def _trace_titles(self):
        return [node["title"] for node in self._opened.values()]

    def _close_invocation(self, summary="", error=""):
        if not self._invocations:
            return
        current = self._invocations[-1]
        if not current.get("running"):
            return
        current["running"] = False
        if error:
            current["error"] = error
            current["summary"] = summary or "Failed"
        elif summary:
            current["summary"] = summary
        self._progress()

    def _complete(self, text):
        self._close_invocation(self._result_text() or "Done")
        entry = self._append("assistant", text, self._trace_titles(), thinking=self._live_thinking)
        entry["invocations"] = [dict(item) for item in self._invocations]
        self._live_thinking = ""
        self._phase = ""

    def _sanitize_stderr(self, stderr, cloud):
        from desktop.provider_errors import append_detail, status_detail
        low = stderr.lower()
        status, detail = status_detail(stderr)
        if status and cloud:
            message = append_detail("The cloud provider returned HTTP " + status + ".", detail)
            return message + " Check the model, session key and quota, then try again."
        if status:
            message = append_detail("The provider returned HTTP " + status + ".", "")
            return message + " Check the model and server, then try again."
        if "connection refused" in low or "failed to connect" in low:
            return "Could not reach the provider. Check that the server is running, then try again."
        if "timed out" in low or "timeout" in low:
            return "The provider did not respond in time. Try again."
        if "unsupported thinking" in low:
            return "The model does not support the selected thinking option. Refresh the model settings."
        if "not found" in low or "unavailable" in low or "unlisted" in low or "no longer listed" in low or "no supported" in low:
            return "The selected model is unavailable or unlisted. Refresh the model settings."
        if "closed the stream" in low or "stream failed" in low:
            return "The reply stream was interrupted. Try again."
        if cloud:
            return "The cloud provider request failed. Check the connection and session key, then try again."
        return "The provider request failed. Check that the server is running and the model is available."

    def _fallback_native(self, provider, model, summary="Native calling failed; using JSON actions"):
        """Switch this organizer session to prompt-JSON after a native transport
        or empty-call failure, preserving the Python-owned tasks and reads."""
        if not self._send_native_tools or self._native_fallback:
            return False
        self._native_fallback = True
        self._close_invocation(summary)
        self._dispatch(provider, model)
        return True

    def _fail(self, message):
        self._close_invocation("Failed", message)
        self._retry_pending = self._staged_mode and bool(self._original)
        self._error = message
        self._phase = ""

    def can_resume(self):
        """True when failed staged work can be manually continued without
        reinterpreting memory: same head, no completed proposal and no pause."""
        return bool(self._retry_pending and not self._busy and not self._paused and self._pending_ops is None
                    and self._memory is not None and self._memory.head() == self._send_head)

    @Slot("QVariantMap", str, "QVariant", result=bool)
    def resume(self, provider, model, think=None):
        """Manually continue the same staged session after a transport failure.
        No model output is invented: the next call receives the truthful tasks,
        staged operations and opened records already owned by Python."""
        provider = dict(provider)
        if not self.can_resume():
            if self._retry_pending and self._memory and self._memory.head() != self._send_head:
                self._clear_staged()
                self._error = "Memory changed since the failed request. Start the request again."
                self._emit()
            return False
        key, injected = self._key_for(provider, model)
        if key != self._session_key:
            self._error = "This memory chat belongs to a different model. Start a new session to use another one."
            self._emit()
            return False
        if injected.get("cloud") and not injected.get("token"):
            self._error = "Connect the cloud provider before continuing the memory chat."
            self._emit()
            return False
        self._retry_pending = False
        self._error = ""
        self._live_thinking = ""
        self._phase = ""
        self._send_think = think if isinstance(think, (bool, str)) else None
        self._progress()
        self._emit()
        self._dispatch(provider, model)
        return True

    # ---- staged harness ----

    def _staged_phase(self):
        return getattr(self, "_agent_phase", "plan")

    def _registry(self):
        """Central tool dispatch for the staged organizer. Actions are validated
        against schemas with role/phase/availability enforcement; nothing here
        commits — propose only ever stages through memory.prepare."""

        def open_available(context=None):
            if not self._memory or self._open_calls >= OPEN_PER_MESSAGE or self._reads_exhausted:
                return False
            visible = {child["id"] for node in self._planner_nodes() for child in node["children"]}
            return bool(visible - set(self._opened))

        def do_open(args, context=None):
            ids = args["ids"]
            visible = set()
            for node in self._planner_nodes():
                for child in node["children"]:
                    visible.add(child["id"])
            fresh = []
            for node_id in dict.fromkeys(ids):
                if node_id in self._opened:
                    continue
                if node_id not in visible:
                    return {"error": "A requested id is not visible."}
                fresh.append(node_id)
            if not fresh:
                # repeated reads end browsing for this request: the read schema
                # disappears on later dispatches instead of looping forever
                self._reads_exhausted = True
                return {"error": "Those records are already open. Browsing is finished; act on the opened records."}
            self._open_calls += 1
            titles = []
            for node_id in fresh[:OPEN_PER_ROUND]:
                node = self._memory.inspect_node(node_id)
                if node is None:
                    return {"error": "A requested id is not visible."}
                self._opened[node_id] = _without_pins(node) if self._exclude_pins else node
                titles.append(node["title"])
            return {"opened": titles}

        def do_plan(args, context=None):
            kinds = requested_creates(self._record_request)
            if kinds and len(args["tasks"]) != len(kinds):
                return {"error": self._record_hint()}
            if self._tasks:
                merged, error = apply_replan(self._tasks, args["tasks"],
                                             correction=self._correction_active)
                if error:
                    return {"error": error}
                self._tasks = merged
                self._restage_retained()
            else:
                tasks, error = validate_plan(args["tasks"])
                if error:
                    return {"error": error}
                self._tasks = tasks
            self._agent_phase = "execute"
            self._correction_active = False
            self._current = ready_batch(self._tasks, batch_size())
            return {"tasks": len(self._tasks)}

        def do_propose(args, context=None):
            return self._stage(args["message"], args["changes"])

        def do_replan(args, context=None):
            self._explicit_replans += 1
            self._agent_phase = "plan"
            return {"replanning": True}

        def do_say(args, context=None):
            return {"message": args["message"]}

        schema_open = {"type": "object", "required": ["ids"], "properties": {
            "ids": {"type": "array", "minItems": 1, "maxItems": OPEN_PER_ROUND,
                    "items": {"type": "string", "maxLength": 120}}}}
        schema_plan = {"type": "object", "required": ["tasks"], "properties": {
            "tasks": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "object"}}}}
        count = len(self._current)
        schema_propose = {"type": "object", "required": ["message", "changes"], "properties": {
            "message": {"type": "string", "maxLength": 400},
            "changes": {"type": "array", "minItems": count, "maxItems": count, "items": {"type": "object"}}}}
        schema_replan = {"type": "object", "required": ["reason"], "properties": {
            "reason": {"type": "string", "minLength": 1, "maxLength": 400}}}
        schema_say = {"type": "object", "required": ["message"], "properties": {
            "message": {"type": "string", "minLength": 1, "maxLength": 4000}}}
        open_description = ("Read 1-4 missing records from availableToOpen. "
                            "For missing preferences open pinned if needed, then the relevant pin IDs. "
                            "Read skills only for reusable procedures.")
        propose_description = (f"Stage one change each for {', '.join(self._current)} only. "
                               "Leave later tasks for the next call. For preferences use op pin "
                               "with scope all, normal, teach or guide and full replacement text.")
        plan_description = ("Plan one task per write. Recording a response rule and all its steps "
                            "is one task per pin. Only the learner can save by choosing Apply.")
        scopes = ", ".join(_PIN_SCOPES[node] for node in self._opened if node in _PIN_SCOPES)
        pin_batch = self._pin_batch()
        if pin_batch:
            propose_description = ("Propose one pin change per target in order: " + ", ".join(pin_batch)
                                   + ". Use op pin, scope and the full replacement text.")
        elif self._record_request:
            plan_description = "Plan one task per record. Creating a record includes its parent link."
            open_description = "Read missing records only from availableToOpen."
            propose_description = (f"Stage one change each for {', '.join(self._current)} only. "
                                   'Use parent "root" for top-level records or the requested folder ID.')
        elif scopes:
            open_description = f"Read missing records only from availableToOpen. These pin scopes are already open: {scopes}."
            propose_description += f" Already open for op pin: {scopes}."
            requested = self._preference_scopes()
            if len(requested) > 1:
                pins = ", ".join(SCOPE_NODES[scope] for scope in requested)
                plan_description += f" Use one tasks array with a separate task for each requested pin: {pins}."
                propose_description += " Keep shared preferences in all and only the mode-specific text in its own pin."
            elif scopes == "all":
                plan_description += " One pin:all task covers the shared preference for Normal, Teach and Guide."
            if self._adding_preference():
                propose_description += " Keep the opened text first. Add a short instruction in the tutor's voice."
            else:
                propose_description += (" For a full reset, omit old text only from that pin."
                                        " Preserve unrelated preferences on other pins.")
        always = lambda context=None: True
        current_ready = lambda context=None: bool(self._current)
        return ToolRegistry([
            Tool(name="open", description=open_description,
                 input_schema=schema_open, roles=frozenset({"organizer.plan", "organizer.execute"}),
                 effect="read", approval=False, retryable=False, result_type="json",
                 available=open_available, execute=do_open),
            Tool(name="plan", description=plan_description,
                 input_schema=schema_plan, roles=frozenset({"organizer.plan"}),
                 effect="read", approval=False, retryable=False, result_type="json",
                 available=always, execute=do_plan),
            Tool(name="propose", description=propose_description,
                 input_schema=schema_propose, roles=frozenset({"organizer.execute"}),
                 effect="stage", approval=False, retryable=False, result_type="json",
                 available=current_ready, execute=do_propose),
            Tool(name="replan", description="Abandon the current plan and plan again.",
                 input_schema=schema_replan, roles=frozenset({"organizer.execute"}),
                 effect="read", approval=False, retryable=False, result_type="json",
                 available=lambda context=None: not pin_batch, execute=do_replan),
            Tool(name="say", description="Reply or ask one focused question.",
                 input_schema=schema_say, roles=frozenset({"organizer.plan", "organizer.execute"}),
                 effect="read", approval=False, retryable=False, result_type="json",
                 available=always, execute=do_say),
            # UI-only commit path: never listed for or dispatchable by the model;
            # approve() invokes it through the explicit approved=True channel
            Tool(name="apply", description="Commit the approved staged batch as one revision.",
                 input_schema={"type": "object", "properties": {}},
                 roles=frozenset({"ui"}),
                 effect="write", approval=True, retryable=False, result_type="json",
                 available=lambda context=None: bool(self._pending_ops) and self._memory is not None,
                 execute=lambda args, context=None: self._apply_pending()),
        ])

    def _restage_retained(self):
        """Rebuild staged ops from retained done tasks after a replan and revalidate
        them as one cumulative preview; if validation no longer holds, conservatively
        invalidate all retained work rather than carry unverifiable operations."""
        retained = []
        for task in self._tasks:
            if task["status"] == "done" and task["changes"]:
                retained.extend(task["changes"])
        if not retained:
            self._staged_ops = []
            self._staged_review = []
            return
        prepared = self._memory.prepare(retained, list(self._opened.keys()), self._send_head) if self._memory else {"error": "no memory"}
        if "error" in prepared:
            for task in self._tasks:
                if task["status"] == "done":
                    task["status"] = "pending"
                    task["changes"] = None
            self._staged_ops = []
            self._staged_review = []
            return
        self._staged_ops = retained
        self._staged_review = prepared["review"]

    def _proposal_size_error(self, changes):
        expected = len(self._current)
        if not isinstance(changes, list) or len(changes) == expected:
            return ""
        error = (f"You submitted {len(changes)} changes for {expected} current task(s). "
                 f"Submit one change each for {', '.join(self._current)} only, in order. "
                 "Leave later tasks for the next call.")
        if len(changes) > expected and len(self._tasks) <= expected:
            error += " If a folder and note share one task, invoke replan and split them into separate dependent tasks."
        return error

    def _stage(self, message, changes):
        """Validate exactly one change per current task against cumulative staged work."""
        size_error = self._proposal_size_error(changes)
        if size_error:
            return {"error": size_error}
        if not self._memory:
            return {"error": "Pinned memory is not available."}
        changes = [_canonical_change(change) for change in changes]
        pin_batch = self._pin_batch()
        if pin_batch:
            for scope, change in zip(pin_batch, changes):
                if not isinstance(change, dict) or change.get("op") != "pin" or change.get("scope") != scope:
                    return {"error": "Propose only the requested pins in order: " + ", ".join(pin_batch)}
        requested = self._preference_scopes()
        resets = self._preference_resets(requested)
        # A reset in one mode can accompany an addition to another. Normalize
        # each pin before validation so review and Apply see the same text.
        for index, change in enumerate(changes):
            if (isinstance(change, dict) and change.get("op") == "pin"
                    and self._adding_preference(change.get("scope"))):
                changes[index] = _preserve_pin(change, self._opened)
        if self._ops_filter is not None:
            rejection = self._ops_filter(changes)
            if rejection:
                return {"error": rejection}
        # The write target identifies a duplicate even when the model
        # paraphrases the rule. Check both staged and same-batch changes.
        pin_tasks = {t["changes"][0]["scope"]: t["id"] for t in self._tasks
                     if t["changes"] and t["changes"][0]["op"] == "pin"}
        for tid, change in zip(self._current, changes):
            if not isinstance(change, dict) or change.get("op") != "pin":
                if self._intent and self._intent.records != "write":
                    return {"error": "Only the requested response preferences may be changed."}
                continue
            if self._intent and not self._intent.scopes:
                return {"error": "Only the requested course records may be changed."}
            if self._record_request:
                return {"error": "The preference is already handled. Propose the requested course records only."}
            scope = change.get("scope")
            if not isinstance(scope, str) or scope not in SCOPE_NODES:
                return {"error": "Use a valid pin scope: all, normal, teach or guide."}
            if requested and scope not in requested:
                return {"replanRequired": True,
                        "error": f"{tid} targets an unrequested mode. Limit preference writes to "
                                 + ", ".join(requested) + ". Keep independent records."}
            if isinstance(change.get("text"), str):
                text = change["text"].strip()
                if text and resets.get(scope) == "Clear":
                    return {"error": f"Use empty text to clear pin:{scope}."}
                if not text and resets.get(scope) != "Clear":
                    request = "\n".join([self._original, *self._corrections])
                    if (resets.get(scope) == "Replace" or self._intent and self._intent.pin_actions
                            or not preference_reset_match(request, scope=scope)):
                        return {"error": f"A replacement or reset for pin:{scope} needs a rule. "
                                         "Use empty text only for an explicit clear."}
                before = self._opened.get(SCOPE_NODES[scope], {}).get("text", "")
                if requested and any(mode != scope for mode in preference_scopes(text.removeprefix(before))):
                    return {"error": f"Write only the instruction for pin:{scope}. Omit rules for other modes."}
            prior = pin_tasks.get(scope)
            if prior:
                return {"replanRequired": True,
                        "error": f"{tid} and {prior} both target pin:{scope}. Plan one task for that pin. "
                                 "Keep completed tasks and all independent writes."}
            pin_tasks[scope] = tid
        cumulative = self._staged_ops + changes
        prepared = self._memory.prepare(cumulative, list(self._opened.keys()), self._send_head)
        if "error" in prepared:
            return {"error": prepared["error"]}
        # Check the operation and parent identity, never the model's task labels.
        kinds = requested_creates(self._record_request)
        for kind, op in zip(kinds, cumulative):
            if op["op"] != "create" or op["kind"] != kind:
                return {"error": f"Create the requested {kind}. Each create includes its parent link."}
        if len(kinds) == len(cumulative) == 2 and cumulative[1]["parent"] != cumulative[0]["id"]:
            return {"error": f'Use the staged folder ID "{cumulative[0]["id"]}" as parent for the {kinds[1]}.'}
        if len(prepared["review"]) != len(cumulative):
            return {"error": "Each task must make a change. Replan without redundant edits."}
        # A model can copy the whole pin back despite an explicit reset.
        # Ask for a corrected replacement before offering that edit for review.
        if not self._corrections:
            for change, item in zip(changes, prepared["review"][len(self._staged_ops):]):
                if item["action"] != "pin" or not preference_reset_match(
                        self._original, scope=change["scope"], full=True):
                    continue
                before, after = item["before"], change["text"].strip()
                if after and resets.get(change["scope"]) == "Clear":
                    return {"error": "The new preference belongs to a different pin. "
                                     'Clear this pin with text "".'}
                copied = before and after.startswith(before) and before not in self._original
                # A single pin must be replaced in one operation. In a mixed
                # request the new instruction can belong to a different pin.
                echoed_reset = after == self._original or preference_reset_match(after)
                required = resets.get(change["scope"]) == "Replace"
                if copied or echoed_reset or (not after and required):
                    return {"error": "The learner requested a reset. Write just the new tutor instruction. "
                                     "Omit the old pin text and the request to reset or remember."}
        task_ids = list(self._current)
        for index, tid in enumerate(task_ids):
            task = next(t for t in self._tasks if t["id"] == tid)
            task["status"] = "done"
            task["changes"] = [changes[index]]
        self._staged_ops = cumulative
        self._staged_review = prepared["review"]
        return {"staged": len(self._staged_ops)}

    def _review_staged(self, provider, model):
        """Check the effective reset targets even if a replan removed pending tasks."""
        if self._record_request:
            return self._review_preferences()
        resets = self._preference_resets(self._preference_scopes())
        staged = {op["scope"] for op in self._staged_ops if op["op"] == "pin"}
        missing = [SCOPE_NODES[scope] for scope, action in resets.items()
                   if scope not in staged and (action != "Clear" or self._opened.get(SCOPE_NODES[scope], {}).get("text"))]
        if missing:
            return self._staged_soft_fail(
                provider, model, "Keep completed work and add the missing reset for " + ", ".join(missing),
                replan=True)
        self._offer_review()

    def _offer_review(self):
        self._pending_ops = list(self._staged_ops)
        self._pending_opened = list(self._opened)
        self._pending_head = self._send_head
        self._pending_review = list(self._staged_review)
        self._complete(REVIEW_MESSAGE)

    def _pause(self, reason):
        self._generation += 1
        if self._process and self._process.state() != QProcess.NotRunning:
            self._process.kill()
        self._process = None
        self._timer.stop()
        self._busy = False
        self._paused = True
        self._close_invocation("Paused")
        self._error = reason + " Correct or adjust your request to continue; nothing is saved without approval."
        self._phase = ""

    def _staged_soft_fail(self, provider, model, reason, *, replan=False):
        """Retry a bad action once, replan a bad task list once, then pause."""
        self._close_invocation("Rejected", reason)
        if not replan and not self._task_retried:
            self._task_retried = True
            self._last_result = {"error": reason}
            self._dispatch(provider, model)
            return
        if self._staged_phase() == "execute" and not self._replan_used and not self._pin_batch():
            self._replan_used = True
            self._task_retried = False
            self._last_result = {"error": reason, "replanRequired": True}
            self._agent_phase = "plan"
            self._dispatch(provider, model)
            return
        self._pause("The organizer could not complete a step: " + reason)

    def _handle_staged(self, parsed, provider, model, malformed):
        action = parsed.get("action")
        handoff = parsed.get("handoff")
        if isinstance(handoff, dict) and isinstance(handoff.get("summary"), str):
            self._handoff = {"summary": handoff["summary"][:300],
                             "next": str(handoff.get("next", ""))[:300]}
        if self._call_count > CALL_CAP:
            self._pause("The organizer needed too many steps for this request.")
            return
        phase = self._staged_phase()
        registry = self._registry()
        if not isinstance(action, str) or action not in registry.names():
            available_now = [d["name"] for d in registry.describe("organizer." + phase)]
            return malformed("Unknown action. Available now: " + ", ".join(sorted(available_now)) + ".")
        if action == "replan" and self._explicit_replans >= 2:
            return self._staged_soft_fail(provider, model, "Replanning is exhausted for this request.")
        args = {k: v for k, v in parsed.items() if k not in ("action", "handoff")}
        ok, result = registry.call(action, args, "organizer." + phase)
        if not ok:
            # The registry enforces minItems/maxItems before _stage runs.
            if action == "propose" and phase == "execute":
                result = self._proposal_size_error(args.get("changes")) or result
            return self._staged_soft_fail(provider, model, result)
        if isinstance(result, dict) and result.get("error"):
            return self._staged_soft_fail(provider, model, result["error"],
                                          replan=result.get("replanRequired", False))
        # every successful step leaves a truthful compact result for the next call
        if isinstance(result, dict):
            self._last_result = {k: v for k, v in result.items() if k != "error"}
        if action == "say":
            self._complete(str(parsed.get("message", "")).strip())
            return
        if action == "open":
            self._task_retried = False
            self._dispatch(provider, model)
            return
        if action == "plan":
            self._task_retried = False
            if plan_finished(self._tasks):
                # a replan can leave only retained completed work: review it now
                return self._review_staged(provider, model)
            self._dispatch(provider, model)
            return
        if action == "replan":
            self._task_retried = False
            self._last_result = {"replanReason": str(parsed.get("reason", ""))[:400]}
            self._dispatch(provider, model)
            return
        # propose: tasks advanced inside _stage
        self._task_retried = False
        if plan_finished(self._tasks):
            return self._review_staged(provider, model)
        self._current = ready_batch(self._tasks, batch_size())
        if not self._current:
            self._pause("The plan's remaining tasks cannot start.")
            return
        self._dispatch(provider, model)

    def _handle_reply(self, process, provider, model, events):
        cloud = bool(self._session_cloud)
        if process.error() == QProcess.FailedToStart:
            self._fail("The memory chat worker failed to start. Restart the app, then try again.")
            return
        if process.exitCode() != 0:
            stderr = bytes(process.readAllStandardError()).decode(errors="replace")
            from desktop.provider_errors import native_transport_unsupported
            if native_transport_unsupported(stderr) and self._fallback_native(provider, model):
                return
            self._fail(self._sanitize_stderr(stderr, cloud))
            return
        if any(event.get("invalid") for event in events) or not events or not events[-1].get("done"):
            self._fail("The reply stream was interrupted. Try again.")
            return
        if events[-1].get("done_reason") == "length":
            self._fail("The reply was cut off by the output limit. Try a smaller request.")
            return
        reply = "".join(event.get("text", "") for event in events if isinstance(event.get("text"), str)).strip()
        if not reply:
            from desktop.provider_errors import native_failure_summary
            if self._fallback_native(provider, model, native_failure_summary(events)):
                return
            self._fail("The model returned an empty reply. Try again.")
            return
        def malformed(reason):
            from desktop.provider_errors import native_failure_summary
            if self._fallback_native(provider, model, native_failure_summary(events)):
                return
            if self._staged_mode:
                # malformed output is a failed step: same bounded ladder as
                # validation failures (retry, replan, pause), never unbounded
                return self._staged_soft_fail(provider, model, "Invalid response format: " + reason)
            if self._format_retried:
                self._fail("Nothing saved. The model still returned an invalid response: "
                           + reason + " Try a smaller request.")
                return
            self._format_retried = True
            self._dispatch(provider, model, format_error=reason)

        fence = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", reply, re.DOTALL | re.IGNORECASE)
        candidate = fence.group(1).strip() if fence else reply
        parsed = None
        if candidate.startswith("{"):
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError as exc:
                return malformed("Invalid JSON at line %d, column %d." % (exc.lineno, exc.colno))
            except (ValueError, RecursionError):
                return malformed("Invalid JSON.")
        if not isinstance(parsed, dict):
            if self._staged_mode:
                # Staged memory editing is an action protocol from the first
                # planning call onward. Accepting prose here lets a small model
                # claim "note added" without any operation or approval.
                return malformed("Plain text is not an action. Return one JSON object for the current step.")
            # plain conversational prose is fine as a chat-only reply
            self._complete(reply)
            return
        if "action" not in parsed:
            return malformed("The JSON object needs an action field.")
        if self._staged_mode:
            return self._handle_staged(parsed, provider, model, malformed)
        action = parsed.get("action")
        if action == "say":
            message = parsed.get("message")
            if not isinstance(message, str) or not message.strip():
                return malformed("The say action needs a nonempty message string.")
            self._complete(message.strip())
            return
        if action == "open":
            ids = parsed.get("ids")
            if not isinstance(ids, list) or not 1 <= len(ids) <= OPEN_PER_ROUND or not all(isinstance(i, str) for i in ids):
                return malformed("The open action needs a list of 1-4 visible id strings.")
            if self._final_only:
                repeated = list(dict.fromkeys(ids))
                names = [self._opened[i]["title"] for i in repeated if i in self._opened]
                if len(names) == len(repeated):
                    self._fail("Nothing saved. The model tried reopening memory after browsing ended: "
                               + ", ".join(names) + ". Try a smaller request.")
                else:
                    self._fail("Nothing saved. The model requested another read after browsing ended. "
                               "Try a smaller request.")
                return
            visible = set()
            for node in self._opened.values():
                for child in node["children"]:
                    visible.add(child["id"])
            fresh = []
            for node_id in dict.fromkeys(ids):
                if node_id in self._opened:
                    continue
                if node_id not in visible:
                    self._error = "The model tried to open memory it cannot see."
                    return
                fresh.append(node_id)
            if self._open_calls + 1 > OPEN_PER_MESSAGE:
                self._error = "The model inspected too much memory at once. Try a narrower request."
                return
            self._open_calls += 1
            if not fresh:
                repeated = list(dict.fromkeys(ids))
                self._dispatch(provider, model, repeated=repeated)
                return
            for node_id in fresh[:OPEN_PER_ROUND]:
                node = self._memory.inspect_node(node_id) if self._memory else None
                if node is None:
                    self._error = "The model tried to open memory it cannot see."
                    return
                self._opened[node_id] = node
            self._busy = True
            self._dispatch(provider, model)
            return
        if action == "propose":
            message = parsed.get("message")
            changes = parsed.get("changes")
            if not isinstance(message, str):
                return malformed("The propose action needs a message string.")
            if not isinstance(changes, list):
                return malformed("The propose action needs a changes array.")
            if not self._memory:
                self._error = "Pinned memory is not available."
                return
            changes = [_canonical_change(change) for change in changes]
            if self._ops_filter is not None:
                rejection = self._ops_filter(changes)
                if rejection:
                    self._error = "Nothing saved. " + rejection
                    return
            prepared = self._memory.prepare(changes, list(self._opened.keys()), self._send_head)
            if "error" in prepared:
                reason = prepared["error"]
                if "changed since this proposal was drafted" in reason:
                    self._error = "Memory changed while this proposal was drafted. Nothing was saved; start a new review."
                    return
                if not self._corrected:
                    # one bounded automatic correction: feed the validation error back
                    self._corrected = True
                    self._validation = {"error": reason, "attempt": changes}
                    self._busy = True
                    self._dispatch(provider, model)
                    return
                self._validation = {"error": reason, "attempt": changes}
                self._error = ("Nothing saved. The corrected proposal was still not accepted: "
                               + reason + " Edit your request or rephrase it.")
                self._append("assistant", "The proposal could not be accepted.", self._trace_titles())
                return
            self._validation = None
            self._pending_ops = changes
            self._pending_opened = list(self._opened.keys())
            self._pending_head = prepared["head"]
            self._pending_review = prepared["review"]
            self._complete(REVIEW_MESSAGE)
            return
        if self._final_only:
            return malformed("Unknown action. Use propose or say.")
        return malformed("Unknown action. Use propose, say or open.")

    @Slot()
    def pause(self):
        """User-initiated pause: kill the in-flight dispatch and wait for a
        typed correction, preserving the original request and staged progress."""
        if not self._staged_mode or not self._busy:
            return
        self._generation += 1
        if self._process and self._process.state() != QProcess.NotRunning:
            self._process.kill()
        self._process = None
        self._timer.stop()
        self._busy = False
        self._paused = True
        self._close_invocation("Paused")
        self._phase = ""
        self._error = "Paused. Correct or adjust your request to continue; nothing is saved without approval."
        self._emit()
        self._progress()

    @Slot()
    def stop(self):
        self._generation += 1
        if self._process and self._process.state() != QProcess.NotRunning:
            self._process.kill()
        self._process = None
        self._timer.stop()
        if self._busy:
            self._busy = False
            self._close_invocation("Stopped")
            self._append("status", "Stopped.")
        self._phase = ""
        self._emit()
        self._progress()

    @Slot()
    def reset(self):
        self._generation += 1
        if self._process and self._process.state() != QProcess.NotRunning:
            self._process.kill()
        self._process = None
        self._timer.stop()
        self._messages = []
        self._opened = {}
        self._open_calls = 0
        self._final_only = False
        self._busy = False
        self._error = ""
        self._pending_ops = None
        self._pending_opened = []
        self._pending_head = ""
        self._pending_review = []
        self._session_key = ""
        self._session_cloud = ""
        self._session_label = ""
        self._validation = None
        self._corrected = False
        self._format_retried = False
        self._live_thinking = ""
        self._invocations = []
        self._phase = ""
        self._send_think = None
        self._send_native_tools = False
        self._native_fallback = False
        self._clear_staged()
        self._corrections = []
        self._replan_used = False
        self._task_retried = False
        self._call_count = 0
        self._explicit_replans = 0
        self._reads_exhausted = False
        self._correction_active = False
        self._paused = False
        self._emit()
        self._progress()

    @Slot()
    def _apply_pending(self):
        error = self._memory.apply(
            self._pending_ops, self._pending_opened, self._pending_head,
            author="agent-approved", model=self._session_label.split(" · ")[-1])
        # either way the proposal is consumed: a failure leaves the batch
        # unverifiable (redraft, never blindly reapply), a success is committed
        self._pending_ops = None
        self._pending_opened = []
        self._pending_head = ""
        self._pending_review = []
        if error:
            return {"error": error}
        return {"applied": True}

    def _clear_staged(self):
        self._original = ""
        self._record_request = ""
        self._pin_changes = []
        self._retry_pending = False
        self._tasks = []
        self._staged_ops = []
        self._staged_review = []
        self._current = []
        self._handoff = None
        self._last_result = None
        self._agent_phase = "plan"

    @Slot()
    def approve(self):
        if self._busy or not self._pending_ops or not self._memory:
            return
        ok, result = self._registry().call("apply", {}, "ui", approved=True)
        if ok and result.get("applied"):
            self._append("status", "Memory changes applied.")
            self._clear_staged()
            self._bridge.memoryChanged.emit()
        else:
            self._error = (result.get("error") if isinstance(result, dict) else None) or (
                "Nothing saved. The proposal could not be applied; draft it again.")
            self._clear_staged()
        self._emit()

    @Slot()
    def discard(self):
        if self._pending_ops:
            self._append("status", "Proposal discarded.")
        self._pending_ops = None
        self._pending_opened = []
        self._pending_head = ""
        self._pending_review = []
        if self._staged_mode:
            self._clear_staged()
        self._error = ""
        self._emit()

    def close(self):
        self._generation += 1
        self._timer.stop()
        self._busy = False
        process, self._process = self._process, None
        if process and process.state() != QProcess.NotRunning:
            process.kill()
            process.waitForFinished(1500)
