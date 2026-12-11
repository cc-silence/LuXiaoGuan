"""Rebuild a log projection on demand through the native widget lifecycle."""
from PySide6.QtCore import QMetaObject, Qt, Signal, Slot
from PySide6.QtWidgets import QPlainTextEdit


class ProjectedLogEdit(QPlainTextEdit):
    """Invalidate stale text immediately; coalesce rebuilds until paint or read."""

    projectionRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.projection_pending = False
        self._projection_scroll = None
        self._rebuild_scheduled = False

    def _schedule_rebuild(self):
        if self._rebuild_scheduled or not self.projection_pending:
            return
        self._rebuild_scheduled = True
        QMetaObject.invokeMethod(self, '_ensure_projection', Qt.QueuedConnection)

    def defer_hidden_projection(self):
        """Keep the existing rendering policy unless the platform opts in."""
        return False

    def invalidate_projection(self):
        if self.projection_pending:
            return
        bar = self.verticalScrollBar()
        self._projection_scroll = (bar.value(), bar.value() == bar.maximum())
        self.projection_pending = True
        if self.isVisible():
            # Never leave previously public text available in a visible widget.
            super().clear()
            self.viewport().update()
            # Rebuild after the current event/paint returns; mutating the
            # document inside paintEvent can leave the view blank on Windows.
            self._schedule_rebuild()

    def rebuild_projection(self):
        self._rebuild_scheduled = False
        bar = self.verticalScrollBar()
        position, at_end = self._projection_scroll or (bar.value(), bar.value() == bar.maximum())
        self._projection_scroll = None
        self.projection_pending = False
        updates = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            self.projectionRequested.emit()
            bar.setValue(bar.maximum() if at_end else position)
        finally:
            self.setUpdatesEnabled(updates)

    @Slot()
    def _ensure_projection(self):
        self._rebuild_scheduled = False
        if self.projection_pending:
            self.rebuild_projection()

    def clear(self):
        self.projection_pending = False
        self._projection_scroll = None
        super().clear()

    def toPlainText(self):
        self._ensure_projection()
        return super().toPlainText()

    def selectAll(self):
        self._ensure_projection()
        super().selectAll()

    def copy(self):
        self._ensure_projection()
        super().copy()

    def createStandardContextMenu(self, *args):
        self._ensure_projection()
        return super().createStandardContextMenu(*args)

    def keyPressEvent(self, event):
        self._ensure_projection()
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        self._ensure_projection()
        super().mousePressEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self.projection_pending:
            self._schedule_rebuild()

    def paintEvent(self, event):
        if self.projection_pending:
            # Rebuilding here mutates the document during paint, which can leave
            # the view blank on Windows. Show empty now and rebuild on the next tick.
            self._schedule_rebuild()
        super().paintEvent(event)


def create_projected_log_edit(parent=None):
    """Select the local display policy without changing Windows rendering."""
    from modules.platform_services.runtime import current_os, LINUX
    if current_os() == LINUX:
        from .linux_projected_log_edit import LinuxProjectedLogEdit
        return LinuxProjectedLogEdit(parent)
    return ProjectedLogEdit(parent)
