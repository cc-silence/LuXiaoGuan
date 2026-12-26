"""Source-controlled application versions for each supported platform."""
import json
import platform
from pathlib import Path
import sys

WINDOWS_VERSION = '1.3.11_alpha'
LINUX_DEBIAN_VERSION = '1.3.9_alpha'
LINUX_MINT_VERSION = '1.3.8_alpha'

_LINUX_VERSIONS = {
    'linux_debian': LINUX_DEBIAN_VERSION,
    'linux_mint': LINUX_MINT_VERSION,
}


def version_for(platform_name, variant=None):
    """Return the committed version for Windows or an explicit Linux variant."""
    if platform_name == 'windows':
        return WINDOWS_VERSION
    if platform_name == 'linux':
        if variant not in _LINUX_VERSIONS:
            raise ValueError('A supported Linux release variant is required')
        return _LINUX_VERSIONS[variant]
    raise ValueError('Unsupported application platform')


def _bundled_linux_variant():
    """Read the package identity written by the Linux release builder."""
    candidates = []
    if getattr(sys, 'frozen', False):
        executable_root = Path(sys.executable).resolve().parent
        candidates.extend((executable_root / 'resources/app-update-baseline.json',
                           Path(getattr(sys, '_MEIPASS', executable_root)) /
                           'resources/app-update-baseline.json'))
    else:
        candidates.append(Path(__file__).resolve().parents[1] /
                          'resources/app-update-baseline.json')
    for path in candidates:
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            continue
        variant = value.get('variant') if isinstance(value, dict) else None
        if variant in _LINUX_VERSIONS:
            return variant
    return None


def runtime_version():
    """Resolve APP_VERSION for this source run or the package's own identity."""
    if sys.platform == 'win32':
        return WINDOWS_VERSION
    if platform.system() != 'Linux':
        return WINDOWS_VERSION
    variant = _bundled_linux_variant()
    if variant is None:
        try:
            from modules.platform_services.linux_update_admission import _os_variant
            variant = _os_variant(platform.freedesktop_os_release())
        except (AttributeError, OSError):
            variant = None
    # Generic Linux source trees have no package marker; Debian is the
    # established/default Linux variant and keeps direct source runs usable.
    return _LINUX_VERSIONS.get(variant, LINUX_DEBIAN_VERSION)
