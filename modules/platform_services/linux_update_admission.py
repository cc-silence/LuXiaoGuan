"""Enable Linux updates only in a native-tested frozen candidate package.

Admission is per release variant: a linux_debian package updates only on
Debian 12/13 with its reviewed Python (private 3.10.22+ or Debian 13 system
3.13), and a linux_mint package only on Linux Mint 21/22 with the Mint
build Python (Ubuntu 22.04 system CPython 3.10.12 or a newer 3.10 patch).
The package variant comes from its bundled baseline; pre-variant packages
are Debian builds. Testing-code/alpha eligibility is loaded by the
presenter only when this admission passes, so Mint alpha follows the same
gate as stable.
"""
import json
import os
from pathlib import Path
import platform
import sys

ADMISSION = 'resources/linux-update-admission.json'
BASELINE = 'resources/app-update-baseline.json'
NATIVE_MODULES = ('tests.test_linux_transaction', 'tests.test_linux_update_files',
                  'tests.test_linux_update_process', 'tests.test_linux_update_worker',
                  'tests.test_linux_recovery_launcher', 'tests.test_linux_update_pipeline',
                  'tests.test_linux_user_install', 'tests.test_linux_update_handoff',
                  'tests.test_linux_update_desktop', 'tests.test_linux_full_package')


def _os_variant(release):
    """Release variant this OS belongs to, or None when unsupported."""
    release = release or {}
    release_id = release.get('ID')
    version = str(release.get('VERSION_ID') or '')
    if release_id == 'debian' and version in ('12', '13'):
        return 'linux_debian'
    if release_id == 'linuxmint' and version.split('.')[0] in ('21', '22'):
        return 'linux_mint'
    return None


def _python_supported(variant, version):
    version = tuple(version[:3])
    if variant == 'linux_mint':
        # Mint builds freeze the Ubuntu 22.04 / Mint 21 system CPython
        # 3.10.12 (or a newer reviewed 3.10 patch on the Mint 22 base).
        return version[:2] == (3, 10) and version >= (3, 10, 12)
    return version[:2] == (3, 13) or (
        version[:2] == (3, 10) and version >= (3, 10, 22))


def runtime_error(system, release, version, package_variant, has_pidfd=True):
    """Pure admission decision for tests; '' means the runtime is admitted."""
    if package_variant not in ('linux_debian', 'linux_mint'):
        return 'Linux updater native validation is not available for this package.'
    if system != 'Linux' or _os_variant(release) != package_variant:
        if package_variant == 'linux_mint':
            return 'Linux updates require the Linux Mint 21 or 22 runtime.'
        return 'Linux updates require the Debian 12 or 13 runtime.'
    if not _python_supported(package_variant, version) or not has_pidfd:
        return 'Linux update runtime prerequisites are unavailable.'
    return ''


def _package_variant(files):
    baseline = json.loads(files.read_bytes(BASELINE, 8 * 1024 * 1024))
    if not isinstance(baseline, dict):
        raise ValueError('Invalid bundled baseline')
    variant = baseline.get('variant')
    if variant is None:
        return 'linux_debian'  # Pre-variant packages were Debian builds.
    if variant not in ('linux_debian', 'linux_mint'):
        raise ValueError('Invalid bundled baseline variant')
    return variant


def unavailable_reason(root=None):
    if not getattr(sys, 'frozen', False):
        return 'Linux automatic updates require the packaged application.'
    root = Path(root or Path(sys.executable).parent).absolute()
    try:
        from .linux_recovery_launcher import LAUNCHER, verify_launcher
        from .linux_update_files import RootedFiles
        with RootedFiles(root) as files:
            package_variant = _package_variant(files)
            value = json.loads(files.read_bytes(ADMISSION, 65536))
            if files.state(ADMISSION)['mode'] != 0o644:
                raise ValueError('Invalid admission mode')
        # Admission records written before the variant split carry no
        # variant; the bundled baseline governs those packages.
        if value.get('variant') not in (None, package_variant):
            raise ValueError('Admission variant differs from the package baseline')
        try:
            release = platform.freedesktop_os_release()
        except OSError:
            release = {}
        error = runtime_error(platform.system(), release, sys.version_info,
                              package_variant, hasattr(os, 'pidfd_open'))
        if error:
            return error
        if (value.get('schema') != 1 or value.get('platform') != 'linux-x64'
                or value.get('protocol') != 1
                or value.get('native_checks_passed') is not True
                or set(value.get('modules', [])) != set(NATIVE_MODULES)):
            raise ValueError('Missing native update evidence')
        verify_launcher(root / LAUNCHER)
    except (OSError, ValueError, KeyError, TypeError):
        return 'Linux updater native validation is not available for this package.'
    return ''
