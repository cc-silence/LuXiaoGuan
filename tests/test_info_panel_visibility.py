"""The floating info controls must stay usable while the log text is hidden."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from modules import resources_rc  # noqa: F401 - load the packaged icon resources
from modules.main_pages.info_panel import InfoPanel
from modules.ui_scale_manager import UiScaleManager


APP = QApplication.instance() or QApplication([])


class InfoPanelVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.host = QWidget()
        self.host.scale_manager = UiScaleManager(100)
        self.host.light_theme = False
        layout = QVBoxLayout(self.host)
        layout.setContentsMargins(0, 0, 0, 0)
        self.panel = InfoPanel(
            self.host,
            default_text="visible log line\nsecond line",
            floating_zoom_controls=True,
            scale_manager=self.host.scale_manager,
        )
        layout.addWidget(self.panel)
        self.host.resize(580, 380)
        self.host.show()
        APP.processEvents()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        APP.processEvents()

    def test_controls_and_log_survive_hide_and_restore(self):
        panel = self.panel
        buttons = (panel.zoom_out_btn, panel.zoom_in_btn, panel.visibility_btn, panel.export_btn)

        self.assertEqual(panel.info_box.toPlainText(), "visible log line\nsecond line")
        self.assertTrue(panel.info_box.viewport().isVisible())
        self.assertTrue(panel.zoom_overlay.isVisible())
        self.assertTrue(all(button.isVisible() and not button.icon().isNull() for button in buttons))

        panel.set_content_hidden(True)
        APP.processEvents()
        self.assertFalse(panel.info_box.viewport().isVisible())
        self.assertTrue(panel.zoom_overlay.isVisible())
        self.assertTrue(all(button.isVisible() for button in buttons))
        self.assertTrue(panel.visibility_btn.isChecked())
        self.assertEqual(panel.info_box.textInteractionFlags(), Qt.NoTextInteraction)

        panel.zoom_in_btn.click()
        self.assertEqual(panel._info_font_delta, 1)
        panel.zoom_out_btn.click()
        self.assertEqual(panel._info_font_delta, 0)

        panel.append_info("logged while hidden")
        self.assertEqual(panel.info_box.toPlainText(), "visible log line\nsecond line\nlogged while hidden")

        panel.visibility_btn.click()
        APP.processEvents()
        self.assertTrue(panel.info_box.viewport().isVisible())
        self.assertTrue(panel.zoom_overlay.isVisible())
        self.assertTrue(all(button.isVisible() for button in buttons))
        self.assertFalse(panel.visibility_btn.isChecked())
        self.assertIn("logged while hidden", panel.info_box.toPlainText())


if __name__ == "__main__":
    unittest.main()
