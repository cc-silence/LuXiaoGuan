"""Monitor desktop launcher failures without waiting on the GUI thread."""
import logging
import subprocess
import threading

from PySide6.QtCore import QObject, Signal, Slot, Qt
from PySide6.QtCore import QCoreApplication

from .desktop_environment import system_desktop_environment

_log = logging.getLogger(__name__)
_slots = threading.BoundedSemaphore(4)
_pending = set()


class _LaunchResult(QObject):
    completed = Signal(str)

    def __init__(self, on_error):
        super().__init__()
        self.on_error = on_error or _log.error
        self.completed.connect(self.deliver, Qt.QueuedConnection)

    @Slot(str)
    def deliver(self, message):
        try:
            if message:
                _log.error(message)
                if self.on_error != _log.error:
                    self.on_error(message)
        finally:
            _pending.discard(self)
            _slots.release()
            self.deleteLater()


def launch_desktop_command(command, on_error=None):
    """Return request acceptance; report a subsequent nonzero exit separately."""
    if QCoreApplication.instance() is None:
        raise RuntimeError("Desktop navigation requires the application event loop")
    if not _slots.acquire(blocking=False):
        raise OSError("文件管理器仍在启动中，请稍后重试。")
    try:
        process = subprocess.Popen(command, start_new_session=True,
                                   env=system_desktop_environment(),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except BaseException:
        _slots.release()
        raise
    result = _LaunchResult(on_error)
    # Navigation can also be requested by a capture worker. Deliver callbacks
    # on the application thread, where a caller may safely show feedback.
    result.moveToThread(QCoreApplication.instance().thread())
    _pending.add(result)

    def monitor():
        message = ""
        try:
            try:
                code = process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                # Some file managers remain attached to xdg-open for their
                # entire window lifetime. Do not kill a user's desktop window.
                return
            if code:
                message = (
                    f"无法打开目录（系统启动器退出码：{code}）。"
                    "请检查系统默认文件管理器设置。")
        except OSError as exc:
            message = f"无法确认文件管理器启动状态：{exc}"
        finally:
            result.completed.emit(message)
    threading.Thread(target=monitor, name="desktop-launch", daemon=True).start()
    return True
