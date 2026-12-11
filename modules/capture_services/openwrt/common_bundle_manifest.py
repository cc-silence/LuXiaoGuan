"""Signed identity for independently updated OpenWrt common-tool bundles."""
import base64
import hashlib
import json
import re
from urllib.parse import urlsplit
from modules.app_update_services.manifest import canonical
from modules.app_update_services.trust import PUBLIC_KEY

from modules.app_update_services.channel import GATEWAY
MANIFEST_URL = GATEWAY + "/offline/openwrt-common/manifest"
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_CATALOG = 64 * 1024 * 1024
from .bundle_specs import COMMON_ROOTS, bundle_spec
from .bundle_compatibility import require_schema, require_client_version



def verify_bundle_manifest(raw, public_key=PUBLIC_KEY, kind="common", *, current_version=None):
    """\u9a8c\u8bc1\u8d44\u6e90\u6e05\u5355\u7b7e\u540d\u548c\u8fb9\u754c\uff0c\u4e0d\u4fe1\u4efb\u672a\u7b7e\u540d\u5730\u5740\u3002"""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    spec = bundle_spec(kind)
    if not 1 <= len(raw) <= 65536:
        raise ValueError("\u79bb\u7ebf\u5305\u6e05\u5355\u5927\u5c0f\u65e0\u6548\u3002")
    envelope = json.loads(raw.decode("utf-8"))
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        raise ValueError("\u79bb\u7ebf\u5305\u7b7e\u540d\u683c\u5f0f\u65e0\u6548\u3002")
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
    try:
        key.verify(base64.b64decode(envelope["signature"], validate=True), canonical(envelope["payload"]))
    except InvalidSignature:
        raise ValueError("\u79bb\u7ebf\u5305\u7b7e\u540d\u6821\u9a8c\u5931\u8d25\u3002") from None
    p = envelope["payload"]
    if not isinstance(p, dict) or p.get("product") != "RouterManager" or p.get("purpose") != spec.purpose:
        raise ValueError("\u4e0b\u8f7d\u8d44\u6e90\u7c7b\u578b\u4e0d\u5339\u914d\u3002")
    require_schema(p.get("schema"))
    for field in ("sha256", "catalog_sha256"):
        if not re.fullmatch("[a-f0-9]{64}", str(p.get(field, ""))):
            raise ValueError("\u79bb\u7ebf\u5305\u6307\u7eb9\u65e0\u6548\u3002")
    if type(p.get("size")) is not int or not 1 <= p["size"] <= MAX_ARCHIVE:
        raise ValueError("\u79bb\u7ebf\u5305\u5bb9\u91cf\u65e0\u6548\u3002")
    if type(p.get("catalog_size")) is not int or not 1 <= p["catalog_size"] <= MAX_CATALOG:
        raise ValueError("\u79bb\u7ebf\u7d22\u5f15\u5bb9\u91cf\u65e0\u6548\u3002")
    if type(p.get("unpacked_size")) is not int or not 1 <= p["unpacked_size"] <= 1024**3:
        raise ValueError("Invalid signed unpacked size")
    filename = str(p.get("filename", ""))
    if not re.fullmatch(re.escape(spec.filename_prefix) + r"[0-9A-Za-z_-]+(?:-delta)?\.zip", filename):
        raise ValueError("\u79bb\u7ebf\u5305\u6587\u4ef6\u540d\u65e0\u6548\u3002")
    expected = GATEWAY + "/offline/" + spec.namespace + "/files/" + p["sha256"] + "/" + filename
    from modules.app_update_services.sources import offline_asset
    github = offline_asset(kind, p["sha256"], filename)
    if p.get("url") not in {expected, github}:
        raise ValueError("\u79bb\u7ebf\u5305\u5730\u5740\u4e0e\u6307\u7eb9\u4e0d\u5339\u914d\u3002")
    delta = p.get("delta")
    if delta is not None:
        if not isinstance(delta, dict):
            raise ValueError("\u589e\u91cf\u79bb\u7ebf\u5305\u5143\u6570\u636e\u65e0\u6548\u3002")
        base = str(delta.get("base_sha256", ""))
        if not re.fullmatch("[a-f0-9]{64}", base) or base == p["sha256"]:
            raise ValueError("\u589e\u91cf\u79bb\u7ebf\u5305\u57fa\u7ebf\u65e0\u6548\u3002")
        if delta.get("target_sha256", p["sha256"]) != p["sha256"]:
            raise ValueError("\u589e\u91cf\u79bb\u7ebf\u5305\u76ee\u6807\u4e0e\u6e05\u5355\u4e0d\u4e00\u81f4\u3002")
        if not re.fullmatch("[a-f0-9]{64}", str(delta.get("sha256", ""))):
            raise ValueError("\u589e\u91cf\u79bb\u7ebf\u5305\u6307\u7eb9\u65e0\u6548\u3002")
        if type(delta.get("size")) is not int or not 1 <= delta["size"] <= MAX_ARCHIVE:
            raise ValueError("\u589e\u91cf\u79bb\u7ebf\u5305\u5bb9\u91cf\u65e0\u6548\u3002")
        delta_filename = str(delta.get("filename", ""))
        if not re.fullmatch(re.escape(spec.filename_prefix) + r"[0-9A-Za-z_-]+-delta\.zip", delta_filename):
            raise ValueError("\u589e\u91cf\u79bb\u7ebf\u5305\u6587\u4ef6\u540d\u65e0\u6548\u3002")
        if delta.get("url") != offline_asset(kind, p["sha256"], delta_filename):
            raise ValueError("\u589e\u91cf\u79bb\u7ebf\u5305\u5730\u5740\u4e0e\u6307\u7eb9\u4e0d\u5339\u914d\u3002")
        if "changed_objects" in delta and (type(delta["changed_objects"]) is not int or delta["changed_objects"] < 0):
            raise ValueError("\u589e\u91cf\u79bb\u7ebf\u5305\u5bf9\u8c61\u6570\u91cf\u65e0\u6548\u3002")
    require_client_version(p, current_version)
    return p


def sha256_file(path, cancel=None):
    """\u6d41\u5f0f\u6821\u9a8c\u6587\u4ef6\uff0c\u5141\u8bb8\u4e2d\u9014\u53d6\u6d88\u3002"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("\u79bb\u7ebf\u5305\u64cd\u4f5c\u5df2\u53d6\u6d88\u3002")
            digest.update(block)
    return digest.hexdigest()
