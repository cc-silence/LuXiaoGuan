"""One cancellable local analysis, owned by the resident service."""
import threading
import time
from PySide6.QtCore import QObject, QThread, Signal, Qt


class AnalysisBudget:
    MAX_FILES = 256
    MAX_LOG_BYTES = 32 * 1024 * 1024

    def __init__(self, cancel=None, seconds=60):
        self.cancel = cancel or threading.Event()
        self.deadline = time.monotonic() + seconds
        self.files = 0
        self.log_bytes = 0

    def check(self):
        if self.cancel.is_set():
            raise InterruptedError("Local analysis cancelled")
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Local analysis deadline exceeded")

    def file(self):
        self.check()
        self.files += 1
        if self.files > self.MAX_FILES:
            raise ValueError("Too many analysis files; select a smaller results directory")

    def read_log(self, path):
        chunks = []
        with path.open('rb') as stream:
            while True:
                self.check()
                chunk = stream.read(min(65536, self.MAX_LOG_BYTES - self.log_bytes + 1))
                if not chunk:
                    break
                self.log_bytes += len(chunk)
                if self.log_bytes > self.MAX_LOG_BYTES:
                    raise ValueError("Analysis logs exceed 32 MiB; select a smaller results directory")
                chunks.append(chunk)
        return b''.join(chunks).decode('utf-8', errors='replace')


class _AnalysisThread(QThread):
    """QThread gives the job a completion boundary after run() returned."""

    def __init__(self, directory, cancel, parent=None):
        super().__init__(parent)
        self.directory = directory
        self.cancel = cancel
        self.report = None
        self.error = ""

    def run(self):
        from .auto_capture_log_analyzer import AutoCaptureLogAnalyzer
        try:
            self.report = AutoCaptureLogAnalyzer.analyze_directory(
                self.directory, budget=AnalysisBudget(self.cancel))
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__

    # Compatibility for existing diagnostics/tests and AutoCaptureLifecycle.
    def join(self, timeout=None):
        milliseconds = -1 if timeout is None else max(0, int(timeout * 1000))
        return self.wait(milliseconds)

    def is_alive(self):
        return self.isRunning()


class OfflineAnalysisJob(QObject):
    completed = Signal(object, str)
    activityChanged = Signal()
    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._cancel = threading.Event()
        self._thread_starter = None

    def set_thread_starter(self, starter):
        """Use the resident lifecycle registry for the real worker thread."""
        self._thread_starter = starter

    @property
    def active(self):
        return self._thread is not None

    def start(self, directory):
        if self.active:
            return False
        self._cancel = threading.Event()
        self._thread = _AnalysisThread(directory, self._cancel, self)
        self._thread.setObjectName("OfflineAnalysis")
        self._thread.finished.connect(self._finish, Qt.QueuedConnection)
        try:
            if self._thread_starter is not None:
                self._thread_starter(self._thread)
            else:
                self._thread.start()
        except BaseException:
            self._thread = None
            raise
        self.activityChanged.emit()
        return True

    def cancel(self):
        self._cancel.set()

    def _finish(self):
        thread = self._thread
        if thread is None:
            return
        report, error = thread.report, thread.error
        self._thread = None
        if not self._cancel.is_set():
            self.completed.emit(report, error)
        thread.deleteLater()
        self.activityChanged.emit()
