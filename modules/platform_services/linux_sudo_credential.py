"""Linux sudo password storage: session cache and private user file.

Persistent sudo passwords use the same low-interaction private-file policy as router
passwords. The desktop keyring is deliberately not accessed, so startup firewall
checks never trigger a keyring unlock prompt.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from threading import Lock

from .runtime import is_linux

SUDO_TARGET = "RouterManager Linux sudo"
SUDO_USERNAME = "sudo"
_FALLBACK_NAME = "sudo-credential"

_SESSION_LOCK = Lock()
_SESSION_PASSWORD = None
_SESSION_REMEMBERED = False
_FALLBACK_NOTICE = (
    "你选择了记住密码时，路小管会把 sudo 密码保存在当前用户私有文件中，"
    "只允许当前用户读取。请确认这台电脑只有你信任的人能使用当前账号。"
)


def fallback_notice():
    return _FALLBACK_NOTICE


def _fallback_path() -> Path:
    from .application_paths import ensure_directory, user_config_dir
    config_dir = user_config_dir()
    ensure_directory(config_dir)
    if os.name == "posix":
        if config_dir.is_symlink():
            raise OSError("Sudo credential directory must not be a symlink")
        os.chmod(config_dir, 0o700)
        if config_dir.stat().st_mode & 0o077:
            raise OSError("Sudo credential directory is not private")
    return config_dir / _FALLBACK_NAME


def _read_fallback() -> str:
    path = _fallback_path()
    try:
        if os.name == "posix" and path.stat().st_mode & 0o077:
            return ""
        data = path.read_bytes()
    except FileNotFoundError:
        return ""
    except OSError:
        return ""
    if len(data) > 4096:
        return ""
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return ""
    if "\0" in text:
        return ""
    return text.rstrip("\n")


def _write_fallback(password: str) -> bool:
    temporary = None
    try:
        path = _fallback_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=".sudo-cred-", text=False)
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            data = password.encode("utf-8")
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        if path.read_bytes() != data:
            raise OSError("Sudo credential fallback verification failed")
        return True
    except (OSError, UnicodeError):
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        return False


def _clear_fallback() -> None:
    try:
        _fallback_path().unlink(missing_ok=True)
    except OSError:
        pass


def clear_session() -> None:
    global _SESSION_PASSWORD, _SESSION_REMEMBERED
    with _SESSION_LOCK:
        _SESSION_PASSWORD = None
        _SESSION_REMEMBERED = False


def clear_saved() -> None:
    clear_session()
    if not is_linux():
        return
    _clear_fallback()


def session_password() -> str | None:
    with _SESSION_LOCK:
        return _SESSION_PASSWORD


def session_remembered() -> bool:
    with _SESSION_LOCK:
        return bool(_SESSION_REMEMBERED)


def set_session(password: str, remembered: bool) -> None:
    global _SESSION_PASSWORD, _SESSION_REMEMBERED
    with _SESSION_LOCK:
        _SESSION_PASSWORD = password
        _SESSION_REMEMBERED = bool(remembered)


def has_saved_password() -> bool:
    if not is_linux():
        return False
    with _SESSION_LOCK:
        if _SESSION_PASSWORD:
            return True
    return bool(_read_fallback())


def load_saved_password() -> str:
    if not is_linux():
        return ""
    with _SESSION_LOCK:
        if _SESSION_PASSWORD:
            return _SESSION_PASSWORD
    value = _read_fallback()
    if value:
        set_session(value, True)
    return value


def save_password(password: str, remember: bool, allow_fallback_file: bool = False) -> tuple[bool, str | None]:
    """Save password to session and optionally the private persistent file.

    ``allow_fallback_file`` remains for API compatibility with the existing
    permission dialog; the private file is now the default persistent store.
    """
    set_session(password, remember)
    if not remember:
        # User asked not to remember persistently.
        _clear_fallback()
        return False, None
    if not is_linux():
        return False, None
    if _write_fallback(password):
        return True, "fallback_file"
    return False, "unavailable"
