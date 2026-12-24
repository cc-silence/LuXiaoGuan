"""Settings page for checking and downloading GitHub cracker tool releases."""
import os
from pathlib import Path
import subprocess
import sys

from PySide6.QtCore import QEvent, QPointF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from modules.common_widgets.collapsible_section import CollapsibleSection
from modules.common_widgets.combo_box import CommonComboBox
from modules.common_widgets.rounded_progress_bar import RoundedProgressBar
from modules.cracker_update_services import (
    CRACKER_APPS,
    asset_platform,
    filter_releases_by_platform,
    normalize_release_platform,
    release_platform,
    select_default_asset,
    user_desktop_dir,
)
from modules.dialog_theme import detect_light_theme, task_progress_stylesheet
from modules.ui_scale_manager import UiScaleManager
from .settings_widgets import (
    create_hint_label,
    create_settings_button,
    create_settings_scroll_page,
    create_settings_section_title,
)


def _format_speed(bps: float) -> str:
    if bps <= 0:
        return ""
    if bps >= 1024 * 1024:
        return f"{bps / 1024 / 1024:.1f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.0f} KB/s"
    return f"{int(bps)} B/s"


def _draw_action_icon(kind: str, color: str, size: int = 22) -> QIcon:
    """Render crisp pause (square), resume (triangle), or cancel (X) icon."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing, True)
    qcolor = QColor(color)
    if kind == "pause":
        painter.setPen(Qt.NoPen)
        painter.setBrush(qcolor)
        margin = size * 0.16
        side = size - 2 * margin
        painter.drawRoundedRect(margin, margin, side, side, 2.5, 2.5)
    elif kind == "resume":
        painter.setPen(Qt.NoPen)
        painter.setBrush(qcolor)
        poly = QPolygonF([
            QPointF(size * 0.18, size * 0.14),
            QPointF(size * 0.86, size * 0.50),
            QPointF(size * 0.18, size * 0.86),
        ])
        painter.drawPolygon(poly)
    elif kind == "cancel":
        pen = QPen(qcolor, max(2.4, size * 0.14))
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        m = size * 0.18
        painter.drawLine(QPointF(m, m), QPointF(size - m, size - m))
        painter.drawLine(QPointF(size - m, m), QPointF(m, size - m))
    painter.end()
    return QIcon(pm)


class CrackerAppCard(QFrame):
    """Single cracker app card showing version, download controls, and release history."""

    def __init__(self, spec, presenter, parent=None, *, simple_mode=False):
        super().__init__(parent)
        self.spec = spec
        self.presenter = presenter
        self.simple_mode = bool(simple_mode)
        self._notes_key = None
        self._assets_key = None
        self.setObjectName("crackerAppCard")
        self.setFrameShape(QFrame.StyledPanel)

        layout = QVBoxLayout(self)
        UiScaleManager.for_widget(self).bind_layout(layout, margins=(14, 14, 14, 14), spacing=8)

        title_row = QHBoxLayout()
        self.title_label = create_settings_section_title(spec.display_name, self)
        title_row.addWidget(self.title_label)
        self.platform_label = create_hint_label("\u7cfb\u7edf\u7248\u672c\uff1a", self, word_wrap=False)
        self.platform_label.setVisible(False)
        self.platform_combo = CommonComboBox(self)
        if spec.key == "wikey":
            for platform in ("windows", "linux-mint", "linux-debian"):
                self.platform_combo.addItem(platform, platform)
            default_platform = "linux-debian" if sys.platform.startswith("linux") else "windows"
        else:
            self.platform_combo.addItem("Windows", "windows")
            self.platform_combo.addItem("Linux", "linux")
            default_platform = "linux" if sys.platform.startswith("linux") else "windows"
        self.platform_combo.setCurrentIndex(max(0, self.platform_combo.findData(default_platform)))
        self.platform_combo.currentIndexChanged.connect(self.refresh)
        self.platform_combo.setVisible(False)
        title_row.addStretch()
        layout.addLayout(title_row)

        self.version_label = QLabel(self)
        self.version_label.setTextFormat(Qt.PlainText)
        self.version_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.version_label)

        self.status_label = QLabel(self)
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        layout.addWidget(self.status_label)

        self.checked_label = create_hint_label("", self)
        self.checked_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.checked_label)

        self.asset_combo = CommonComboBox(self)
        layout.addWidget(self.asset_combo)

        btn_row = QHBoxLayout()
        self.check_button = create_settings_button("\u68c0\u67e5\u66f4\u65b0", self, "success")
        self.download_button = create_settings_button("\u4e0b\u8f7d\u8f6f\u4ef6", self, "success")
        self.open_folder_button = create_settings_button("\u6253\u5f00\u6587\u4ef6\u5939", self, "secondary")
        self.copy_link_button = create_settings_button("\u590d\u5236\u94fe\u63a5", self, "secondary")
        self.check_button.installEventFilter(self)

        self.check_button.clicked.connect(self._check)
        self.download_button.clicked.connect(self._download)
        self.open_folder_button.clicked.connect(self._open_folder)
        self.copy_link_button.clicked.connect(self._copy_link)

        for btn in (
            self.check_button,
            self.download_button,
            self.open_folder_button,
            self.copy_link_button,
        ):
            btn.setAutoDefault(False)
            btn.setDefault(False)
            btn_row.addWidget(btn)
        btn_row.addWidget(self.platform_label)
        btn_row.addWidget(self.platform_combo)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        prog_row = QHBoxLayout()
        self.progress_bar = RoundedProgressBar(self)
        self.progress_bar.setObjectName("taskDialogProgressBar")
        self.progress_bar.setTextVisible(False)
        self.progress_label = QLabel(self)
        self.progress_label.setTextFormat(Qt.PlainText)
        self.pause_resume_button = QToolButton(self)
        self.pause_resume_button.setAutoRaise(True)
        self.pause_resume_button.setCursor(Qt.PointingHandCursor)
        self.pause_resume_button.setFixedSize(28, 28)
        self.pause_resume_button.setIconSize(QSize(22, 22))
        self.pause_resume_button.clicked.connect(self._toggle_pause_resume)

        self.cancel_icon_button = QToolButton(self)
        self.cancel_icon_button.setAutoRaise(True)
        self.cancel_icon_button.setCursor(Qt.PointingHandCursor)
        self.cancel_icon_button.setFixedSize(28, 28)
        self.cancel_icon_button.setIconSize(QSize(22, 22))
        self.cancel_icon_button.setToolTip("\u53d6\u6d88\u4e0b\u8f7d")
        self.cancel_icon_button.clicked.connect(self._cancel)

        prog_row.addWidget(self.progress_bar, 1)
        prog_row.addWidget(self.progress_label)
        prog_row.addWidget(self.pause_resume_button)
        prog_row.addWidget(self.cancel_icon_button)
        layout.addLayout(prog_row)

        self.view_mode = CommonComboBox(self)
        self.view_mode.addItems(["\u5168\u90e8\u5386\u53f2\u7248\u672c", "\u6700\u65b0\u7248\u672c\u8bf4\u660e"])
        self.view_mode.currentIndexChanged.connect(self.refresh)
        layout.addWidget(self.view_mode)

        self.notes_scroll = QScrollArea(self)
        self.notes_scroll.setWidgetResizable(True)
        self.notes_scroll.setFrameShape(QFrame.NoFrame)
        self.notes_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.notes_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.notes_scroll.viewport().setAutoFillBackground(False)
        UiScaleManager.for_widget(self).bind_metrics(self.notes_scroll, min_height=200)
        self.notes_container = QWidget(self.notes_scroll)
        self.notes_container.setObjectName("settingsCardBody")
        self.notes_container.setStyleSheet("QWidget#settingsCardBody { background: transparent; }")
        self.notes_layout = QVBoxLayout(self.notes_container)
        self.notes_layout.setContentsMargins(0, 0, 0, 0)
        self.notes_layout.setSpacing(6)
        self.notes_scroll.setWidget(self.notes_container)
        self.release_sections: list[CollapsibleSection] = []
        layout.addWidget(self.notes_scroll, 1)

        if self.simple_mode:
            self.platform_label.hide()
            self.platform_combo.hide()
            self.open_folder_button.hide()
            self.pause_resume_button.hide()
            self.cancel_icon_button.hide()
            self.view_mode.hide()
            self.notes_scroll.hide()

        self.refresh()

    def _apply_theme_styles(self):
        light = detect_light_theme(self)
        scale = UiScaleManager.for_widget(self)
        prog_style = task_progress_stylesheet(light, scale)
        if self.progress_bar.styleSheet() != prog_style:
            self.progress_bar.setStyleSheet(prog_style)
        border = "#d0d7de" if light else "#2f3640"
        bg = "#f8fafc" if light else "#161b22"
        card_style = (
            f"QFrame#crackerAppCard {{ border: 1px solid {border}; "
            f"border-radius: 8px; background-color: {bg}; }}"
        )
        if self.styleSheet() != card_style:
            self.setStyleSheet(card_style)
        if light:
            open_style = (
                "QPushButton { background-color: #16a34a; border: 1px solid #15803d; color: #ffffff; }"
                "QPushButton:hover { background-color: #15803d; }"
                "QPushButton:pressed { background-color: #166534; }"
            )
        else:
            open_style = (
                "QPushButton { background-color: #15803d; border: 1px solid #22c55e; color: #ffffff; }"
                "QPushButton:hover { background-color: #16a34a; }"
                "QPushButton:pressed { background-color: #166534; }"
            )
        if self.open_folder_button.styleSheet() != open_style:
            self.open_folder_button.setStyleSheet(open_style)
        if light:
            combo_style = (
                "QComboBox { background-color: #16a34a; border: 1px solid #15803d; color: #ffffff; font-weight: 600; }"
                "QComboBox:hover { background-color: #15803d; }"
                "QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; width: 25px; "
                "border-left: 1px solid #15803d; border-top-right-radius: 3px; border-bottom-right-radius: 3px; "
                "background-color: #15803d; background-image: url(:/icons/images/icons/cil-arrow-bottom.png); "
                "background-position: center; background-repeat: no-repeat; }"
                "QComboBox::drop-down:hover { background-color: #166534; }"
                "QComboBox QAbstractItemView { background-color: #ffffff; color: #1f2937; "
                "selection-background-color: #dcfce7; selection-color: #166534; }"
            )
        else:
            combo_style = (
                "QComboBox { background-color: #15803d; border: 1px solid #22c55e; color: #ffffff; font-weight: 600; }"
                "QComboBox:hover { background-color: #16a34a; }"
                "QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; width: 25px; "
                "border-left: 1px solid #22c55e; border-top-right-radius: 3px; border-bottom-right-radius: 3px; "
                "background-color: #166534; background-image: url(:/icons/images/icons/cil-arrow-bottom.png); "
                "background-position: center; background-repeat: no-repeat; }"
                "QComboBox::drop-down:hover { background-color: #16a34a; }"
                "QComboBox QAbstractItemView { background-color: #1f242c; color: #e5e7eb; "
                "selection-background-color: #15803d; selection-color: #ffffff; }"
            )
        combo_style += "QComboBox { min-height: 0px; padding-top: 0px; padding-bottom: 0px; }"
        if self.platform_combo.styleSheet() != combo_style:
            self.platform_combo.setStyleSheet(combo_style)
        self.platform_combo.setFixedHeight(max(
            self.check_button.sizeHint().height(), self.check_button.minimumHeight()
        ))

    def showEvent(self, event):
        self._apply_theme_styles()
        super().showEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.StyleChange and hasattr(self, "progress_bar"):
            self._apply_theme_styles()

    def eventFilter(self, watched, event):
        if watched is self.check_button and event.type() == QEvent.Resize:
            height = event.size().height()
            if height > 0 and self.platform_combo.height() != height:
                self.platform_combo.setFixedHeight(height)
        return super().eventFilter(watched, event)

    def _item(self) -> dict:
        if self.presenter is None:
            return {}
        return self.presenter.items.get(self.spec.key, {})

    def _filtered_releases(self):
        releases = self._item().get("releases") or []
        if self.spec.key == "wikey":
            platform = normalize_release_platform(self.platform_combo.currentData() or "windows")
            return filter_releases_by_platform(releases, platform)
        available = {release_platform(r) for r in releases}
        if len(available) > 1:
            platform = self.platform_combo.currentData() or "windows"
            filtered = filter_releases_by_platform(releases, platform)
            return filtered if filtered else releases
        return releases

    def _active_latest(self):
        filtered = self._filtered_releases()
        if filtered:
            return filtered[0]
        if self.spec.key == "wikey":
            return None
        return self._item().get("latest")

    def _selected_asset(self):
        latest = self._active_latest()
        if latest is None:
            return None
        platform = release_platform(latest)
        data = self.asset_combo.currentData()
        if data is not None:
            return data if asset_platform(data) == platform else None
        if latest.assets and not any(asset_platform(asset) == platform for asset in latest.assets):
            return None
        fallback = select_default_asset(latest)
        return fallback if fallback is not None and asset_platform(fallback) == platform else None

    def _check(self):
        if self.presenter is not None:
            self.presenter.check_one(self.spec.key, manual=True)

    def _download(self):
        if self.presenter is None:
            return
        asset = self._selected_asset()
        if asset is None:
            return
        default_path = user_desktop_dir() / asset.name
        picked, _ = QFileDialog.getSaveFileName(
            self,
            f"\u4e0b\u8f7d {self.spec.display_name}",
            str(default_path),
            "\u6240\u6709\u6587\u4ef6 (*.*)",
        )
        if picked:
            latest = self._active_latest()
            self.presenter.start_download(self.spec.key, asset, picked, tag=latest.tag if latest is not None else "")

    def _toggle_pause_resume(self):
        if self.presenter is None:
            return
        state = self._item().get("state", "idle")
        if state == "downloading":
            self.presenter.pause_download(self.spec.key)
        elif state == "paused":
            self.presenter.resume_download(self.spec.key)

    def _cancel(self):
        if self.presenter is not None:
            self.presenter.cancel_download(self.spec.key)

    def _open_folder(self):
        saved = self._item().get("downloaded_path") or ""
        if not saved:
            return
        path = Path(saved)
        if sys.platform == "win32" and path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            from modules.platform_services.windows_shortcuts import open_folder_in_explorer
            open_folder_in_explorer(path.parent)

    def _copy_link(self):
        asset = self._selected_asset()
        url = asset.url if asset is not None else self.spec.repo_url
        QApplication.clipboard().setText(url)
        from modules.common_widgets.floating_feedback import FloatingFeedback

        feedback = getattr(self, "_copy_feedback", None)
        if feedback is None:
            feedback = self._copy_feedback = FloatingFeedback(self)
        feedback.show_feedback("\u590d\u5236\u6210\u5291" if False else "\u590d\u5236\u6210\u529f", "success", UiScaleManager.for_widget(self))

    def _rebuild_release_sections(self, releases, all_versions: bool):
        while self.notes_layout.count():
            child = self.notes_layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.deleteLater()
        self.release_sections.clear()
        target = releases if all_versions else releases[:1]
        if not target:
            self.notes_layout.addWidget(create_hint_label("\u6682\u65e0\u53d1\u5e03\u8bf4\u660e\u3002", self.notes_container))
            self.notes_layout.addStretch(1)
            return
        for rel in target:
            date_part = rel.published_at[:10] if rel.published_at else "\u672a\u77e5\u65e5\u671f"
            title = rel.name if rel.name == rel.tag or not rel.tag else f"{rel.name} ({rel.tag})"
            section = CollapsibleSection(title, description=date_part, expanded=False, parent=self.notes_container)
            body_label = QLabel(rel.body or "\u6b64\u7248\u672c\u672a\u63d0\u4f9b\u66f4\u65b0\u8bf4\u660e\u3002", section)
            body_label.setTextFormat(Qt.PlainText)
            body_label.setWordWrap(True)
            body_label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            section.addWidget(body_label)
            self.notes_layout.addWidget(section)
            self.release_sections.append(section)
        self.notes_layout.addStretch(1)

    def refresh(self):
        item = self._item()
        state = item.get("state", "idle")
        releases = item.get("releases") or []
        available_platforms = {release_platform(r) for r in releases}
        has_multi_platform = len(available_platforms) > 1
        downloading = state == "downloading"
        if not downloading and (has_multi_platform or self.spec.key == "wikey"):
            preferred = item.pop("preferred_platform", None)
            if preferred:
                normalized = normalize_release_platform(preferred)
                combo_platform = (
                    "linux"
                    if self.spec.key != "wikey" and normalized in {"linux-mint", "linux-debian"}
                    else normalized
                )
                idx = self.platform_combo.findData(combo_platform)
                if idx >= 0 and idx != self.platform_combo.currentIndex():
                    self.platform_combo.blockSignals(True)
                    self.platform_combo.setCurrentIndex(idx)
                    self.platform_combo.blockSignals(False)
        active_releases = self._filtered_releases()
        latest = self._active_latest()
        checking_any = bool(self.presenter and self.presenter.is_checking(
            self.spec.key if self.simple_mode else None))
        busy = checking_any or downloading

        show_platform_selector = self.spec.key == "wikey" or has_multi_platform
        self.platform_label.setVisible(show_platform_selector)
        self.platform_combo.setVisible(show_platform_selector)
        self.platform_combo.setEnabled(not downloading)

        self.version_label.setText(
            f"\u6700\u65b0\u7248\u672c\uff1a{latest.tag}"
            if latest is not None
            else (
                "\u6700\u65b0\u7248\u672c\uff1a\u6682\u65e0\u8be5\u7cfb\u7edf\u7248\u672c"
                if self.spec.key == "wikey" and state in {"ready", "empty", "downloaded"}
                else "\u6700\u65b0\u7248\u672c\uff1a\u5c1a\u672a\u83b7\u53d6"
            )
        )
        status_map = {
            "idle": "\u5c1a\u672a\u68c0\u67e5\u66f4\u65b0\u3002",
            "checking": "\u6b63\u5728\u4ece GitHub \u68c0\u67e5\u66f4\u65b0\u2026",
            "ready": "\u5df2\u83b7\u53d6\u6700\u65b0\u53d1\u5e03\u4fe1\u606f\uff0c\u53ef\u70b9\u51fb\u4e0b\u8f7d\u8f6f\u4ef6\u3002",
            "empty": "\u8be5\u4ed3\u5e93\u6682\u65e0\u53ef\u7528 Release \u53d1\u5e03\u3002",
            "downloading": "\u6b63\u5728\u4e0b\u8f7d\u8f6f\u4ef6\u2026",
            "paused": "\u4e0b\u8f7d\u5df2\u6682\u505c\uff0c\u70b9\u51fb\u7ee7\u7eed\u53ef\u4ece\u65ad\u70b9\u7eed\u4f20\u3002",
            "downloaded": f"\u5df2\u4e0b\u8f7d\u5230\uff1a{item.get('downloaded_path', '')}",
            "error": item.get("error") or "\u68c0\u67e5\u6216\u4e0b\u8f7d\u5931\u8d25\u3002",
        }
        status_text = status_map.get(state, "")
        if self.spec.key == "wikey" and latest is None and state in {"ready", "empty", "downloaded"}:
            status_text = "\u6682\u65e0\u8be5\u7cfb\u7edf\u7248\u672c\u3002"
        self.status_label.setText(status_text)
        last_checked = item.get("last_checked") or ""
        self.checked_label.setText(f"\u6700\u8fd1\u68c0\u67e5\uff1a{last_checked}" if last_checked else "")
        self.checked_label.setVisible(bool(last_checked))

        assets_key = (id(latest), self.platform_combo.currentData())
        if assets_key != self._assets_key:
            self._assets_key = assets_key
            self.asset_combo.clear()
            if latest is not None:
                matching_assets = [asset for asset in latest.assets if asset_platform(asset) == release_platform(latest)]
                for asset in matching_assets:
                    size_mb = f" ({asset.size / 1024 / 1024:.1f} MB)" if asset.size else ""
                    self.asset_combo.addItem(f"{asset.name}{size_mb}", asset)
                default_asset = select_default_asset(latest) if matching_assets or not latest.assets else None
                if not latest.assets and default_asset is not None:
                    self.asset_combo.addItem(default_asset.name, default_asset)
                if default_asset is not None:
                    for idx in range(self.asset_combo.count()):
                        if self.asset_combo.itemData(idx) == default_asset:
                            self.asset_combo.setCurrentIndex(idx)
                            break
        self.asset_combo.setVisible(self.asset_combo.count() > 1)
        self.asset_combo.setEnabled(not downloading)

        self.check_button.setEnabled(self.presenter is not None and not busy)
        self.check_button.setText("\u6b63\u5728\u68c0\u67e5\u2026" if state == "checking" else "\u68c0\u67e5\u66f4\u65b0")
        self.download_button.setEnabled(self.presenter is not None and not busy and self._selected_asset() is not None)
        self.open_folder_button.setVisible(
            not self.simple_mode and bool(item.get("downloaded_path")) and state == "downloaded")
        self.copy_link_button.setEnabled(self._selected_asset() is not None or bool(self.spec.repo_url))

        paused = state == "paused"
        show_progress = state in {"downloading", "paused", "downloaded"}
        self.progress_bar.setVisible(show_progress)
        self.progress_label.setVisible(show_progress)
        show_controls = state in {"downloading", "paused"}
        self.pause_resume_button.setVisible(show_controls and not self.simple_mode)
        self.cancel_icon_button.setVisible(show_controls and not self.simple_mode)
        if show_controls:
            light = detect_light_theme(self)
            if paused:
                self.pause_resume_button.setIcon(_draw_action_icon("resume", "#16a34a" if light else "#22c55e"))
                self.pause_resume_button.setToolTip("\u7ee7\u7eed\u4e0b\u8f7d")
            else:
                self.pause_resume_button.setIcon(_draw_action_icon("pause", "#d97706" if light else "#f59e0b"))
                self.pause_resume_button.setToolTip("\u6682\u505c\u4e0b\u8f7d")
            self.cancel_icon_button.setIcon(_draw_action_icon("cancel", "#dc2626" if light else "#f87171"))
        if state == "downloaded":
            self.progress_bar.setRange(0, 1000)
            self.progress_bar.setValue(1000)
            self.progress_label.setText("100%")
        elif downloading or paused:
            total = item.get("download_total", 0)
            done = item.get("download_completed", 0)
            speed = _format_speed(float(item.get("download_speed_bps") or 0.0)) if downloading else ""
            suffix = f"  {speed}" if speed else ""
            if total > 0:
                pct = min(100, round(done * 100 / total))
                self.progress_bar.setRange(0, 1000)
                self.progress_bar.setValue(min(1000, round(done * 1000 / total)))
                self.progress_label.setText(
                    f"{done / 1024 / 1024:.1f} / {total / 1024 / 1024:.1f} MB ({pct}%){suffix}"
                )
            else:
                self.progress_bar.setRange(0, 0 if downloading else 1000)
                base_text = f"{done / 1024 / 1024:.1f} MB" if done else "0%"
                self.progress_label.setText(f"{base_text}{suffix}")

        all_versions = self.view_mode.currentIndex() == 0
        notes_key = (id(releases), len(active_releases), self.platform_combo.currentData(), all_versions)
        if notes_key != self._notes_key:
            self._notes_key = notes_key
            self._rebuild_release_sections(active_releases, all_versions=all_versions)


class CrackerUpdatePage(QWidget):
    """Settings page hosting left (WiFi 破解者) and right (wikey跑包工具) update cards."""

    def __init__(self, presenter, parent=None):
        super().__init__(parent)
        self.presenter = presenter
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        page, container, layout = create_settings_scroll_page(self)
        outer.addWidget(page)

        header = QHBoxLayout()
        header.addWidget(create_settings_section_title("\u8dd1\u5305\u8f6f\u4ef6\u66f4\u65b0", container))
        header.addStretch()
        self.check_all_button = create_settings_button("\u5168\u90e8\u68c0\u67e5\u66f4\u65b0", container, "secondary")
        self.check_all_button.setAutoDefault(False)
        self.check_all_button.setDefault(False)
        self.check_all_button.clicked.connect(self._check_all)
        header.addWidget(self.check_all_button)
        layout.addLayout(header)

        cards_row = QHBoxLayout()
        UiScaleManager.for_widget(container).bind_layout(cards_row, margins=(0, 0, 0, 0), spacing=12)
        self.cards = {}
        ordered = sorted(CRACKER_APPS, key=lambda s: 0 if s.position == "left" else 1)
        for spec in ordered:
            card = CrackerAppCard(spec, presenter, container)
            self.cards[spec.key] = card
            cards_row.addWidget(card, 1)
        layout.addLayout(cards_row, 1)

        if presenter is not None:
            presenter.stateChanged.connect(self.refresh)
        self.refresh()

    def _check_all(self):
        if self.presenter is not None:
            self.presenter.check_all(manual=True)

    def refresh(self):
        checking = bool(self.presenter and self.presenter.is_checking())
        self.check_all_button.setEnabled(self.presenter is not None and not checking)
        self.check_all_button.setText("\u6b63\u5728\u68c0\u67e5\u2026" if checking else "\u5168\u90e8\u68c0\u67e5\u66f4\u65b0")
        for card in self.cards.values():
            card.refresh()
