"""Local backup picker defaults; platform simulations are not desktop acceptance."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication, QWidget

from modules.main_pages.packet_capture.openwrt import maintenance_actions as actions_module
from modules.main_pages.packet_capture.openwrt import backup_filenames
from modules.platform_services import runtime


class BackupDesktopDefaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.desktop = self.root / '\u684c\u9762 \u5907\u4efd'
        self.page = QWidget()
        self.addCleanup(self.page.deleteLater)
        device = SimpleNamespace(model='Router A', hostname='router',
                                 distribution='OpenWrt', version='23.05.5')
        ssh = SimpleNamespace(connected=True, _client=object(), host_fingerprint='fingerprint')
        self.page.manager = SimpleNamespace(manager=SimpleNamespace(ssh=ssh), submit=Mock())
        self.page.capture_service = SimpleNamespace(
            openwrt_snapshot=SimpleNamespace(device=device), is_busy=False)
        self.page._message = Mock()
        self.page._sync = Mock()
        self.actions = actions_module.MaintenanceActions(self.page)
        clock = patch.object(backup_filenames, 'datetime')
        clock.start().now.return_value = datetime(2026, 12, 11, 12, 34, 56)
        self.addCleanup(clock.stop)
        self.picker_patch = patch.object(actions_module.QFileDialog, 'getSaveFileName',
                                        return_value=('', ''))
        self.picker = self.picker_patch.start()
        self.addCleanup(self.picker_patch.stop)

    def expected_name(self, before=False):
        title = ('\u914d\u7f6e\u5907\u4efd' if not before else
                 '\u6267\u884c' + ('\u64cd\u4f5c' if before is True else before) +
                 '\u524d\u5907\u4efd')
        return title + '_Router A_router_OpenWrt_23.05.5_20261211_123456.tar.gz'

    def test_linux_uses_localized_system_desktop_and_existing_names(self):
        with patch.object(runtime, 'current_os', return_value=runtime.LINUX), \
                patch.object(QStandardPaths, 'writableLocation',
                             return_value=str(self.desktop)) as lookup:
            for before in (False, True, '\u6062\u590d\u914d\u7f6e', '\u6062\u590d\u51fa\u5382\u8bbe\u7f6e'):
                with self.subTest(before=before):
                    self.assertIsNone(self.actions._destination(before))
                    self.assertEqual(self.picker.call_args.args[2],
                                     str(self.desktop / self.expected_name(before)))
            lookup.assert_called_with(QStandardPaths.DesktopLocation)
        self.assertFalse(self.desktop.exists())

    def test_windows_keeps_original_filename_without_desktop_lookup(self):
        with patch.object(runtime, 'current_os', return_value=runtime.WINDOWS), \
                patch.object(actions_module, 'user_desktop_directory') as lookup:
            for before in (False, True, '\u6062\u590d\u914d\u7f6e', '\u6062\u590d\u51fa\u5382\u8bbe\u7f6e'):
                with self.subTest(before=before):
                    self.assertIsNone(self.actions._destination(before))
                    self.assertEqual(self.picker.call_args.args[2], self.expected_name(before))
            lookup.assert_not_called()

    def test_missing_device_still_uses_existing_timestamp_name(self):
        self.page.capture_service.openwrt_snapshot = None
        with patch.object(runtime, 'current_os', return_value=runtime.LINUX), \
                patch.object(actions_module, 'user_desktop_directory', return_value=self.desktop):
            self.actions._destination()
        self.assertEqual(self.picker.call_args.args[2], str(
            self.desktop / '\u914d\u7f6e\u5907\u4efd_20261211_123456.tar.gz'))

    def test_user_chosen_directory_and_archive_suffix_are_preserved(self):
        with patch.object(runtime, 'current_os', return_value=runtime.LINUX), \
                patch.object(actions_module, 'user_desktop_directory', return_value=self.desktop):
            for name, expected in (('chosen', 'chosen.tar.gz'),
                                   ('chosen.tgz', 'chosen.tgz'),
                                   ('chosen.TAR.GZ', 'chosen.TAR.GZ')):
                with self.subTest(name=name):
                    self.picker.return_value = (str(self.root / name), '')
                    self.assertEqual(self.actions._destination(), (str(self.root / expected), None))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cancel_manual_backup_submits_no_work(self):
        with patch.object(runtime, 'current_os', return_value=runtime.LINUX), \
                patch.object(actions_module, 'user_desktop_directory', return_value=self.desktop), \
                patch('modules.main_pages.packet_capture.openwrt.router_login_prompt.require_router_login',
                      return_value=True):
            self.actions.start('backup')
        self.page.manager.submit.assert_not_called()
        self.page._message.assert_not_called()
        self.assertFalse(self.actions.active)

    def test_cancel_pre_operation_backup_does_not_apply_restore_or_reset(self):
        with patch.object(runtime, 'current_os', return_value=runtime.LINUX), \
                patch.object(actions_module, 'user_desktop_directory', return_value=self.desktop), \
                patch.object(actions_module, 'MaintenanceReviewDialog') as dialog:
            review_dialog = dialog.return_value
            review_dialog.Accepted = 1
            review_dialog.exec.return_value = 1
            review_dialog.backup_requested = True
            for operation in ('restore', 'reset'):
                with self.subTest(operation=operation):
                    self.actions.pending['preview'] = ('preview', self.actions._identity())
                    self.assertTrue(self.actions.completed('preview', {'operation': operation}))
                    self.page.manager.submit.assert_not_called()
                    self.assertFalse(self.actions.active)
            self.assertEqual(self.picker.call_count, 2)
        self.page._message.assert_not_called()


if __name__ == '__main__':
    unittest.main()
