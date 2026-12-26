"""Streaming release asset downloader with HTTP Range resume and atomic placement."""
import errno
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from modules.network_policy import allowed_channels
from .github_releases import channel_proxies


def cracker_download_cache_dir() -> Path:
    """Return dedicated cache directory for resumable cracker downloads."""
    from modules.platform_services import application_paths

    base = (
        Path(sys.executable).parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent.parent.parent
    )
    if application_paths.is_linux():
        return application_paths.user_state_dir() / "cracker-downloads"
    return application_paths.work_data_dir(base) / "cracker-downloads"


def _safe_key(app_key: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(app_key or "").strip())
    return cleaned or "cracker"


def _cache_paths(app_key: str, cache_dir=None) -> tuple[Path, Path]:
    root = Path(cache_dir) if cache_dir is not None else cracker_download_cache_dir()
    key = _safe_key(app_key)
    return root / f"{key}.part", root / f"{key}.meta.json"


def _unlink_quiet(path: Path):
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def cleanup_stale_partial_download(
    app_key: str,
    current_tag: str = "",
    current_url: str = "",
    cache_dir=None,
) -> bool:
    """Delete cached partial download if it belongs to an older tag/URL or is corrupt."""
    if not app_key:
        return False
    part_path, meta_path = _cache_paths(app_key, cache_dir=cache_dir)
    if not part_path.exists() and not meta_path.exists():
        return False

    stale = False
    if not meta_path.is_file():
        stale = True
    else:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                stale = True
            else:
                stored_tag = str(meta.get("tag") or "")
                stored_url = str(meta.get("url") or "")
                if current_tag and stored_tag and stored_tag != current_tag:
                    stale = True
                elif current_url and stored_url and stored_url != current_url:
                    stale = True
        except (OSError, ValueError):
            stale = True

    if stale:
        _unlink_quiet(part_path)
        _unlink_quiet(meta_path)
        return True
    return False


def remove_partial_download(app_key: str, cache_dir=None) -> None:
    """Remove the resumable cache for an explicitly cancelled download."""
    if not app_key:
        return
    part_path, meta_path = _cache_paths(app_key, cache_dir=cache_dir)
    _unlink_quiet(part_path)
    _unlink_quiet(meta_path)


