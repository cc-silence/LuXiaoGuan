"""Native password editing with measured, Linux-only mask glyph selection.

Qt's SH_LineEdit_PasswordCharacter selects the glyph, not its font advance.
Some CJK fonts give U+2022 a full-em advance with mostly empty side bearings.
Keep normal masks; use U+2219 only when its measured advance is smaller and
its visible dot is comparable. QLineEdit retains all editing and echo behavior.
"""

import sys

from PySide6.QtCore import QEvent
from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import QApplication, QLineEdit, QProxyStyle, QStyle


def password_mask_character(font, native_character, platform):
    """Change only sparse Linux masks; preserve the native glyph elsewhere."""
    if not platform.startswith("linux"):
        return native_character
    metrics = QFontMetricsF(font)
    native = chr(native_character)
    advance = metrics.horizontalAdvance(native)
    ink = metrics.tightBoundingRect(native).width()
    if ink <= 0 or advance <= 2 * ink:
        return native_character
    candidate = "\u2219"
    if (metrics.inFont(candidate)
            and 0 < metrics.horizontalAdvance(candidate) < advance
            and metrics.tightBoundingRect(candidate).width() >= ink * 0.7):
        return ord(candidate)
    return native_character


class _PasswordMaskStyle(QProxyStyle):
    """Own a separate native style; never adopt QApplication's shared style."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        native = super().styleHint(hint, option, widget, returnData)
        if hint == QStyle.SH_LineEdit_PasswordCharacter and widget is not None:
            return password_mask_character(widget.font(), native, sys.platform)
        return native


class PasswordLineEdit(QLineEdit):
    """Drop-in QLineEdit; Linux mask geometry follows theme/font changes.

Qt 6.8.2 qlineedit.cpp handles FontChange by changing only the layout font;
StyleChange refreshes its cached password character. Invoke that native
refresh synchronously after a font change, without toggling echo or text.
The local proxy is a QObject child and dies with this input; no global cache.
"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._password_mask_style = None
        if sys.platform.startswith("linux"):
            base = QApplication.style()
            while isinstance(base, QProxyStyle):
                base = base.baseStyle()
            style = _PasswordMaskStyle(base.objectName())
            style.setParent(self)
            self._password_mask_style = style
            self.setStyle(style)

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.FontChange
                and getattr(self, "_password_mask_style", None) is not None):
            super().changeEvent(QEvent(QEvent.StyleChange))
