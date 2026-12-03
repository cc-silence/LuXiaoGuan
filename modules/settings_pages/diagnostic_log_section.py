"""\u5168\u5c40\u8bbe\u7f6e\u4e2d\u7684\u5bfc\u51fa\u8bca\u65ad\u65e5\u5fd7\u533a\u57df\uff0c\u590d\u7528\u7edf\u4e00\u8bbe\u7f6e\u63a7\u4ef6\u548c\u540e\u53f0\u5bfc\u51fa\u670d\u52a1\u3002"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from modules.ui_scale_manager import UiScaleManager
from .settings_widgets import (
    create_hint_label,
    create_settings_button,
    create_settings_section_title,
)


class DiagnosticLogSection(QWidget):
    def __init__(self, runtime, parent=None):
        super().__init__(parent)
        self.runtime = runtime
        self._service = None
        self._active = False
        layout = QVBoxLayout(self)
        UiScaleManager.for_widget(self).bind_layout(layout, margins=(0, 0, 0, 0), spacing=8)
        layout.addWidget(create_settings_section_title("\u8bca\u65ad\u65e5\u5fd7", self))
        row = QHBoxLayout()
        self.button = create_settings_button("\u5bfc\u51fa\u8bca\u65ad\u65e5\u5fd7", self, "secondary")
        self.button.setAutoDefault(False)
        self.button.setDefault(False)
        self.button.clicked.connect(self._export_logs)
        row.addWidget(self.button)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(
            create_hint_label(
                "\u5bfc\u51fa\u6700\u8fd1 5 \u5929\u5185\u7684\u9519\u8bef\u4e0e\u5d29\u6e83\u8bca\u65ad\u65e5\u5fd7\u538b\u7f29\u5305\uff0c\u7528\u4e8e\u6392\u67e5\u95ea\u9000\u548c\u5f02\u5e38\u3002",
                self,
            )
        )
        self.status_hint = create_hint_label("", self)
        self.status_hint.setTextFormat(Qt.PlainText)
        self.status_hint.hide()
        layout.addWidget(self.status_hint)
        self.destroyed.connect(self._detach)

    def _set_status(self, text):
        self.status_hint.setText(text)
        self.status_hint.setVisible(bool(text))

    def _export_logs(self):
        if self._active or getattr(self.runtime, "_exiting", False):
            return
        service = self.runtime.log_export_service
        if service.active:
            self._set_status("\u5df2\u6709\u65e5\u5fd7\u6b63\u5728\u5bfc\u51fa\uff0c\u8bf7\u7b49\u5f85\u5b8c\u6210\u3002")
            return
        from modules.crash_diagnostics_export import RECENT_DIAGNOSTIC_DAYS, export_crash_diagnostics
        from modules.log_export_paths import choose_log_export_path

        picked = choose_log_export_path(self, "\u5bfc\u51fa\u8bca\u65ad\u65e5\u5fd7", "crash-diagnostics")
        if not picked or getattr(self.runtime, "_exiting", False):
            return
        app_updates = getattr(self.runtime, "app_updates", None)
        checker = getattr(app_updates, "checker", None)
        app_version = getattr(checker, "current_version", "") or getattr(
            getattr(self.runtime, "log_history", None), "version", ""
        )
        self._service = service
        service.completed.connect(self._completed)
        service.failed.connect(self._failed)
        service.activityChanged.connect(self._activity_changed)
        self._active = True
        self.button.setEnabled(False)
        self.button.setText("\u6b63\u5728\u5bfc\u51fa\u2026\u2026")
        self._set_status("\u6b63\u5728\u5bfc\u51fa\u8bca\u65ad\u65e5\u5fd7\u2026\u2026")
        if not service.start(
            export_operation=export_crash_diagnostics,
            destination=picked,
            app_version=app_version,
            days=RECENT_DIAGNOSTIC_DAYS,
        ):
            self._set_status("\u5bfc\u51fa\u670d\u52a1\u6b63\u5fd9\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002")
            self._detach()

    def _completed(self, result):
        files_included = result.get("files_included", 0)
        zip_path = result.get("zip_path", "")
        if files_included > 0:
            self._set_status(
                f"\u8bca\u65ad\u65e5\u5fd7\u5df2\u5bfc\u51fa\uff08\u542b {files_included} \u4e2a\u65e5\u5fd7\u6587\u4ef6\uff09\uff1a{zip_path}"
            )
        else:
            self._set_status(
                f"\u8bca\u65ad\u65e5\u5fd7\u5df2\u5bfc\u51fa\uff08\u8fd1 5 \u5929\u5185\u65e0\u9519\u8bef\u6216\u5d29\u6e83\u65e5\u5fd7\uff0c\u5df2\u5305\u542b\u73af\u5883\u4e0e\u5185\u5b58\u4fe1\u606f\uff09\uff1a{zip_path}"
            )

    def _failed(self, reason):
        self._set_status("\u8bca\u65ad\u65e5\u5fd7\u5bfc\u51fa\u5931\u8d25\uff1a" + str(reason))

    def _activity_changed(self):
        if self._service is not None and not self._service.active:
            self._detach()

    def _detach(self, *_args):
        service, self._service = self._service, None
        if service is not None:
            for signal, slot in (
                (service.completed, self._completed),
                (service.failed, self._failed),
                (service.activityChanged, self._activity_changed),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self._active = False
        try:
            self.button.setEnabled(True)
            self.button.setText("\u5bfc\u51fa\u8bca\u65ad\u65e5\u5fd7")
        except RuntimeError:
            pass
