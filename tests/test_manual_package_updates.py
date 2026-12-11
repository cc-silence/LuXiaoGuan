"""Full-package-only publishing and old-catalog client behavior."""
import hashlib,json,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
import tests.test_app_updates as fixtures
from scripts.publishing import application

class ManualPublishingTests(unittest.TestCase):
 def test_preparation_never_generates_catalog_or_blobs(self):
  with tempfile.TemporaryDirectory() as temporary:
   root=Path(temporary);archive=root/'LuXiaoGuan_v2.0.9_alpha_20261030_080000.zip'
   with zipfile.ZipFile(archive,'w') as zipped:zipped.writestr('LuXiaoGuan/LuXiaoGuan.exe',b'fixture')
   descriptor=root/'descriptor.json';descriptor.write_text(json.dumps(dict(product='RouterManager',platform='win-x64',version='2.0.9_alpha',archive=archive.name,size=archive.stat().st_size,sha256=hashlib.sha256(archive.read_bytes()).hexdigest())),encoding='utf-8')
   with patch.object(application,'ROOT',root),patch.object(application,'metadata_path',return_value=descriptor),patch.object(application,'sign',fixtures.signed),patch.object(application,'PUBLIC_KEY',fixtures.PUBLIC):
    _,manifest,payload,objects=application.prepare(archive,'manual fixture')
   self.assertEqual(objects,{})
   self.assertEqual(payload['delivery_mode'],'full-package')
   self.assertNotIn('catalog_url',payload)
   self.assertEqual([p.name for p in manifest.parent.iterdir()],['manifest.json'])

 def test_manifest_history_rolls_forward_from_previous_release(self):
  previous=dict(fixtures.PAYLOAD,version='2.0.8_alpha',notes='older',published_at='2026-10-18T12:00:00+08:00',
                history=[dict(version='2.0.7_alpha',notes='oldest',published_at='2026-10-17T12:00:00+08:00',resource_revision=0),
                         dict(version='2.0.8_alpha',notes='older',published_at='2026-10-18T12:00:00+08:00',resource_revision=0)])
  payload=dict(fixtures.PAYLOAD,version='2.0.9_alpha',notes='newer',published_at='2026-10-19T12:00:00+08:00')
  with tempfile.TemporaryDirectory() as temporary:
   path=Path(temporary)/'manifest.json';path.write_bytes(fixtures.signed(previous))
   with patch.object(application,'PUBLIC_KEY',fixtures.PUBLIC),patch.object(application,'_history_seed',return_value=[]):
    history=application._release_history(payload,path)
  self.assertEqual([item['version'] for item in history],['2.0.7_alpha','2.0.8_alpha','2.0.9_alpha'])
  self.assertEqual(history[-1]['notes'],'newer')

 def test_history_seed_restores_release_before_manifest_history(self):
  payload=dict(fixtures.PAYLOAD,version='2.0.9_alpha',notes='newer',published_at='2026-10-19T12:00:00+08:00')
  history=application._release_history(payload)
  self.assertEqual([item['version'] for item in history],['1.1.0','2.0.9_alpha'])
  self.assertIn('首个正式版',history[0]['notes'])
  self.assertEqual(history[-1]['notes'],'newer')

 def test_retry_reuse_ignores_nested_history_timestamps(self):
  first=dict(fixtures.PAYLOAD,history=[dict(version='2.0.9_alpha',notes='new',published_at='2026-10-19T12:00:00+08:00',resource_revision=0)])
  retry=dict(first,published_at='2026-10-19T12:05:00+08:00',
             history=[dict(version='2.0.9_alpha',notes='new',published_at='2026-10-19T12:05:00+08:00',resource_revision=0)])
  self.assertEqual(application._comparable(first),application._comparable(retry))

 def test_history_format_uses_manifest_entries_without_catalog(self):
  from modules.app_update_services.catalog import format_history,history_rows
  history=[dict(version='2.0.8_alpha',notes='old',published_at='2026-10-18T12:00:00+08:00',resource_revision=0),
           dict(version='2.0.9_alpha',notes='new',published_at='2026-10-19T12:00:00+08:00',resource_revision=0)]
  text=format_history(history_rows(history,'2.0.8_alpha'))
  self.assertIn('2.0.9_alpha',text);self.assertIn('new',text);self.assertNotIn('old',text)

