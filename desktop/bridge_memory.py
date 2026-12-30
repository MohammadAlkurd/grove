"""Saved memory, course memory and staged course captures."""
from PySide6.QtCore import QObject, Property, Signal, Slot

from desktop import agent as agentmod


class MemoryBridge:
    memoryChanged = Signal()

    @Slot(str, result=str)
    def pinnedNote(self, scope):
        if not self.memory:
            return ""
        return self.memory.note(scope)

    @Slot(str, str, str, result=str)
    def savePin(self, scope, original, text):
        if not self.memory:
            return "Pinned memory is not available."
        if not isinstance(text, str):
            return "Invalid note."
        result = self.memory.save(scope, original, text)
        if not result:
            self.memoryChanged.emit()
        return result

    @Slot(result="QVariantList")
    def memoryHistory(self):
        if not self.memory:
            return []
        return self.memory.history()

    @Slot(str, result=str)
    def undoMemory(self, revision):
        if not self.memory:
            return "Pinned memory is not available."
        result = self.memory.undo(str(revision))
        if not result:
            self.memoryChanged.emit()
        return result

    @Slot(result=str)
    def memoryProblem(self):
        if not self.memory:
            return "Pinned memory is not available."
        return self.memory.error

    @Slot("QVariantMap", result=str)
    def changeMemory(self, op):
        """Apply one change the learner made in the memory graph (create, edit or delete)."""
        if not self.memory:
            return "Memory is not available."
        op = dict(op)
        original, original_title = op.pop("original", None), op.pop("originalTitle", None)
        current = (self.memory.inspect_node(str(op.get("id"))) or {}) if op.get("op") == "edit" else {}
        if current and ("text" in op and current.get("text") != original
                        or original_title is not None and current.get("title") != original_title):
            return "This note changed since you started editing. Cancel and edit it again."
        opened = {n["id"] for n in self.memory.graph_map()["nodes"]}
        error = self.memory.apply([op], opened, self.memory.head(), author="learner")
        if not error:
            self.memoryChanged.emit()
        return error

    @Slot(result="QVariantMap")
    def memoryMap(self):
        if not self.memory:
            return {"nodes": [], "edges": []}
        return self.memory.graph_map()

    @Slot(str, result="QVariantMap")
    def memoryNode(self, node):
        if not self.memory:
            return {}
        return self.memory.inspect_node(str(node)) or {}

    @Property(QObject, constant=True)
    def organizer(self):
        return self._organizer

    @Property(QObject, constant=True)
    def courseMemory(self):
        return self._course

    @Slot(int, bool, "QVariantMap", str)
    def setCourseEnabled(self, index, enabled, provider, model):
        if not self._course:
            return
        (self._course_off.discard if enabled else self._course_off.add)(index)
        settings = self._mcp_settings()
        settings.setValue("ui/courseOn", "1" if enabled else "0")
        settings.sync()
        self._course.changed.emit()

    @Slot(int, "QVariantMap", str, result=bool)
    def courseEnabledFor(self, index, provider, model):
        """Course memory is on by default; off only when turned off for this chat."""
        if not self._course or not isinstance(index, int) or index < 0 or index in self._course_off:
            return False
        return self._mcp_settings().value("ui/courseOn", "1") == "1"

    @Slot(int, result="QVariantMap")
    def courseState(self, index):
        if not self._course or not self.memory:
            return {}
        capture = self._captures.get(index)
        return {"enabled": index not in self._course_off, "capture": capture.state() if capture else None}

    @Slot(int)
    def dropCourseChat(self, index):
        self._course_off.discard(index)
        capture = self._captures.pop(index, None)
        if capture:
            capture.close()
        try:
            from desktop import sessionfiles
            sessionfiles.drop_chat("chat-" + str(index))
        except OSError:
            pass

    def _stage_change(self, index, ops, opened, head, review, reason):
        old = self._captures.pop(index, None)
        if old:
            old.close()
        self._captures[index] = agentmod.StagedChange(self, self.memory, ops, opened, head, review, reason)
        self.courseCaptureChanged.emit()

    courseCaptureChanged = Signal()

    @Slot(int)
    def approveCapture(self, index):
        capture = self._captures.pop(index, None)
        if capture:
            error = capture.approve()
            capture.close()
            if error:
                self.notice.emit(error)
        self.courseCaptureChanged.emit()

    @Slot(int)
    def discardCapture(self, index):
        capture = self._captures.pop(index, None)
        if capture:
            capture.discard()
            capture.close()
        self.courseCaptureChanged.emit()

    @Slot(str, result="QVariantMap")
    def pinnedContext(self, mode):
        if not self.memory:
            return {}
        return self.memory.context(str(mode))
