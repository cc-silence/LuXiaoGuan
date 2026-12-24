"""Embedded settings page with immediate persistence and scoped appearance."""
import sys

from .identity import DISPLAY_NAME
from PySide6.QtCore import Qt, QSignalBlocker, Signal
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame
from modules.common_widgets.settings_nav_panel import SettingsNavPanel
from .close_behavior import normalize_close_action
from modules.common_widgets.common_dialogs import MessageDialog
from modules.common_widgets.combo_box import CommonComboBox
from modules.config_services.proxy_config_manager import ProxyConfigManager
from modules.settings_pages.proxy_settings_page import build_proxy_page
from modules.settings_pages.settings_widgets import create_hint_label, create_settings_scroll_page, create_settings_section_title, create_separator
from modules.ui_scale_manager import UiScaleManager


class RouterSettings(QFrame):
    """Settings apply immediately; update work remains owned by the runtime."""
    finished = Signal(int)

    def __init__(self, owner):
        super().__init__(owner)
        self.setObjectName("settingsWindowFrame")
        self.owner = owner
        self.scale_manager = owner.scale_manager
        initial_scale = self.scale_manager.global_scale
        initial_family = self.scale_manager.font_family
        self.content_layout = QHBoxLayout(self)
        self.scale_manager.bind_layout(self.content_layout, margins=(4,4,4,0), spacing=12)
        self.nav_panel = SettingsNavPanel(self)
        self.scale_manager.bind_metrics(self.nav_panel, min_width=130)
        self.nav_panel.add_title("\u8bbe\u7f6e")
        self.nav_panel.add_section("\u8f6f\u4ef6\u8bbe\u7f6e")
        self.nav_panel.add_button("\u5168\u5c40\u8bbe\u7f6e", ":/icons/images/icons/cil-settings.png")
        self.nav_panel.add_button("\u4ee3\u7406\u8bbe\u7f6e", ":/icons/images/icons/cil-link-alt.png")
        self.nav_panel.add_spacing()
        self.nav_panel.add_section(DISPLAY_NAME)
        self.nav_panel.add_button("\u5728\u7ebf\u66f4\u65b0", ":/icons/images/icons/cil-reload.png")
        self.nav_panel.add_button("\u8dd1\u5305\u8f6f\u4ef6\u66f4\u65b0", ":/icons/images/icons/cil-cloud-download.png")
        self.nav_panel.add_button("\u8de8\u7cfb\u7edf\u4e0b\u8f7d", ":/icons/images/icons/cil-cloud-download.png")
        self.nav_panel.add_stretch()
        self.content_layout.addWidget(self.nav_panel)
        right = QVBoxLayout()
        right.setContentsMargins(0,0,0,0)
        right.setSpacing(0)
        self.content_layout.addLayout(right, 1)
        self.pages = QStackedWidget(self)
        right.addWidget(self.pages, 1)
        for index, button in enumerate(self.nav_panel.buttons):
            button.clicked.connect(lambda _checked=False, index=index: self.pages.setCurrentIndex(index))
        self.pages.currentChanged.connect(lambda index: self.nav_panel.set_checked(self.nav_panel.buttons[index]))
        self.pages.currentChanged.connect(self._ensure_page)
        self.nav_panel.set_checked(self.nav_panel.buttons[0])
        appearance, container, layout = create_settings_scroll_page(self.pages)
        layout.addWidget(create_settings_section_title("\u754c\u9762\u5916\u89c2", container))
        self.ui_scale_combo = CommonComboBox(container)
        for level, label in zip(UiScaleManager.GLOBAL_LEVELS, ("\u6807\u51c6", "\u8f83\u5927", "\u5927", "\u7279\u5927")):
            self.ui_scale_combo.addItem(f"{label} ({level}%)", level)
        self.ui_scale_combo.setCurrentIndex(self.ui_scale_combo.findData(initial_scale))
        self.ui_scale_combo.setToolTip("\u540c\u65f6\u8c03\u6574\u6587\u5b57\u548c\u63a7\u4ef6\u5927\u5c0f\uff0c\u9009\u62e9\u540e\u7acb\u5373\u4fdd\u5b58\u5e76\u751f\u6548\u3002")
        self.ui_font_combo = CommonComboBox(container)
        fonts = [("\u9ed8\u8ba4\u5b57\u4f53 (\u5fae\u8f6f\u96c5\u9ed1)", "default"), ("\u5fae\u8f6f\u96c5\u9ed1\uff08\u7c97\u4f53\uff09", "bold"), ("\u5b8b\u4f53", "SimSun"), ("\u9ed1\u4f53", "SimHei"), ("\u5fae\u8f6f\u96c5\u9ed1", "Microsoft YaHei"), ("\u6977\u4f53", "KaiTi"), ("\u4eff\u5b8b", "FangSong"), ("Arial", "Arial"), ("Consolas", "Consolas")]
        for label, value in fonts:
            self.ui_font_combo.addItem(label, value)
        self.ui_font_combo.setCurrentIndex(max(0, self.ui_font_combo.findData(initial_family)))
        self.ui_font_combo.setToolTip("\u9009\u62e9\u754c\u9762\u5b57\u4f53\uff0c\u6587\u5b57\u5927\u5c0f\u8ddf\u968f\u754c\u9762\u7f29\u653e\u3002")
        self._add_row(layout, container, "\u754c\u9762\u7f29\u653e", self.ui_scale_combo)
        self._add_row(layout, container, "\u754c\u9762\u5b57\u4f53", self.ui_font_combo)
        layout.addWidget(create_separator(container))
        layout.addWidget(create_settings_section_title("\u884c\u4e3a\u8bbe\u7f6e", container))
        self.close_button_action_combo = CommonComboBox(container)
        for text, value in (("\u6bcf\u6b21\u8be2\u95ee", "ask"), ("\u5173\u95ed\u8f6f\u4ef6", "exit"), ("\u6700\u5c0f\u5316\u5230\u6258\u76d8", "tray")):
            self.close_button_action_combo.addItem(text, value)
        action = normalize_close_action(owner.runtime.config.get("runtime", "close_button_action", fallback="ask"))
        self.close_button_action_combo.setCurrentIndex(self.close_button_action_combo.findData(action))
        self.close_button_action_combo.setToolTip("\u63a7\u5236\u6807\u9898\u680f\u5173\u95ed\u6309\u94ae\u3002\u6258\u76d8\u6a21\u5f0f\u7ee7\u7eed\u540e\u53f0\u4efb\u52a1\uff0c\u53ef\u4ece\u6258\u76d8\u6062\u590d\u6216\u9000\u51fa\u3002")
        self._add_row(layout, container, "\u5173\u95ed\u6309\u94ae\u884c\u4e3a", self.close_button_action_combo)
        layout.addWidget(create_hint_label("\u8bbe\u7f6e\u4fee\u6539\u540e\u81ea\u52a8\u4fdd\u5b58\u5e76\u751f\u6548\u3002", appearance))
        layout.addWidget(create_separator(container))
        from modules.settings_pages.desktop_shortcut_section import DesktopShortcutSection
        self.desktop_shortcut_section = DesktopShortcutSection(owner.runtime.desktop_shortcuts, container)
        layout.addWidget(self.desktop_shortcut_section)
        layout.addWidget(create_separator(container))
        from modules.settings_pages.diagnostic_log_section import DiagnosticLogSection
        self.diagnostic_log_section = DiagnosticLogSection(owner.runtime, container)
        layout.addWidget(self.diagnostic_log_section)
        layout.addStretch()
        self.pages.addWidget(appearance)
        self._proxy_page_placeholder = None
        if sys.platform == "linux":
            self._proxy_page_placeholder = QFrame(self.pages)
            self._proxy_page_placeholder.setObjectName("settingsDeferredPage")
            self.pages.addWidget(self._proxy_page_placeholder)
        else:
            self.proxy_config_manager = ProxyConfigManager()
            self.pages.addWidget(build_proxy_page(self, immediate=True))
        self.update_page = None
        self.cracker_update_page = None
        self.cross_system_download_page = None
        self._deferred_page_placeholders = []
        for _ in range(3):
            placeholder = QFrame(self.pages)
            placeholder.setObjectName("settingsDeferredPage")
            self._deferred_page_placeholders.append(placeholder)
            self.pages.addWidget(placeholder)
        for combo in (self.ui_scale_combo, self.ui_font_combo, self.close_button_action_combo):
            combo.currentIndexChanged.connect(self._apply_settings)
        self.sync_appearance()

    def _ensure_page(self, index):
        """Create heavyweight update pages only when their tab is selected."""
        if index == 1 and self._proxy_page_placeholder is not None:
            return self._ensure_proxy_page()
        if index not in (2, 3, 4):
            return self.pages.widget(index)
        if index == 2 and self.update_page is not None:
            return self.update_page
        if index == 3 and self.cracker_update_page is not None:
            return self.cracker_update_page
        if index == 4 and self.cross_system_download_page is not None:
            return self.cross_system_download_page
        placeholder = self._deferred_page_placeholders[index - 2]
        if index == 2:
            from modules.settings_pages.app_update_page import AppUpdatePage
            page = AppUpdatePage(self.owner.runtime.app_updates, self.pages)
            self.update_page = page
        elif index == 3:
            from modules.settings_pages.cracker_update_page import CrackerUpdatePage
            page = CrackerUpdatePage(self.owner.runtime.cracker_updates, self.pages)
            self.cracker_update_page = page
        else:
            from modules.settings_pages.cross_system_download_page import CrossSystemDownloadPage
            from modules.desktop_shell.cross_system_download_presenter import CrossSystemDownloadPresenter
            from modules.platform_services.runtime import is_linux, is_windows
            if is_windows():
                current_system = "windows"
            elif is_linux():
                current_system = ("linux-mint" if self.owner.runtime.app_updates.checker._linux_variant
                                  == "linux_mint" else "linux-debian")
            else:
                current_system = "windows"
            presenter = self.owner.runtime.cross_system_downloads
            if presenter is None:
                presenter = CrossSystemDownloadPresenter(current_system, self.owner.runtime)
                self.owner.runtime.cross_system_downloads = presenter
                presenter.activityChanged.connect(self.owner.runtime._maybe_finish_exit)
            page = CrossSystemDownloadPage(current_system, self.pages, presenter=presenter)
            self.cross_system_download_page = page
        position = self.pages.indexOf(placeholder)
        self.pages.removeWidget(placeholder)
        placeholder.deleteLater()
        self._deferred_page_placeholders[index - 2] = page
        self.pages.insertWidget(position, page)
        self.sync_appearance()
        self.pages.setCurrentWidget(page)
        return page

    def _ensure_proxy_page(self):
        """Build the Linux proxy editor once, without selecting adjacent tabs."""
        self.sync_appearance()
        self.proxy_config_manager = ProxyConfigManager()
        page = build_proxy_page(self, immediate=True)
        placeholder = self._proxy_page_placeholder
        position = self.pages.indexOf(placeholder)
        self._proxy_page_placeholder = None
        # Removing the selected placeholder otherwise selects the update tab and
        # reenters _ensure_page before the proxy page has been inserted.
        with QSignalBlocker(self.pages):
            self.pages.removeWidget(placeholder)
            self.pages.insertWidget(position, page)
            self.pages.setCurrentWidget(page)
        placeholder.deleteLater()
        # The appearance key is already current, so sync_appearance alone would
        # skip metrics registered by the newly created widgets.
        self.scale_manager.apply_bound_metrics(page)
        return page

    def _add_row(self, layout, parent, text, combo):
        """复用原全局设置的横向表单对齐和缩放尺寸。"""
        row = QHBoxLayout()
        self.scale_manager.bind_layout(row, margins=(0,0,0,0), spacing=10)
        label = QLabel(text, parent)
        label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.scale_manager.bind_metrics(label, min_width=86)
        row.addWidget(label)
        row.addWidget(combo, 1)
        layout.addLayout(row)

    def _apply_settings(self):
        """Persist valid selections before synchronizing live appearance."""
        from copy import deepcopy
        config = deepcopy(self.owner.runtime.config)
        scale, family = self.ui_scale_combo.currentData(), self.ui_font_combo.currentData()
        action = normalize_close_action(self.close_button_action_combo.currentData())
        config.set("ui", "scale", str(scale))
        config.set("ui", "font_family", family)
        config.set("runtime", "close_button_action", action)
        try:
            self.owner.config_manager.save(config)
        except (OSError, ValueError) as exc:
            values = (self.owner.scale_manager.global_scale, self.owner.scale_manager.font_family,
                      normalize_close_action(self.owner.runtime.config.get(
                          "runtime", "close_button_action", fallback="ask")))
            for combo, value in zip((self.ui_scale_combo, self.ui_font_combo,
                                     self.close_button_action_combo), values):
                with QSignalBlocker(combo):
                    combo.setCurrentIndex(combo.findData(value))
            MessageDialog("\u4fdd\u5b58\u5931\u8d25", str(exc), self).exec()
            return
        self.owner.runtime.config = config
        self.owner.apply_appearance(scale, family, self.owner.theme_name)
        self.sync_appearance()

    def sync_appearance(self):
        """Synchronize this page through the existing shared theme and metrics."""
        key=(self.owner.scale_manager.global_scale,self.owner.scale_manager.font_family,self.owner.theme_name)
        if getattr(self,"_appearance_key",None)==key:return
        self.scale_manager=self.owner.scale_manager
        self.scale_manager.publish(self)
        self.scale_manager.apply_bound_metrics(self)
        self.nav_panel.set_light_theme(self.owner.theme_name == "light.qss")
        from modules.dialog_theme import build_base_stylesheet
        style=build_base_stylesheet(self.owner.config_manager,self.owner.theme_name=="light.qss",self.owner.theme_name,self.scale_manager)
        if self.styleSheet()!=style:
            self.setStyleSheet(style)
        self._appearance_key=key

    def done(self, result):
        """Flush an active proxy edit before leaving; saved settings never roll back."""
        flush_proxy = getattr(self, "_proxy_flush_fn", None)
        if flush_proxy is not None and not flush_proxy():
            self.pages.setCurrentIndex(1)
            return
        self.finished.emit(result)

    def accept(self):
        self.done(1)

    def reject(self):
        self.done(0)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)
