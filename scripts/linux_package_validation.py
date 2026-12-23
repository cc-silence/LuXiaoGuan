"""Verify an entire Unix ZIP against its baseline before native acceptance or signing."""
import json
from urllib.parse import parse_qsl, urlsplit
import zipfile
from modules.app_update_services.catalog import BASELINE
from modules.app_update_services.linux_install_plan import catalog_files
from modules.app_update_services.release_targets import normalize_linux_variant
from modules.release_identity import archive_root
from scripts.linux_release_layout import REQUIRED_RUNTIME_FILES, verify_zip
from modules.platform_services.linux_update_admission import ADMISSION, NATIVE_MODULES

CHANNEL_CONFIG = 'resources/app-update-channel.json'
_CHANNEL_VARIANTS = {
    'linux-x64': 'linux_debian',  # pre-split channel identity
    'linux_debian-x64': 'linux_debian',
    'linux_mint-x64': 'linux_mint',
}


def channel_config_variant(raw):
    """Variant declared by the bundled update-channel configuration.

    The configuration must name its channel explicitly in the manifest URL;
    a missing or unknown platform selector cannot be reconciled with the
    package variant and is rejected.
    """
    config = json.loads(raw)
    if not isinstance(config, dict):
        raise ValueError('Invalid bundled update channel configuration')
    url = config.get('manifest_url')
    if not isinstance(url, str):
        raise ValueError('Bundled update channel configuration has no manifest URL')
    selectors = [value for key, value in parse_qsl(urlsplit(url).query)
                 if key == 'platform']
    if len(selectors) != 1 or selectors[0] not in _CHANNEL_VARIANTS:
        raise ValueError('Bundled update channel configuration does not name a Linux variant channel')
    return _CHANNEL_VARIANTS[selectors[0]]


def verify_archive(archive, version, variant=None):
    """Verify the ZIP; when variant is given, reconcile package identity.

    The bundled baseline variant, the bundled channel configuration and
    the admission record must all agree with the expected variant (a
    missing baseline/admission variant is a legacy Debian package).
    """
    if variant is not None:
        variant = normalize_linux_variant(variant)
    with zipfile.ZipFile(archive) as zipped:
        prefix = archive_root(zipped.namelist()); info = zipped.getinfo(prefix + BASELINE)
        if info.file_size > 8 * 1024 * 1024:
            raise ValueError('Excessive Linux baseline')
        raw = zipped.read(info); catalog = json.loads(raw); entries = catalog_files(catalog)
        if catalog['version'] != version:
            raise ValueError('Linux archive version differs')
        baseline_variant = normalize_linux_variant(catalog.get('variant'))
        if variant is not None and baseline_variant != variant:
            raise ValueError('Linux archive baseline variant %s differs from expected %s'
                             % (baseline_variant, variant))
        required = REQUIRED_RUNTIME_FILES | {ADMISSION, CHANNEL_CONFIG}
        if not required.issubset(entries) or not any(
                n.startswith('resources/libpython3.10.so')
                or n.startswith('resources/libpython3.13.so') for n in entries):
            raise ValueError('Required Linux runtime resource is missing')
        for name in required:
            if entries[name]['kind'] != 'file':
                raise ValueError('Required Linux resource must be a file')
        if entries[CHANNEL_CONFIG]['size'] > 65536:
            raise ValueError('Excessive bundled update channel configuration')
        config_variant = channel_config_variant(zipped.read(prefix + CHANNEL_CONFIG))
        expected = variant if variant is not None else baseline_variant
        if config_variant != expected:
            raise ValueError('Linux archive channel configuration variant %s differs from %s'
                             % (config_variant, expected))
        for name in ('LuXiaoGuan', 'bin/router_terminal/libroutermanager_terminal.so'):
            with zipped.open(prefix + name) as source:
                header = source.read(20)
            if len(header) != 20 or header[:7] != b'\x7fELF\x02\x01\x01' or int.from_bytes(header[18:20], 'little') != 62:
                raise ValueError('Foreign Linux runtime binary')
        if entries[ADMISSION]['size'] > 65536:
            raise ValueError('Excessive updater admission')
        admission = json.loads(zipped.read(prefix + ADMISSION))
        if (admission.get('schema') != 1 or admission.get('protocol') != 1
                or admission.get('platform') != 'linux-x64'
                or admission.get('variant') not in (None, expected)
                or admission.get('native_checks_passed') is not True
                or set(admission.get('modules', [])) != set(NATIVE_MODULES)):
            raise ValueError('Linux updater native checks are missing')
    verify_zip(archive, list(entries.values()), raw)
    return catalog
