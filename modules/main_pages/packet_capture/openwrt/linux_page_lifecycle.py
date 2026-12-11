"""Linux view reclamation; resident services keep device and task state."""
from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import QApplication, QDialog

from .openwrt_page import OpenWrtPage


class LinuxOpenWrtPage(OpenWrtPage):
    def __init__(self, *args, **kwargs):
        self._capture_view = None
        self._settings_size = None
        self._lifetime_disposed = False
        super().__init__(*args, **kwargs)
        # Deliver after the current service notification has finished. Qt drops
        # receiver events on destruction, with no polling or cleanup timer.
        self.service.activityChanged.connect(self._release_idle_capture, Qt.QueuedConnection)

    def _ensure_subpage(self, name):
        created = name not in self._created_pages
        self._pending_capture_view = self._capture_view if created and name == 'capture' else None
        try:
            page = super()._ensure_subpage(name)
        finally:
            self._pending_capture_view = None
        if created and name == 'capture':
            page.idleRequested.connect(self._release_idle_capture, Qt.QueuedConnection)
        if created and name == 'capture' and self._capture_view is not None:
            state = self._capture_view
            page.tools.capture_seconds.setValue(state['timeout'])
            table = page.access_points
            table.horizontalHeader().restoreState(state['header'])
            table.sortItems(*state['sort'])
            filters = table.signal_filter.overlay
            filters.search.setPlainText(state['search'])
            filters.only_checked.setChecked(state['only_checked'])
            filters.hide_hidden.setChecked(state['hide_hidden'])
            filters.toggle.setChecked(state['filter_expanded'])
            table.signal_filter.refresh()
            if hasattr(page, 'info_dock'):
                page.info_dock.splitter.restoreState(state['splitter'])
                page.info_dock._expanded_ratio = state['panel_ratio']
                page.info_dock.set_collapsed(state['panel_collapsed'])
        elif created and name == 'settings':
            dialog = self._settings_dialog
            if self._settings_size is not None:
                dialog.resize(*self._settings_size)
            dialog.finished.connect(self._release_settings_dialog)
        return page

    def _restore_capture_mask_history(self, table):
        state = self._pending_capture_view
        if state is not None:
            table.restore_mask_identity_history(
                state['masked_ssids'], state['masked_bssids'],
                overflow=state['identity_overflow'],
            )

    def show_page(self, name):
        page = super().show_page(name)
        if self.current_page_name == 'capture' and self._capture_view is not None:
            # Show has activated the layouts; restore scroll ranges afterwards.
            page.layout().activate()
            page.access_points.verticalScrollBar().setValue(self._capture_view['table_scroll'])
            page.tools_scroll.verticalScrollBar().setValue(self._capture_view['tools_scroll'])
        self._release_idle_capture()
        return page

    def collect_settings(self, include_transient=True):
        data = super().collect_settings(include_transient=include_transient)
        if include_transient and 'capture' not in self._created_pages and self._capture_view is not None:
            data['idle_timeout_seconds'] = self._capture_view['timeout']
        return data

    @Slot()
    def _release_idle_capture(self):
        if self._lifetime_disposed or self.current_page_name == 'capture':
            return
        page = self._created_pages.get('capture')
        if page is None or page.isVisible():
            return
        service = self.service
        if (service.is_busy or service.task_controller.busy
                or service.openwrt_snapshot.task_state not in {'idle', 'failed'}
                or page.scan_default_band._event is not None
                or page.signal_export._job is not None
                or page.access_points._checkbox_paint.active):
            return
        if (QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None
                or any(dialog.isVisible() for dialog in page.findChildren(QDialog))):
            return
        table = page.access_points
        filters = table.signal_filter.overlay
        dock = getattr(page, 'info_dock', None)
        self._capture_view = {
            'timeout': page.tools.capture_seconds.value(),
            'header': table.horizontalHeader().saveState(),
            'sort': (table.horizontalHeader().sortIndicatorSection(),
                     table.horizontalHeader().sortIndicatorOrder()),
            'table_scroll': table.verticalScrollBar().value(),
            'tools_scroll': page.tools_scroll.verticalScrollBar().value(),
            'search': filters.search.toPlainText(),
            'only_checked': filters.only_checked.isChecked(),
            'hide_hidden': filters.hide_hidden.isChecked(),
            'filter_expanded': filters.toggle.isChecked(),
            'splitter': dock.splitter.saveState() if dock else None,
            'panel_ratio': dock._expanded_ratio if dock else None,
            'panel_collapsed': dock.collapsed if dock else False,
            'masked_ssids': table._ssid_values,
            'masked_bssids': table._bssid_values,
            'identity_overflow': table._identity_overflow,
        }
        self.settings.update(page.tools.collect_settings(include_transient=False))
        self.settings.update(table.mask_state())
        # Keep the shared log and remove the old dock's overlay button before
        # deleting its owner, otherwise it survives in the retained panel.
        if dock is not None:
            if dock._overlay is not None:
                dock._overlay.layout().removeWidget(dock.toggle_button)
            dock.toggle_button.setParent(dock)
            dock.panel.hide()
            dock.panel.setParent(self)
        service.openwrtSnapshotChanged.disconnect(page.apply_snapshot)
        page.signal_export.dispose()
        self.stack.removeWidget(page)
        del self._created_pages['capture']
        page.deleteLater()

    @Slot(int)
    def _release_settings_dialog(self, _result):
        dialog = self._settings_dialog
        if self._lifetime_disposed or dialog is None:
            return
        # finished is emitted after the dialog's existing pending-edit flush.
        self.settings.update(dialog.page.collect_settings())
        self._settings_size = (dialog.width(), dialog.height())
        dialog.page.cancel_preview()
        self.service.openwrtSnapshotChanged.disconnect(dialog.page._apply_snapshot)
        del self._created_pages['settings']
        self._settings_dialog = None
        dialog.deleteLater()

    def dispose(self):
        self._lifetime_disposed = True
        self.service.activityChanged.disconnect(self._release_idle_capture)
        super().dispose()
