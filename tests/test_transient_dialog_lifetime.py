"""One-shot modal dialogs release widgets after returning their result."""
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, Qt
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from tests.test_standalone import APP
from modules.common_widgets.common_dialogs import (
    ConfirmDialog, MessageDialog, exec_confirm_with_countdown,
)


class TransientDialogLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.owner = QWidget()
        self.owner.show()
        self.addCleanup(self.owner.deleteLater)

    def drain_deletes(self):
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        APP.processEvents()

    def test_repeated_messages_leave_no_parent_owned_dialogs(self):
        for _ in range(8):
            dialog = MessageDialog("Result", "Completed", self.owner)
            QMetaObject.invokeMethod(dialog.ok_button, "click", Qt.QueuedConnection)
            self.assertEqual(dialog.exec(), dialog.Accepted)
            self.drain_deletes()
            self.assertFalse(isValid(dialog))
        self.assertEqual(self.owner.findChildren(MessageDialog), [])

    def test_confirmation_result_is_readable_before_deferred_release(self):
        dialog = ConfirmDialog("Confirm", "Continue?", self.owner,
                               remember_option_text="Remember", cancel_text="Cancel")
        dialog.remember_option.setChecked(True)
        QMetaObject.invokeMethod(dialog.no_button, "click", Qt.QueuedConnection)
        self.assertEqual(dialog.exec(), dialog.ActionNo)
        self.assertTrue(dialog.remember_checked)
        self.assertTrue(dialog.secondary_selected)
        self.assertTrue(dialog.remember_option.isChecked())
        self.drain_deletes()
        self.assertFalse(isValid(dialog))

    def test_countdown_cleanup_runs_before_widgets_are_released(self):
        dialog = ConfirmDialog("Confirm", "Continue?", self.owner)
        QMetaObject.invokeMethod(dialog.no_button, "click", Qt.QueuedConnection)
        self.assertEqual(exec_confirm_with_countdown(dialog), dialog.Rejected)
        self.assertEqual(dialog.yes_button.text(), "\u786e\u5b9a")
        self.drain_deletes()
        self.assertFalse(isValid(dialog))
