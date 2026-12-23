"""Read-only admission checks for a Linux build host, per release variant.

linux_debian admits two profiles: the reviewed private CPython 3.10 / Qt 6.3.2
build, and the Debian 13 (trixie) system CPython 3.13 / Qt 6.8.2 build.
linux_mint admits the Ubuntu 22.04 (Linux Mint 21 base, also runs on Mint 22)
system CPython 3.10 with the same pinned Qt 6.3.2 wheel set.
Windows requirements stay unchanged."""
import argparse
import json
from pathlib import Path
import platform
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.linux_variants import get_variant
# This Linux profile changes only after wheel and native SDK review.
REVIEWED_QT_VERSION = "6.3.2"
# Debian 13 (trixie) system Qt, shipped as python3-pyside6 6.8.2.1 / Qt 6.8.2.
SYSTEM_QT_VERSION = "6.8.2"
SYSTEM_PYTHON = (3, 13)
PROBE = r'''
import importlib, importlib.metadata, json, sys
requirements = json.loads(sys.argv[1])
errors = []
versions = {}
def _base(version):
    return '.'.join(str(version).split('.')[:3])
for name, expected in requirements.items():
    try:
        actual = importlib.metadata.version(name)
        versions[name] = actual
        if _base(actual) != _base(expected):
            errors.append(f'{name}: expected {expected}, found {actual}')
    except importlib.metadata.PackageNotFoundError:
        errors.append(f'{name}: not installed')
for name in ('ssl', 'sqlite3', 'bz2', 'lzma', 'ctypes', 'zlib',
             'PySide6.QtCore', 'PySide6.QtGui', 'PySide6.QtWidgets',
             'PySide6.QtNetwork', 'paramiko', 'cryptography', 'bcrypt',
             'nacl', 'invoke', 'cffi', 'requests', 'py7zr', 'secretstorage', 'jeepney'):
    try:
        importlib.import_module(name)
    except Exception as exc:
        errors.append(f'{name}: {type(exc).__name__}: {exc}')
try:
    from pathlib import Path
    from PySide6.QtCore import QLibrary, QLibraryInfo, qVersion
    if '.'.join(qVersion().split('.')[:3]) != '.'.join(requirements['PySide6'].split('.')[:3]):
        errors.append('Qt runtime does not match the pinned PySide6 version')
    plugin = QLibrary(str(Path(QLibraryInfo.path(QLibraryInfo.PluginsPath)) / 'platforms/libqxcb.so'))
    if not plugin.load():
        errors.append('Qt xcb platform dependencies: ' + plugin.errorString())
    else:
        plugin.unload()
except ImportError:
    pass
print(json.dumps({'versions': versions, 'errors': errors}))
'''


def host_errors(system, release, version, implementation, machine, variant=None):
    variant = get_variant(variant)
    errors = []
    if variant['name'] == 'linux_mint':
        if system != 'Linux':
            errors.append('Run on the Ubuntu 22.04 / Linux Mint 21 or 22 Linux build host.')
        release_id = release.get('ID')
        release_version = release.get('VERSION_ID') or ''
        mint_ok = release_id == 'linuxmint' and release_version.split('.')[0] in ('21', '22')
        ubuntu_ok = release_id == 'ubuntu' and release_version in ('22.04', '24.04')
        if not (mint_ok or ubuntu_ok):
            errors.append('The linux_mint build target is Linux Mint 21/22 (built on Ubuntu 22.04 for Mint 21, or Ubuntu 24.04 for Mint 22 only), not another derivative.')
        if implementation != 'CPython' or tuple(version[:2]) != (3, 10):
            errors.append('Use CPython 3.10 (Ubuntu 22.04 / Mint 21 system Python, or a standalone 3.10 on Ubuntu 24.04); do not replace system Python.')
        if machine.lower() not in ('x86_64', 'amd64'):
            errors.append('The confirmed linux_mint target requires Intel/AMD x86-64.')
        return errors
    if system != 'Linux':
        errors.append('Run on the Debian 12 or 13 Linux build host.')
    if release.get('ID') != 'debian' or release.get('VERSION_ID') not in ('12', '13'):
        errors.append('The build target is Debian 12 or 13, not a derivative.')
    if implementation != 'CPython' or tuple(version[:2]) not in ((3, 10), SYSTEM_PYTHON):
        errors.append('Use a private CPython 3.10, or the Debian 13 system CPython 3.13; do not replace system Python.')
    elif tuple(version[:2]) == (3, 10) and (len(version) < 3 or version[2] < 22):
        errors.append('Use CPython 3.10.22 or a reviewed newer 3.10 patch; earlier security fixes are required.')
    if machine.lower() not in ('x86_64', 'amd64'):
        errors.append('The confirmed Debian target requires Intel/AMD x86-64.')
    return errors


