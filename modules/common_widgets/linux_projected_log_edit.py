"""Keep hidden Linux log panels in raw storage without a second text document."""
from PySide6.QtCore import QMetaObject, Qt, Slot
from PySide6.QtWidgets import QPlainTextEdit

from .projected_log_edit import ProjectedLogEdit


class LinuxProjectedLogEdit(ProjectedLogEdit):
    def _schedule_rebuild(self):
        if self._rebuild_scheduled or not self.projection_pending:
            return
        self._rebuild_scheduled = True
        # A queued receiver call is discarded by Qt when the widget dies.
        QMetaObject.invokeMethod(self, '_rebuild_when_scheduled', Qt.QueuedConnection)

    def _release_projection(self):
        if not self.projection_pending:
            bar = self.verticalScrollBar()
            self._projection_scroll = (bar.value(), bar.value() == bar.maximum())
            self.projection_pending = True
        # The owner retains raw entries. Do not use the public clear(), which
        # marks a projection current and discards its saved scroll position.
        if not self.document().isEmpty():
            QPlainTextEdit.clear(self)

    def defer_hidden_projection(self):
        if self.isVisible():
            return False
        self._release_projection()
        return True

    def invalidate_projection(self):
        if not self.defer_hidden_projection():
            super().invalidate_projection()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._release_projection()

    @Slot()
    def _rebuild_when_scheduled(self):
        # A queued visible rebuild may arrive after a page switch. Only reads
        # and visible lifecycle events should request another display copy.
        self._rebuild_scheduled = False
        if self.isVisible():
            self._ensure_projection()
