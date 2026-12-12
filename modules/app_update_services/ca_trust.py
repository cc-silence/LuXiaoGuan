"""Filter expired trust entries for Linux application update traffic.

A stale cross-certificate in the system CA file can shadow a valid newer
cross-certificate in the server chain. Keep TLS and hostname verification;
do not alter the operating system's trust store.
"""
from __future__ import annotations

import datetime
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import tempfile

from modules.platform_services.runtime import is_linux

def filtered_bundle(data: bytes) -> bytes:
    """Return the PEM entries in *data* that are still valid right now."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    certificates = x509.load_pem_x509_certificates(data)
    now = datetime.datetime.now(datetime.timezone.utc)
    kept = []
    for certificate in certificates:
        starts = getattr(certificate, "not_valid_before_utc", None)
        if starts is None:
            starts = certificate.not_valid_before.replace(tzinfo=datetime.timezone.utc)
        expires = getattr(certificate, "not_valid_after_utc", None)
        if expires is None:
            expires = certificate.not_valid_after.replace(tzinfo=datetime.timezone.utc)
        if starts <= now < expires:
            kept.append(certificate.public_bytes(serialization.Encoding.PEM))
    return b"".join(kept)


def _source_path(session):
    """Use the same trust source as a requests session with trust_env=False."""
    if isinstance(session.verify, (str, bytes, os.PathLike)):
        return Path(session.verify)
    if session.verify is False:
        raise ValueError("Update TLS verification must remain enabled")
    from requests.certs import where
    return Path(where())


@contextmanager
def session_trust(session):
    """Own one immutable trust snapshot for the lifetime of a download session."""
    if not is_linux():
        yield
        return
    from modules.platform_services.application_paths import user_state_dir

    original = session.verify
    with ExitStack() as resources:
        try:
            source = _source_path(session)
            if source.is_dir():
                # Requests supports OpenSSL CA directories. Preserve that trust
                # source and its native validation instead of treating it as PEM.
                target = source
            else:
                payload = filtered_bundle(source.read_bytes())
                if not payload:
                    raise ValueError("No unexpired update CA certificates")
                directory = user_state_dir()
                directory.mkdir(parents=True, exist_ok=True)
                # Keep this private snapshot until every connection/redirect completes.
                temporary = resources.enter_context(
                    tempfile.TemporaryDirectory(prefix='update-ca-', dir=directory))
                with tempfile.NamedTemporaryFile(mode='wb', prefix='ca-', dir=temporary,
                                                 delete=False) as stream:
                    stream.write(payload)
                    target = Path(stream.name)
        except (ImportError, OSError, ValueError) as exc:
            from .diagnostics import record, exception_chain
            record("ca_preparation_failed", stage="download", chain=exception_chain(exc))
            raise
        session.verify = str(target)
        try:
            yield
        finally:
            session.verify = original


def qt_configuration():
    """Return a Qt TLS configuration with expired system CAs removed."""
    if not is_linux():
        return None
    try:
        from PySide6.QtCore import QDateTime
        from PySide6.QtNetwork import QSslConfiguration

        now = QDateTime.currentDateTime()
        configuration = QSslConfiguration.defaultConfiguration()
        # Keep application-provided trust settings as well as its TLS options.
        certificates = [item for item in configuration.caCertificates()
                        if item.expiryDate() > now]
        if not certificates:
            raise ValueError("No unexpired update CA certificates")
        configuration.setCaCertificates(certificates)
        return configuration
    except (ImportError, RuntimeError, ValueError) as exc:
        from .diagnostics import record, exception_chain
        record("ca_preparation_failed", stage="manifest", chain=exception_chain(exc))
        raise ValueError("Unable to prepare update TLS trust") from exc
