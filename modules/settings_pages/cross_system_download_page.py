"""Settings page for manually downloading another platform's latest package."""
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from modules.desktop_shell.cross_system_download_presenter import CrossSystemDownloadPresenter
from modules.settings_pages.cracker_update_page import CrackerAppCard
from modules.settings_pages.settings_widgets import create_settings_section_title, create_settings_scroll_page
from modules.ui_scale_manager import UiScaleManager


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
            card = CrackerAppCard(spec, self.presenter, container, simple_mode=True)
            self.cards[system] = card
            row.addWidget(card, 1, Qt.AlignTop)
        layout.addLayout(row)
        layout.addStretch()
        self.presenter.changed.connect(self.refresh)

    def refresh(self):
        for card in self.cards.values():
            card.refresh()
