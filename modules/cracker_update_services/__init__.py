"""Cracker tool GitHub release checking, state persistence, and download services."""
from .downloader import cleanup_stale_partial_download, cracker_download_cache_dir, download_release_asset, remove_partial_download
from .github_releases import (
    GitHubRelease,
    ReleaseAsset,
    asset_platform,
    fetch_github_releases,
    filter_releases_by_platform,
    format_release_history,
    normalize_release_platform,
    parse_releases_payload,
    release_platform,
    select_default_asset,
)
from .registry import CRACKER_APPS, CrackerAppSpec, get_cracker_app, user_desktop_dir
from .state_store import is_tag_notified, load_notified_tags, mark_tags_notified

__all__ = [
    "CRACKER_APPS",
    "CrackerAppSpec",
    "GitHubRelease",
    "ReleaseAsset",
    "asset_platform",
    "cleanup_stale_partial_download",
    "remove_partial_download",
    "cracker_download_cache_dir",
    "download_release_asset",
    "fetch_github_releases",
    "filter_releases_by_platform",
    "format_release_history",
    "get_cracker_app",
    "is_tag_notified",
    "load_notified_tags",
    "mark_tags_notified",
    "normalize_release_platform",
    "parse_releases_payload",
    "release_platform",
    "select_default_asset",
    "user_desktop_dir",
]
