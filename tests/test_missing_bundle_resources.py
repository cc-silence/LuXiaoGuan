"""A signed but absent local bundle can fall through, unreadable data cannot."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from modules.capture_services.openwrt.common_bundle_repository import CommonBundleRepository
from modules.capture_services.openwrt.common_bundle_installer import install_from_local
from modules.capture_services.openwrt.installation_sources import install_with_sources
from modules.capture_services.openwrt.signal_manager import SignalError
from tests.test_common_offline_bundle import fixture


class MissingBundleResourcesTests(unittest.TestCase):
    def setup_repository(self, root, kind='common', apk=False):
        f = fixture(root / 'source', kind=kind, apk=apk)
        target = root / 'resources'
        target.mkdir()
        (target / 'current.json').write_bytes(f.envelope)
        return f, CommonBundleRepository(target, f.public, kind)

    def test_signed_missing_resources_use_router_then_computer(self):
        for kind in ('common', 'capture'):
            for apk in (False, True):
                with self.subTest(kind=kind, apk=apk), TemporaryDirectory() as folder:
                    f, repo = self.setup_repository(Path(folder), kind, apk)
                    wanted = ('tmux',) if kind == 'common' else ('reaver',)
                    order = []
                    manager, tell = Mock(), Mock()
                    def local():
                        order.append('local')
                        return install_from_local(manager, wanted, f.device, None, True, Event(), tell, repository=repo)
                    def online():
                        order.append('router')
                        raise SignalError('offline_retry', 'network unavailable')
                    source = install_with_sources(local, online, lambda: order.append('computer'), tell)
                    self.assertEqual(order, ['local', 'router', 'computer'])
                    self.assertTrue(source)
                    manager._execute_stage.assert_not_called()
                    manager._install_offline.assert_not_called()
                    self.assertEqual((repo.root / 'current.json').read_bytes(), f.envelope)

    def test_missing_download_still_considers_builtin_base(self):
        with TemporaryDirectory() as folder:
            f, repo = self.setup_repository(Path(folder))
            with patch('modules.capture_services.openwrt.common_bundle_installer.CommonBundleRepository', return_value=repo), \
                 patch('modules.capture_services.openwrt.builtin_base_installer.install_builtin', return_value=True) as builtin:
                online, computer = Mock(), Mock()
                install_with_sources(lambda: install_from_local(Mock(), ('wpa-cli',), f.device, None, True, Event(), Mock()),
                                     online, computer, Mock())
                builtin.assert_called_once()
                online.assert_not_called()
                computer.assert_not_called()

    def test_valid_bundle_ignores_unrelated_unmanaged_date_directory(self):
        from modules.capture_services.openwrt.common_bundle_download import prepare_archive
        with TemporaryDirectory() as folder:
            f, repo = self.setup_repository(Path(folder))
            prepare_archive(f.archive, f.envelope, repo.root, Event(), public_key=f.public)
            (repo.root / 'versions' / '20000101-01').mkdir()
            self.assertIsNotNone(repo.profile(f.device))

    def test_corruption_links_and_permission_do_not_fall_through(self):
        cases = ('versions_file', 'legacy_file', 'bad_marker', 'missing_marker',
                 'short_link', 'dangling_link', 'catalog_missing', 'bad_signature', 'permission')
        for case in cases:
            with self.subTest(case=case), TemporaryDirectory() as folder:
                f, repo = self.setup_repository(Path(folder))
                versions = repo.root / 'versions'
                if case == 'versions_file':
                    versions.write_text('invalid', encoding='utf-8')
                else:
                    versions.mkdir()
                short = versions / '20261212-01'
                if case == 'legacy_file':
                    (versions / f.payload['sha256']).write_text('invalid', encoding='utf-8')
                elif case in ('bad_marker', 'missing_marker'):
                    short.mkdir()
                    if case == 'bad_marker':
                        (short / 'revision.json').write_text('{', encoding='utf-8')
                elif case in ('short_link', 'dangling_link'):
                    destination = repo.root / 'elsewhere'
                    if case == 'short_link':
                        destination.mkdir()
                    short.symlink_to(destination, target_is_directory=True)
                elif case == 'catalog_missing':
                    (versions / f.payload['sha256']).mkdir()
                elif case == 'bad_signature':
                    envelope = json.loads(f.envelope)
                    envelope['payload']['size'] += 1
                    (repo.root / 'current.json').write_text(json.dumps(envelope), encoding='utf-8')
                online, computer = Mock(), Mock()
                def local():
                    return install_from_local(Mock(), ('tmux',), f.device, None, True, Event(), Mock(), repository=repo)
                if case == 'permission':
                    with patch.object(Path, 'lstat', side_effect=PermissionError('denied')):
                        with self.assertRaises(SignalError):
                            install_with_sources(local, online, computer, Mock())
                else:
                    with self.assertRaises(Exception):
                        install_with_sources(local, online, computer, Mock())
                online.assert_not_called()
                computer.assert_not_called()