class ManualCheckingTests(unittest.TestCase):
 def test_old_catalog_metadata_does_not_trigger_a_catalog_request(self):
  fixture=fixtures.NetworkTests('test_real_http_new_version_and_repeat_check')
  fixtures.NetworkTests.setUpClass();fixture.setUp()
  try:
   payload=dict(fixtures.PAYLOAD,catalog_url='https://unreachable.invalid/catalog.json',catalog_sha256='a'*64,catalog_size=100)
   raw=fixtures.signed(payload)
   with patch.object(fixtures,'signed',return_value=raw):result=fixture.run_check()
   self.assertEqual(result[0][0],'ok')
   self.assertIsNone(result[0][1].catalog)
   self.assertEqual(fixture.checker._stage,'manifest')
  finally:fixture.tearDown();fixtures.NetworkTests.tearDownClass()

class ManualPageTests(unittest.TestCase):
 def test_old_incremental_release_uses_browser_without_transfer_or_install(self):
  from configparser import ConfigParser
  from dataclasses import replace
  from PySide6.QtCore import QObject
  from modules.desktop_shell.app_update_presenter import AppUpdatePresenter
  from modules.settings_pages.app_update_page import AppUpdatePage
  runtime=QObject();runtime._exiting=False;runtime.main_window=None;runtime.config=ConfigParser()
  with patch('modules.platform_services.app_update_access.read_code',return_value=''):
   presenter=AppUpdatePresenter('2.0.8_alpha',runtime)
  page=AppUpdatePage(presenter)
  try:
   release=replace(fixtures.verify_manifest(fixtures.signed(),fixtures.PUBLIC),catalog={'files':[],'history':[]})
   presenter._inline_check=True;presenter._completed(release,True)
   with patch.object(presenter,'prepare_plan') as download,patch('PySide6.QtGui.QDesktopServices.openUrl') as browser:
    page.download_button.click()
   download.assert_called_once_with(download=True);browser.assert_not_called()

  finally:
   presenter.stop();page.close();page.deleteLater();runtime.deleteLater();fixtures.APP.processEvents()

 def test_all_versions_view_uses_signed_manifest_history_without_catalog(self):
  from dataclasses import replace
  from PySide6.QtCore import QObject
  from configparser import ConfigParser
  from modules.desktop_shell.app_update_presenter import AppUpdatePresenter
  from modules.settings_pages.app_update_page import AppUpdatePage
  runtime=QObject();runtime._exiting=False;runtime.main_window=None;runtime.config=ConfigParser()
  with patch('modules.platform_services.app_update_access.read_code',return_value=''):
   presenter=AppUpdatePresenter('2.0.8_alpha',runtime)
  page=AppUpdatePage(presenter)
  try:
   history=[dict(version='2.0.8_alpha',notes='older',published_at='2026-10-18T12:00:00+08:00',resource_revision=0),
            dict(version='2.0.9_alpha',notes='newer',published_at='2026-10-19T12:00:00+08:00',resource_revision=0)]
   release=replace(fixtures.verify_manifest(fixtures.signed(dict(fixtures.PAYLOAD,history=history)),fixtures.PUBLIC),catalog=None)
   presenter._inline_check=True;presenter._completed(release,True)
   page.view_mode.setCurrentIndex(1)
   titles=[s.title for s in page.release_sections]
   bodies="\n".join(lbl.text() for s in page.release_sections for lbl in s.findChildren(type(page.version_label)))
   self.assertIn('2.0.8_alpha',titles);self.assertIn('2.0.9_alpha',titles);self.assertIn('newer',bodies)
  finally:
   presenter.stop();page.close();page.deleteLater();runtime.deleteLater();fixtures.APP.processEvents()

if __name__=='__main__':unittest.main()
