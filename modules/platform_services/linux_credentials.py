"""Linux credential storage used only inside the bounded credential worker.

Router login passwords use the private per-user fallback file directly so a
locked desktop keyring never interrupts router login. Other credential targets
retain the Secret Service backend.
"""
from contextlib import closing, contextmanager
import hashlib
import os
import tempfile
from .credentials import CredentialError, UPDATE_TESTING_TARGET, validate_request

APPLICATION = "RouterManager"
_ROUTER_TARGET_PREFIX = "RouterManager:OpenWrt:"
_FALLBACK_DIRECTORY = "router-credentials"


def _is_router_target(target):
    return str(target).startswith(_ROUTER_TARGET_PREFIX)


def _is_private_file_target(target):
    return _is_router_target(target) or target == UPDATE_TESTING_TARGET


def _fallback_path(target):
    from .application_paths import user_config_dir
    directory = user_config_dir() / _FALLBACK_DIRECTORY
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.name == "posix":
        if directory.is_symlink():
            raise OSError("Credential fallback directory must not be a symlink")
        os.chmod(directory, 0o700)
        if directory.stat().st_mode & 0o077:
            raise OSError("Credential fallback directory is not private")
    digest = hashlib.sha256(str(target).encode("utf-8")).hexdigest()
    return directory / ("credential-" + digest)


def _fallback_read(target):
    try:
        path = _fallback_path(target)
        if os.name == "posix" and path.stat().st_mode & 0o077:
            return ""
        data = path.read_bytes()
    except (FileNotFoundError, OSError):
        return ""
    if len(data) > 4096 or b"\0" in data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeError:
        return ""


def _fallback_write(target, password):
    temporary = None
    try:
        path = _fallback_path(target)
        fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=".credential-", text=False)
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(password.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        if path.read_bytes() != password.encode("utf-8"):
            raise OSError("Credential fallback verification failed")
        return True
    except (OSError, UnicodeError):
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass
        return False


def _fallback_delete(target):
    try:
        _fallback_path(target).unlink(missing_ok=True)
        return True
    except OSError:
        return False


@contextmanager
def _collection(prompt_unlock=True):
    try:
        import secretstorage
        from secretstorage.collection import get_collection_by_alias, SESSION_COLLECTION
        from secretstorage.util import open_session
    except ImportError:
        raise CredentialError("missing_dependency") from None
    try:
        with closing(secretstorage.dbus_init()) as connection:
            collection = get_collection_by_alias(connection, "default")
            if collection.collection_path == SESSION_COLLECTION:
                raise CredentialError("unavailable")
            if collection.is_locked():
                if not prompt_unlock:
                    raise CredentialError("locked")
                # SecretStorage executes the Secret Service prompt through D-Bus.
                # The prompt belongs to the desktop keyring, never to this app.
                if collection.unlock():
                    raise CredentialError("unlock_cancelled")
                if collection.is_locked():
                    raise CredentialError("locked")
            session = open_session(connection)
            if not session.encrypted:
                raise CredentialError("unencrypted")
            collection.session = session
            yield collection
    except CredentialError:
        raise
    except Exception:
        # D-Bus exceptions can contain request data. Never expose their raw text.
        raise CredentialError("unavailable") from None


def _matches(collection, attributes, prompt_unlock=True):
    items = []
    for index, item in enumerate(collection.search_items(attributes)):
        if index >= 8:
            raise CredentialError("ambiguous")
        actual = item.get_attributes()
        if any(actual.get(key) != value for key, value in attributes.items()):
            raise CredentialError("verification")
        if item.is_locked():
            if not prompt_unlock:
                raise CredentialError("locked")
            if item.unlock():
                raise CredentialError("unlock_cancelled")
            if item.is_locked():
                raise CredentialError("locked")
        items.append(item)
    return items


def perform(payload):
    payload = validate_request(payload)
    attributes = {"application": APPLICATION, "target": payload["target"]}
    operation = payload["operation"]
    if _is_private_file_target(payload["target"]):
        if operation == "read":
            return _fallback_read(payload["target"])
        if operation == "write" and _fallback_write(payload["target"], payload["password"]):
            return True
        if operation == "delete" and _fallback_delete(payload["target"]):
            return True
        raise CredentialError("unavailable")
    prompt_unlock = True
    try:
        with _collection(prompt_unlock=prompt_unlock) as collection:
            items = _matches(collection, attributes, prompt_unlock=prompt_unlock)
            if operation == "read":
                if len(items) > 1:
                    raise CredentialError("ambiguous")
                if not items:
                    fallback = _fallback_read(payload["target"])
                    return fallback
                raw = items[0].get_secret()
                if not isinstance(raw, bytes) or len(raw) > 16384:
                    raise CredentialError("verification")
                try:
                    text = raw.decode("utf-8")
                except UnicodeError:
                    raise CredentialError("verification") from None
                if len(text) > 4096:
                    raise CredentialError("verification")
                if not _fallback_delete(payload["target"]):
                    raise CredentialError("verification")
                return text
            if operation == "write":
                if len(items) > 1:
                    raise CredentialError("ambiguous")
                secret = payload["password"].encode("utf-8")
                collection.create_item("RouterManager router password", attributes, secret,
                                       replace=True, content_type="text/plain; charset=utf-8")
                verified = _matches(collection, attributes, prompt_unlock=prompt_unlock)
                if len(verified) != 1 or verified[0].get_secret() != secret:
                    raise CredentialError("verification")
            else:
                for item in items:
                    item.delete()
                if _matches(collection, attributes, prompt_unlock=prompt_unlock):
                    raise CredentialError("verification")
        if operation in {"write", "delete"} and not _fallback_delete(payload["target"]):
            raise CredentialError("verification")
        return True
    except CredentialError as error:
        if (not _is_private_file_target(payload["target"])
                or error.code not in {"missing_dependency", "unavailable", "locked",
                                      "unlock_cancelled", "unencrypted", "timeout"}):
            raise
        if operation == "read":
            return _fallback_read(payload["target"])
        if operation == "write" and _fallback_write(payload["target"], payload["password"]):
            return True
        if operation == "delete":
            if _fallback_delete(payload["target"]):
                return True
        raise
