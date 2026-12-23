"""Signed RouterManager application publication using the existing update contract."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from threading import Event
import time
import zipfile

from modules.app_update_services.manifest import canonical, verify_manifest, version_key, MAX_HISTORY_ENTRIES
from modules.app_update_services.catalog import parse_catalog
from modules.app_update_services.trust import PUBLIC_KEY
from modules.capture_services.openwrt.common_bundle_manifest import sha256_file
from modules.capture_services.openwrt.common_bundle_download import _receive
from .archive_probe import probe_archive
from .cloudflare import ROOT, upload
from .offline import gateway
from .signing import sign
from modules.release_identity import APPLICATION_EXECUTABLES,archive_root
from scripts.release_metadata import metadata_path
from .storage import ensure_space, publication_lock, StorageQuotaError
from .retention import cleanup_retention
from scripts.build_cleanup import cleanup_publishing
from modules.app_update_services.release_targets import channel_key, manifest_endpoint, compatibility_key, archive_key, channel_platform, payload_platform, normalize_linux_variant
from .alpha_space import reserve_alpha_space, resume_alpha_space, prepared_alpha, assert_alpha_channel, complete_alpha_space


def _history_seed():
    """Backfill notes from releases published before manifests carried history."""

    path = Path(__file__).with_name("history_seed.json")
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("Invalid history seed")
    return [dict(item) for item in entries]


def _release_history(payload, previous=None):
    """Keep ordered release notes so full-package clients can show older versions."""

    if previous is not None and not hasattr(previous, "version"):
        previous = verify_manifest(Path(previous).read_bytes(), PUBLIC_KEY,
                                   expected_platform=payload["platform"])
    merged = {}
    for item in _history_seed():
        merged[(version_key(item["version"]), item.get("resource_revision", 0))] = dict(item)
    if previous is not None:
        inherited = previous.history or (dict(version=previous.version, notes=previous.notes,
                                              published_at=previous.published_at,
                                              resource_revision=previous.resource_revision),)
        for item in inherited:
            merged[(version_key(item["version"]), item.get("resource_revision", 0))] = dict(item)
    current_key = (version_key(payload["version"]), payload.get("resource_revision", 0))
    records = [item for key, item in merged.items() if key < current_key]
    records.sort(key=lambda item: (version_key(item["version"]), item.get("resource_revision", 0)))
    records.append(dict(version=payload["version"], notes=payload["notes"],
                        published_at=payload["published_at"],
                        resource_revision=payload.get("resource_revision", 0)))
    records = records[-MAX_HISTORY_ENTRIES:]
    # Keep the signed manifest comfortably below its 64 KiB transfer limit.
    while len(records) > 1 and len(canonical(records)) > 48000:
        records.pop(0)
    return records


def _comparable(payload):
    """Drop publication timestamps, including nested history ones, for retry reuse."""

    result = {key: value for key, value in payload.items() if key != "published_at"}
    if "history" in result:
        result["history"] = [{key: value for key, value in item.items() if key != "published_at"}
                             for item in result["history"]]
    return result


def _descriptor_identity(descriptor, archive_name):
    """Reconcile descriptor platform/variant before any channel is touched.

    The descriptor platform is a package platform (win-x64/linux-x64),
    never a channel identifier such as linux_mint-x64. For Linux the
    descriptor variant (missing = legacy Debian), the archive filename
    tag, the bundled baseline variant and the bundled channel
    configuration must all agree; the last two are checked against this
    variant by verify_archive during prepare().
    """
    if not isinstance(descriptor, dict):
        raise ValueError("Release descriptor is invalid")
    platform = descriptor.get("platform")
    if platform not in ("win-x64", "linux-x64"):
        raise ValueError("Release descriptor platform must be win-x64 or linux-x64, "
                         "not a channel identifier: %r" % (platform,))
    if platform == "win-x64":
        if descriptor.get("variant") is not None:
            raise ValueError("Windows release descriptor must not carry a Linux variant")
        if descriptor.get("mint_compatibility") is not None:
            raise ValueError("Windows release descriptor must not carry mint_compatibility")
        return platform, "win-x64", None
    variant = normalize_linux_variant(descriptor.get("variant"))
    from scripts.linux_variants import archive_variant
    tag_variant = archive_variant(archive_name)
    if tag_variant != variant:
        raise ValueError("Archive filename variant %s differs from descriptor variant %s"
                         % (tag_variant, variant))
    compatibility = descriptor.get("mint_compatibility")
    if variant == "linux_mint" and compatibility != "linux-mint-21-and-22":
        # A Mint-22-only (or unknown-host) build must not be published to
        # the shared Mint 21/22 channel as if it ran on both.
        raise ValueError("linux_mint package with mint_compatibility=%r cannot be "
                         "published to the Linux Mint 21/22 channel" % (compatibility,))
    if variant == "linux_debian" and compatibility is not None:
        raise ValueError("linux_debian descriptor must not carry mint_compatibility")
    return platform, variant + "-x64", variant


def prepare(archive, notes, previous_manifest=None, previous_catalog=None, *, legacy_bridge=False, mirror=False):
    archive = Path(archive).resolve()
    descriptor = json.loads(metadata_path(archive,".release.json",existing=True).read_text(encoding="utf-8"))
    platform, channel, variant = _descriptor_identity(descriptor, archive.name)
    if legacy_bridge and platform!="win-x64":raise ValueError("Legacy bridge is only supported for existing Windows clients")
    if descriptor.get("product") != "RouterManager":
        raise ValueError("Only verified RouterManager releases may be published")
    version_key(descriptor["version"])
    digest = sha256_file(archive)
    if (archive.stat().st_size != descriptor["size"] or digest != descriptor["sha256"]
            or descriptor["archive"] != archive.name
            or not re.fullmatch(r"(?:RouterManager|LuXiaoGuan)_v[0-9A-Za-z._-]+\.zip", archive.name)):
        raise ValueError("Application archive differs from its release descriptor")
    with zipfile.ZipFile(archive) as zipped:
        prefix=archive_root(zipped.namelist())
        names=("LuXiaoGuan",) if platform=="linux-x64" else APPLICATION_EXECUTABLES
        if zipped.testzip() or not any(prefix+name in zipped.namelist() for name in names):
            raise ValueError("Application ZIP is incomplete or belongs to another product")
    if platform=="linux-x64":
        from scripts.linux_package_validation import verify_archive
        # Baseline variant + bundled channel configuration must agree with
        # the descriptor variant and archive tag checked above; any
        # mismatch rejects here, before signing or switching a channel.
        verify_archive(archive,descriptor["version"],variant=variant)
    previous = None
    release = None
    if previous_manifest is not None:
        release = verify_manifest(Path(previous_manifest).read_bytes(), PUBLIC_KEY, expected_platform=platform)
        if version_key(descriptor["version"]) <= version_key(release.version):
            raise ValueError("Application publication must advance the signed release version")
    folder = ROOT/"build/publishing/application"/digest
    folder.mkdir(parents=True, exist_ok=True)
    payload = dict(schema=1, product="RouterManager", platform=platform,
        version=descriptor["version"], notes=notes,
        url=gateway()+"/"+archive_key(channel,digest,archive.name), size=archive.stat().st_size,
        sha256=digest, published_at=datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"))
    if platform == "linux-x64":
        payload["variant"] = variant
    payload["delivery_mode"] = "full-package"
    if mirror:
        from modules.app_update_services.sources import asset_url
        payload['mirrors'] = [asset_url('app-'+channel+'-'+payload['version'],archive.name)]
        if version_key(payload['version'])[1] == 1:
            from modules.platform_services.app_update_access import read_code
            import hashlib
            code=read_code(publisher=True) or read_code()
            if not code: raise ValueError('Testing credential is required for signed GitHub eligibility')
            payload['testing_code_sha256']=hashlib.sha256(code.encode('ascii')).hexdigest()
    objects = {}
    if legacy_bridge:
        from scripts.app_update_catalog import artifacts
        catalog,objects,fields=artifacts(archive,folder,payload)
        payload.update(fields)
        payload['legacy_bridge']=True
    payload["history"] = _release_history(payload, release)
    manifest = folder/"manifest.json"
    if mirror and manifest.exists():
        old=json.loads(manifest.read_bytes())['payload']
        verify_manifest(manifest.read_bytes(), PUBLIC_KEY, expected_platform=platform)
        if _comparable(old) == _comparable(payload):
            payload=old
    manifest.write_bytes(sign(payload))
    release = verify_manifest(manifest.read_bytes(), PUBLIC_KEY, expected_platform=platform)
    if release.catalog_url:parse_catalog(canonical(catalog),release)
    return archive, manifest, payload, objects


def _require_empty_bridge(platform,channel):
    from .storage_api import StorageAPI
    api=StorageAPI()
    try:
        from modules.app_update_services.release_targets import COMPATIBILITY_CHANNELS
        inventory=api.inventory()
        if any(key in inventory for key in COMPATIBILITY_CHANNELS):
            raise ValueError('Legacy bridge already exists; use ordinary full-package publication')
    finally:api.close()


@publication_lock
def publish(archive, notes, previous_manifest=None, previous_catalog=None, *, legacy_bridge=False, mirror=False):
    platform=_publication_platform(archive)
    if legacy_bridge and platform!="win-x64":raise ValueError("Linux has no legacy bridge")
    if legacy_bridge:_require_empty_bridge(platform,"stable")
    archive, manifest, payload, objects = prepare(archive, notes, previous_manifest, previous_catalog,legacy_bridge=legacy_bridge,mirror=mirror)
    if version_key(payload["version"])[1] != 4:
        raise ValueError("Preview releases require a separately configured tester channel; stable channel was not changed")
    platform=channel_platform(payload)
    space_objects=dict(objects)
    if legacy_bridge:space_objects['bridge-reserve']=dict(key=compatibility_key('win-x64','stable'),size=manifest.stat().st_size)
    ensure_space(space_objects, archive, manifest, payload, channel_key(platform,"stable"))
    for row in objects.values():
        path = Path(row["path"])
        if sha256_file(path) != row["sha256"] or path.stat().st_size != row["size"]:
            raise ValueError("Application update object changed after preparation")
        upload(path, row["key"], "application/octet-stream" if row["key"].startswith("blobs/") else "application/json")
    upload(archive, archive_key(platform,payload["sha256"],archive.name), "application/zip")
    probe_archive(payload['url'], payload['size'])
    release = verify_manifest(manifest.read_bytes(), PUBLIC_KEY, expected_platform=payload_platform(platform))
    # The signed channel is switched only after all referenced immutable content exists.
    upload(manifest, channel_key(platform,"stable"), "application/json")
    raw = _receive(gateway()+manifest_endpoint(platform), None, 65536, Event(), lambda *_: None, time.monotonic()+60, headers={"X-RouterManager-Update-Mode":"full-package"})
    release = verify_manifest(raw, PUBLIC_KEY, expected_platform=payload_platform(platform))
    if raw != manifest.read_bytes() or release.sha256 != payload["sha256"]:
        raise ValueError("Public application update manifest verification failed")
    if legacy_bridge:
        bridge_key=compatibility_key(payload['platform'],'alpha' if version_key(payload['version'])[1]==1 else 'stable')
        from .storage_api import StorageAPI
        bridge_api=StorageAPI()
        try:
            inventory=bridge_api.inventory()
            if bridge_key in inventory and bridge_api.read(bridge_key)!=manifest.read_bytes():
                raise ValueError('A different legacy bridge already exists; refusing replacement')
            bridge_api.put(manifest,bridge_key,'application/json')
            if bridge_api.read(bridge_key)!=manifest.read_bytes():raise ValueError('Legacy bridge readback failed')
        finally:bridge_api.close()
    cleanup_retention()
    cleanup_publishing(ROOT,manifest.parent)
    return dict(status="published-and-client-verified", version=release.version, manifest_url=gateway()+manifest_endpoint(platform))



def _publication_platform(archive):
    # prepare() still validates every actual archive and its required descriptor.
    try:
        descriptor = metadata_path(archive, ".release.json", existing=True)
    except ValueError:
        return "win-x64"
    if not descriptor.is_file():
        return "win-x64"
    data = json.loads(descriptor.read_text(encoding="utf-8"))
    # Reject channel identifiers / invalid variants before reading or
    # switching any channel; prepare() performs the full reconciliation.
    return _descriptor_identity(data, Path(archive).name)[1]


@publication_lock
def publish_alpha(archive, notes='', previous_manifest=None, previous_catalog=None, *, legacy_bridge=False, mirror=False):
    """Probe the public ZIP before switching the protected tester channel."""
    import base64
    platform = _publication_platform(archive)
    if legacy_bridge and platform!="win-x64":raise ValueError("Linux has no legacy bridge")
    if legacy_bridge:_require_empty_bridge(platform,"alpha")
    alpha_key = channel_key(platform, 'alpha')
    endpoint = gateway() + manifest_endpoint(platform)
    replacement = resume_alpha_space(archive, platform, root=ROOT)
    from modules.platform_services.app_update_access import read_code
    code = read_code(publisher=True) or read_code()
    if not code:
        raise ValueError('A verified local testing credential is required for alpha publication')
    headers = {'X-RouterManager-Test-Code': code, 'X-RouterManager-Update-Mode':'full-package'}
    def read_current():
        try:
            return _receive(endpoint, None, 65536, Event(), lambda *_:None,
                            time.monotonic()+60, headers=headers)
        except ValueError as exc:
            if str(exc).endswith('HTTP 204'):
                return None
            raise
    current_raw = base64.b64decode(replacement["previous_manifest"], validate=True) if replacement else read_current()
    previous = {}
    if current_raw is not None:
        previous_release = verify_manifest(current_raw, PUBLIC_KEY, expected_platform=payload_platform(platform))
        folder = ROOT/'build/publishing/previous-alpha'/platform
        folder.mkdir(parents=True, exist_ok=True)
        previous_manifest = folder/'manifest.json'
        previous_catalog = None
        previous_manifest.write_bytes(current_raw)
    archive, manifest, payload, objects = prepared_alpha(replacement) if replacement else prepare(archive, notes, previous_manifest, previous_catalog,legacy_bridge=legacy_bridge,mirror=mirror)
    if version_key(payload['version'])[1] != 1:
        raise ValueError('Only alpha versions may use publish_alpha')
    if replacement is None:
        try:
            space_objects=dict(objects)
            if legacy_bridge:space_objects['bridge-reserve']=dict(key=compatibility_key(platform,'alpha'),size=manifest.stat().st_size)
            ensure_space(space_objects, archive, manifest, payload, alpha_key)
        except StorageQuotaError:
            if legacy_bridge:raise ValueError('Legacy bridge requires safe ordinary storage headroom')
            replacement = reserve_alpha_space(objects, archive, manifest, payload,
                                               current_raw, root=ROOT)
    known = {row['blob_sha256'] for row in previous.get('files', [])}
    pending = []
    reused = 0
    for row in objects.values():
        path = Path(row['path'])
        if sha256_file(path) != row['sha256'] or path.stat().st_size != row['size']:
            raise ValueError('Application update object changed after preparation')
        if row['key'].startswith('blobs/') and row['sha256'] in known:
            reused += 1
        else:
            pending.append(row)
    from concurrent.futures import ThreadPoolExecutor, as_completed
    def send(row):
        upload(Path(row['path']), row['key'],
               'application/octet-stream' if row['key'].startswith('blobs/') else 'application/json')
    print('Uploading '+str(len(pending))+' immutable update objects; reusing '+str(reused), flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(send, row) for row in pending]
        for completed, future in enumerate(as_completed(futures), 1):
            future.result()
            if completed % 20 == 0 or completed == len(pending):
                print('Update objects uploaded: '+str(completed)+'/'+str(len(pending)), flush=True)
    uploaded = len(pending)
    print('Uploading full alpha ZIP', flush=True)
    upload(archive, archive_key(platform,payload['sha256'],archive.name), 'application/zip')
    probe_archive(payload['url'], payload['size'])
    if replacement is not None:
        assert_alpha_channel(replacement)
    elif read_current() != current_raw:
        raise ValueError('The alpha channel changed during publication; refusing to overwrite it')
    upload(manifest, alpha_key, 'application/json')
    raw = _receive(endpoint, None, 65536, Event(), lambda *_:None,
                   time.monotonic()+60, headers=headers)
    release = verify_manifest(raw, PUBLIC_KEY, expected_platform=payload_platform(platform))
    if raw != manifest.read_bytes() or release.sha256 != payload['sha256']:
        raise ValueError('Alpha client manifest verification failed')
    if legacy_bridge:
        bridge_key=compatibility_key(payload['platform'],'alpha' if version_key(payload['version'])[1]==1 else 'stable')
        from .storage_api import StorageAPI
        bridge_api=StorageAPI()
        try:
            inventory=bridge_api.inventory()
            if bridge_key in inventory and bridge_api.read(bridge_key)!=manifest.read_bytes():
                raise ValueError('A different legacy bridge already exists; refusing replacement')
            bridge_api.put(manifest,bridge_key,'application/json')
            if bridge_api.read(bridge_key)!=manifest.read_bytes():raise ValueError('Legacy bridge readback failed')
        finally:bridge_api.close()
    cleanup_retention()
    if replacement is not None:
        complete_alpha_space(replacement, root=ROOT)
    cleanup_publishing(ROOT,manifest.parent)
    result = dict(status='published-and-client-verified', channel='alpha', version=release.version,
                  archive_url=release.url, sha256=release.sha256, size=release.size,
                  manifest_url=endpoint, uploaded_objects=uploaded, reused_objects=reused)
    (manifest.parent/'publication.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    return result
