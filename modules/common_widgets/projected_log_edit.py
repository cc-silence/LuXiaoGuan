"""Rebuild a log projection on demand through the native widget lifecycle."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QPlainTextEdit


class ProjectedLogEdit(QPlainTextEdit):
    """Invalidate stale text immediately; coalesce rebuilds until paint or read."""

    projectionRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.projection_pending = False
        self._projection_scroll = None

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

    def rebuild_projection(self):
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

    def _ensure_projection(self):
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
        self._ensure_projection()
        super().showEvent(event)

    def paintEvent(self, event):
        self._ensure_projection()
        super().paintEvent(event)
