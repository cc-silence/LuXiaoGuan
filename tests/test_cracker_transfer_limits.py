"""Regression checks for bounded release checks and cancellable final placement."""
import errno
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from modules.cracker_update_services import downloader, github_releases
from modules.network_policy import CHANNEL_DIRECT, NetworkChannel


CHANNELS = [NetworkChannel(CHANNEL_DIRECT, "direct")]
SPEC = SimpleNamespace(owner="owner", repo="repo", display_name="Tool")


class Response:
    status_code = 200

    def __init__(self, chunks=(), headers=None):
        self.chunks = chunks
        self.headers = headers or {}
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield from self.chunks


class ReleaseLimitTests(unittest.TestCase):
    def test_success_streams_and_closes_response(self):
        response = Response([b'[{"tag_name":', b'"v1"}]'])
        with patch("requests.Session.get", return_value=response) as get:
            releases = github_releases.fetch_github_releases(SPEC, channels=CHANNELS)
        self.assertEqual(releases[0].tag, "v1")
        self.assertTrue(get.call_args.kwargs["stream"])
        self.assertTrue(response.closed)

    def test_declared_or_actual_oversized_response_is_rejected(self):
        for response in (Response(headers={"Content-Length": "100"}),
                         Response([b"123", b"456"], {"Content-Length": "1"})):
            with self.subTest(headers=response.headers):
                with patch("requests.Session.get", return_value=response):
                    with self.assertRaisesRegex(RuntimeError, "size limit"):
                        github_releases.fetch_github_releases(
                            SPEC, channels=CHANNELS, max_response_bytes=5)
                self.assertTrue(response.closed)

    def test_cancel_during_body_does_not_try_another_route(self):
        cancel = threading.Event()

        def chunks():
            yield b"["
            cancel.set()
            yield b"]"

        response = Response(chunks())
        with patch("requests.Session.get", return_value=response) as get:
            with self.assertRaises(InterruptedError):
                github_releases.fetch_github_releases(
                    SPEC, cancel_event=cancel, channels=CHANNELS * 2)
        self.assertEqual(get.call_count, 1)
        self.assertTrue(response.closed)

    def test_deadline_is_shared_across_routes(self):
        clock = [0.0]

        def fail(*args, **kwargs):
            clock[0] += 2
            raise OSError("unreachable")

        with patch.object(github_releases.time, "monotonic", side_effect=lambda: clock[0]):
            with patch("requests.Session.get", side_effect=fail) as get:
                with self.assertRaises(TimeoutError):
                    github_releases.fetch_github_releases(
                        SPEC, channels=CHANNELS * 3, total_timeout=3)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args.kwargs["timeout"], (1, 1))

    def test_deadline_expires_during_body(self):
        clock = [0.0]

        def chunks():
            yield b"["
            clock[0] = 4.0
            yield b"]"

        response = Response(chunks())
        with patch.object(github_releases.time, "monotonic", side_effect=lambda: clock[0]):
            with patch("requests.Session.get", return_value=response) as get:
                with self.assertRaises(TimeoutError):
                    github_releases.fetch_github_releases(
                        SPEC, channels=CHANNELS * 2, total_timeout=3)
        self.assertEqual(get.call_count, 1)
        self.assertTrue(response.closed)

    def test_real_http_trickle_and_compressed_body_are_bounded(self):
        class Handler(BaseHTTPRequestHandler):
            mode = "trickle"

            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                if self.mode == "gzip":
                    payload = gzip.compress(b" " * 10000)
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_header("Content-Length", "1000")
                self.end_headers()
                try:
                    for _ in range(50):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        time.sleep(0.01)
                except (ConnectionError, OSError):
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        import requests
        original_get = requests.Session.get

        def local_get(session, url, **kwargs):
            return original_get(session, f"http://127.0.0.1:{server.server_port}/", **kwargs)

        try:
            with patch("requests.Session.get", new=local_get):
                started = time.monotonic()
                with self.assertRaises(TimeoutError):
                    github_releases.fetch_github_releases(
                        SPEC, channels=CHANNELS, total_timeout=0.08)
                self.assertLess(time.monotonic() - started, 1.0)
                Handler.mode = "gzip"
                with self.assertRaisesRegex(RuntimeError, "size limit"):
                    github_releases.fetch_github_releases(
                        SPEC, channels=CHANNELS, max_response_bytes=200)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)