def pinned_requirements(path):
    result, visited = {}, set()
    def load(source):
        source = source.resolve()
        if source in visited:
            raise ValueError('Recursive or repeated dependency include.')
        visited.add(source)
        for line in source.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if line.startswith('-r '):
                name = line[3:].strip()
                if not name or Path(name).name != name or '/' in name or chr(92) in name:
                    raise ValueError('Dependency includes must be local filenames.')
                load(source.parent / name)
                continue
            match = re.fullmatch(r'([A-Za-z0-9_.-]+)==([^\s;]+)', line)
            if match is None:
                raise ValueError('Expected an exact dependency pin: ' + line)
            if match[1].lower() in {name.lower() for name in result}:
                raise ValueError('Duplicate dependency: ' + match[1])
            result[match[1]] = match[2]
    load(path)
    if result.get('PySide6') != REVIEWED_QT_VERSION:
        raise ValueError('Review the runtime profile before changing PySide6.')
    return result


def probe_dependencies(requirements, timeout=45):
    try:
        process = subprocess.run(
            [sys.executable, '-I', '-c', PROBE, json.dumps(requirements)],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=timeout)
    except subprocess.TimeoutExpired:
        return {'versions': {}, 'errors': ['Dependency import probe timed out.']}
    if process.returncode:
        return {'versions': {}, 'errors': [
            f'Dependency probe exited with {process.returncode}: {process.stderr[-4000:]}']}
    try:
        report = json.loads(process.stdout)
        if not isinstance(report['versions'], dict) or not isinstance(report['errors'], list):
            raise ValueError('Invalid dependency report')
        return report
    except (ValueError, KeyError, TypeError):
        return {'versions': {}, 'errors': ['Dependency probe returned an invalid report.']}


def inspect_runtime(variant=None):
    variant = get_variant(variant)
    try:
        release = platform.freedesktop_os_release() if sys.platform.startswith('linux') else {}
    except OSError:
        release = {}
    host = {'system': platform.system(), 'release': release,
            'python': list(sys.version_info[:3]), 'implementation': platform.python_implementation(),
            'architecture': platform.machine(), 'executable': sys.executable}
    errors = host_errors(host['system'], release, host['python'],
                         host['implementation'], host['architecture'], variant['name'])
    report = {'stage': 'runtime-admission', 'variant': variant['name'], 'host': host, 'versions': {}, 'errors': errors,
              'application_validated': False}
    if not errors:
        requirements = pinned_requirements(ROOT / variant['requirements'])
        if variant['name'] == 'linux_debian' and release.get('VERSION_ID') == '13' and tuple(host['python'][:2]) == SYSTEM_PYTHON:
            # Debian 13 system packages replace the pinned wheel set; only the
            # Qt version is still checked, by importability plus qVersion().
            requirements = {'PySide6': SYSTEM_QT_VERSION}
        report.update(probe_dependencies(requirements))
    report['ready'] = not report['errors']
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, help='Optional JSON evidence file')
    parser.add_argument('--variant', default='linux_debian',
                        choices=('linux_debian', 'linux_mint'),
                        help='Linux release variant to admit (default: linux_debian)')
    args = parser.parse_args(argv)
    try:
        report = inspect_runtime(args.variant)
    except (OSError, ValueError) as exc:
        report = {'stage': 'runtime-admission', 'ready': False,
                  'application_validated': False, 'errors': [str(exc)]}
    text = json.dumps(report, indent=2, ensure_ascii=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text + '\n', encoding='utf-8')
    print(text)
    return 0 if report['ready'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
