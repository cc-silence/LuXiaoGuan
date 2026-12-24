"""GitHub Releases API client, release parser, and history formatter."""
from dataclasses import dataclass
import json
import time
from modules.network_policy import CHANNEL_DIRECT, allowed_channels


ARCHIVE_SUFFIXES = (".zip", ".7z", ".rar", ".tar.gz", ".tgz", ".exe")
MAX_RELEASE_RESPONSE_BYTES = 4 * 1024 * 1024


def _check_fetch_state(cancel_event, deadline):
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("\u68c0\u67e5\u5df2\u53d6\u6d88")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("GitHub release check deadline exceeded")
    return remaining


def _read_release_body(resp, cancel_event, deadline, max_bytes):
    """Bound decoded bytes, including responses with missing or false length headers."""
    if int(resp.headers.get("Content-Length") or 0) > max_bytes:
        raise ValueError("GitHub release response exceeds size limit")
    body = bytearray()
    # read1 returns available bytes instead of waiting to fill a large chunk.
    # This keeps cancellation/deadline checks active with slow trickle responses.
    read1 = getattr(getattr(resp, "raw", None), "read1", None)
    chunks = None if callable(read1) else resp.iter_content(chunk_size=1024)
    while True:
        _check_fetch_state(cancel_event, deadline)
        if chunks is None:
            chunk = read1(min(65536, max_bytes - len(body) + 1), decode_content=True)
        else:
            chunk = next(chunks, b"")
        _check_fetch_state(cancel_event, deadline)
        if not chunk:
            break
        if len(body) + len(chunk) > max_bytes:
            raise ValueError("GitHub release response exceeds size limit")
        body.extend(chunk)
    return bytes(body)


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    url: str
    size: int = 0


@dataclass(frozen=True)
class GitHubRelease:
    tag: str
    name: str
    published_at: str
    body: str
    html_url: str
    prerelease: bool
    assets: tuple[ReleaseAsset, ...]
    zipball_url: str = ""


def parse_releases_payload(items) -> list[GitHubRelease]:
    """Parse GitHub releases JSON list, excluding drafts."""
    if not isinstance(items, list):
        return []
    parsed: list[GitHubRelease] = []
    for item in items:
        if not isinstance(item, dict) or item.get("draft"):
            continue
        tag = str(item.get("tag_name") or "").strip()
        name = str(item.get("name") or tag).strip()
        if not tag and not name:
            continue
        assets_raw = item.get("assets") or []
        assets = tuple(
            ReleaseAsset(
                name=str(a.get("name") or "").strip(),
                url=str(a.get("browser_download_url") or "").strip(),
                size=int(a.get("size") or 0),
            )
            for a in assets_raw
            if isinstance(a, dict) and a.get("browser_download_url") and a.get("name")
        )
        parsed.append(
            GitHubRelease(
                tag=tag or name,
                name=name or tag,
                published_at=str(item.get("published_at") or item.get("created_at") or "").strip(),
                body=str(item.get("body") or "").strip(),
                html_url=str(item.get("html_url") or "").strip(),
                prerelease=bool(item.get("prerelease")),
                assets=assets,
                zipball_url=str(item.get("zipball_url") or "").strip(),
            )
        )
    stable = [r for r in parsed if not r.prerelease]
    return stable if stable else parsed


def normalize_release_platform(platform: str) -> str:
    """Normalize saved platform values; unknown values safely default to Windows."""
    value = str(platform or "").strip().lower().replace("_", "-")
    if value == "linux-mint":
        return "linux-mint"
    if value in ("linux", "linux-debian"):
        return "linux-debian"
    return "windows"


def asset_platform(asset: ReleaseAsset | str) -> str:
    """Detect an asset's platform from its name, including legacy Linux names."""
    name = str(getattr(asset, "name", asset) or "").lower().replace("_", "-")
    if "linux-mint" in name:
        return "linux-mint"
    if "linux" in name or "debian" in name:
        return "linux-debian"
    return "windows"


def release_platform(release: GitHubRelease) -> str:
    """Detect one of three platforms, preferring explicit release tag prefixes."""
    tag = release.tag.lower()
    if tag.startswith(("linux-mint-", "linux_mint")):
        return "linux-mint"
    if tag.startswith(("linux-debian-", "linux_debian", "linux-v", "linux-", "linux_")):
        return "linux-debian"
    if tag.startswith("v"):
        return "windows"
    return asset_platform(" ".join([release.name, *(asset.name for asset in release.assets)]))