class DownloadPlacementTests(unittest.TestCase):
    def test_final_callback_cancel_preserves_destination_and_resume_cache(self):
        for resume in (False, True):
            with self.subTest(resume=resume), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                dest = root / "final.zip"
                dest.write_bytes(b"old")
                cancel = threading.Event()

                def progress(done, total):
                    if done == total:
                        cancel.set()

                with patch("requests.Session.get", return_value=Response([b"new"], {"Content-Length": "3"})):
                    with self.assertRaises(InterruptedError):
                        downloader.download_release_asset(
                            "https://example.invalid/a", dest, app_key="tool" if resume else "",
                            cancel_event=cancel, progress_cb=progress, channels=CHANNELS,
                            cache_dir=root / "cache")
                self.assertEqual(dest.read_bytes(), b"old")
                self.assertFalse(list(root.glob(".luxiaoguan-cracker-*.part")))
                if resume:
                    self.assertEqual((root / "cache/tool.part").read_bytes(), b"new")
                    self.assertTrue((root / "cache/tool.meta.json").is_file())

    def test_completed_range_cancel_keeps_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "tool.part").write_bytes(b"new")
            downloader._write_meta(root / "tool.meta.json", "v1", "url", "", 3)
            response = Response()
            response.status_code = 416
            cancel = threading.Event()
            with patch("requests.Session.get", return_value=response):
                with self.assertRaises(InterruptedError):
                    downloader.download_release_asset(
                        "url", root / "dest", app_key="tool", tag="v1", expected_size=3,
                        cancel_event=cancel, progress_cb=lambda *_: cancel.set(),
                        channels=CHANNELS, cache_dir=root)
            self.assertEqual((root / "tool.part").read_bytes(), b"new")
            self.assertTrue((root / "tool.meta.json").exists())
            self.assertFalse((root / "dest").exists())

    def test_cross_volume_cancel_during_copy_and_before_commit(self):
        for cancel_at, size in ((3, 2 * 1024 * 1024), (4, 10)):
            with self.subTest(cancel_at=cancel_at), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                src, dest = root / "cache.part", root / "dest.zip"
                payload = b"x" * size
                src.write_bytes(payload)
                dest.write_bytes(b"old")
                cancel = threading.Event()
                check = downloader._check_cancelled
                count = [0]

                def check_cancel(event):
                    count[0] += 1
                    if count[0] == cancel_at:
                        cancel.set()
                    check(event)

                with patch.object(downloader.os, "replace", side_effect=OSError(errno.EXDEV, "cross volume")) as replace:
                    with patch.object(downloader, "_check_cancelled", side_effect=check_cancel):
                        with self.assertRaises(InterruptedError):
                            downloader._move_to_destination(src, dest, cancel)
                self.assertEqual(replace.call_count, 1)
                self.assertEqual(src.read_bytes(), payload)
                self.assertEqual(dest.read_bytes(), b"old")
                self.assertFalse(list(root.glob(".luxiaoguan-cracker-*.part")))

    def test_cross_volume_success_and_commit_failure(self):
        for fail_commit in (False, True):
            with self.subTest(fail_commit=fail_commit), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                src, dest = root / "cache.part", root / "dest.zip"
                src.write_bytes(b"new")
                dest.write_bytes(b"old")
                original_replace = downloader.os.replace
                count = [0]

                def replace(source, target):
                    count[0] += 1
                    if count[0] == 1:
                        raise OSError(errno.EXDEV, "cross volume")
                    if fail_commit:
                        raise PermissionError("destination locked")
                    original_replace(source, target)

                with patch.object(downloader.os, "replace", side_effect=replace):
                    if fail_commit:
                        with self.assertRaises(PermissionError):
                            downloader._move_to_destination(src, dest)
                    else:
                        downloader._move_to_destination(src, dest)
                self.assertEqual(src.exists(), fail_commit)
                self.assertEqual(dest.read_bytes(), b"old" if fail_commit else b"new")
                self.assertFalse(list(root.glob(".luxiaoguan-cracker-*.part")))
