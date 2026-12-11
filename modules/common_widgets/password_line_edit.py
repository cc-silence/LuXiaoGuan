"""Native password editing with measured, Linux-only mask glyph selection.

Qt's SH_LineEdit_PasswordCharacter selects the glyph, not its font advance.
Some CJK fonts give U+2022 a full-em advance with mostly empty side bearings.
Keep normal masks; use U+2219 only when its measured advance is smaller and
its visible dot is comparable. QLineEdit retains all editing and echo behavior.
"""

import sys

from PySide6.QtCore import QEvent
from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import QLineEdit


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


class PasswordLineEdit(QLineEdit):
    """Drop-in QLineEdit; Linux mask geometry follows theme/font changes.

Qt 6.8.2 qlineedit.cpp handles FontChange by changing only the layout font;
StyleChange refreshes its cached password character. Invoke that native
refresh synchronously after a font change, without toggling echo or text.
The application installs the shared WidgetFilterStyle before creating inputs.
This widget never installs or owns a style; native themes and filters stay shared.
"""

    def __init__(self, parent=None):
        super().__init__(parent)
        if sys.platform.startswith("linux"):
            self.setProperty("routerPasswordMask", True)
            # QLineEdit has already cached its mask during native construction.
            super().changeEvent(QEvent(QEvent.StyleChange))

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.FontChange
                and self.property("routerPasswordMask")):
            super().changeEvent(QEvent(QEvent.StyleChange))
