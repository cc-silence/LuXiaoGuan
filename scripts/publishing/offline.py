"""Prepare, sign and publish verified RouterManager offline dependency bundles."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import zipfile

from modules.capture_services.openwrt.bundle_metadata import write_metadata
from modules.capture_services.openwrt.bundle_specs import bundle_spec
from modules.capture_services.openwrt.common_bundle_manifest import verify_bundle_manifest, sha256_file
from modules.capture_services.openwrt.common_bundle_repository import validate_catalog
from modules.app_update_services.manifest import canonical, https_url
from .signing import sign
from .cloudflare import ROOT


def gateway():
    from modules.app_update_services.channel import GATEWAY
    if not GATEWAY:
        raise ValueError("Deploy and configure the RouterManager gateway first")
    return https_url(GATEWAY)


def _previous_verified_archive(kind, current, explicit=None):
    """Find the newest locally verified full archive to use as a delta base."""
    current = Path(current).resolve()
    if explicit is not None:
        path, previous = explicit
        path = Path(path).resolve()
        if (path == current or not path.is_file() or path.name != previous.get("filename")
                or previous.get("delta") or sha256_file(path) != previous.get("sha256")):
            raise ValueError("Previous offline archive does not match its signed manifest")
        return path.stat().st_mtime, path, previous
    base = ROOT / "build/publishing" / kind
    if not base.is_dir():
        return None
    candidates = []
    for path in base.rglob("*.zip"):
        if path.resolve() == current or path.name.endswith("-delta.zip"):
            continue
        try:
            report_path = path.with_suffix(".report.json")
            if not report_path.is_file():
                continue
            report = json.loads(report_path.read_text(encoding="utf-8"))
            digest = sha256_file(path)
            if (not report.get("complete") or report.get("zip_sha256") != digest
                    or report.get("zip_bytes") != path.stat().st_size):
                continue
            manifest = path.parent / "manifest.json"
            if not manifest.is_file():
                continue
            previous = verify_bundle_manifest(manifest.read_bytes(), kind=kind)
            if (previous["sha256"] != digest or previous["filename"] != path.name
                    or previous.get("delta")):
                continue
            candidates.append((path.stat().st_mtime, path, previous))
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            continue
    return max(candidates, default=None, key=lambda row: row[0])


def prepare(kind, archive, coverage, *, min_app_version=None, previous_archive=None):
    spec = bundle_spec(kind)
    archive = Path(archive).resolve()
    if not archive.name.startswith(spec.filename_prefix):
        raise ValueError("Use a RouterManager-owned offline archive")
    report_path = archive.with_suffix(".report.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    digest = sha256_file(archive)
    if (not report.get("complete") or report["zip_sha256"] != digest
            or report["zip_bytes"] != archive.stat().st_size):
        raise ValueError("Archive differs from its verified build report")
    evidence = json.loads(Path(coverage).read_text(encoding="utf-8"))
    with zipfile.ZipFile(archive) as zipped:
        raw = zipped.read("catalog.json")
        catalog = json.loads(raw)
        objects = validate_catalog(catalog, kind)
        if not spec.roots.issubset(set(catalog['roots'])):
            raise ValueError('New publication must cover all current bundle roots')
        from modules.app_update_services.manifest import version_key
        declared_minimum = catalog.get("min_app_version")
        if min_app_version is not None:
            version_key(min_app_version)
            if declared_minimum is not None and version_key(min_app_version) < version_key(declared_minimum):
                raise ValueError("Minimum application version cannot weaken the catalog requirement")
        minimum = min_app_version if min_app_version is not None else declared_minimum
        if kind == "capture" and not catalog.get("hcx_variants"):
            raise ValueError("Rebuild the capture bundle with designated hcx payloads before publication")
        if (evidence["catalog_sha256"] != hashlib.sha256(raw).hexdigest()
                or evidence["profiles_verified"] != len(catalog["profiles"])
                or evidence["objects_verified"] != len(objects)):
            raise ValueError("Coverage audit belongs to a different archive")
        names = zipped.namelist()
        if len(names) != len(set(names)) or len(names) > 30000:
            raise ValueError("Archive contains duplicate or too many entries")
        if set(names) != {"catalog.json"} | {"objects/"+sha for sha in objects}:
            raise ValueError("Archive contains missing or unreferenced objects")
    folder = ROOT / "build/publishing" / kind / digest
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / "manifest.json"
    if manifest.exists():
        payload = verify_bundle_manifest(manifest.read_bytes(), kind=kind)
        if payload["sha256"] != digest or payload["filename"] != archive.name:
            raise ValueError("Publication retry points to different content or asset filename")
        if payload.get("min_app_version") != minimum:
            raise ValueError("Publication retry has different compatibility requirements; prepare a new archive")
    else:
        now = datetime.now(timezone(timedelta(hours=8)))
        payload = dict(schema=1, product="RouterManager", purpose=spec.purpose,
            revision=now.strftime("%Y%m%d%H%M%S"), sha256=digest,
            size=archive.stat().st_size, filename=archive.name,
            catalog_sha256=hashlib.sha256(raw).hexdigest(), catalog_size=len(raw),
            unpacked_size=len(raw)+sum(row["size"] for row in objects.values()),
            profiles=len(catalog["profiles"]), releases=catalog["releases"],
            architectures=sorted({p["architecture"] for p in catalog["profiles"]}),
            published_at=now.isoformat(timespec="seconds"),
            url=gateway()+"/offline/"+spec.namespace+"/files/"+digest+"/"+archive.name)
        if minimum is not None:
            payload["min_app_version"] = minimum
        if previous_archive is not None and previous_archive[1].get("sha256") == digest:
            previous = None
        else:
            previous = _previous_verified_archive(kind, archive, previous_archive)
        if previous is not None:
            from modules.capture_services.openwrt.bundle_delta import build_delta_archive
            _mtime, previous_archive, previous_payload = previous
            delta_filename = archive.stem + "-delta.zip"
            delta_path = folder / delta_filename
            delta = build_delta_archive(previous_archive, archive, delta_path, kind=kind)
            delta["filename"] = delta_filename
            delta["base_sha256"] = previous_payload["sha256"]
            from modules.app_update_services.sources import offline_asset
            delta["url"] = offline_asset(kind, digest, delta_filename)
            payload["delta"] = delta
        signed = sign(payload)
        verify_bundle_manifest(signed, kind=kind)
        write_metadata(manifest, signed)
    return archive, manifest, payload



def publish(kind, archive, coverage, *, min_app_version=None):
    """Compatibility entry point; all new bundles use the GitHub coordinator."""
    from .mirrored import publish_offline
    return publish_offline(kind,archive,coverage,min_app_version=min_app_version)
