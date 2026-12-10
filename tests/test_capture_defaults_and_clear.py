"""Capture defaults and clearing completion markers are consistent with visible rows."""
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock
import unittest
from PySide6.QtWidgets import QWidget
from tests.test_standalone import APP
from modules.display_privacy import DisplayPrivacy
from modules.config_services.capture_settings_manager import CaptureSettingsManager
from modules.capture_services.capture_service import CaptureService
from modules.capture_services.openwrt.models import OpenWrtSessionSnapshot, AccessPointInfo, AccessPointCaptureState, CaptureArtifact
from modules.main_pages.packet_capture.openwrt.access_point_table import AccessPointTable
from modules.main_pages.packet_capture.openwrt.capture_tool_panel import CaptureToolPanel


class CaptureDefaultsAndClearTests(unittest.TestCase):
    def test_single_target_timeout_defaults_to_one_twenty_and_is_transient(self):
        with TemporaryDirectory() as folder:
            manager=CaptureSettingsManager(Path(folder)/'settings.json')
            for settings in ({},{'openwrt':{'scan_seconds':'bad','idle_timeout_seconds':'bad'}}):
                values=manager.normalize(settings)['openwrt']
                self.assertEqual((values['scan_seconds'],values['idle_timeout_seconds']),(120,120))
            # 单目标超时不再从配置继承：旧版本保存的 180 也会回到默认 120。
            values=manager.normalize({'openwrt':{'scan_seconds':24,'idle_timeout_seconds':180}})['openwrt']
            self.assertEqual((values['scan_seconds'],values['idle_timeout_seconds']),(24,120))
        panel=CaptureToolPanel({})
        try:
            self.assertEqual((panel.scan_seconds.value(),panel.capture_seconds.value()),(120,120))
            # 即使外部传入旧值，面板也只从默认 120 开始。
            panel.load_settings({'idle_timeout_seconds':180})
            self.assertEqual(panel.capture_seconds.value(),120)
            # 本次运行内的修改仍用于执行，但不进入写回配置的收集结果。
            panel.capture_seconds.setValue(300)
            self.assertEqual(panel.collect_settings()['idle_timeout_seconds'],300)
            self.assertNotIn('idle_timeout_seconds',panel.collect_settings(include_transient=False))
        finally:
            panel.deleteLater();APP.processEvents()

    def test_old_saved_single_target_timeout_is_removed_from_disk_on_load(self):
        with TemporaryDirectory() as folder:
            folder=Path(folder)
            manager=CaptureSettingsManager()
            # 真实用户使用拆分双存：覆盖到临时目录，避免读写本机配置。
            manager._primary_dir=folder/'user'/'capture'
            manager._mirror_dir=folder/'app'/'capture'
            stale={'scan_seconds':30,'idle_timeout_seconds':60}
            for directory in (manager._primary_dir,manager._mirror_dir):
                directory.mkdir(parents=True,exist_ok=True)
                (directory/'openwrt_settings.json').write_text(json.dumps(stale),encoding='utf-8')
            values=manager.load()['openwrt']
            self.assertEqual((values['scan_seconds'],values['idle_timeout_seconds']),(30,120))
            # 升级读取时就把旧值写回 120，磁盘两份都不再保留 60。
            for directory in (manager._primary_dir,manager._mirror_dir):
                on_disk=json.loads((directory/'openwrt_settings.json').read_text(encoding='utf-8'))
                self.assertEqual(on_disk['idle_timeout_seconds'],120)
                self.assertEqual(on_disk['scan_seconds'],30)
            # 已经是 120 的配置读取时不改写文件。
            clean=(manager._primary_dir/'openwrt_settings.json')
            before=clean.read_bytes()
            manager.load()
            self.assertEqual(clean.read_bytes(),before)

    def test_clear_includes_current_artifact_targets_with_privacy_on_or_off(self):
        for enabled in (False,True):
            with self.subTest(privacy=enabled),TemporaryDirectory() as folder:
                owner=QWidget();owner.display_privacy=DisplayPrivacy(owner)
                owner.display_privacy.set_enabled(enabled)
                table=AccessPointTable(owner)
                a=AccessPointInfo('AA:BB:CC:DD:EE:01','Private-One',-40,channel=6,encryption="WPA2",capture_state=AccessPointCaptureState.CAPTURED)
                b=AccessPointInfo('AA:BB:CC:DD:EE:02','Private-Two',-45,channel=6,encryption="WPA2",capture_state=AccessPointCaptureState.CAPTURED)
                path=Path(folder)/'keep.cap';path.write_bytes(b'preserved')
                artifact=CaptureArtifact('cap',str(path),bssid=a.bssid,verified=True)
                snapshot=replace(OpenWrtSessionSnapshot(),access_points=(a,b),artifacts=(artifact,))
                service=NS(_verified_history={a.bssid:{},b.bssid:{}},
                    verified_results=NS(availability={a.bssid:'present'},revision=1),
                    openwrt_backend=NS(snapshot=snapshot),openwrtSnapshotChanged=Mock(),verifiedHistoryChanged=Mock())
                table.set_access_points(snapshot.access_points)
                before=table.item(0,table.STATUS_COLUMN).text()
                self.assertEqual(CaptureService.clear_verified_history(service),2)
                after=service.openwrt_backend.snapshot
                table.set_access_points(after.access_points);APP.processEvents()
                for row in range(2):
                    self.assertNotEqual(table.item(row,table.STATUS_COLUMN).text(),before)
                self.assertTrue(all(p.capture_state==AccessPointCaptureState.PENDING for p in after.access_points))
                self.assertEqual(after.artifacts,(artifact,));self.assertEqual(path.read_bytes(),b'preserved')
                self.assertEqual(service.verified_results.revision,2)
                self.assertEqual(service._verified_history,{})
                service.openwrtSnapshotChanged.emit.assert_called_once_with(after)
                owner.close();owner.deleteLater();APP.processEvents()
