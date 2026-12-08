"""Privacy invalidations coalesce before paint without retaining stale text."""
from contextlib import ExitStack
import unittest
from unittest.mock import patch

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QWidget, QStackedWidget, QVBoxLayout

from tests.test_standalone import APP
from modules.display_privacy import DisplayPrivacy, MASKED_TEXT
from modules.main_pages.info_panel import InfoPanel


class InfoProjectionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.owner = QWidget()
        self.owner.display_privacy = DisplayPrivacy(self.owner)
        self.privacy = self.owner.display_privacy
        self.stack = QStackedWidget(self.owner)
        QVBoxLayout(self.owner).addWidget(self.stack)
        self.panels = [InfoPanel(self.owner) for _ in range(6)]
        for panel in self.panels:
            self.stack.addWidget(panel)
            panel.append_info("\n".join(f"network-{i % 5} entry {i}" for i in range(2000)))
        self.owner.resize(700, 500)
        self.owner.show()
        APP.processEvents()
        self.privacy.set_enabled(True)
        APP.processEvents()
        self.addCleanup(self.owner.deleteLater)

    def test_identity_burst_renders_only_visible_panel_once(self):
        raw = [panel.export_entries() for panel in self.panels]
        with ExitStack() as patches:
            renders = [patches.enter_context(patch.object(
                panel, "_append_rendered_entries", wraps=panel._append_rendered_entries))
                for panel in self.panels]
            for i in range(5):
                self.privacy.register_values([f"network-{i}"])
            self.assertEqual(sum(mock.call_count for mock in renders), 0)
            APP.processEvents()
            self.assertEqual(renders[0].call_count, 1)
            self.assertEqual(sum(mock.call_count for mock in renders[1:]), 0)
            self.assertIn(MASKED_TEXT, self.panels[0].info_box.toPlainText())
            self.stack.setCurrentIndex(1)
            APP.processEvents()
            self.assertEqual(renders[1].call_count, 1)
            self.assertNotIn("network-", self.panels[1].info_box.toPlainText())
        self.assertEqual([panel.export_entries() for panel in self.panels], raw)

    def test_hidden_append_trim_toggle_and_clear_preserve_current_projection(self):
        panel = self.panels[2]
        self.privacy.register_values(["network-1"])
        for i in range(30):
            panel.append_info(f"new network-1 {i}", "warning")
        shown = panel.info_box.toPlainText()
        self.assertNotIn("network-1", shown)
        self.assertEqual(len(panel.export_entries()), 2000)
        self.assertTrue(shown.endswith("new " + MASKED_TEXT + " 29"))
        self.privacy.set_enabled(False)
        self.assertIn("new network-1 29", panel.info_box.toPlainText())
        self.privacy.set_enabled(True)
        panel.clear()
        panel.append_info("after clear")
        self.assertEqual(panel.info_box.toPlainText(), "after clear")

    def test_copy_and_scroll_use_latest_projection(self):
        panel = self.panels[0]
        box = panel.info_box
        bar = box.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        before = bar.value()
        self.privacy.register_values(["network-1"])
        APP.processEvents()
        self.assertEqual(bar.value(), before)
        self.privacy.register_values(["network-2"])
        box.selectAll()
        box.copy()
        self.assertNotIn("network-2", APP.clipboard().text())
        self.assertNotIn("network-1", box.toPlainText())
