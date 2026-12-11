"""Linux hidden documents are disposable; raw records remain authoritative."""
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QWidget, QStackedWidget, QVBoxLayout
from tests.test_standalone import APP
from modules.common_widgets.projected_log_edit import (
    ProjectedLogEdit, create_projected_log_edit,
)
from modules.common_widgets.linux_projected_log_edit import LinuxProjectedLogEdit
from modules.display_privacy import DisplayPrivacy, MASKED_TEXT
from modules.main_pages.info_panel import InfoPanel


class LinuxLogMemoryTests(unittest.TestCase):
    def setUp(self):
        self.policy = patch('modules.platform_services.runtime.current_os', return_value='linux')
        self.policy.start()
        self.addCleanup(self.policy.stop)
        self.owner = QWidget()
        self.owner.display_privacy = DisplayPrivacy(self.owner)
        self.stack = QStackedWidget(self.owner)
        QVBoxLayout(self.owner).addWidget(self.stack)
        self.panel = InfoPanel(self.owner)
        self.stack.addWidget(self.panel)
        self.stack.addWidget(QWidget())
        self.owner.resize(700, 500)
        self.owner.show()
        APP.processEvents()
        self.addCleanup(self.owner.deleteLater)

    def hide_panel(self):
        self.stack.setCurrentIndex(1)
        APP.processEvents()

    def test_hidden_append_retains_raw_only_then_rebuilds_on_show(self):
        self.panel.append_info('old')
        self.hide_panel()
        self.assertTrue(self.panel.info_box.document().isEmpty())
        with patch.object(self.panel, '_append_rendered_entries', wraps=self.panel._append_rendered_entries) as render:
            for i in range(2010):
                self.panel.append_info('entry ' + str(i))
            render.assert_not_called()
            self.assertEqual(len(self.panel.export_entries()), 2000)
            self.assertTrue(self.panel.info_box.document().isEmpty())
            self.stack.setCurrentIndex(0)
            APP.processEvents()
            render.assert_called_once()
        self.assertTrue(self.panel.info_box.toPlainText().startswith('entry 10\n'))
        self.assertTrue(self.panel.info_box.toPlainText().endswith('entry 2009'))

    def test_hidden_copy_privacy_and_clear_use_latest_raw_entries(self):
        self.panel.append_info('private-network')
        self.hide_panel()
        privacy = self.owner.display_privacy
        privacy.register_values(['private-network'])
        privacy.set_enabled(True)
        self.assertTrue(self.panel.info_box.document().isEmpty())
        self.panel.info_box.selectAll()
        self.panel.info_box.copy()
        self.assertIn(MASKED_TEXT, APP.clipboard().text())
        self.assertNotIn('private-network', APP.clipboard().text())
        self.panel.clear()
        self.panel.append_info('after clear')
        self.assertTrue(self.panel.info_box.document().isEmpty())
        self.assertEqual(self.panel.info_box.toPlainText(), 'after clear')

    def test_queued_privacy_rebuild_does_not_recreate_hidden_document(self):
        self.panel.append_info('entry')
        self.panel.info_box.invalidate_projection()
        self.stack.setCurrentIndex(1)
        APP.processEvents()
        self.assertTrue(self.panel.info_box.projection_pending)
        self.assertTrue(self.panel.info_box.document().isEmpty())

    def test_scrolled_position_survives_hide_show(self):
        self.panel.append_info('\n'.join('line ' + str(i) for i in range(1000)))
        APP.processEvents()
        bar = self.panel.info_box.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        position = bar.value()
        self.hide_panel()
        self.stack.setCurrentIndex(0)
        APP.processEvents()
        self.assertEqual(bar.value(), position)

    def test_platform_selection_keeps_windows_policy(self):
        with patch('modules.platform_services.runtime.current_os', return_value='windows'):
            box = create_projected_log_edit(self.owner)
        self.assertIs(type(box), ProjectedLogEdit)
        self.assertFalse(box.defer_hidden_projection())
        box.insertPlainText('windows hidden text')
        self.assertEqual(box.document().toPlainText(), 'windows hidden text')
        self.assertIsInstance(self.panel.info_box, LinuxProjectedLogEdit)

    def test_destroyed_widget_cancels_queued_rebuild(self):
        box = self.panel.info_box
        box.invalidate_projection()
        box.clear()
        box.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        # Do not replace this with a weakref check: native destruction must
        # cancel the pending receiver event even while Python retains box.
        APP.processEvents()

    def test_hidden_read_is_released_on_next_append(self):
        self.panel.append_info('initial')
        self.hide_panel()
        self.assertEqual(self.panel.info_box.toPlainText(), 'initial')
        self.panel.append_info('next')
        self.assertTrue(self.panel.info_box.document().isEmpty())
        self.assertEqual(self.panel.info_box.toPlainText(), 'initial\nnext')
