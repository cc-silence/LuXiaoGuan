"""普通单目标抓包运行时默认超时的回归测试。"""

import ast
from pathlib import Path
import unittest

from modules.capture_services.auto_handshake import AutoHandshakeRequest
from modules.capture_services.openwrt.models import AccessPointInfo


ROOT = Path(__file__).resolve().parents[1]


class CaptureRuntimeTimeoutDefaultTests(unittest.TestCase):
    def test_auto_handshake_uses_120_for_missing_and_zero(self):
        point = AccessPointInfo("02:11:22:33:44:55", band="2.4G", channel=6, selected=True)
        for settings in ({}, {"idle_timeout_seconds": 0}):
            with self.subTest(settings=settings):
                request = AutoHandshakeRequest.from_selection((point,), settings)
                self.assertEqual(request.capture_seconds, 120)

    def test_runtime_default_fallbacks_are_120(self):
        paths = (
            "modules/capture_services/capture_service.py",
            "modules/capture_services/backends/openwrt_backend.py",
            "modules/capture_services/parallel_handshake.py",
            "modules/capture_services/auto_handshake.py",
        )
        for relative in paths:
            with self.subTest(path=relative):
                tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
                matches = []
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        if node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant):
                            if node.args[0].value == "idle_timeout_seconds" and len(node.args) > 1:
                                matches.append(node.args[1])
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        if node.func.attr == "get" and node.keywords:
                            for keyword in node.keywords:
                                if keyword.arg == "idle_timeout_seconds":
                                    matches.append(keyword.value)
                self.assertTrue(matches, f"no runtime idle timeout fallback found in {relative}")
                self.assertTrue(
                    all(isinstance(node, ast.Constant) and node.value == 120 for node in matches),
                    f"runtime idle timeout fallback is not 120 in {relative}",
                )

    def test_scan_and_pmkid_timeout_fields_are_not_relabelled(self):
        auto_source = (ROOT / "modules/capture_services/auto_handshake.py").read_text(encoding="utf-8")
        self.assertIn('settings.get("scan_seconds", 60)', auto_source)
        source = (ROOT / "modules/capture_services/backends/openwrt_backend.py").read_text(encoding="utf-8")
        self.assertIn('settings.get("scan_seconds", 120)', source)
        self.assertIn('settings.get("pmkid_idle_timeout_seconds", 180)', source)


if __name__ == "__main__":
    unittest.main()
