"""信号分组标题，可在同一行附带名称排序按钮。"""
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QPainter, QPalette, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget

from modules.ui_scale_manager import UiScaleManager


class _TriangleButton(QToolButton):
    """自绘实心三角，不依赖系统字体是否带符号。"""

    def __init__(self, up, parent=None):
        super().__init__(parent)
        self._up = up

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.palette().color(QPalette.ButtonText))
        wide, tall = 10.0, 9.0
        center_x = self.width() / 2
        center_y = self.height() / 2
        if self._up:
            points = (QPointF(center_x, center_y - tall / 2),
                      QPointF(center_x - wide / 2, center_y + tall / 2),
                      QPointF(center_x + wide / 2, center_y + tall / 2))
        else:
            points = (QPointF(center_x, center_y + tall / 2),
                      QPointF(center_x - wide / 2, center_y - tall / 2),
                      QPointF(center_x + wide / 2, center_y - tall / 2))
        painter.drawPolygon(QPolygonF(points))


class SignalSectionHeader(QWidget):
    """分组标题；外层负责按服务快照回放排序状态，不直接改动信号配置。"""

    sortRequested = Signal(str)

    def __init__(self, title, parent=None, *, sortable=False):
        super().__init__(parent)
        self.setObjectName("captureSignalSectionHeader")
        layout = QHBoxLayout(self)
        UiScaleManager.for_widget(self).bind_layout(layout, margins=(0, 8, 0, 0), spacing=2)
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("captureSignalSectionTitle")
        layout.addWidget(self.title_label)
        self.sort_buttons = {}
        if sortable:
            for mode, up, tip in (
                ("asc", True, "\u6309\u4fe1\u53f7\u540d\u79f0\u5347\u5e8f\u6392\u5217"),
                ("desc", False, "\u6309\u4fe1\u53f7\u540d\u79f0\u964d\u5e8f\u6392\u5217"),
            ):
                button = _TriangleButton(up, self)
                button.setObjectName("captureSignalSortButton")
                button.setToolTip(tip)
                button.setAccessibleName(tip)
                button.setAutoRaise(True)
                button.setCursor(Qt.PointingHandCursor)
                button.setFocusPolicy(Qt.NoFocus)
                UiScaleManager.for_widget(self).bind_metrics(button, fixed_size=(20, 20))
                button.clicked.connect(lambda checked=False, value=mode: self.sortRequested.emit(value))
                layout.addWidget(button, 0, Qt.AlignVCenter)
                self.sort_buttons[mode] = button
            self.set_sort_mode("")
        layout.addStretch(1)

    def set_sort_available(self, available):
        """没有成员时隐藏排序入口，避免出现点了没有反应的箭头。"""

        for button in self.sort_buttons.values():
            button.setVisible(bool(available))

    def set_sort_mode(self, mode):
        """高亮当前排序方向；空字符串表示回到默认顺序。"""

        mode = mode if mode in self.sort_buttons else ""
        for value, button in self.sort_buttons.items():
            active = value == mode
            if bool(button.property("sortActive")) != active:
                button.setProperty("sortActive", active)
                button.style().unpolish(button)
                button.style().polish(button)
            button.setToolTip(
                "\u6309\u4fe1\u53f7\u540d\u79f0\u5347\u5e8f\u6392\u5217\uff0c\u518d\u70b9\u4e00\u6b21\u6062\u590d\u9ed8\u8ba4\u987a\u5e8f"
                if active and value == "asc" else
                "\u6309\u4fe1\u53f7\u540d\u79f0\u964d\u5e8f\u6392\u5217\uff0c\u518d\u70b9\u4e00\u6b21\u6062\u590d\u9ed8\u8ba4\u987a\u5e8f"
                if active else
                "\u6309\u4fe1\u53f7\u540d\u79f0\u5347\u5e8f\u6392\u5217"
                if value == "asc" else
                "\u6309\u4fe1\u53f7\u540d\u79f0\u964d\u5e8f\u6392\u5217"
            )
