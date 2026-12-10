import unittest

from PySide6.QtGui import QImage

from modules.common_widgets.combo_box import CommonComboBox
from modules.dialog_theme import combo_popup_stylesheet
from tests.test_standalone import APP


class LinuxComboPopupRenderTests(unittest.TestCase):
    def test_dark_popup_has_no_outer_padding_or_light_viewport(self):
        combo = CommonComboBox()
        self.addCleanup(combo.deleteLater)
        combo.addItems(("one", "two", "three"))
        combo.set_light_theme(False)
        combo.show()
        combo.showPopup()
        APP.processEvents()

        view = combo.view()
        stylesheet = combo_popup_stylesheet(False)
        self.assertIn("padding: 0px;", stylesheet)
        self.assertIn("QAbstractItemView[winboxComboPopup=\"true\"]::viewport", stylesheet)
        image = view.parentWidget().grab().toImage().convertToFormat(QImage.Format_RGB32)
        self.assertFalse(image.isNull())
        colors = {image.pixelColor(x, 0).name() for x in range(image.width())}
        self.assertNotIn("#f9f9f9", colors)
        for y in (0, image.height() - 1):
            color = image.pixelColor(image.width() // 2, y)
            self.assertLess(max(color.red(), color.green(), color.blue()), 100)


if __name__ == "__main__":
    unittest.main()
