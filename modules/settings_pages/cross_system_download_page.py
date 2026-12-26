"""Settings page for manually downloading another platform's latest package."""
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QFileSystemWatcher, Qt
from PySide6.QtWidgets import QBoxLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from shiboken6 import isValid

from modules.desktop_shell.cross_system_download_presenter import CrossSystemDownloadPresenter
from modules.platform_services.windows_shortcuts import open_download_location
from modules.settings_pages.cracker_update_page import CrackerAppCard
from modules.settings_pages.settings_widgets import create_settings_section_title, create_settings_scroll_page
from modules.ui_scale_manager import UiScaleManager


class _DownloadCard(CrackerAppCard):
    def __init__(self, spec, presenter, parent):
        self._watcher = QFileSystemWatcher()
        super().__init__(spec, presenter, parent, simple_mode=True)
        self._watcher.setParent(self)
        self._watcher.fileChanged.connect(self._file_changed)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status_label.installEventFilter(self)

    def _file_changed(self, path):
        if self._item().get("downloaded_path") == path:
            self.refresh()

    def refresh(self):
        item = self._item()
        path = item.get("downloaded_path") if item.get("state") == "downloaded" else ""
        if path:
            try:
                exists = Path(path).is_file()
            except OSError:
                exists = False
            if not exists:
                path = ""
                item.update(state="ready" if item.get("release") else "idle", path="", downloaded_path="",
                            download_completed=0, download_total=0, download_destination="")
        watched = self._watcher.files()
        if watched and path not in watched:
            self._watcher.removePaths(watched)
        if path and path not in watched:
            self._watcher.addPath(path)
        super().refresh()
        if item.get("state") == "cancelling":
            self.status_label.setText("正在取消下载…")
            self.check_button.setEnabled(False)
            self.download_button.setEnabled(False)
        self.status_label.setToolTip(path or "")
        self._fit_path()

    def _fit_path(self):
        label = self.status_label
        if label.toolTip():
            prefix = "已下载到："
            metrics = label.fontMetrics()
            available = max(0, label.contentsRect().width() - metrics.horizontalAdvance(prefix))
            label.setText(prefix + metrics.elidedText(label.toolTip(), Qt.ElideMiddle, available))

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Resize, QEvent.FontChange) and watched is self.status_label:
            self._fit_path()
        return super().eventFilter(watched, event)

    def _open_folder(self):
        path = self._item().get("downloaded_path")
        if not path:
            return
        try:
            if not open_download_location(path, on_error=self._folder_error):
                self._folder_error("请检查系统默认文件管理器设置。")
        except FileNotFoundError:
            self.refresh()
            self._folder_error("下载文件或目录不存在，请重新下载。")
        except (OSError, RuntimeError, ValueError) as exc:
            self._folder_error(f"请检查目录权限和系统默认文件管理器设置。\n{exc}")

    def _folder_error(self, message):
        if isValid(self):
            from modules.common_widgets.common_dialogs import MessageDialog
            MessageDialog("无法打开文件所在目录", message, self.window()).exec()


class CrossSystemDownloadPage(QWidget):
    """Two fixed-platform cards, using the established cracker card component."""
    def __init__(self, current_system, parent=None, presenter=None):
        super().__init__(parent)
        self.presenter = presenter or CrossSystemDownloadPresenter(current_system, self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        page, container, layout = create_settings_scroll_page(self)
        outer.addWidget(page)
        layout.addWidget(create_settings_section_title("跨系统下载", container))
        row = QHBoxLayout()
        UiScaleManager.for_widget(container).bind_layout(row, margins=(0, 0, 0, 0), spacing=12)
        self.cards = {}
        for system in self.presenter.systems:
            spec = SimpleNamespace(key=system, display_name=system, repo_url="")
            card = _DownloadCard(spec, self.presenter, container)
            self.cards[system] = card
            row.addWidget(card, 1, Qt.AlignTop)
        layout.addLayout(row)
        layout.addStretch()
        self._row = row
        self._viewport = page.viewport()
        self._viewport.installEventFilter(self)
        self.presenter.changed.connect(self.refresh)

    def eventFilter(self, watched, event):
        if watched is self._viewport and event.type() == QEvent.Resize:
            self._fit_cards()
        return super().eventFilter(watched, event)

    def _fit_cards(self):
        margins = self._row.parentWidget().layout().contentsMargins()
        available = self._viewport.width() - margins.left() - margins.right()
        required = sum(card.minimumSizeHint().width() for card in self.cards.values()) + self._row.spacing()
        self._row.setDirection(QBoxLayout.LeftToRight if available >= required else QBoxLayout.TopToBottom)

    def refresh(self):
        for card in self.cards.values():
            card.refresh()
        self._fit_cards()
