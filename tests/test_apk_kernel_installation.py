"""PC-assisted ZeroTier retains exact kernel identity and native install guards."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from modules.capture_services.openwrt import apk_kernel_feed as kernel
from modules.capture_services.openwrt import apk_package_feed as feed
from modules.capture_services.openwrt.apk_offline import ApkOfflineInstaller
from modules.capture_services.openwrt.signal_manager import SignalError
from tests.test_apk_target_repository import RepositoryFixture, DEVICE, TARGET_ROOT, ARCH_ROOT, digest
from tests.test_apk_kernel_feed import VERSION, TUN_VERSION, KMOD_PATH, RUNNING, snapshot


class InstallationFixture(RepositoryFixture):
    def __init__(self):
        super().__init__()
        self.rows['target']['kernel'] = VERSION
        self.rows['packages']['zerotier'] = '1.14.2-r1'
        self.rows['kmods'] = {'kmod-tun': TUN_VERSION}
        self.objects[TARGET_ROOT + KMOD_PATH + 'packages.adb'] = b'native-index:kmods'
        self.module = b'exact-tun-package'
        self.filename = feed.package_filename('kmod-tun', TUN_VERSION)
        self.objects[TARGET_ROOT + KMOD_PATH + self.filename] = self.module
        self.objects[TARGET_ROOT + 'sha256sums'] += (
            digest(b'native-index:kmods') + ' *' + KMOD_PATH + 'packages.adb\n' +
            digest(self.module) + ' *' + KMOD_PATH + self.filename + '\n').encode()
        zero = b'zero-package'
        self.objects[ARCH_ROOT + 'packages/zerotier-1.14.2-r1.apk'] = zero
        self.objects[ARCH_ROOT + 'sha256sums'] += (
            digest(zero) + ' *packages/zerotier-1.14.2-r1.apk\n').encode()
        self.installed = snapshot(('kernel', VERSION))
        self.recheck = None
        self.probes = 0
        self.plan = [('kmod-tun', TUN_VERSION), ('zerotier', '1.14.2-r1')]
        self.cancel = None
        self.cancel_at = None

    def read_index(self, raw, **kwargs):
        rows = super().read_index(raw, **kwargs)
        for row in rows:
            row['architecture'] = DEVICE.package_architecture
            row['depends'] = ([dict(name='kernel', version=VERSION, match=0)]
                              if row['name'] == 'kmod-tun' else [])
        return rows

    def stage(self, name, command, *_):
        self.commands.append((name, command))
        if name == 'apk_kernel_packages':
            self.probes += 1
            return self.recheck if self.probes > 1 and self.recheck is not None else self.installed
        if name == 'apk_running_kernel':
            return RUNNING
        if name == 'apk_simulate_plan':
            return '\n'.join(f'({i}/{len(self.plan)}) Installing {name} ({version})'
                             for i, (name, version) in enumerate(self.plan, 1))
        return 'OK:'

    def fetch(self, url, **kwargs):
        if url == self.cancel_at:
            self.cancel.set()
            raise RuntimeError('request cancelled')
        return super().fetch(url, **kwargs)

    def install(self, root):
        installer = ApkOfflineInstaller(self.stage, fetch=self.fetch,
            uploader=lambda src, dst: self.uploads.append((dst, Path(src).read_bytes())))
        with patch.object(kernel, 'read_apk_index', side_effect=self.read_index), patch(
                'modules.capture_services.openwrt.apk_metadata.read_apk_index', side_effect=self.read_index):
            return installer.install(('zerotier',), DEVICE, root, self.cancel)


class KernelInstallationTests(unittest.TestCase):
    def test_missing_tun_installs_exact_verified_package_and_rechecks_live_identity(self):
        f = InstallationFixture()
        with TemporaryDirectory() as root:
            self.assertEqual(f.install(root), f.plan)
        self.assertEqual(f.probes, 2)
        self.assertTrue(any(dst.endswith('/kmods/' + f.filename) and raw == f.module for dst, raw in f.uploads))
        commands = [name for name, _ in f.commands]
        self.assertEqual(commands[-2:], ['apk_install', 'apk_cleanup'])
        self.assertTrue(any('kmods/packages.adb' in cmd for name, cmd in f.commands if name == 'apk_repos'))
        install = next(cmd for name, cmd in f.commands if name == 'apk_install')
        self.assertNotIn('--force', install)
        self.assertNotIn('--allow-untrusted', install)

    def test_existing_tun_does_not_fetch_or_upload_a_kernel_repository(self):
        f = InstallationFixture()
        f.installed = snapshot(('kernel', VERSION), ('kmod-tun', TUN_VERSION))
        f.plan = [('zerotier', '1.14.2-r1')]
        with TemporaryDirectory() as root:
            f.install(root)
        self.assertEqual(f.probes, 1)
        self.assertFalse(any('/kmods/' in url for url in f.requested))
        self.assertFalse(any('/kmods/' in dst for dst, _ in f.uploads))
        self.assertIn('apk_install', [name for name, _ in f.commands])

    def test_unexpected_kernel_components_or_versions_prevent_all_package_transfers(self):
        for item in (('kernel', VERSION), ('kmod-mac80211', '1'), ('kmod-tun', 'wrong')):
            with self.subTest(item=item), TemporaryDirectory() as root:
                f = InstallationFixture()
                f.plan.insert(0, item)
                with self.assertRaises(ValueError):
                    f.install(root)
                self.assertFalse(any(dst.endswith('.apk') for dst, _ in f.uploads))
                self.assertNotIn('apk_install', [name for name, _ in f.commands])
                self.assertEqual(f.commands[-1][0], 'apk_cleanup')

    def test_changed_device_identity_prevents_actual_install(self):
        for changed in (snapshot(('kernel', VERSION.replace('f0a7', 'aaaa'))),
                        snapshot(('kernel', VERSION), ('kmod-tun', TUN_VERSION))):
            with self.subTest(changed=changed), TemporaryDirectory() as root:
                f = InstallationFixture()
                f.recheck = changed
                with self.assertRaises(ValueError):
                    f.install(root)
                self.assertNotIn('apk_install', [name for name, _ in f.commands])
                self.assertEqual(f.commands[-1][0], 'apk_cleanup')

    def test_kernel_network_or_hash_failure_never_installs(self):
        for fault in ('index_missing', 'package_bad', 'hash_wrong_abi'):
            with self.subTest(fault=fault), TemporaryDirectory() as root:
                f = InstallationFixture()
                if fault == 'index_missing':
                    del f.objects[TARGET_ROOT + KMOD_PATH + 'packages.adb']
                elif fault == 'package_bad':
                    f.objects[TARGET_ROOT + KMOD_PATH + f.filename] = b'corrupt'
                else:
                    f.objects[TARGET_ROOT + 'sha256sums'] = f.objects[TARGET_ROOT + 'sha256sums'].replace(
                        (KMOD_PATH + f.filename).encode(), ('kmods/other-abi/' + f.filename).encode())
                with self.assertRaises((RuntimeError, ValueError)):
                    f.install(root)
                self.assertFalse(any(dst.endswith('.apk') for dst, _ in f.uploads))
                self.assertNotIn('apk_install', [name for name, _ in f.commands])
                self.assertEqual(f.commands[-1][0], 'apk_cleanup')

    def test_cancel_during_kernel_or_package_download_reports_cancelled_and_cleans_up(self):
        for suffix in ('sha256sums', KMOD_PATH + 'packages.adb', KMOD_PATH + feed.package_filename('kmod-tun', TUN_VERSION)):
            with self.subTest(suffix=suffix), TemporaryDirectory() as root:
                f = InstallationFixture()
                f.cancel, f.cancel_at = Event(), TARGET_ROOT + suffix
                with self.assertRaises(SignalError) as error:
                    f.install(root)
                self.assertEqual(error.exception.code, 'cancelled')
                self.assertNotIn('apk_install', [name for name, _ in f.commands])
                self.assertEqual(f.commands[-1][0], 'apk_cleanup')

    def test_kmod_hash_accepts_only_exact_abi_path_and_tun_package(self):
        f = InstallationFixture()
        p = feed.ApkPackage('kmod-tun', TUN_VERSION, TARGET_ROOT + KMOD_PATH, 'kmods')
        f.objects[TARGET_ROOT + 'sha256sums'] += ('0' * 64 + ' *kmods/other/' + f.filename + '\n').encode()
        self.assertEqual(feed.fetch_package_sha256sums(f.fetch, [p]), {('kmods', f.filename): digest(f.module)})
        for base in (p.base_url.replace('25.12.6', '25.12-SNAPSHOT'),
                     p.base_url.replace('downloads.openwrt.org', 'unknown.invalid'),
                     TARGET_ROOT + 'kmods/../'):
            with self.subTest(base=base), self.assertRaises(ValueError):
                feed.fetch_package_sha256sums(f.fetch, [feed.ApkPackage(p.name, p.version, base, 'kmods')])
        with self.assertRaises(ValueError):
            feed.fetch_package_sha256sums(f.fetch, [feed.ApkPackage('kmod-other', p.version, p.base_url, 'kmods')])

    def test_same_name_other_version_cannot_shadow_native_exact_plan(self):
        f = InstallationFixture()
        f.rows['target']['zerotier'] = 'older'
        with TemporaryDirectory() as root:
            f.install(root)
        self.assertIn(ARCH_ROOT + 'packages/zerotier-1.14.2-r1.apk', f.requested)
        self.assertNotIn(TARGET_ROOT + 'packages/zerotier-older.apk', f.requested)


if __name__ == '__main__':
    unittest.main()
