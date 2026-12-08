"""Own local automatic-capture threads until their final cleanup has returned."""

import threading
import time

from PySide6.QtCore import QObject, Qt, Signal


class AutoCaptureLifecycle(QObject):
    """Admission, cancellation and actual thread completion, independent of radio state.

    All automatic-capture threads must enter through start_thread(). The observer
    joins the actual worker before notifying Qt; a final 'idle' radio signal alone
    cannot release the shared SSH connection. Remote autonomous jobs are not owned
    by this registry and are deliberately left running.
    """

    activityChanged = Signal()

    def __init__(self, service):
        super().__init__(service)
        self.service = service
        self._lock = threading.Condition()
        self._threads = set()
        self._closed = False
        self.activityChanged.connect(service.owner.activityChanged, Qt.QueuedConnection)
        analysis_signal = getattr(service.offline_analysis, "activityChanged", None)
        if analysis_signal is not None:
            analysis_signal.connect(self._analysis_activity_changed)

    def _analysis_activity_changed(self):
        if self._closed and not self.service.offline_analysis.active:
            self.service.owner.shutdown()
        self.activityChanged.emit()

    @property
    def active(self):
        with self._lock:
            return bool(self._threads)

    def start_thread(self, thread, allow_shutdown=False):
        """Start and retain an unstarted threading.Thread; reject exit-time work."""
        admitted = threading.Event()
        started = []
        def observe_admitted():
            admitted.wait()
            if started:
                self._observe(thread)
        observer = threading.Thread(target=observe_admitted,
                                    name="AutoCaptureCompletion", daemon=True)
        with self._lock:
            if self._closed and not allow_shutdown:
                raise RuntimeError("Automatic capture is shutting down")
            # Reserve the completion observer before starting side effects.
            # Failure here must never look like a failed deployment admission
            # while its worker is already modifying the router.
            observer.start()
            self._threads.add(thread)
            try:
                thread.start()
                started.append(True)
            except BaseException:
                self._threads.remove(thread)
                self._lock.notify_all()
                raise
            finally:
                admitted.set()
        self.activityChanged.emit()
        return thread

    def _observe(self, thread):
        thread.join()
        with self._lock:
            self._threads.discard(thread)
            self._lock.notify_all()
        self.activityChanged.emit()

    def request_stop(self):
        """Called on Qt's owner thread: close admission and request local cleanup."""
        self.service._disposed = True
        self.service.offline_analysis.cancel()
        with self._lock:
            self._closed = True
        self.service.stop_all()

    def wait(self, cancel, timeout=120.0):
        """Backend-thread only; share one deadline across every retained worker."""
        deadline = time.monotonic() + timeout
        with self._lock:
            if not self._closed:
                raise RuntimeError("Automatic capture shutdown was not requested")
            threads = tuple(self._threads)
        for thread in threads:
            if cancel.is_set():
                raise InterruptedError("Automatic capture shutdown wait cancelled; SSH retained")
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                raise TimeoutError(f"Automatic capture thread {thread.name} has not stopped; SSH retained")
            with self._lock:
                self._threads.discard(thread)
        if cancel.is_set():
            raise InterruptedError("Automatic capture shutdown wait cancelled; SSH retained")
        boot_lock = getattr(self.service, "_boot_operation_lock", None)
        if boot_lock is not None:
            # Deployment threads already performing side effects are allowed to
            # finish. Acquiring and immediately releasing observes their finally.
            remaining = max(0.0, deadline - time.monotonic())
            acquired = boot_lock.acquire(timeout=remaining)
            if not acquired:
                raise TimeoutError("Automatic capture deployment has not stopped; SSH retained")
            boot_lock.release()
            if cancel.is_set():
                raise InterruptedError("Automatic capture shutdown wait cancelled; SSH retained")
