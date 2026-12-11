"""Shared dialog results remain accessible on PySide6 widget instances."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMetaObject, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog
from modules.common_widgets.common_dialogs import ConfirmDialog
from modules.common_widgets.frameless_dialog import FramelessDialog


APP = QApplication.instance() or QApplication([])


class DialogResultCompatibilityTests(unittest.TestCase):
    def test_shared_and_confirmation_instances_keep_native_result_codes(self):
        for dialog in (FramelessDialog("Test"), ConfirmDialog("Test", "Confirm")):
            with self.subTest(dialog=type(dialog).__name__):
                self.addCleanup(dialog.deleteLater)
                self.assertEqual(dialog.Accepted, QDialog.DialogCode.Accepted)
                self.assertEqual(dialog.Rejected, QDialog.DialogCode.Rejected)
                dialog.accept()
                self.assertEqual(dialog.result(), dialog.Accepted)
                dialog.reject()
                self.assertEqual(dialog.result(), dialog.Rejected)
        self.assertEqual(ConfirmDialog.ActionNo, 2)

    def test_modal_buttons_preserve_two_and_three_choice_results(self):
        for three_buttons in (False, True):
            choices = ("yes", "no", "cancel") if three_buttons else ("yes", "no")
            for choice in choices:
                with self.subTest(three_buttons=three_buttons, choice=choice):
                    dialog = ConfirmDialog("Test", "Confirm", cancel_text="Cancel" if three_buttons else "")
                    button = getattr(dialog, choice + "_button")
                    QMetaObject.invokeMethod(button, "click", Qt.QueuedConnection)
                    result = dialog.exec()
                    expected = (dialog.Accepted if choice == "yes" else
                                dialog.ActionNo if choice == "no" and three_buttons else dialog.Rejected)
                    self.assertEqual(result, expected)
                    self.assertEqual(dialog.result_action, choice)
                    self.assertEqual(dialog.secondary_selected, choice == "no")

    def test_close_and_escape_remain_rejection(self):
        for action in ("close", "escape"):
            dialog = FramelessDialog("Test")
            self.addCleanup(dialog.deleteLater)
            dialog.show()
            APP.processEvents()
            if action == "close":
                dialog.close()
            else:
                QTest.keyClick(dialog, Qt.Key_Escape)
            self.assertEqual(dialog.result(), dialog.Rejected)
            self.assertFalse(dialog.isVisible())

    def test_lan_netmask_accepts_custom_text_without_inserting_an_option(self):
        from modules.main_pages.packet_capture.openwrt.router_config_dialog import RouterConfigDialog
        review = dict(config="network", values=dict(proto="static", ipaddr="192.168.1.1",
                                                   netmask="255.255.255.0"))
        dialog = RouterConfigDialog(review)
        self.addCleanup(dialog.deleteLater)
        editor = dialog.controls["netmask"]
        self.assertEqual(editor.insertPolicy(), QComboBox.InsertPolicy.NoInsert)
        count = editor.count()
        editor.setEditText("255.255.252.0")
        QTest.keyClick(editor.lineEdit(), Qt.Key_Return)
        self.assertEqual(editor.currentText(), "255.255.252.0")
        self.assertEqual(editor.count(), count)
