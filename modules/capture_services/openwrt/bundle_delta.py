"""Signed object-level delta bundles for offline dependency updates."""
import hashlib
import json
import os
import shutil
import zipfile
from pathlib import Path

from .bundle_layout import reserve_version
from .bundle_object_paths import object_names, prepare_object_layout, short_object_path
from .bundle_version_cleanup import retire_old_bundles
from .common_bundle_manifest import sha256_file, verify_bundle_manifest
from .common_bundle_repository import CommonBundleRepository, safe_path, validate_catalog


class DeltaUnavailable(ValueError):
    """The local base cannot satisfy the signed delta; use the full archive."""


class DeltaIntegrityError(ValueError):
    """The downloaded delta is corrupt and must not be silently ignored."""


def _catalog(archive, kind):
    with zipfile.ZipFile(archive) as zipped:
        raw = zipped.read("catalog.json")
    value = json.loads(raw.decode("utf-8"))
    return raw, value, validate_catalog(value, kind)


def build_delta_archive(previous, current, output, *, kind="common", cancel=None):
    """Build a ZIP containing the target catalog and objects absent from base."""
    previous = Path(previous)
    current = Path(current)
    output = Path(output)
    _previous_raw, _previous_catalog, previous_objects = _catalog(previous, kind)
    current_raw, _current_catalog, current_objects = _catalog(current, kind)
    base_sha = sha256_file(previous, cancel)
    target_sha = sha256_file(current, cancel)
    changed = sorted(set(current_objects) - set(previous_objects))
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(current) as source, zipfile.ZipFile(
            output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as delta:
        delta.writestr("catalog.json", current_raw)
        for digest in changed:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Delta bundle build cancelled")
            info = source.getinfo("objects/" + digest)
            with source.open(info) as src, delta.open("objects/" + digest, "w", force_zip64=True) as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
    return dict(
        base_sha256=base_sha,
        target_sha256=target_sha,
        sha256=sha256_file(output, cancel),
        size=output.stat().st_size,
        changed_objects=len(changed),
    )


def _write_verified_object(source, target, expected_sha, expected_size, cancel):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    size = 0
    try:
        with source as stream, temporary.open("wb") as output:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                if cancel.is_set():
                    raise InterruptedError("Delta bundle apply cancelled")
                size += len(block)
                if size > expected_size:
                    raise DeltaIntegrityError("Delta object exceeds signed size")
                digest.update(block)
                output.write(block)
        if size != expected_size or digest.hexdigest() != expected_sha:
            raise DeltaIntegrityError("Delta object fingerprint mismatch")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def apply_delta_bundle(delta_archive, raw_manifest, root, cancel, stage=lambda *_: None,
                       public_key=None, kind="common"):
    """Apply a signed delta against the currently active verified repository."""
    options = {"public_key": public_key} if public_key else {}
    payload = verify_bundle_manifest(raw_manifest, kind=kind, **options)
    delta_meta = payload.get("delta")
    if not isinstance(delta_meta, dict):
        raise ValueError("Signed manifest has no delta bundle")
    delta_archive = Path(delta_archive)
    if delta_archive.stat().st_size != delta_meta["size"] or sha256_file(delta_archive, cancel) != delta_meta["sha256"]:
        raise DeltaIntegrityError("Delta bundle fingerprint mismatch")
    root = Path(root)
    repository = CommonBundleRepository(root, public_key, kind)
    if not repository._load() or repository.revision != delta_meta["base_sha256"]:
        raise DeltaUnavailable("Local bundle is not the signed delta base")
    try:
        delta_file = zipfile.ZipFile(delta_archive)
    except (OSError, zipfile.BadZipFile) as exc:
        raise DeltaIntegrityError("Delta archive is not a valid ZIP") from exc
    with delta_file as delta:
        try:
            catalog_raw = delta.read("catalog.json")
        except KeyError as exc:
            raise DeltaIntegrityError("Delta archive has no catalog") from exc
        catalog = json.loads(catalog_raw.decode("utf-8"))
        objects = validate_catalog(catalog, kind)
        if hashlib.sha256(catalog_raw).hexdigest() != payload["catalog_sha256"] or len(catalog_raw) != payload["catalog_size"]:
            raise DeltaIntegrityError("Delta catalog does not match target manifest")
        names = set(delta.namelist())
        delta_objects = {name[8:] for name in names if name.startswith("objects/")}
        if names != {"catalog.json"} | {"objects/" + digest for digest in delta_objects}:
            raise DeltaIntegrityError("Delta archive contains unexpected files")
        if not delta_objects.issubset(objects):
            raise DeltaIntegrityError("Delta archive contains unregistered objects")
        version = reserve_version(root, payload["sha256"], kind, payload=payload)
        labels = object_names(objects)
        prepare_object_layout(version, labels)
        stage("正在复用本地离线包对象…", "info")
        if shutil.disk_usage(root).free < payload["unpacked_size"] + 32 * 1024 * 1024:
            raise ValueError("磁盘空间不足，无法准备增量离线包。")
        for digest, row in objects.items():
            if cancel.is_set():
                raise InterruptedError("Delta bundle apply cancelled")
            target = short_object_path(version, digest, labels)
            if digest in delta_objects:
                info = delta.getinfo("objects/" + digest)
                if info.file_size != row["size"]:
                    raise DeltaIntegrityError("Delta object size does not match catalog")
                _write_verified_object(delta.open(info), target, digest, row["size"], cancel)
            else:
                try:
                    source = repository.object_path(row, cancel)
                except ValueError as exc:
                    raise DeltaUnavailable("Local object is missing or invalid") from exc
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        safe_path(version, "catalog.json").write_bytes(catalog_raw)
    temporary = safe_path(root, "current.pending.json")
    temporary.write_bytes(raw_manifest)
    if cancel.is_set():
        raise InterruptedError("Delta bundle activation cancelled")
    os.replace(temporary, safe_path(root, "current.json"))
    cleanup = retire_old_bundles(root, payload, raw_manifest, cancel, stage, kind, public_key=public_key)
    return dict(
        cleanup=cleanup,
        directory=version.name,
        content_path=str(version),
        path=str(root),
        archive="",
        profiles=len(catalog["profiles"]),
        sha256=payload["sha256"],
        payload=payload,
        delta=True,
    )
