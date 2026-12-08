"""Local performance boundaries without a router or network access."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from tests.test_standalone import APP
from modules.common_widgets.privacy_log_view import PrivacyLogView
from modules.capture_services.openwrt.auto_capture_service import AutoCaptureRadioSession, RadioCaptureStats
from modules.capture_services.openwrt.live_capture_details import LiveCaptureDetails
from modules.capture_services.openwrt.offline_analysis_job import AnalysisBudget, OfflineAnalysisJob
from modules.capture_services.openwrt.auto_capture_log_analyzer import AutoCaptureLogAnalyzer


class CapturePerformanceBoundaries(unittest.TestCase):
    def test_radio_layout_returns_after_empty_snapshot_without_repeated_rebuilds(self):
        """空设备快照后恢复原射频，两个视图均重新显示且稳定刷新不重排。"""
        from modules.main_pages.packet_capture.openwrt.auto_capture_page import AutoCapturePage
        from modules.capture_services.openwrt.auto_capture_service import AutoCaptureService
        from modules.capture_services.openwrt.models import (
            OpenWrtConnectionState, OpenWrtDeviceInfo, OpenWrtRadioInfo,
            OpenWrtSessionSnapshot,
        )
        owner = MagicMock()
        owner.settings = {}
        snapshot = OpenWrtSessionSnapshot(
            connection_state=OpenWrtConnectionState.CONNECTED,
            device=OpenWrtDeviceInfo(radios=(OpenWrtRadioInfo(
                name="radio0", interface="phy0", bands=("5G",), free=True),)),
        )
        owner.openwrt_snapshot = snapshot
        automatic = AutoCaptureService(owner)
        owner.auto_capture = automatic
        with patch.object(automatic, 'refresh_boot_status'), patch.object(automatic, 'refresh_radio_idle_status'):
            page = AutoCapturePage(owner, {})
            try:
                for tabbed in (False, True):
                    with self.subTest(tabbed=tabbed):
                        (page.radio_tabbed if tabbed else page.radio_split).setChecked(True)
                        panel = page.tabbed_container if tabbed else page.split_container
                        card = page.radio_cards['radio0']
                        with patch.object(page, '_reposition_cards', wraps=page._reposition_cards) as reposition:
                            page._on_snapshot_changed(OpenWrtSessionSnapshot())
                            self.assertTrue(panel.isHidden())
                            page._on_snapshot_changed(snapshot)
                            self.assertFalse(panel.isHidden())
                            self.assertIs(page.radio_cards['radio0'], card)
                            page._on_snapshot_changed(snapshot)
                            self.assertEqual(reposition.call_count, 1)
            finally:
                page.dispose()
                page.deleteLater()

    def test_repeated_addressless_output_does_not_allocate_unique_targets(self):
        session = SimpleNamespace(_live_details=LiveCaptureDetails(), _pmkid_set=set(),
                                  _eapol_set=set(), _unknown_pmkid=False, _unknown_eapol=False,
                                  stats=RadioCaptureStats())
        for _ in range(1000):
            AutoCaptureRadioSession._parse_stream_stats(session, 'PMKID EAPOL handshake\n')
        self.assertEqual((len(session._pmkid_set), len(session._eapol_set)), (0, 0))
        self.assertEqual((session.stats.pmkid_count, session.stats.eapol_count), (1, 1))

    def test_character_budget_does_not_rebuild_on_every_append(self):
        view = PrivacyLogView()
        try:
            view.setPlainText(('a' * 240 + '\n') * 829)
            with patch.object(view, '_refresh_privacy', wraps=view._refresh_privacy) as refresh:
                for _ in range(100):
                    view.insert_raw_text('a' * 240 + '\n')
                    self.assertLessEqual(view._raw.characterCount() - 1, view.MAX_RAW_CHARACTERS)
                self.assertLessEqual(refresh.call_count, 2)
        finally:
            view.deleteLater()

    def test_analysis_limits_and_cancellation_are_not_swallowed(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'run_1.log'
            path.write_text('diagnostic text', encoding='utf-8')
            budget = AnalysisBudget()
            budget.MAX_LOG_BYTES = 3
            with self.assertRaises(ValueError):
                AutoCaptureLogAnalyzer.analyze_directory(directory, budget=budget)
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(InterruptedError):
                AutoCaptureLogAnalyzer.analyze_directory(directory, budget=AnalysisBudget(cancel))
            budget = AnalysisBudget(seconds=-1)
            with self.assertRaises(TimeoutError):
                AutoCaptureLogAnalyzer.analyze_directory(directory, budget=budget)

    def test_analysis_job_rejects_duplicate_and_cancels_before_delivery(self):
        entered, release = threading.Event(), threading.Event()
        def analyze(directory, *, budget):
            entered.set()
            release.wait(3)
            budget.check()
        job = OfflineAnalysisJob()
        results = []
        job.completed.connect(lambda *args: results.append(args))
        with patch.object(AutoCaptureLogAnalyzer, 'analyze_directory', side_effect=analyze):
            self.assertTrue(job.start('unused'))
            self.assertTrue(entered.wait(2))
            self.assertFalse(job.start('unused'))
            job.cancel()
            release.set()
            job._thread.join(3)
            APP.processEvents()
            self.assertFalse(job.active)
            self.assertEqual(results, [])
        job.deleteLater()
