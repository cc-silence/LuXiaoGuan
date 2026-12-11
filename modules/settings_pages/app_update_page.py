"""\u66f4\u65b0\u4e2d\u5fc3\uff1a\u8de8\u7248\u672c\u8bf4\u660e\u3001\u6587\u4ef6\u8ba1\u5212\u4e0e\u5b89\u5168\u91cd\u542f\u5165\u53e3\u3002"""
from PySide6.QtCore import Qt,QEvent
from modules.release_identity import DISPLAY_NAME
from PySide6.QtWidgets import QApplication,QFrame,QHBoxLayout,QLabel,QLineEdit,QScrollArea,QWidget,QVBoxLayout
from modules.common_widgets.collapsible_section import CollapsibleSection
from modules.common_widgets.combo_box import CommonComboBox
from modules.common_widgets.rounded_progress_bar import RoundedProgressBar
from .settings_widgets import create_hint_label,create_settings_button,create_settings_content_panel,create_settings_scroll_page,create_settings_section_title


def download_size(value):
    if value<1024:return f"{value} B"
    if value<1024*1024:return f"{value/1024:.1f} KB"
    return f"{value/1024/1024:.2f} MB"


class AppUpdatePage(QWidget):
    """\u754c\u9762\u53ea\u8ba2\u9605\u516c\u5171\u66f4\u65b0\u670d\u52a1\uff0c\u4e0d\u6301\u6709\u7f51\u7edc\u6216\u66ff\u6362\u4efb\u52a1\u3002"""
    def __init__(self,presenter,parent=None):
        super().__init__(parent)
        self.presenter=presenter
        self._notes_key=None
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0)
        page,container,layout=create_settings_scroll_page(self);outer.addWidget(page)
        layout.addWidget(create_settings_section_title(DISPLAY_NAME + " \u66f4\u65b0",container))
        cards=QHBoxLayout();cards.setContentsMargins(0,0,0,0);cards.setSpacing(12)
        self.update_card,update_layout=create_settings_content_panel(container)
        update_layout.addWidget(create_settings_section_title("\u66f4\u65b0\u72b6\u6001",self.update_card))
        self.version_label=QLabel(self.update_card);self.version_label.setTextFormat(Qt.PlainText);update_layout.addWidget(self.version_label)
        self.status_label=QLabel(self.update_card);self.status_label.setTextFormat(Qt.PlainText);self.status_label.setWordWrap(True);update_layout.addWidget(self.status_label)
        self.checked_label=create_hint_label("",self.update_card);update_layout.addWidget(self.checked_label)
        self.plan_label=create_hint_label("",self.update_card);self.plan_label.setTextFormat(Qt.PlainText);update_layout.addWidget(self.plan_label)
        self.progress_bar=RoundedProgressBar(self.update_card);self.progress_bar.setObjectName("taskDialogProgressBar")
        self.progress_bar.setTextVisible(False);update_layout.addWidget(self.progress_bar)
        self.progress_label=QLabel(self.update_card);update_layout.addWidget(self.progress_label)
        row=QHBoxLayout()
        self.check_button=create_settings_button("\u68c0\u67e5\u66f4\u65b0",self.update_card,"primary")
        self.download_button=create_settings_button("\u4e0b\u8f7d\u66f4\u65b0",self.update_card,"secondary")
        self.cancel_button=create_settings_button("\u53d6\u6d88\u4e0b\u8f7d",self.update_card,"secondary")
        self.check_button.clicked.connect(self._check);self.download_button.clicked.connect(self._download)
        self.cancel_button.clicked.connect(self._cancel)
        for button in (self.check_button,self.download_button,self.cancel_button):row.addWidget(button)
        row.addStretch()
        self.export_log_button=create_settings_button("\u5bfc\u51fa\u65e5\u5fd7",self.update_card,"secondary")
        self.export_log_button.clicked.connect(self._export_logs)
        row.addWidget(self.export_log_button)
        self.export_hint=create_hint_label("",self.update_card)
        self.export_hint.setTextFormat(Qt.PlainText);self.export_hint.hide();update_layout.addWidget(self.export_hint)
        if presenter is not None:presenter.log_exporter.changed.connect(self._refresh_export)
        self._refresh_export()
        self.package_link_area=QWidget(self.update_card)
        # 纯容器不绘制自己的底色，由 settingsCardBody 规则保持透明，避免在卡片上盖出浅色块。
        self.package_link_area.setObjectName("settingsCardBody")
        package_layout=QVBoxLayout(self.package_link_area);package_layout.setContentsMargins(0,0,0,0)
        package_layout.addWidget(create_hint_label("\u5b8c\u6574\u5305\u4e0b\u8f7d\u94fe\u63a5\uff1a\u8f6f\u4ef6\u5185\u4e0b\u8f7d\u5931\u8d25\u65f6\uff0c\u53ef\u590d\u5236\u5230\u6d4f\u89c8\u5668\u4e0b\u8f7d\u3002",self.package_link_area))
        package_row=QHBoxLayout()
        self.package_link=QLineEdit(self.package_link_area);self.package_link.setObjectName("settingsLineEdit")
        self.package_link.setReadOnly(True)
        self.package_link.setAccessibleName("\u5b8c\u6574\u5305\u4e0b\u8f7d\u94fe\u63a5")
        self.copy_package_link_button=create_settings_button("\u590d\u5236\u94fe\u63a5",self.package_link_area,"secondary")
        self.copy_package_link_button.clicked.connect(self._copy_package_link)
        package_row.addWidget(self.package_link,1);package_row.addWidget(self.copy_package_link_button)
        package_layout.addLayout(package_row);update_layout.addWidget(self.package_link_area)
        # 操作行固定在卡片底部，与右侧内测按钮行保持同一高度。
        update_layout.addStretch(1)
        update_layout.addLayout(row)
        cards.addWidget(self.update_card,3)
        self.test_card,test_layout=create_settings_content_panel(container)
        title_row=QHBoxLayout();title_row.setContentsMargins(0,0,0,0);title_row.setSpacing(8)
        title_row.addWidget(create_settings_section_title("\u5185\u6d4b\u7801",self.test_card))
        # 内测状态紧跟标题右侧，避免单独占一行拉高卡片。
        self.access_hint=create_hint_label("",self.test_card)
        title_row.addWidget(self.access_hint,1)
        test_layout.addLayout(title_row)
        code_row=QHBoxLayout()
        self.test_code_input=QLineEdit(self.test_card);self.test_code_input.setObjectName("settingsLineEdit")
        self.test_code_input.setEchoMode(QLineEdit.Password);self.test_code_input.setMaxLength(96)
        self.test_code_input.setPlaceholderText("\u8f93\u5165\u5185\u6d4b\u7801\uff0c\u63a5\u6536 alpha / beta \u66f4\u65b0")
        self.test_code_input.setText(presenter.checker.test_code if presenter else "")
        code_row.addWidget(self.test_code_input,1)
        self.test_code_visibility_button=create_settings_button("\u663e\u793a",self.test_card,"secondary")
        self.test_code_visibility_button.clicked.connect(self._toggle_test_code_visibility)
        code_row.addWidget(self.test_code_visibility_button)
        test_layout.addLayout(code_row)
        access_row=QHBoxLayout()
        self.test_code_button=create_settings_button("\u4fdd\u5b58\u5e76\u9a8c\u8bc1",self.test_card,"primary")
        self.leave_test_button=create_settings_button("\u9000\u51fa\u5185\u6d4b",self.test_card,"secondary")
        self.test_code_button.clicked.connect(lambda:self.presenter and self.presenter.set_test_code(self.test_code_input.text(),self))
        self.test_code_input.returnPressed.connect(self.test_code_button.click)
        self.leave_test_button.clicked.connect(self._leave_testing)
        access_row.addWidget(self.test_code_button,1);access_row.addWidget(self.leave_test_button,1)
        test_layout.addStretch(1)
        test_layout.addLayout(access_row)
        cards.addWidget(self.test_card,2)
        layout.addLayout(cards)
        self.view_mode=CommonComboBox(container)
        self.view_mode.addItems(["\u672c\u6b21\u5168\u90e8\u66f4\u65b0\u8bf4\u660e","\u6240\u6709\u5386\u53f2\u7248\u672c"])
        self.view_mode.currentIndexChanged.connect(self.refresh);layout.addWidget(self.view_mode)
        self.notes_scroll=QScrollArea(container)
        self.notes_scroll.setWidgetResizable(True)
        self.notes_scroll.setFrameShape(QFrame.NoFrame)
        self.notes_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.notes_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.notes_scroll.viewport().setAutoFillBackground(False)
        from modules.ui_scale_manager import UiScaleManager
        UiScaleManager.for_widget(parent).bind_metrics(self.notes_scroll,min_height=150)
        self.notes_container=QWidget(self.notes_scroll)
        self.notes_container.setObjectName("settingsCardBody")
        self.notes_container.setStyleSheet("QWidget#settingsCardBody { background: transparent; }")
        self.notes_layout=QVBoxLayout(self.notes_container)
        self.notes_layout.setContentsMargins(0,0,0,0)
        self.notes_layout.setSpacing(6)
        self.notes_scroll.setWidget(self.notes_container)
        self.release_sections=[]
        layout.addWidget(self.notes_scroll,1)
        if presenter is not None:presenter.stateChanged.connect(self.refresh)
        self.refresh()

    def _copy_package_link(self):
        if self.presenter is None or self.presenter.release is None:return
        release=self.presenter.release
        QApplication.clipboard().setText(release.url)
        from modules.common_widgets.floating_feedback import FloatingFeedback
        from modules.ui_scale_manager import UiScaleManager
        feedback=getattr(self,"_copy_feedback",None)
        if feedback is None:
            feedback=self._copy_feedback=FloatingFeedback(self)
        feedback.show_feedback("复制成功","success",UiScaleManager.for_widget(self))
        from modules.app_update_services.diagnostics import record,endpoint_host
        record("full_package_link_copied", host=endpoint_host(release.url), version=release.version)

    def _export_logs(self):
        if self.presenter is not None:self.presenter.log_exporter.start(self)

    def _refresh_export(self):
        exporter=self.presenter.log_exporter if self.presenter is not None else None
        self.export_log_button.setEnabled(exporter is not None and not exporter.active)
        self.export_hint.setText(exporter.message if exporter else "")
        self.export_hint.setVisible(bool(exporter and exporter.message))

    def _toggle_test_code_visibility(self):
        """切换内测码明文显示；按钮文字表示点击后能做什么。"""
        showing = self.test_code_input.echoMode() == QLineEdit.Normal
        self.test_code_input.setEchoMode(QLineEdit.Password if showing else QLineEdit.Normal)
        self.test_code_visibility_button.setText("\u663e\u793a" if showing else "\u9690\u85cf")

    def hideEvent(self,event):
        # 页面隐藏时回到密文状态，避免再次打开设置直接露出内测码。
        self.test_code_input.setEchoMode(QLineEdit.Password)
        self.test_code_visibility_button.setText("\u663e\u793a")
        feedback=getattr(self,"_copy_feedback",None)
        if feedback is not None:feedback.hide()
        super().hideEvent(event)

    def _leave_testing(self):
        self.test_code_input.clear()
        self.test_code_input.setEchoMode(QLineEdit.Password)
        self.test_code_visibility_button.setText("\u663e\u793a")
        if self.presenter:self.presenter.set_test_code("",self)

    def _apply_progress_style(self):
        """\u8ddf\u968f\u516c\u5171\u4e3b\u9898\u4e0e\u7f29\u653e\uff0c\u53ea\u5728\u6837\u5f0f\u53d8\u5316\u65f6\u66f4\u65b0\u3002"""
        from modules.dialog_theme import detect_light_theme,task_progress_stylesheet
        from modules.ui_scale_manager import UiScaleManager
        style=task_progress_stylesheet(detect_light_theme(self),UiScaleManager.for_widget(self))
        if self.progress_bar.styleSheet()!=style:self.progress_bar.setStyleSheet(style)

    def showEvent(self,event):
        self._apply_progress_style()
        super().showEvent(event)

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==QEvent.StyleChange and hasattr(self,"progress_bar"):self._apply_progress_style()

    def _check(self):
        if self.presenter is not None:self.presenter.check_manually(self,inline=True)

    def _download(self):
        presenter=self.presenter
        if presenter is None:return
        if presenter.state=="ready":presenter.install_update(self)
        else:presenter.prepare_plan(download=True)

    def _cancel(self):
        if self.presenter is not None:self.presenter.cancel_transfer()

    def refresh(self):
        """\u9875\u9762\u91cd\u5f00\u6216\u5207\u6362\u5386\u53f2\u89c6\u56fe\u53ea\u8bfb\u5185\u5b58\uff0c\u4e0d\u91cd\u590d\u8054\u7f51\u3002"""
        p=self.presenter;release=p.release if p else None;plan=p.plan if p else None;busy=bool(p and p.active)
        self.package_link_area.setVisible(release is not None)
        package_url=release.url if release else ""
        if self.package_link.text()!=package_url:
            self.package_link.setText(package_url)
            self.package_link.setCursorPosition(0)
        self.copy_package_link_button.setEnabled(release is not None)
        self.test_code_button.setEnabled(p is not None and not busy)
        self.test_code_input.setEnabled(not busy)
        self.leave_test_button.setEnabled(p is not None and not busy and bool(p.checker.test_code))
        self.access_hint.setText("\u5185\u6d4b\u5df2\u542f\u7528\uff1a\u53ef\u63a5\u6536\u6b63\u5f0f\u7248\u3001alpha \u548c beta \u66f4\u65b0\u3002" if p and p.checker.test_code and p._pending_test_code is None else "\u672a\u542f\u7528\u5185\u6d4b\uff1a\u53ea\u63a5\u6536\u6b63\u5f0f\u7248\u66f4\u65b0\u3002")
        progress_visible=bool(p and p.state in {"planning","downloading","ready"})
        self.progress_bar.setVisible(progress_visible);self.progress_label.setVisible(progress_visible)
        total=p.download_total if p and p.state=="downloading" else 0;done=p.download_completed if p else 0
        if p and p.state=="ready":
            self.progress_bar.setRange(0,1000);self.progress_bar.setValue(1000);self.progress_label.setText("100%")
        else:
            self.progress_bar.setRange(0,1000 if total else 0)
            self.progress_bar.setValue(min(1000,round(done*1000/total)) if total else 0)
            self.progress_label.setText(f"{min(100,round(done*100/total))}%" if total else "")
        self.check_button.setEnabled(p is not None and not busy)
        self.check_button.setText("\u6b63\u5728\u68c0\u67e5\u2026" if p and p.state=="checking" else "\u68c0\u67e5\u66f4\u65b0")
        self.download_button.setVisible(release is not None)
        incremental=False
        queueable=bool(p and p.state=="planning" and plan and not p._download_requested)
        self.download_button.setEnabled(p is not None and (not busy or queueable) and (not incremental or (plan is not None and not plan["conflicts"])))
        action_ready=bool(release is not None and self.download_button.isEnabled())
        if self.download_button.property("updateActionReady") != action_ready:
            self.download_button.setProperty("updateActionReady",action_ready)
            self.download_button.style().unpolish(self.download_button)
            self.download_button.style().polish(self.download_button)
            self.download_button.update()
        self.download_button.setText("\u91cd\u542f\u5e76\u5b89\u88c5\u66f4\u65b0" if p and p.state=="ready" else "\u4e0b\u8f7d\u65b0\u7248")
        self.cancel_button.setVisible(bool(p and p._worker is not None))
        self.version_label.setText("\u5f53\u524d\u7248\u672c\uff1a"+(p.checker.current_version if p else "\u672a\u77e5")+(f"  (\u8d44\u6e90\u66f4\u65b0 {p.checker.resource_revision})" if p and p.checker.resource_revision else ""))
        messages={"idle":"\u5c1a\u672a\u68c0\u67e5\u66f4\u65b0\u3002","checking":"\u6b63\u5728\u68c0\u67e5\u66f4\u65b0\u2026",
                  "planning":"\u6b63\u5728\u540e\u53f0\u6838\u5bf9\u672c\u673a\u6587\u4ef6\u2026","current":"\u5f53\u524d\u5df2\u662f\u6700\u65b0\u7248\u672c\u3002",
                  "available":"\u53d1\u73b0\u65b0\u7248\u672c\uff1a"+((release.version+(f" (\u8d44\u6e90\u66f4\u65b0 {release.resource_revision})" if release.resource_revision else "")) if release else ""),
                  "downloading":"\u6b63\u5728\u4e0b\u8f7d\u5e76\u6821\u9a8c\u66f4\u65b0\uff1a"+(p.progress_text if p else ""),
                  "ready":"\u66f4\u65b0\u5df2\u51c6\u5907\u597d\uff0c\u70b9\u51fb\u91cd\u542f\u540e\u5b89\u88c5\u5e76\u81ea\u52a8\u91cd\u65b0\u6253\u5f00\u3002",
                  "error":p.error if p else ""}
        self.status_label.setText((p.error or messages.get(p.state,"")) if p else "\u8bf7\u4ece RouterManager \u6b63\u5f0f\u5165\u53e3\u542f\u52a8\u3002")
        self.checked_label.setText("\u6700\u8fd1\u6210\u529f\u68c0\u67e5\uff1a"+p.last_checked if p and p.last_checked else "")
        self.checked_label.setVisible(bool(p and p.last_checked))
        summary=(f"\u672c\u6b21\u9700\u4e0b\u8f7d {download_size(plan['download_bytes'])}" if plan else "")
        if plan and plan["conflicts"]:
            summary+="\n\u68c0\u6d4b\u5230\u672c\u5730\u4fee\u6539\u51b2\u7a81\uff0c\u4e3a\u4fdd\u7559\u4f60\u7684\u4fee\u6539\uff0c\u5df2\u6682\u505c\u5b89\u88c5\u3002"
        if plan and plan.get("estimated"):summary="\u9884\u8ba1\u4e0b\u8f7d "+download_size(plan["download_bytes"])+"\uff08\u6b63\u5728\u540e\u53f0\u6838\u5bf9\u672c\u673a\u6587\u4ef6\uff09"
        self.plan_label.setText(summary)
        self.plan_label.setVisible(plan is not None)
        latest=p.latest_release if p else None
        all_versions=self.view_mode.currentIndex()==1
        key=(id(latest),id(release),all_versions)
        if key==self._notes_key:return
        self._notes_key=key
        from modules.app_update_services.catalog import history_rows
        current=p.checker.current_version if p else ""
        revision=p.checker.resource_revision if p else 0
        history=getattr(latest,"history",()) if latest else ()
        if latest and latest.catalog:
            rows=list(reversed(history_rows(latest.catalog["history"],current,all_versions,revision)))
            empty_message="\u6ca1\u6709\u5f85\u66f4\u65b0\u7684\u7248\u672c\uff0c\u53ef\u5207\u6362\u67e5\u770b\u6240\u6709\u5386\u53f2\u7248\u672c\u3002"
        elif history:
            rows=list(reversed(history_rows(history,current,all_versions,revision)))
            empty_message=("\u6682\u65e0\u53ef\u663e\u793a\u7684\u5386\u53f2\u7248\u672c\u3002" if all_versions else
                           "\u6ca1\u6709\u5f85\u66f4\u65b0\u7684\u7248\u672c\uff0c\u53ef\u5207\u6362\u67e5\u770b\u6240\u6709\u5386\u53f2\u7248\u672c\u3002")
        else:
            src=release or latest
            rows=[{"version":src.version,"resource_revision":getattr(src,"resource_revision",0),"published_at":"","notes":src.notes}] if (src and src.notes) else []
            empty_message=("\u5f53\u524d\u7248\u672c\u6682\u65e0\u53ef\u663e\u793a\u7684\u66f4\u65b0\u8bf4\u660e\u3002" if all_versions
                           else "\u68c0\u67e5\u66f4\u65b0\u540e\uff0c\u8fd9\u91cc\u4f1a\u663e\u793a\u76f8\u5e94\u7684\u66f4\u65b0\u8bf4\u660e\u3002")
        self._rebuild_release_sections(rows,empty_message)

    def _rebuild_release_sections(self,rows,empty_message):
        while self.notes_layout.count():
            child=self.notes_layout.takeAt(0)
            widget=child.widget()
            if widget is not None:
                widget.deleteLater()
        self.release_sections.clear()
        if not rows:
            self.notes_layout.addWidget(create_hint_label(empty_message,self.notes_container))
            self.notes_layout.addStretch(1)
            return
        for item in rows:
            title=item["version"]+(f" (\u8d44\u6e90\u66f4\u65b0 {item['resource_revision']})" if item.get("resource_revision") else "")
            date_part=(item.get("published_at") or "")[:10]
            section=CollapsibleSection(title,description=date_part,expanded=False,parent=self.notes_container)
            body_label=QLabel(item.get("notes") or "\u672c\u7248\u672c\u6682\u65e0\u66f4\u65b0\u8bf4\u660e\u3002",section)
            body_label.setTextFormat(Qt.PlainText)
            body_label.setWordWrap(True)
            body_label.setTextInteractionFlags(Qt.TextSelectableByMouse|Qt.TextSelectableByKeyboard)
            section.addWidget(body_label)
            self.notes_layout.addWidget(section)
            self.release_sections.append(section)
        self.notes_layout.addStretch(1)


def build_app_update_page(window):
    """\u8bbe\u7f6e\u5bfc\u822a\u7684\u60f0\u6027\u6784\u5efa\u5165\u53e3\u3002"""
    page=AppUpdatePage(getattr(QApplication.instance(),"routermanager_app_updates",None),window.pages)
    window.app_update_page=page
    return page
