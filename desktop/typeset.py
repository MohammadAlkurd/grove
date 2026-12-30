"""Typesets the math in replies with desktop/math.js (MathJax) in Qt's JS engine, on one background thread."""
from pathlib import Path

from PySide6.QtCore import QLoggingCategory, QObject, QThread, Signal, Slot
from PySide6.QtQml import QJSEngine, QJSValue

SCRIPT = Path(__file__).with_name("math.js")
# The bundled MathJax uses functions before declaring them, which is valid but logs dozens of lines.
QLoggingCategory.setFilterRules("qt.qml.usedbeforedeclared=false")


class _Engine(QObject):
    done = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.js = None

    @Slot()
    def load(self):
        self.js = QJSEngine()  # loading takes about a second, so it starts with the thread
        self.js.evaluate(SCRIPT.read_text(encoding="utf-8") if SCRIPT.exists() else "")

    @Slot(str, str)
    def run(self, key, text):
        self.js.setInterrupted(False)
        render = self.js.globalObject().property("groveMath")
        # A plain str fails to convert when it holds characters such as an em dash, and the call gets no text.
        result = render.call([QJSValue(text)]) if render.isCallable() else None
        self.done.emit(key, result.toString() if result is not None and not result.isError() else "[]")


class Typesetter(QObject):
    """typeset(key, text) is answered by done(key, json) in request order."""
    done = Signal(str, str)
    _request = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = QThread()
        self._engine = _Engine()
        self._engine.moveToThread(self._thread)
        self._request.connect(self._engine.run)
        self._engine.done.connect(self.done)
        self._thread.started.connect(self._engine.load)
        self._thread.start()

    def typeset(self, key, text):
        self._request.emit(key, text)

    def interrupt(self):
        """Abort the formula being typeset; its request answers "[]"."""
        if self._engine.js is not None:
            self._engine.js.setInterrupted(True)

    def close(self):
        self.interrupt()
        self._thread.quit()
        self._thread.wait()
