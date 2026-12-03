"""GitHub Releases API client, release parser, and history formatter."""
from dataclasses import dataclass
from modules.network_policy import CHANNEL_DIRECT, allowed_channels


ARCHIVE_SUFFIXES = (".zip", ".7z", ".rar", ".tar.gz", ".tgz", ".exe")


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


def select_default_asset(release: GitHubRelease) -> ReleaseAsset | None:
    """Prefer archive/installer assets; fall back to first asset or source zipball."""
    if release.assets:
        for suffix in ARCHIVE_SUFFIXES:
            for asset in release.assets:
                if asset.name.lower().endswith(suffix):
                    return asset
        return release.assets[0]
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


def fetch_github_releases(spec, cancel_event=None, timeout=15, channels=None) -> list[GitHubRelease]:
    """Fetch GitHub releases for spec using configured proxy channels with direct fallback."""
    import requests

    api_url = f"https://api.github.com/repos/{spec.owner}/{spec.repo}/releases?per_page=20"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "LuXiaoGuan",
    }
    routes = list(channels) if channels is not None else allowed_channels(None, "proxy")
    last_error = None
    for channel in routes:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("\u68c0\u67e5\u5df2\u53d6\u6d88")
        session = requests.Session()
        session.trust_env = False
        try:
            resp = session.get(
                api_url,
                headers=headers,
                proxies=channel_proxies(channel),
                timeout=timeout,
            )
            if resp.status_code == 403 and "rate limit" in resp.text.lower():
                last_error = "GitHub API \u8bf7\u6c42\u8fc7\u4e8e\u9891\u7e41\uff0c\u8bf7\u7a0d\u540e\u518d\u8bd5\u3002"
                continue
            resp.raise_for_status()
            return parse_releases_payload(resp.json())
        except Exception as exc:
            last_error = str(exc) or type(exc).__name__
        finally:
            session.close()
    detail = last_error or "\u7f51\u7edc\u4e0d\u53ef\u8fbe"
    raise RuntimeError(f"\u83b7\u53d6 {spec.display_name} \u66f4\u65b0\u5931\u8d25\uff1a{detail}")
