"""Linux 下载路径的定向模拟回归，不代表 Debian 桌面验收。"""
from configparser import ConfigParser
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from modules import config_manager as config
from modules.download_services import download_paths
from modules.platform_services import application_paths


class LinuxDesktopDownloadPathsTests(unittest.TestCase):
    """保护桌面默认目录、用户选择以及下载与扫描共用的路径规则。"""

    def test_desktop_lookup_uses_custom_qt_location_without_creating_it(self):
        """桌面重定向由公共接口解析，路径查询不创建目录。"""
        from PySide6.QtCore import QStandardPaths
        with TemporaryDirectory() as folder:
            desktop = Path(folder) / 'custom-desktop'
            with patch.object(application_paths, 'is_linux', return_value=True), \
                    patch.object(QStandardPaths, 'writableLocation', return_value=str(desktop)):
                self.assertEqual(application_paths.user_desktop_directory(), desktop)
                self.assertFalse(desktop.exists())

    def test_empty_or_relative_desktop_location_falls_back_to_home(self):
        """无桌面配置或无效相对路径时，回落到当前用户目录下的 Desktop。"""
        from PySide6.QtCore import QStandardPaths
        with patch.object(application_paths, 'is_linux', return_value=True):
            for location in ('', 'relative-desktop'):
                with self.subTest(location=location), \
                        patch.object(QStandardPaths, 'writableLocation', return_value=location):
                    self.assertEqual(application_paths.user_desktop_directory(), Path.home() / 'Desktop')

    def test_default_and_custom_directory_round_trip(self):
        """默认使用桌面；自选目录保存并重新读取后不附加产品或软件子目录。"""
        with TemporaryDirectory() as folder:
            root = Path(folder)
            desktop, custom = root / 'desktop', root / 'custom'
            manager = config.DownloadConfigManager(root / 'download.ini')
            with patch.object(application_paths, 'is_linux', return_value=True), \
                    patch.object(application_paths, 'user_desktop_directory', return_value=desktop), \
                    patch.object(download_paths, 'is_linux', return_value=True):
                self.assertEqual(manager.normalized_download_dir(''), desktop)
                self.assertEqual(manager.normalized_download_dir(config.USER_DOWNLOADS_TOKEN), desktop)
                data = ConfigParser()
                data.read_dict(manager.DEFAULTS)
                data.set('download', 'download_dir', manager.portable_download_dir(str(custom)))
                manager.save(data)
                saved = manager.load()
                value = saved.get('download', 'download_dir')
                self.assertEqual(manager.normalized_download_dir(value), custom)
                self.assertEqual(download_paths.software_download_directory(manager, 'Tool', value), custom)

    def test_legacy_default_migrates_once_but_custom_subdirectory_is_preserved(self):
        """仅迁移旧内置默认值；用户选的同名子目录保持原值。"""
        with TemporaryDirectory() as folder, patch.object(application_paths, 'is_linux', return_value=True):
            manager = config.DownloadConfigManager(Path(folder) / 'download.ini')
            for separator in ('/', '\\'):
                data = ConfigParser()
                data.read_dict(manager.DEFAULTS)
                data.set('download', 'download_dir', config.USER_DOWNLOADS_TOKEN + separator + config.WINBOX_DOWNLOAD_DIR_NAME)
                manager.save(data)
                migrated = manager.load()
                self.assertEqual(migrated.get('download', 'download_dir'), config.USER_DOWNLOADS_TOKEN)
                self.assertEqual(manager.load().get('download', 'download_dir'), config.USER_DOWNLOADS_TOKEN)
            custom = str(Path(folder) / config.WINBOX_DOWNLOAD_DIR_NAME)
            migrated.set('download', 'download_dir', custom)
            manager.save(migrated)
            self.assertEqual(manager.load().get('download', 'download_dir'), custom)

    def test_directory_button_uses_same_root_once_for_multiple_software_items(self):
        """Linux 创建目录按钮复用下载根目录，不为每项重复创建软件子目录。"""
        from modules.update_services.update_package_scanner import UpdatePackageScanner
        with TemporaryDirectory() as folder, patch.object(download_paths, 'is_linux', return_value=True):
            root = Path(folder) / 'desktop'
            scanner = UpdatePackageScanner(download_manager=Mock(), software_manager=Mock(), update_settings_manager=Mock())
            with patch.object(scanner, 'download_root', return_value=root), \
                    patch.object(scanner, 'enabled_software_items', return_value=[{'name': 'A'}, {'name': 'B'}]):
                messages = scanner.create_software_directories()
            self.assertEqual([message['directory'] for message in messages], [root])
            self.assertTrue(root.is_dir())
            self.assertEqual(list(root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
