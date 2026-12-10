import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

import modules.resources_rc
from modules.common_widgets.action_button import ActionButton, _SYMBOL_ICONS
from modules.common_widgets.sweep_button import SweepButton
from modules.common_widgets.icon_button import refresh_tool_button_icons
from PySide6.QtWidgets import QWidget


class ActionButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_all_action_symbols_render_in_both_themes_and_disabled_state(self):
        root = QWidget()
        for light in (False, True):
            root.light_theme = light
            for symbol in _SYMBOL_ICONS:
                button = ActionButton(symbol + "\ufe0f Action", root)
                refresh_tool_button_icons(root, light)
                self.assertEqual(button.text(), "Action")
                for mode in (QIcon.Normal, QIcon.Disabled):
                    image = button.icon().pixmap(QSize(24, 24), mode).toImage()
                    self.assertFalse(image.isNull(), (symbol, light, mode))
                    self.assertTrue(any(image.pixelColor(x, y).alpha()
                                        for x in range(24) for y in range(24)), symbol)
                button.deleteLater()
        root.deleteLater()

    def test_runtime_state_changes_replace_and_clear_icons(self):
        button = SweepButton("\u25b6 Start")
        self.assertEqual(button.text(), "Start")
        button.setText("\u23f3 Starting")
        self.assertIn("hourglass", button.property("iconPath"))
        button.setText("\u23f9 Stop")
        self.assertIn("stop", button.property("iconPath"))
        button.setText("Ready")
        self.assertTrue(button.icon().isNull())
        self.assertIsNone(button.property("iconPath"))
        button.deleteLater()
