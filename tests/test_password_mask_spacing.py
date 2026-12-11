"""Render native and corrected masks, preserving plaintext and platform policy."""

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QLineEdit, QStyle, QVBoxLayout, QWidget
from shiboken6 import isValid

from modules.common_widgets.password_line_edit import PasswordLineEdit, password_mask_character
from modules.main_pages.packet_capture.capture_page_styles import CapturePageStyleManager
from modules.main_pages.packet_capture.openwrt.connection_section import ConnectionSection
from modules.ui_scale_manager import UiScaleManager


APP = QApplication.instance() or QApplication([])
HAS_CJK_FONT = "Noto Sans CJK SC" in QFontDatabase.families()
LINUX_CJK_RENDER = sys.platform.startswith("linux") and HAS_CJK_FONT


class PasswordMaskSpacingTests(unittest.TestCase):
    def setUp(self):
        self.font = APP.font()

    def tearDown(self):
        APP.setFont(self.font)
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_platform_policy_keeps_windows_and_compact_fonts(self):
        for native_character in (0x2022, 0x25CF):
            self.assertEqual(password_mask_character(APP.font(), native_character, "win32"), native_character)
        if "Noto Sans" in QFontDatabase.families():
            self.assertEqual(password_mask_character(QFont("Noto Sans", 11), 0x2022, "linux"), 0x2022)
        if HAS_CJK_FONT:
            self.assertEqual(password_mask_character(QFont("Noto Sans CJK SC", 11), 0x2022, "linux"), 0x2219)
        with patch.object(sys, "platform", "win32"):
            edit = PasswordLineEdit()
        self.assertIsNone(edit._password_mask_style)
        self.assertIs(edit.style(), APP.style())
        edit.deleteLater()

    @unittest.skipUnless(LINUX_CJK_RENDER, "Requires Linux and Noto Sans CJK SC")
    def test_real_render_is_tighter_in_both_themes_and_scales(self):
        self.assertIn("Noto Sans CJK SC", QFontDatabase.families())
        for light in (True, False):
            for scale in UiScaleManager.GLOBAL_LEVELS:
                with self.subTest(light=light, scale=scale):
                    manager = UiScaleManager(scale, "Noto Sans CJK SC")
                    manager.apply_application_font(APP)
                    host = QWidget()
                    layout = QVBoxLayout(host)
                    original, corrected = QLineEdit(host), PasswordLineEdit(host)
                    try:
                        for edit in (original, corrected):
                            edit.setFocusPolicy(Qt.NoFocus)
                            edit.setObjectName("captureLineEdit")
                            edit.setEchoMode(QLineEdit.Password)
                            edit.setText("12345678")
                            edit.setFixedSize(500, manager.px(40))
                            layout.addWidget(edit)
                        host.setStyleSheet(CapturePageStyleManager(SimpleNamespace(
                            light_theme=light, scale_manager=manager))._build_stylesheet())
                        host.show()
                        host.clearFocus()
                        original.clearFocus()
                        corrected.clearFocus()
                        APP.processEvents()
                        native = ord(original.displayText()[0])
                        expected = password_mask_character(corrected.font(), native, sys.platform)
                        self.assertEqual(corrected.displayText(), chr(expected) * 8)
                        widths = []
                        for label, edit in (("before", original), ("after", corrected)):
                            image = edit.grab().toImage()
                            image.save(f"/tmp/password-mask-{'light' if light else 'dark'}-{scale}-{label}.png")
                            columns = []
                            for x in range(10, image.width() - 10):
                                for y in range(7, image.height() - 7):
                                    color = image.pixelColor(x, y)
                                    if (max(color.red(), color.green(), color.blue()) < 100 if light
                                            else min(color.red(), color.green(), color.blue()) > 170):
                                        columns.append(x)
                                        break
                            groups = []
                            for x in columns:
                                if not groups or x > groups[-1][-1] + 1:
                                    groups.append([x])
                                else:
                                    groups[-1].append(x)
                            self.assertEqual(len(groups), 8)
                            widths.append(columns[-1] - columns[0] + 1)
                        if expected != native:
                            self.assertLess(widths[1], widths[0])
                        else:
                            self.assertEqual(widths[1], widths[0])
                        self.assertEqual(corrected.font(), original.font())
                        corrected.setEchoMode(QLineEdit.Normal)
                        self.assertEqual(corrected.displayText(), "12345678")
                        corrected.setEchoMode(QLineEdit.Password)
                        self.assertEqual(corrected.text(), "12345678")
                    finally:
                        host.hide()
                        host.deleteLater()
                        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    @unittest.skipUnless(LINUX_CJK_RENDER and "Noto Sans" in QFontDatabase.families(),
                         "Requires Linux, Noto Sans and Noto Sans CJK SC")
    def test_font_changes_refresh_cached_character_and_release_style(self):
        edit = PasswordLineEdit()
        style = edit._password_mask_style
        edit.setEchoMode(QLineEdit.Password)
        edit.setText("password")
        native = style.baseStyle().styleHint(QStyle.SH_LineEdit_PasswordCharacter)
        for family in ("Noto Sans CJK SC", "Noto Sans"):
            edit.setFont(QFont(family, 11))
            expected = password_mask_character(edit.font(), native, sys.platform)
            self.assertEqual(edit.displayText(), chr(expected) * 8)
        edit.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertFalse(isValid(style))

    def test_connection_eye_and_password_callback_preserve_original_text(self):
        parent = QWidget()
        received = []
        section = ConnectionSection(parent, {}, lambda action: None, received.append)
        try:
            section.password.setText("Example-123")
            original_font = section.password.font()
            section.password_toggle.setChecked(True)
            self.assertEqual(section.password.displayText(), "Example-123")
            self.assertEqual(section.password.font(), original_font)
            section.password_toggle.setChecked(False)
            self.assertEqual(section.password.font(), original_font)
            self.assertEqual(section.password_text(), "Example-123")
            self.assertEqual(received, ["Example-123"])
            self.assertNotIn("password", section.collect())
        finally:
            parent.deleteLater()

    def test_dynamic_qss_and_all_scales_preserve_plaintext_and_windows_render(self):
        platforms = ("linux", "win32") if LINUX_CJK_RENDER else ("win32",)
        for platform in platforms:
            with self.subTest(platform=platform), patch.object(sys, "platform", platform):
                family = "Noto Sans CJK SC" if platform == "linux" else self.font.family()
                UiScaleManager(100, family).apply_application_font(APP)
                host = QWidget()
                layout = QVBoxLayout(host)
                original, corrected = QLineEdit(host), PasswordLineEdit(host)
                try:
                    for edit in (original, corrected):
                        edit.setObjectName("captureLineEdit")
                        edit.setFocusPolicy(Qt.NoFocus)
                        edit.setText("Example-123")
                        layout.addWidget(edit)
                    host.show()
                    for scale in UiScaleManager.GLOBAL_LEVELS:
                        manager = UiScaleManager(scale, family)
                        manager.apply_application_font(APP)
                        for light in (False, True, False):
                            host.setStyleSheet(CapturePageStyleManager(SimpleNamespace(
                                light_theme=light, scale_manager=manager))._build_stylesheet())
                            for edit in (original, corrected):
                                edit.setFixedSize(500, manager.px(40))
                                edit.setEchoMode(QLineEdit.Normal)
                            APP.processEvents()
                            self.assertEqual(original.font(), corrected.font())
                            self.assertEqual(corrected.displayText(), "Example-123")
                            self.assertEqual(original.grab().toImage(), corrected.grab().toImage())
                            for edit in (original, corrected):
                                edit.setEchoMode(QLineEdit.Password)
                            APP.processEvents()
                            native = ord(original.displayText()[0])
                            expected = password_mask_character(corrected.font(), native, platform)
                            self.assertEqual(corrected.displayText(), chr(expected) * 11)
                            if platform == "win32":
                                self.assertIsNone(corrected._password_mask_style)
                                self.assertEqual(corrected.displayText(), original.displayText())
                                self.assertEqual(original.grab().toImage(), corrected.grab().toImage())
                finally:
                    host.hide()
                    host.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    unittest.main()
