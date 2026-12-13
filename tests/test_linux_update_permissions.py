"""Stable diagnostics for rejected Linux update directory permissions."""
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from modules.app_update_services.failure_codes import failure_code, failure_text
from modules.app_update_services.linux_update_jobs import ownership


class LinuxUpdatePermissionsTests(unittest.TestCase):
    def check_directory(self, uid=1000, mode=0o755):
        store = SimpleNamespace(fd=42)
        info = SimpleNamespace(st_uid=uid, st_mode=stat.S_IFDIR | mode)
        with (patch('modules.app_update_services.linux_update_jobs.os.geteuid', return_value=1000, create=True),
              patch('modules.app_update_services.linux_update_jobs.os.fstat', return_value=info)):
            ownership(store)

    def test_current_user_safe_permissions_pass(self):
        for mode in (0o700, 0o750, 0o755):
            with self.subTest(mode=oct(mode)):
                self.check_directory(mode=mode)

    def test_different_owner_has_specific_diagnostic(self):
        with self.assertRaises(PermissionError) as raised:
            self.check_directory(uid=1001)
        self.assertEqual(failure_code(raised.exception), 'linux_update_owner_mismatch')
        self.assertIn('当前用户', failure_text(raised.exception))

    def test_group_or_other_write_is_rejected_with_specific_diagnostic(self):
        for mode in (0o775, 0o757, 0o777):
            with self.subTest(mode=oct(mode)), self.assertRaises(PermissionError) as raised:
                self.check_directory(mode=mode)
            self.assertEqual(failure_code(raised.exception), 'linux_update_unsafe_permissions')
            self.assertIn('同组或其他用户', failure_text(raised.exception))

    def test_ordinary_permission_error_retains_existing_classification(self):
        error = PermissionError('ordinary filesystem denial')
        self.assertEqual(failure_code(error), 'permission_denied')
        self.assertEqual(failure_text(error), '没有权限写入更新目录。')


if __name__ == '__main__':
    unittest.main()
