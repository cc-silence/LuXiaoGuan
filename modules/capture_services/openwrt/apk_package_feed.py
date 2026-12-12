"""Bounded PC-side APK sources, exact package lookup and verified downloads.

Native APK computes dependencies using the uploaded official packages.adb files.
The PC reads the same bytes with the shared metadata reader to locate exact
binary names, including ABI suffixes. JSON remains for legacy metadata callers.
Package bytes must match official SHA256 records before transfer or installation.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .signal_package_feed import fetch_bytes
from .firmware_profile import release_kind, canonical_release, package_directory, repository_paths
from .package_cache import prepare_cache_directory, checked_cache_target

_MIRRORS = ("https://downloads.openwrt.org", "https://archive.openwrt.org")
# Architecture feeds and the optional target feed share one source definition.
_ARCH_FEEDS = ("base", "packages", "luci")

_MAX_INDEX_BYTES = 8 * 1024 * 1024
_MAX_PACKAGE_BYTES = 64 * 1024 * 1024
_MAX_TOTAL_BYTES = 256 * 1024 * 1024

_SAFE_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*")
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.\-]*")
_SAFE_VERSION = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+~\-]*")
_SAFE_APK = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+~\-]*\.apk")
_SHA256 = re.compile(r"[a-fA-F0-9]{64}")



@dataclass(frozen=True)
class ApkProfile:
    """Validated APK firmware profile, including RC and development releases."""

    release: str
    package_arch: str


@dataclass(frozen=True)
class ApkPackage:
    """索引中解析出的单个包；base_url 是该包所在 feed 目录（下载 .apk 用）。"""

    name: str
    version: str
    base_url: str
    feed: str = ""

    @property
    def filename(self):
        return package_filename(self.name, self.version)


def normalize_apk_profile(version, package_arch, package_manager):
    """Validate firmware identity before constructing official APK URLs."""
    release = str(version or "").strip()
    arch = str(package_arch or "").strip()
    if str(package_manager or "").strip() != "apk":
        raise ValueError("当前设备不是 apk 包管理器，未按 apk 处理。")
    if not release or not arch:
        raise ValueError("设备版本或软件包架构信息不完整。")
    release = canonical_release(release)
    if ".." in release or ".." in arch:
        raise ValueError("设备档案含不安全字符，已拒绝。")
    if not _SAFE_SEGMENT.fullmatch(release) or not _SAFE_SEGMENT.fullmatch(arch):
        raise ValueError("设备档案含不安全字符，已拒绝。")
    return ApkProfile(release, arch)


def _repository_sources(profile, target="", feeds=_ARCH_FEEDS):
    """Use identical repository roots for native planning and PC downloads."""
    if not feeds or any(feed not in _ARCH_FEEDS for feed in feeds):
        raise ValueError("软件源类别无效。")
    sources = []
    if target:
        parts = str(target).split("/")
        if len(parts) != 2 or not all(part != ".." and _SAFE_SEGMENT.fullmatch(part) for part in parts):
            raise ValueError("设备 target 含不安全字符，已拒绝。")
        for mirror in _MIRRORS:
            for path in repository_paths(profile.release):
                if not path.startswith("releases/packages-"):
                    base = f"{mirror}/{path}/targets/{target}/packages/"
                    sources.append(("target", base))
    for feed in feeds:
        for mirror in _MIRRORS:
            for path in package_directory(profile.release, profile.package_arch, feed):
                base = f"{mirror}/{path}/"
                sources.append((feed, base))
    return sources


def index_sources(profile, feeds=_ARCH_FEEDS):
    """Return the legacy architecture JSON indexes for metadata-only callers."""
    return [(feed, base, base + "index.json")
            for feed, base in _repository_sources(profile, feeds=feeds)]


def adb_sources(profile, target=""):
    """Return native indexes; an empty target preserves architecture-only callers."""
    return [(feed, base, base + "packages.adb")
            for feed, base in _repository_sources(profile, target)]


class ApkIndexes(dict):
    """Native index bytes together with each successfully downloaded repository."""

    def __init__(self):
        super().__init__()
        self.base_urls = {}


def download_adb_files(fetch, profile, target="", cancel_event=None, *, feeds=None):
    """按 feed 下载官方 packages.adb（镜像主源优先）；返回「feed → 字节」。

    feeds 为空表示全部来源；任一 feed 全部镜像失败即带真实原因报错。
    """
    order = []
    grouped = {}
    for feed_name, base, url in adb_sources(profile, target):
        if feeds is not None and feed_name not in feeds:
            continue
        if feed_name not in grouped:
            grouped[feed_name] = []
            order.append(feed_name)
        grouped[feed_name].append((base, url))
    result = ApkIndexes()
    errors = []
    for feed_name in order:
        _check_cancel(cancel_event)
        for base, url in grouped[feed_name]:
            _check_cancel(cancel_event)
            try:
                result[feed_name] = fetch(url, timeout=60, cancel_event=cancel_event,
                                          limit=_MAX_INDEX_BYTES)
                result.base_urls[feed_name] = base
                break
            except RuntimeError as exc:
                _check_cancel(cancel_event)
                errors.append(f"{feed_name}：{url}：{exc}")
    if len(result) != len(order):
        raise RuntimeError("下载 apk 索引 packages.adb 失败：" + "；".join(errors) + "。")
    return result


def packages_from_adb(indexes, names, cancel_event=None, *, versions=None):
    """Locate exact binary package names in the same bytes used by native APK.

    JSON indexes use logical names (libuv), which can differ from installable
    binary names (libuv1). Retain only the bounded native plan, not a full cache.
    """
    from .apk_metadata import read_apk_index
    wanted = set(names)
    if len(wanted) > 64:
        raise ValueError("APK \u5b89\u88c5\u8ba1\u5212\u8d85\u51fa\u67e5\u8be2\u4e0a\u9650\u3002")
    packages = {}
    for feed_name, raw in indexes.items():
        _check_cancel(cancel_event)
        base = indexes.base_urls[feed_name]
        for row in read_apk_index(raw, names=wanted, cancel_event=cancel_event):
            _check_cancel(cancel_event)
            if (row["name"] in wanted and (versions is None
                    or row["version"] == versions.get(row["name"]))):
                package_filename(row["name"], row["version"])
                packages.setdefault(row["name"], ApkPackage(row["name"], row["version"], base, feed_name))
    return packages


def package_filename(name, version):
    """apk 包文件名固定为 ``<name>-<version>.apk``；非法字符直接拒绝。"""
    text = f"{str(name or '')}-{str(version or '')}.apk"
    if not _SAFE_NAME.fullmatch(str(name or "")) or not _SAFE_VERSION.fullmatch(str(version or "")):
        raise ValueError(f"apk 包名或版本非法：{name} {version}。")
    if not _SAFE_APK.fullmatch(text):
        raise ValueError(f"apk 包文件名非法：{text}。")
    return text


def is_safe_apk_filename(name):
    """离线包文件名白名单：无路径、无空格的 .apk（版本可含 ``~``）。"""
    return bool(_SAFE_APK.fullmatch(str(name or "")))


def _check_cancel(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("下载已取消。")


def fetch_index_json(url, fetch=fetch_bytes, cancel_event=None):
    """下载并解析单个 feed 的 index.json；返回「包名 → 版本」。"""
    raw = fetch(url, timeout=60, cancel_event=cancel_event, limit=_MAX_INDEX_BYTES)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("软件源索引不是有效的 JSON。") from exc
    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, dict) or not packages:
        raise RuntimeError("软件源索引为空或格式无效。")
    result = {}
    for name, version in packages.items():
        if not isinstance(name, str) or not isinstance(version, str):
            continue
        if _SAFE_NAME.fullmatch(name) and _SAFE_VERSION.fullmatch(version):
            result[name] = version
    if not result:
        raise RuntimeError("软件源索引没有可用条目。")
    return result


def merge_index(fetch, profile, cancel_event=None, *, feeds=_ARCH_FEEDS, require_complete=False):
    """按 feed 合并索引；同名前一个 feed 优先，镜像主源优先。

    require_complete 为真时任一 feed 读取失败都带真实原因报错，不静默当作没有包。
    """
    merged = {}
    errors = []
    for feed in feeds:
        _check_cancel(cancel_event)
        loaded = False
        feed_errors = []
        for _feed, base, index_url in index_sources(profile, (feed,)):
            _check_cancel(cancel_event)
            try:
                entries = fetch_index_json(index_url, fetch, cancel_event)
            except RuntimeError as exc:
                _check_cancel(cancel_event)
                feed_errors.append(f"{index_url}：{exc}")
                continue
            for name, version in entries.items():
                merged.setdefault(name, ApkPackage(name, version, base, feed))
            loaded = True
            break
        if require_complete and not loaded:
            errors.append(f"{feed}：" + "；".join(feed_errors))
    if require_complete and errors:
        raise RuntimeError(
            "未能完整读取 apk 官方源，无法判断包是否存在；请检查电脑网络后重试。原因："
            + " / ".join(errors))
    return merged


def fetch_sha256sums(fetch, profile, cancel_event=None):
    """Keep the legacy architecture-only filename-to-hash API."""
    urls = (f"{mirror}/{path.rstrip('/')}/sha256sums" for mirror in _MIRRORS
            for path in package_directory(profile.release, profile.package_arch, ""))
    return _fetch_sha256_table(fetch, urls, cancel_event, scoped=False)


def fetch_package_sha256sums(fetch, packages, cancel_event=None):
    """Fetch scoped hashes from the repositories that supplied the native plan.

    A branch may fall back to a shared package tree for one feed only. Keep
    each successful root, and never mix target packages with kmods or images.
    """
    roots = {}
    for package in packages:
        _check_cancel(cancel_event)
        if package.feed == "kmods":
            match = re.fullmatch(
                r"(https://(?:downloads|archive)\.openwrt\.org/releases/"
                r"[0-9]{2}\.[0-9]{2}\.[0-9]+/targets/[A-Za-z0-9_][A-Za-z0-9_.\-]*/"
                r"[A-Za-z0-9_][A-Za-z0-9_.\-]*/)(kmods/[0-9]+\.[0-9]+\.[0-9]+-"
                r"[1-9][0-9]*-[a-f0-9]{32}/)", package.base_url)
            if match is None or package.name != "kmod-tun":
                raise ValueError("Invalid exact TUN kernel repository")
            root, prefix = match.groups()
        else:
            if package.feed not in ("target", *_ARCH_FEEDS):
                raise ValueError("Invalid APK repository category: " + package.feed)
            prefix = ("packages" if package.feed == "target" else package.feed) + "/"
            if not package.base_url.endswith(prefix):
                raise ValueError("Invalid APK repository directory")
            root = package.base_url.removesuffix(prefix)
        roots.setdefault(root, {})[prefix + package.filename] = (package.feed, package.filename)
    result = {}
    for root, package_paths in roots.items():
        # A mirror retry keeps the exact selected repository path and release.
        urls = [root + "sha256sums"]
        for mirror in _MIRRORS:
            if root.startswith(mirror + "/"):
                urls.extend(other + root[len(mirror):] + "sha256sums"
                            for other in _MIRRORS if other != mirror)
                break
        table = _fetch_sha256_table(fetch, urls, cancel_event, scoped=True, package_paths=package_paths)
        for key, digest in table.items():
            if key in result and result[key] != digest:
                raise RuntimeError("\u5b98\u65b9\u54c8\u5e0c\u8868\u5305\u542b\u51b2\u7a81\u8bb0\u5f55\uff1a" + key[1])
            result[key] = digest
    return result


def _fetch_sha256_table(fetch, urls, cancel_event, *, scoped, target=False, wanted=None, package_paths=None):
    last_error = None
    for url in urls:
        _check_cancel(cancel_event)
        try:
            raw = fetch(url, timeout=60, cancel_event=cancel_event, limit=_MAX_INDEX_BYTES)
        except RuntimeError as exc:
            _check_cancel(cancel_event)
            last_error = exc
            continue
        result = {}
        for line in raw.decode("utf-8", errors="ignore").splitlines():
            parts = line.split(None, 1)
            if len(parts) != 2 or not _SHA256.fullmatch(parts[0]):
                continue
            path = parts[1].strip().lstrip("*")
            name = path.rsplit("/", 1)[-1]
            if is_safe_apk_filename(name):
                key = name
                if scoped and package_paths is not None:
                    key = package_paths.get(path)
                    if key is None:
                        continue
                elif scoped:
                    pieces = path.split("/")
                    allowed = ("packages",) if target else _ARCH_FEEDS
                    if len(pieces) != 2 or pieces[0] not in allowed:
                        continue
                    key = ("target" if target else pieces[0], name)
                    if wanted is not None and key not in wanted:
                        continue
                digest = parts[0].lower()
                if scoped and key in result and result[key] != digest:
                    raise RuntimeError("\u5b98\u65b9\u54c8\u5e0c\u8868\u5305\u542b\u51b2\u7a81\u8bb0\u5f55\uff1a" + name)
                result[key] = digest
        if not result:
            last_error = RuntimeError("sha256sums 为空或格式无效。")
            continue
        return result
    raise RuntimeError(f"读取 apk 官方哈希表失败：{last_error}。")


def _valid_cached(path, sha256):
    """缓存命中必须字节与 sha256 双对，否则视为未命中。"""
    try:
        if not path.is_file() or not 0 < path.stat().st_size <= _MAX_PACKAGE_BYTES:
            return False
        digest = hashlib.sha256()
        received = 0
        with path.open("rb") as stream:
            while block := stream.read(256 * 1024):
                received += len(block)
                if received > _MAX_PACKAGE_BYTES:
                    return False
                digest.update(block)
        return digest.hexdigest().lower() == sha256
    except OSError:
        return False


def download_apk_packages(packages, sha_map, cache_dir, fetch=fetch_bytes,
                          cancel_event=None, message=None):
    """按闭包清单下载并校验 .apk；返回本地路径列表（按输入顺序）。

    每个包必须能在官方 sha256sums 中找到哈希，否则拒绝下载，不降低校验标准。
    """
    tell = message or (lambda _text, _level: None)
    _check_cancel(cancel_event)
    root = prepare_cache_directory(cache_dir)
    total = len(packages)
    total_bytes = 0
    paths = []
    for position, package in enumerate(packages, start=1):
        _check_cancel(cancel_event)
        filename = package.filename
        sha256 = str(sha_map.get((package.feed, filename), sha_map.get(filename, ""))).lower()
        if not _SHA256.fullmatch(sha256):
            raise RuntimeError(f"官方哈希表缺少 {filename}，拒绝下载。")
        target = checked_cache_target(root, root / filename)
        if _valid_cached(target, sha256):
            total_bytes += target.stat().st_size
            if total_bytes > _MAX_TOTAL_BYTES:
                raise RuntimeError("待下载超过 256MB 上限，已中止。")
            tell(f"{package.name} 已缓存，跳过下载。", "info")
        else:
            tell(f"正在下载 {package.name}（第 {position}/{total} 个）…", "info")
            raw = fetch(package.base_url + filename, timeout=180, cancel_event=cancel_event,
                        limit=_MAX_PACKAGE_BYTES)
            _check_cancel(cancel_event)
            if not 0 < len(raw) <= _MAX_PACKAGE_BYTES:
                raise RuntimeError("安装包大小超出上限。")
            total_bytes += len(raw)
            if total_bytes > _MAX_TOTAL_BYTES:
                raise RuntimeError("待下载超过 256MB 上限，已中止。")
            if hashlib.sha256(raw).hexdigest().lower() != sha256:
                raise RuntimeError(f"安装包校验失败：{filename}。")
            checked_cache_target(root, target).write_bytes(raw)
            if not _valid_cached(target, sha256):
                target.unlink(missing_ok=True)
                raise RuntimeError(f"安装包校验失败：{filename}。")
            tell(f"{package.name} 下载完成。", "success")
        paths.append(target)
    return paths


def parse_simulate_plan(text):
    """解析 ``apk --simulate`` 输出，返回按顺序的 (name, version) 列表。

    只接受 ``Installing``；出现卸载/升降级/替换等动作一律拒绝，避免误改既有软件。
    """
    from .apk_plan import parse_actions
    planned = []
    for verb, name, version in parse_actions(text):
        if verb != "Installing":
            raise ValueError("apk 计划包含卸载或替换已有软件，已停止：" + name)
        planned.append((name, version))
    if not planned:
        raise ValueError("apk 未返回可核实的安装计划。")
    return planned
