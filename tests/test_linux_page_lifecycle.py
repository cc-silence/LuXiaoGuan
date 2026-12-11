"""Idle Linux views are rebuilt from services without stopping their tasks."""
import unittest
import sys
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from shiboken6 import isValid
from tests import test_standalone as standalone
from modules.main_pages.packet_capture.openwrt.openwrt_page import OpenWrtPage, create_openwrt_page
from modules.main_pages.packet_capture.openwrt.linux_page_lifecycle import LinuxOpenWrtPage
from modules.main_pages.packet_capture.openwrt.router_login_page import RouterLoginPage
from modules.capture_services.openwrt.models import AccessPointInfo

APP = standalone.APP

class LinuxPageLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        factory = patch('modules.main_pages.packet_capture_page.create_openwrt_page',
                        side_effect=LinuxOpenWrtPage)
        factory.start()
        cls.addClassCleanup(factory.stop)
        standalone.StandaloneTests.setUpClass()
        cls.window = standalone.StandaloneTests.window
        cls.container = cls.window.packet_capture_page.openwrt_tab

    @classmethod
    def tearDownClass(cls):
        standalone.StandaloneTests.tearDownClass()

    def tearDown(self):
        self.container.show_page('login')
        self.container.service.set_openwrt_access_points(())
        APP.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_idle_page_destroyed_and_state_restored_without_duplicate_buttons(self):
        owner = self.container
        with patch.object(type(owner.service), 'is_busy', new=property(lambda _service: False)):
            owner.service.set_openwrt_access_points((AccessPointInfo(
                '02:00:00:00:00:01', ssid='saved AP', channel=1, encryption='WPA2',
            ),))
            owner.service.set_openwrt_selected_bssids(('02:00:00:00:00:01',))
            page = owner.show_page('capture')
            page.tools.capture_seconds.setValue(347)
            page.access_points.sortItems(4, Qt.AscendingOrder)
            filters = page.access_points.signal_filter.overlay
            filters.search.setPlainText('retained search')
            filters.only_checked.setChecked(True)
            filters.hide_hidden.setChecked(True)
            filters.toggle.setChecked(True)
            panel = page.info_panel
            panel.append_info('retained log')
            page.info_dock.set_collapsed(True)
            button_count = panel.zoom_overlay.layout().count()
            owner.show_page('login')
        self.assertNotIn('capture', owner._created_pages)
        self.assertEqual(owner.collect_settings()['idle_timeout_seconds'], 347)
        self.assertNotIn('idle_timeout_seconds', owner.collect_settings(include_transient=False))
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertFalse(isValid(page))
        self.assertTrue(isValid(panel))
        with patch.object(type(owner.service), 'is_busy', new=property(lambda _service: False)):
            rebuilt = owner.show_page('capture')
        self.assertIsNot(rebuilt, page)
        self.assertEqual(rebuilt.tools.capture_seconds.value(), 347)
        self.assertEqual(rebuilt.access_points.rowCount(), 1)
        self.assertEqual(rebuilt.access_points.selected_bssids(), ('02:00:00:00:00:01',))
        self.assertEqual(rebuilt.access_points.horizontalHeader().sortIndicatorSection(), 4)
        restored = rebuilt.access_points.signal_filter.overlay
        self.assertEqual(restored.search.toPlainText(), 'retained search')
        self.assertTrue(restored.only_checked.isChecked())
        self.assertTrue(restored.hide_hidden.isChecked())
        self.assertTrue(restored.toggle.isChecked())
        self.assertTrue(rebuilt.info_dock.collapsed)
        self.assertEqual(panel.zoom_overlay.layout().count(), button_count)
        self.assertIn('retained log', panel.info_box.toPlainText())

    def test_busy_page_retained_then_released_on_activity_event(self):
        owner = self.container
        busy = [True]
        with patch.object(type(owner.service), 'is_busy', new=property(lambda _service: busy[0])):
            page = owner.show_page('capture')
            owner.show_page('login')
            self.assertIs(owner._created_pages['capture'], page)
            busy[0] = False
            owner.service.activityChanged.emit()
            APP.processEvents()
        self.assertNotIn('capture', owner._created_pages)

    def test_historical_masked_ssid_stays_hidden_after_page_rebuild(self):
        owner = self.container
        with patch.object(type(owner.service), 'is_busy', new=property(lambda _service: False)):
            owner.service.set_openwrt_access_points((AccessPointInfo(
                '02:00:00:00:00:02', ssid='private-network-name', channel=1, encryption='WPA2',
            ),))
            page = owner.show_page('capture')
            page.access_points.set_masked(mask_ssid=True)
            page.info_panel.append_info('last seen private-network-name')
            self.assertNotIn('private-network-name', page.info_panel.info_box.toPlainText())
            panel = page.info_panel
            owner.show_page('login')
            owner.service.set_openwrt_access_points(())
            rebuilt = owner.show_page('capture')
            self.assertIs(rebuilt.info_panel, panel)
            self.assertNotIn('private-network-name', panel.info_box.toPlainText())

    def test_history_can_be_hidden_after_rebuild_when_mask_was_previously_off(self):
        owner = self.container
        with patch.object(type(owner.service), 'is_busy', new=property(lambda _service: False)):
            owner.service.set_openwrt_access_points((AccessPointInfo(
                '02:00:00:00:00:03', ssid='historical-private-name', channel=1, encryption='WPA2',
            ),))
            page = owner.show_page('capture')
            page.access_points.set_masked(mask_ssid=False, mask_bssid=False)
            page.info_panel.append_info('last seen historical-private-name 02:00:00:00:00:03')
            panel = page.info_panel
            owner.show_page('login')
            owner.service.set_openwrt_access_points(())
            rebuilt = owner.show_page('capture')
            rebuilt.access_points.set_masked(mask_ssid=True, mask_bssid=True)
            self.assertNotIn('historical-private-name', panel.info_box.toPlainText())
            self.assertNotIn('02:00:00:00:00:03', panel.info_box.toPlainText())

    def test_export_or_probe_is_not_cancelled_to_reclaim_page(self):
        owner = self.container
        with patch.object(type(owner.service), 'is_busy', new=property(lambda _service: False)):
            page = owner.show_page('capture')
            for controller, field in ((page.signal_export, '_job'), (page.scan_default_band, '_event')):
                with patch.object(controller, field, object()), patch.object(page.signal_export, 'dispose') as dispose, patch.object(page.scan_default_band, 'cancel'):
                    owner.show_page('login')
                    self.assertIs(owner._created_pages['capture'], page)
                    dispose.assert_not_called()
                owner.show_page('capture')

    def test_closed_settings_dialog_is_deleted_and_reopened_from_saved_fields(self):
        owner = self.container
        owner.show_capture_settings()
        dialog = owner._settings_dialog
        dialog.page.auto_open.setChecked(False)
        dialog.page.active_deauth.setChecked(False)
        dialog.reject()
        self.assertIsNone(owner._settings_dialog)
        self.assertNotIn('settings', owner._created_pages)
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertFalse(isValid(dialog))
        owner.show_capture_settings()
        self.assertFalse(owner._settings_dialog.page.auto_open.isChecked())
        self.assertFalse(owner._settings_dialog.page.active_deauth.isChecked())
        owner._settings_dialog.reject()

    def test_windows_factory_retains_original_page_policy(self):
        with patch('modules.platform_services.runtime.current_os', return_value='windows'), patch.object(RouterLoginPage, '_load_saved_password'):
            owner = create_openwrt_page(self.container.service, dict(self.container.settings))
        try:
            self.assertIs(type(owner), OpenWrtPage)
            capture = owner.show_page('capture')
            owner.show_page('login')
            self.assertIs(owner._created_pages['capture'], capture)
            self.assertIsInstance(self.container, LinuxOpenWrtPage)
        finally:
            owner.dispose()
            owner.deleteLater()

    def test_first_page_export_completion_releases_hidden_idle_view(self):
        with patch.object(RouterLoginPage, '_load_saved_password'):
            owner = LinuxOpenWrtPage(self.container.service, dict(self.container.settings))
        try:
            with patch.object(type(owner.service), 'is_busy', new=property(lambda _service: False)):
                page = owner.show_page('capture')
                page.signal_export._job = object()
                owner.show_page('login')
                self.assertIs(owner._created_pages['capture'], page)
                page.signal_export._finished(False, '', 0)
                APP.processEvents()
                self.assertNotIn('capture', owner._created_pages)
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                self.assertFalse(isValid(page))
        finally:
            # Do not leave a fake export job for disposal after a failed check.
            if 'capture' in owner._created_pages:
                owner._created_pages['capture'].signal_export._job = None
            owner.dispose()
            owner.deleteLater()

    def test_settings_close_reopen_drops_scroll_callbacks_with_deleted_dialog(self):
        from PySide6.QtTest import QTest
        owner = self.container
        errors = []
        with patch.object(sys, 'excepthook', side_effect=lambda *args: errors.append(args)):
            for _ in range(3):
                owner.show_capture_settings()
                dialog = owner._settings_dialog
                scroll = dialog.page.scroll_area
                APP.processEvents()
                scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
                # Keep a real scroll animation and service layout callbacks in
                # flight when the Linux finished handler deletes the dialog.
                scroll._original_y = scroll.widget().y()
                scroll._overscroll_val = 12.0
                scroll._bounce_back()
                owner.service.openwrtSnapshotChanged.emit(owner.service.openwrt_snapshot)
                dialog.reject()
                self.assertIsNone(owner._settings_dialog)
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                self.assertFalse(isValid(scroll))
                owner.show_capture_settings()
                APP.processEvents()
                owner._settings_dialog.reject()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                QTest.qWait(180)
        self.assertEqual([(kind.__name__, str(exc)) for kind, exc, _tb in errors], [])