def filter_releases_by_platform(releases: list[GitHubRelease], platform: str) -> list[GitHubRelease]:
    """Return releases matching the requested platform."""
    platform = normalize_release_platform(platform)
    return [r for r in releases if release_platform(r) == platform]


def select_default_asset(release: GitHubRelease) -> ReleaseAsset | None:
    """Prefer matching-platform assets, then preserve archive/installer fallback order."""
    if release.assets:
        platform = release_platform(release)
        assets = tuple(a for a in release.assets if asset_platform(a) == platform) or release.assets
        for suffix in ARCHIVE_SUFFIXES:
            for asset in assets:
                if asset.name.lower().endswith(suffix):
                    return asset
        return assets[0]
    if release.zipball_url:
        safe_tag = release.tag.replace("/", "_") or "release"
        return ReleaseAsset(name=f"{safe_tag}.zip", url=release.zipball_url, size=0)
    return None


def format_release_history(releases: list[GitHubRelease], all_versions: bool = True) -> str:
    """Format latest or full release history notes for display."""
    if not releases:
        return "\u6682\u65e0\u53d1\u5e03\u8bf4\u660e\u3002"
    target = releases if all_versions else releases[:1]
    sections = []
    for rel in target:
        date_part = rel.published_at[:10] if rel.published_at else "\u672a\u77e5\u65e5\u671f"
        title = rel.name if rel.name == rel.tag or not rel.tag else f"{rel.name} ({rel.tag})"
        header = f"=== {title}  [{date_part}] ==="
        body = rel.body or "\u6b64\u7248\u672c\u672a\u63d0\u4f9b\u66f4\u65b0\u8bf4\u660e\u3002"
        sections.append(f"{header}\n{body}")
    return "\n\n".join(sections)


def channel_proxies(channel) -> dict[str, str]:
    """Convert NetworkChannel to requests proxies dict."""
    if getattr(channel, "name", CHANNEL_DIRECT) == CHANNEL_DIRECT or not getattr(channel, "proxy_url", ""):
        return {}
    url = channel.proxy_url
    return {"http": url, "https": url}


def fetch_github_releases(
    spec, cancel_event=None, timeout=15, channels=None, *,
    total_timeout=45, max_response_bytes=MAX_RELEASE_RESPONSE_BYTES,
) -> list[GitHubRelease]:
    """Fetch GitHub releases for spec using configured proxy channels with direct fallback."""
    import requests

    if timeout <= 0 or total_timeout <= 0 or max_response_bytes <= 0:
        raise ValueError("Timeouts and response size limit must be positive")
    deadline = time.monotonic() + total_timeout
    api_url = f"https://api.github.com/repos/{spec.owner}/{spec.repo}/releases?per_page=20"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "LuXiaoGuan",
    }
    routes = list(channels) if channels is not None else allowed_channels(None, "proxy")
    last_error = None
    for channel in routes:
        remaining = _check_fetch_state(cancel_event, deadline)
        session = requests.Session()
        session.trust_env = False
        try:
            with session.get(
                api_url,
                headers=headers,
                proxies=channel_proxies(channel),
                timeout=(min(timeout, remaining), min(timeout, remaining, 3)),
                stream=True,
            ) as resp:
                _check_fetch_state(cancel_event, deadline)
                body = _read_release_body(resp, cancel_event, deadline, max_response_bytes)
                if resp.status_code == 403 and b"rate limit" in body.lower():
                    last_error = "GitHub API \u8bf7\u6c42\u8fc7\u4e8e\u9891\u7e41\uff0c\u8bf7\u7a0d\u540e\u518d\u8bd5\u3002"
                    continue
                resp.raise_for_status()
                releases = parse_releases_payload(json.loads(body))
                _check_fetch_state(cancel_event, deadline)
                return releases
        except (InterruptedError, TimeoutError):
            raise
        except Exception as exc:
            _check_fetch_state(cancel_event, deadline)
            last_error = str(exc) or type(exc).__name__
        finally:
            session.close()
    detail = last_error or "\u7f51\u7edc\u4e0d\u53ef\u8fbe"
    raise RuntimeError(f"\u83b7\u53d6 {spec.display_name} \u66f4\u65b0\u5931\u8d25\uff1a{detail}")