def _check_cancelled(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("\u4e0b\u8f7d\u5df2\u53d6\u6d88")


def _move_to_destination(src_part: Path, dest: Path, cancel_event=None):
    dest.parent.mkdir(parents=True, exist_ok=True)
    _check_cancelled(cancel_event)
    try:
        os.replace(src_part, dest)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    fd, temp_dest = tempfile.mkstemp(
        prefix=".luxiaoguan-cracker-", suffix=".part", dir=dest.parent
    )
    os.close(fd)
    try:
        with src_part.open("rb") as source, open(temp_dest, "wb") as target:
            while True:
                _check_cancelled(cancel_event)
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                target.write(chunk)
        _check_cancelled(cancel_event)
        os.replace(temp_dest, dest)
        _unlink_quiet(src_part)
    finally:
        if os.path.exists(temp_dest):
            _unlink_quiet(Path(temp_dest))


def _write_meta(meta_path: Path, tag: str, url: str, etag: str, total_size: int):
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(
        json.dumps(
            {
                "tag": str(tag or ""),
                "url": str(url or ""),
                "etag": str(etag or ""),
                "total_size": int(total_size or 0),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def download_release_asset(
    url: str,
    destination,
    *,
    app_key: str = "",
    tag: str = "",
    expected_size: int = 0,
    cancel_event=None,
    progress_cb=None,
    timeout=20,
    channels=None,
    cache_dir=None,
) -> Path:
    """Download a GitHub release asset atomically, with HTTP Range resume when app_key is set."""
    import requests

    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    routes = list(channels) if channels is not None else allowed_channels(None, "proxy")
    last_error = None

    if not app_key:
        for channel in routes:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("\u4e0b\u8f7d\u5df2\u53d6\u6d88")
            fd, temp_path = tempfile.mkstemp(
                prefix=".luxiaoguan-cracker-", suffix=".part", dir=dest.parent
            )
            os.close(fd)
            session = requests.Session()
            session.trust_env = False
            try:
                with session.get(
                    url,
                    headers={"User-Agent": "LuXiaoGuan"},
                    proxies=channel_proxies(channel),
                    stream=True,
                    timeout=timeout,
                ) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("Content-Length") or 0) or int(expected_size or 0)
                    downloaded = 0
                    last_report = 0.0
                    with open(temp_path, "wb") as stream:
                        for chunk in resp.iter_content(chunk_size=65536):
                            if cancel_event is not None and cancel_event.is_set():
                                raise InterruptedError("\u4e0b\u8f7d\u5df2\u53d6\u6d88")
                            if not chunk:
                                continue
                            stream.write(chunk)
                            downloaded += len(chunk)
                            now = time.monotonic()
                            if progress_cb is not None and (
                                now - last_report >= 0.1 or (total and downloaded >= total)
                            ):
                                progress_cb(downloaded, total)
                                last_report = now
                    if progress_cb is not None:
                        progress_cb(downloaded, total)
                _check_cancelled(cancel_event)
                os.replace(temp_path, dest)
                return dest
            except InterruptedError:
                raise
            except Exception as exc:
                last_error = str(exc) or type(exc).__name__
            finally:
                session.close()
                if os.path.exists(temp_path):
                    _unlink_quiet(Path(temp_path))
        detail = last_error or "\u7f51\u7edc\u4e0d\u53ef\u8fbe"
        raise RuntimeError(f"\u4e0b\u8f7d\u5931\u8d25\uff1a{detail}")

    cleanup_stale_partial_download(app_key, current_tag=tag, current_url=url, cache_dir=cache_dir)
    part_path, meta_path = _cache_paths(app_key, cache_dir=cache_dir)
    part_path.parent.mkdir(parents=True, exist_ok=True)

    for channel in routes:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("\u4e0b\u8f7d\u5df2\u53d6\u6d88")

        existing_size = part_path.stat().st_size if part_path.is_file() else 0
        if expected_size > 0 and existing_size > expected_size:
            _unlink_quiet(part_path)
            existing_size = 0

        stored_etag = ""
        if meta_path.is_file():
            try:
                stored_etag = str((json.loads(meta_path.read_text(encoding="utf-8")) or {}).get("etag") or "")
            except (OSError, ValueError):
                stored_etag = ""

        headers = {"User-Agent": "LuXiaoGuan"}
        if existing_size > 0:
            headers["Range"] = f"bytes={existing_size}-"
            if stored_etag:
                headers["If-Range"] = stored_etag

        session = requests.Session()
        session.trust_env = False
        try:
            with session.get(
                url,
                headers=headers,
                proxies=channel_proxies(channel),
                stream=True,
                timeout=timeout,
            ) as resp:
                status = getattr(resp, "status_code", 200)
                if status == 416:
                    if expected_size > 0 and existing_size == expected_size:
                        if progress_cb is not None:
                            progress_cb(existing_size, expected_size)
                        _move_to_destination(part_path, dest, cancel_event)
                        _unlink_quiet(meta_path)
                        return dest
                    _unlink_quiet(part_path)
                    _unlink_quiet(meta_path)
                    raise RuntimeError("HTTP 416 Range Not Satisfiable")

                resp.raise_for_status()
                etag = str(resp.headers.get("ETag") or stored_etag or "")
                content_len = int(resp.headers.get("Content-Length") or 0)

                if status == 206 and existing_size > 0:
                    mode = "ab"
                    downloaded = existing_size
                    total = (existing_size + content_len) if content_len > 0 else int(expected_size or 0)
                else:
                    mode = "wb"
                    downloaded = 0
                    total = content_len or int(expected_size or 0)

                _write_meta(meta_path, tag, url, etag, total)
                if progress_cb is not None:
                    progress_cb(downloaded, total)

                last_report = time.monotonic()
                with open(part_path, mode) as stream:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("\u4e0b\u8f7d\u5df2\u53d6\u6d88")
                        if not chunk:
                            continue
                        stream.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if progress_cb is not None and (
                            now - last_report >= 0.1 or (total and downloaded >= total)
                        ):
                            progress_cb(downloaded, total)
                            last_report = now
                if progress_cb is not None:
                    progress_cb(downloaded, total)

            _move_to_destination(part_path, dest, cancel_event)
            _unlink_quiet(meta_path)
            return dest
        except InterruptedError:
            raise
        except Exception as exc:
            last_error = str(exc) or type(exc).__name__
        finally:
            session.close()

    detail = last_error or "\u7f51\u7edc\u4e0d\u53ef\u8fbe"
    raise RuntimeError(f"\u4e0b\u8f7d\u5931\u8d25\uff1a{detail}")
