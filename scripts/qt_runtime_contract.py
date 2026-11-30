"""Refuse packaging with a Qt runtime different from the reviewed GUI dependency.

The pinned PySide6 6.3.2 wheel is the reviewed profile. On Linux, the
Debian 13 (trixie) system PySide6/Qt 6.8.2 is also accepted; Windows keeps
the pinned profile only."""
from pathlib import Path
import re
import sys

ROOT=Path(__file__).resolve().parents[1]

# Debian 13 (trixie) system Qt, shipped as python3-pyside6 6.8.2.1 / Qt 6.8.2.
LINUX_SYSTEM_QT_VERSION="6.8.2"


def expected_qt_version(path=None):
    text=Path(path or ROOT/'requirements.txt').read_text(encoding='utf-8')
    matches=re.findall(r'^PySide6==([0-9]+\.[0-9]+\.[0-9]+)[ \t]*$',text,re.MULTILINE)
    if len(matches)!=1:raise RuntimeError('Require one exact PySide6 release pin')
    return matches[0]


def _qt_base(version):
    return '.'.join(str(version).split('.')[:3])


def _pyside_version():
    import PySide6
    version=getattr(PySide6,'__version__',None)
    if version:
        return version
    # Debian system PySide6 does not define __version__; read the package metadata.
    import importlib.metadata
    return importlib.metadata.version('PySide6')


def accepted_qt_versions():
    versions={expected_qt_version()}
    if sys.platform.startswith('linux'):
        versions.add(LINUX_SYSTEM_QT_VERSION)
    return versions


def require_qt_runtime():
    from PySide6.QtCore import qVersion
    accepted=accepted_qt_versions()
    actual=_qt_base(_pyside_version());qt=_qt_base(qVersion())
    if actual!=qt or actual not in accepted:
        raise RuntimeError('Qt runtime mismatch: accepted '+', '.join(sorted(accepted))+', PySide6='+actual+', Qt='+qt+
            '. Use the pinned PySide6 build environment or the Debian 13 system PySide6 6.8.2.')
    return dict(pyside=actual,qt=qt)
