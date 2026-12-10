"""Splitter handles stay invisible while retaining native mouse interaction."""
import unittest
from types import SimpleNamespace

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollBar, QSplitter, QVBoxLayout, QWidget

from modules.main_pages.packet_capture.capture_page_styles import CapturePageStyleManager
from modules.ui_scale_manager import UiScaleManager
from tests.test_standalone import APP


class SplitterRenderTests(unittest.TestCase):
    def test_handles_stay_invisible_during_hover_and_drag(self):
        for light in (False, True):
            for scale in (100, 150):
                page = SimpleNamespace(light_theme=light, scale_manager=UiScaleManager(scale))
                stylesheet = CapturePageStyleManager(page)._build_stylesheet()
                for name in ("", "captureContentSplitter", "routerFilesSplitter", "mainPageWorkspace"):
                    for orientation in (Qt.Horizontal, Qt.Vertical):
                        with self.subTest(light=light, scale=scale, name=name, orientation=orientation):
                            self._check_handle(stylesheet, name, orientation, scale)

    def _check_handle(self, stylesheet, name, orientation, scale):
        host = QWidget()
        host.setObjectName("splitterReviewHost")
        host.setStyleSheet(stylesheet + "\nQWidget#splitterReviewHost { background: #4b5967; }")
        layout = QVBoxLayout(host)
        splitter = QSplitter(orientation, host)
        splitter.setObjectName(name)
        splitter.setHandleWidth(round(8 * scale / 100))
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(QWidget())
        splitter.addWidget(QWidget())
        layout.addWidget(splitter)
        host.resize(600, 400)
        try:
            host.show()
            self.assertTrue(QTest.qWaitForWindowExposed(host))
            splitter.setSizes([200, 200])
            APP.processEvents()
            handle = splitter.handle(1)
            center = handle.rect().center()
            before = splitter.sizes()
            QTest.mouseMove(host, QPoint(1, 1))
            APP.processEvents()
            self._assert_background(host, handle)
            QTest.mouseMove(handle, center)
            QTest.qWait(50)
            self.assertTrue(handle.underMouse())
            self.assertTrue(handle.underMouse())
            self._assert_background(host, handle)
            QTest.mousePress(handle, Qt.LeftButton, Qt.NoModifier, center)
            APP.processEvents()
            self._assert_background(host, handle)
            offset = QPoint(40, 0) if orientation == Qt.Horizontal else QPoint(0, 40)
            QTest.mouseMove(handle, center + offset)
            QTest.mouseRelease(handle, Qt.LeftButton, Qt.NoModifier, center + offset)
            APP.processEvents()
            self.assertGreater(splitter.sizes()[0], before[0])
            self.assertGreater(min(splitter.sizes()), 0)
            expected = Qt.SplitHCursor if orientation == Qt.Horizontal else Qt.SplitVCursor
            self.assertEqual(handle.cursor().shape(), expected)
        finally:
            host.close()
            host.deleteLater()
            APP.processEvents()

    def _assert_background(self, host, handle):
        point = handle.mapTo(host, handle.rect().center())
        image = host.grab().toImage()
        ratio = image.devicePixelRatio()
        self.assertEqual(image.pixelColor(round(point.x() * ratio), round(point.y() * ratio)).name(), "#4b5967")

    def test_scrollbar_hover_remains_visible(self):
        for light in (False, True):
            with self.subTest(light=light):
                page = SimpleNamespace(light_theme=light, scale_manager=UiScaleManager(100))
                bar = QScrollBar(Qt.Vertical)
                bar.setObjectName("autoHideScrollBar")
                bar.setStyleSheet(CapturePageStyleManager(page)._build_stylesheet())
                bar.setRange(0, 100)
                bar.setPageStep(100)
                bar.resize(12, 240)
                try:
                    bar.show()
                    self.assertTrue(QTest.qWaitForWindowExposed(bar))
                    APP.processEvents()
                    QTest.mouseMove(bar, QPoint(bar.width() // 2, 30))
                    QTest.qWait(50)
                    self.assertTrue(bar.underMouse())
                    image = bar.grab().toImage()
                    self.assertEqual(image.pixelColor(bar.width() // 2, 30).name(), "#0078d4")
                finally:
                    bar.close()
                    bar.deleteLater()


if __name__ == "__main__":
    unittest.main()
