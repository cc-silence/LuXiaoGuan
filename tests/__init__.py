"""Test helpers shared across suites."""


def request_header(request, name):
    """Read a request header on PySide6 6.3 (bytes) and 6.8 (str)."""
    try:
        return bytes(request.rawHeader(name))
    except TypeError:
        return bytes(request.rawHeader(name.encode("ascii")))


def has_request_header(request, name):
    """Check a request header on PySide6 6.3 (bytes) and 6.8 (str)."""
    try:
        return request.hasRawHeader(name)
    except TypeError:
        return request.hasRawHeader(name.encode("ascii"))
