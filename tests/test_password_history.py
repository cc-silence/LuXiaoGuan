"""Durable per-signal deduplication without storing credentials in the database."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import patch
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from modules.capture_services.openwrt.password_history import PasswordAttemptHistory,clear_history
from modules.capture_services.backends.openwrt_backend import _record_password_failure

class PasswordHistoryTests(unittest.TestCase):
    def test_reopen_dedup_target_isolation_and_clear_preserve_other_files(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'history.db';key=b'k'*32
            target=NS(bssid='02:11:22:33:44:55',ssid='private-ssid')
            other=NS(bssid='02:11:22:33:44:66',ssid='private-ssid')
            with PasswordAttemptHistory(path,key=key) as history:
                history.mark(target,'private-password');history.mark(target,'private-password')
                self.assertEqual(history.count,1);self.assertFalse(history.contains(other,'private-password'))
            with PasswordAttemptHistory(path,key=key) as history:self.assertTrue(history.contains(target,'private-password'))
            self.assertNotIn(b'private-password',path.read_bytes());self.assertNotIn(b'private-ssid',path.read_bytes())
            keep=Path(folder)/'dictionary.txt';keep.write_text('keep',encoding='utf-8')
            self.assertEqual(clear_history(path),1);self.assertEqual(keep.read_text(),'keep')
            with PasswordAttemptHistory(path,key=key) as history:self.assertFalse(history.contains(target,'private-password'))

    def test_missing_file_key_migrates_and_clears_old_fingerprints(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'history.db';target=NS(bssid='02:11:22:33:44:55',ssid='fixture')
            with PasswordAttemptHistory(path,key=b'k'*32) as history:history.mark(target,'candidate')
            with patch('modules.platform_services.credentials.read_generic_password',side_effect=AssertionError('keyring read')),patch('modules.platform_services.credentials.write_generic_password',side_effect=AssertionError('keyring write')):
                with PasswordAttemptHistory(path) as history:
                    self.assertEqual(history.count,0)
                    self.assertFalse(history.contains(target,'candidate'))
                with PasswordAttemptHistory(path) as history:
                    self.assertEqual(history.count,0)

    def test_file_key_is_created_verified_and_reused_without_system_storage(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'history.db';target=NS(bssid='02:11:22:33:44:55',ssid='fixture')
            key_path=path.with_name('password-attempt-history.key')
            with patch('modules.platform_services.credentials.read_generic_password',side_effect=AssertionError('keyring read')),patch('modules.platform_services.credentials.write_generic_password',side_effect=AssertionError('keyring write')):
                with PasswordAttemptHistory(path) as history:history.mark(target,'candidate')
                self.assertTrue(key_path.is_file())
                self.assertEqual(key_path.stat().st_size,64)
                with PasswordAttemptHistory(path) as history:
                    self.assertEqual(history.count,1)
                    self.assertTrue(history.contains(target,'candidate'))
            if os.name=='posix':
                self.assertEqual(key_path.parent.stat().st_mode & 0o777,0o700)
                self.assertEqual(key_path.stat().st_mode & 0o777,0o600)

    def test_concurrent_first_open_reuses_one_atomic_key(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'history.db'
            def open_history(unused):
                with PasswordAttemptHistory(path) as history:return history._key
            with ThreadPoolExecutor(max_workers=12) as workers:
                keys=tuple(workers.map(open_history,range(24)))
            self.assertEqual(len(set(keys)),1)
            self.assertEqual(len(keys[0]),32)
            with PasswordAttemptHistory(path) as history:self.assertEqual(history._key,keys[0])

    @unittest.skipUnless(os.name=='posix','POSIX permission check')
    def test_existing_key_and_parent_permissions_are_restricted(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'history.db';key_path=path.with_name('password-attempt-history.key')
            with PasswordAttemptHistory(path) as history:expected=history._key
            os.chmod(path.parent,0o755);os.chmod(key_path,0o644)
            with PasswordAttemptHistory(path) as history:self.assertEqual(history._key,expected)
            self.assertEqual(path.parent.stat().st_mode & 0o777,0o700)
            self.assertEqual(key_path.stat().st_mode & 0o777,0o600)

    def test_corrupt_file_key_fails_explicitly(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'history.db'
            key_path=path.with_name('password-attempt-history.key')
            key_path.write_text('invalid',encoding='ascii')
            with self.assertRaisesRegex(RuntimeError,'invalid length|invalid'):
                PasswordAttemptHistory(path)

    def test_password_failure_diagnostic_has_safe_stage_and_redacted_message(self):
        class Journal:
            def record(self,event,**fields):self.row=dict(event=event,**fields)
        journal=Journal()
        _record_password_failure(journal,RuntimeError('password=fixture-secret SSID=fixture-network'))
        from modules.capture_services.openwrt.operation_diagnostics import _fields
        row=_fields(journal.row)
        self.assertEqual(row['exception_type'],'RuntimeError')
        self.assertEqual(row['stage'],'execute_or_restore')
        self.assertIn('error_message',row)
        self.assertNotIn('fixture-secret',row['error_message'])
        self.assertNotIn('fixture-network',row['error_message'])

    def test_password_failure_diagnostic_does_not_keep_local_paths(self):
        class Journal:
            def record(self,event,**fields):self.row=dict(event=event,**fields)
        journal=Journal();local_path=r'C:\Users\fixture-user\private\password-attempt-history.key'
        _record_password_failure(journal,OSError(13,'permission denied',local_path))
        from modules.capture_services.openwrt.operation_diagnostics import _fields
        row=_fields(journal.row)
        self.assertNotIn(local_path,str(row))
        self.assertEqual(row['exception_type'],'PermissionError')
        self.assertEqual(row['stage'],'execute_or_restore')

    def test_capacity_stops_instead_of_evicting_and_repeating_old_candidates(self):
        with TemporaryDirectory() as folder,patch('modules.capture_services.openwrt.password_history.MAX_RECORDS',1):
            with PasswordAttemptHistory(Path(folder)/'history.db',key=b'k'*32) as history:
                target=NS(bssid='02:11:22:33:44:55',ssid='fixture');history.mark(target,'first-pass')
                with self.assertRaises(RuntimeError):history.mark(target,'second-pass')
                self.assertTrue(history.contains(target,'first-pass'))
