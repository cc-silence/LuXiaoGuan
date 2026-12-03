"""Trusted full-package links survive incremental failures and preserve selection."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from configparser import ConfigParser
import unittest
from unittest.mock import patch
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication,QLabel,QLineEdit,QScrollArea
from tests.test_app_updates import signed,PUBLIC
from modules.app_update_services.manifest import verify_manifest
from modules.desktop_shell.app_update_presenter import AppUpdatePresenter
from modules.settings_pages.app_update_page import AppUpdatePage

APP=QApplication.instance() or QApplication([])

class BrowserFallbackTests(unittest.TestCase):
    def setUp(self):
        self.runtime=QObject();self.runtime._exiting=False;self.runtime.main_window=None;self.runtime.config=ConfigParser()
        with patch('modules.platform_services.app_update_access.read_code',return_value=''):
            self.presenter=AppUpdatePresenter('2.0.8_alpha',self.runtime)
        self.page=AppUpdatePage(self.presenter)

    def tearDown(self):
        self.presenter.stop();self.page.close();self.page.deleteLater();self.runtime.deleteLater();APP.processEvents()

    def test_update_and_test_cards_stay_equal_with_visibility_toggle(self):
        from modules.config_manager import ConfigManager
        from modules.dialog_theme import build_base_stylesheet
        for theme in ('dark.qss','light.qss'):
            self.page.setStyleSheet(build_base_stylesheet(ConfigManager(),theme_name=theme))
            self.page.resize(880,560);self.page.show();APP.processEvents()
            self.assertEqual(self.page.update_card.height(),self.page.test_card.height())
            self.assertFalse(hasattr(self.page,'hint'))
            self.assertEqual(self.page.test_code_button.objectName(),'settingsPrimaryButton')
            self.assertEqual(self.page.test_code_button.objectName(),self.page.check_button.objectName())
            check_top=self.page.check_button.mapTo(self.page,self.page.check_button.rect().topLeft()).y()
            test_top=self.page.test_code_button.mapTo(self.page,self.page.test_code_button.rect().topLeft()).y()
            leave_top=self.page.leave_test_button.mapTo(self.page,self.page.leave_test_button.rect().topLeft()).y()
            self.assertEqual((test_top,leave_top),(check_top,check_top))
            self.assertEqual(self.page.findChild(QScrollArea).horizontalScrollBar().maximum(),0)
            self.assertGreaterEqual(self.page.access_hint.height(),self.page.access_hint.heightForWidth(self.page.access_hint.width()))
            title=self.page.test_card.findChild(QLabel,'settingsSectionTitle')
            self.assertGreaterEqual(self.page.access_hint.x(),title.x()+title.width())
            self.assertLessEqual(self.page.access_hint.x()+self.page.access_hint.width(),self.page.test_card.width())
            self.assertEqual(self.page.test_code_input.echoMode(),QLineEdit.Password)
            self.assertEqual(self.page.test_code_visibility_button.text(),'显示')
            self.page.test_code_visibility_button.click()
            self.assertEqual(self.page.test_code_input.echoMode(),QLineEdit.Normal)
            self.assertEqual(self.page.test_code_visibility_button.text(),'隐藏')
            self.page.test_code_visibility_button.click()
            self.assertEqual(self.page.test_code_input.echoMode(),QLineEdit.Password)
            self.assertEqual(self.page.test_code_visibility_button.text(),'显示')

    def test_link_is_hidden_without_a_verified_release(self):
        self.assertTrue(self.page.package_link_area.isHidden())
        self.assertEqual(self.page.package_link.text(),'')

    def test_failed_download_keeps_verified_link_and_copy_uses_signed_url(self):
        release=verify_manifest(signed(),PUBLIC)
        self.presenter._release=release;self.presenter.state='error';self.presenter.error='offline fixture';self.page.refresh()
        self.assertFalse(self.page.package_link_area.isHidden())
        self.assertTrue(self.page.package_link.isReadOnly())
        self.assertFalse(hasattr(self.page,"browser_download_button"))
        self.assertEqual(self.page.package_link.text(),release.url)
        self.page.copy_package_link_button.click()
        self.assertEqual(APP.clipboard().text(),release.url)
        with patch('PySide6.QtGui.QDesktopServices.openUrl',return_value=True) as opened:
            self.presenter.download_release()
        self.assertEqual(opened.call_args.args[0].toString(),release.url)

    def test_progress_refresh_does_not_destroy_manual_link_selection(self):
        self.presenter._release=verify_manifest(signed(),PUBLIC);self.page.refresh()
        self.page.package_link.selectAll();selected=self.page.package_link.selectedText()
        self.page.refresh()
        self.assertEqual(self.page.package_link.selectedText(),selected)
        self.presenter._release=None;self.page.refresh()
        self.assertTrue(self.page.package_link_area.isHidden());self.assertEqual(self.page.package_link.text(),'')

    def test_ready_page_waits_for_click_and_cancel_preserves_download(self):
        from pathlib import Path
        from unittest.mock import Mock
        from modules.dialog_theme import build_base_stylesheet
        from modules.config_manager import ConfigManager
        self.presenter._release=verify_manifest(signed(),PUBLIC)
        self.presenter.state='ready'
        self.presenter.plan=dict(stage='not-used',full_package=True,download_bytes=self.presenter.release.size,conflicts=[])
        self.runtime.idle_blockers=lambda:[]
        self.runtime.exit_application=Mock()
        from PySide6.QtGui import QFontDatabase,QFont
        if not QFontDatabase.families() and Path('C:/Windows/Fonts/msyh.ttc').is_file():
            QFontDatabase.addApplicationFont('C:/Windows/Fonts/msyh.ttc')
        original_font=APP.font();self.addCleanup(lambda:APP.setFont(original_font))
        if 'Microsoft YaHei UI' in QFontDatabase.families():APP.setFont(QFont('Microsoft YaHei UI',10))
        output=Path('build/update-confirm-review');output.mkdir(parents=True,exist_ok=True)
        for theme in ('dark.qss','light.qss'):
            self.page.setStyleSheet(build_base_stylesheet(ConfigManager(),theme_name=theme))
            self.page.resize(900,700);self.page.refresh();self.page.show();APP.processEvents()
            self.assertTrue(self.page.download_button.isEnabled())
            self.assertIn('\u91cd\u542f',self.page.download_button.text())
            self.assertTrue(self.page.grab().save(str(output/('ready-'+theme+'.png'))))
        with patch('modules.common_widgets.common_dialogs.ConfirmDialog.exec',return_value=0) as confirm,patch('modules.platform_services.app_update_install.launch_helper') as launch:
            self.page.download_button.click()
            confirm.assert_called_once();launch.assert_not_called()
        self.runtime.exit_application.assert_not_called()
        self.assertEqual(self.presenter.state,'ready');self.assertIsNotNone(self.presenter.plan)

    def test_failed_browser_launch_retains_link_and_reports_error(self):
        self.presenter._release=verify_manifest(signed(),PUBLIC);self.page.refresh()
        with patch('PySide6.QtGui.QDesktopServices.openUrl',return_value=False):
            self.presenter.download_release()
        self.assertEqual(self.presenter.state,'error')
        self.assertEqual(self.page.package_link.text(),self.presenter.release.url)

if __name__=='__main__':unittest.main()
