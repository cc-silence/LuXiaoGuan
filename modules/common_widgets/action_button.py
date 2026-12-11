"""Text action buttons with bundled icons instead of font-dependent symbols."""
from PySide6.QtCore import QEvent
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QPushButton

from modules.dialog_theme import detect_light_theme
from modules.icon_utils import get_theme_icon
from modules.ui_scale_manager import UiScaleManager


_SYMBOL_ICONS = {
    "\U0001f4c2": "cil-folder-open.png",
    "\U0001f4c1": "cil-folder.png",
    "\U0001f5a5": "cil-terminal.png",
    "\U0001f4e4": "cil-data-transfer-up.png",
    "\U0001f4e5": "cil-data-transfer-down.png",
    "\U0001f4ca": "cil-chart.png",
    "\U0001f5d1": "cil-trash.png",
    "\u25b6": "cil-media-play.png",
    "\u23f9": "cil-media-stop.png",
    "\u23f3": "cil-hourglass.png",
    "\u2699": "cil-settings.png",
    "\u26a1": "cil-bolt.png",
    "\u2753": "cil-help.png",
}


class ActionButton(QPushButton):
    """Accept legacy symbol prefixes; keep dynamic setText updates portable."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._symbol_icon = False
        self.setText(text)

    def setText(self, text):
        icon = _SYMBOL_ICONS.get(text[:1])
        if icon:
            text = text[1:].lstrip("\ufe0f ")
            self._symbol_icon = True
            self.setProperty("iconPath", ":/icons/images/icons/" + icon)
            UiScaleManager.for_widget(self).bind_metrics(self, icon_size=18)
            self._refresh_action_icon()
        elif getattr(self, "_symbol_icon", False):
            self._symbol_icon = False
            self.setProperty("iconPath", None)
            self.setIcon(QIcon())
        super().setText(text)

    def _refresh_action_icon(self):
        path = self.property("iconPath")
        if path:
            self.setIcon(get_theme_icon(path, detect_light_theme(self)))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange):
            self._refresh_action_icon()
