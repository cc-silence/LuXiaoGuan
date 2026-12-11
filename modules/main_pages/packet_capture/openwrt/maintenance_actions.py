"""File pickers and connection-bound maintenance confirmations, with no remote work on UI."""
from .backup_filenames import backup_filename
from pathlib import Path
from PySide6.QtWidgets import QFileDialog
from .maintenance_review_dialog import MaintenanceReviewDialog
from modules.common_widgets.common_dialogs import ConfirmDialog, MessageDialog
from modules.user_errors import user_error
from modules.platform_services.application_paths import user_desktop_directory
from modules.platform_services.runtime import is_linux
from .settings_impacts import DISCONNECT_WARNING


class MaintenanceActions:
    def __init__(self, page):
        self.page = page
        self.pending = {}
        self.disposed = False
        self.progress_dialogs = {}
        self.reset_inventories = {}
        progress_signal = getattr(page.manager, "progress", None)
        if progress_signal is not None: progress_signal.connect(self._progress)

    @property
    def active(self):
        return bool(self.pending)

    def _identity(self):
        ssh = self.page.manager.manager.ssh
        return ssh._client, ssh.host_fingerprint

    def _current(self, identity):
        return self.page.manager.manager.ssh.connected and identity == self._identity()

    def _destination(self, before=False):
        snapshot = getattr(self.page.capture_service, "openwrt_snapshot", None)
        device = getattr(snapshot, "device", None)
        default = backup_filename("操作" if before is True else before, device=device)
        if is_linux():
            default = str(user_desktop_directory() / default)
        path, _ = QFileDialog.getSaveFileName(self.page, "保存操作前备份" if before else "保存配置备份", default,
                                             "OpenWrt 配置备份 (*.tar.gz)")
        if not path:
            return None
        if not path.lower().endswith((".tar.gz", ".tgz")):
            path += ".tar.gz"
        destination = Path(path)
        if destination.is_symlink():
            raise ValueError("请选择普通文件路径，不覆盖符号链接。")
        from modules.capture_services.openwrt.router_management import RouterManagement
        expected = RouterManagement.identity(destination.lstat()) if destination.exists() else None
        return path, expected

    def start(self, operation):
        page = self.page
        from .router_login_prompt import require_router_login
        if not require_router_login(page,page.manager.manager.ssh.connected):return
        if self.active or page.capture_service.is_busy:
            return
        identity = self._identity()
        try:
            if operation == "reboot":
                dialog = ConfirmDialog("确认重启路由器", DISCONNECT_WARNING +
                    "\n\n请先保存配置，并确认已结束其他路由器任务。", page,
                    yes_text="确认重启", no_text="取消")
                try:
                    if dialog.exec() != dialog.Accepted or not self._current(identity):
                        return
                finally:
                    dialog.deleteLater()
                key = page.manager.submit("maintenance_reboot")
                self.pending[key] = ("done", identity)
                page._message("正在发送重启请求；连接断开属于预期情况，请等待后重新登录。")
            elif operation == "backup":
                picked = self._destination()
                if picked is None or not self._current(identity):
                    return
                path, expected = picked
                key = page.manager.submit("maintenance_backup", destination=path, expected=expected)
                self.pending[key] = ("done", identity)
                self._show_progress(key)
                page._message("正在生成并校验配置备份，请等待。")
            else:
                source = ""
                if operation == "restore":
                    source, _ = QFileDialog.getOpenFileName(page, "选择配置备份", "", "OpenWrt 配置备份 (*.tar.gz *.tgz)")
                    if not source or not self._current(identity):
                        return
                key = page.manager.submit("maintenance_preview", kind=operation, source=source)
                self.pending[key] = ("preview", identity)
                page._message("正在检查设备能力和备份内容，尚未修改路由器。")
        except Exception as exc:
            from modules.capture_services.management_diagnostics import record_management_error
            record_management_error(page.manager.manager.runner,"maintenance_validation",operation,exc)
            page._message(user_error(exc), "error")
        page._sync()

    def completed(self, key, result):
        item = self.pending.pop(key, None)
        if item is None:
            return False
        self._finish_progress(key)
        page = self.page
        try:
            if self.disposed:
                self.reset_inventories.pop(key,None)
                return True
            phase, identity = item
            if phase == "done":
                page._message(result["note"],"warning" if result.get("outcome")=="uncertain" else "info")
                if result.get("operation")=="restore":
                    saved=self.reset_inventories.pop(key,{})
                    if saved.get("state")!="changed":return True
                    from modules.capture_services.lan_client_recovery import factory_reset_plan
                    from .network_recovery_result_dialog import NetworkRecoveryResultDialog
                    defaults=saved["target"]
                    plan=factory_reset_plan(saved.get("inventory",{}),defaults)
                    plan["factory_refresh_defaults"]=dict(defaults)
                    result=dict(result,recovery_title="\u6062\u590d\u914d\u7f6e\uff1a\u91cd\u65b0\u8fde\u63a5",note=result["note"]+"\n\n\u6062\u590d\u540e\u7684\u767b\u5f55\u5730\u5740\uff1a"+defaults["address"])
                    plan["factory_result_note"]=result["note"]
                    dialog=NetworkRecoveryResultDialog(result,plan,page.capture_service,page,requires_restart_confirmation=True)
                    try:dialog.exec()
                    finally:dialog.deleteLater()
                    return True
                if result.get("operation")=="reset":
                    from .factory_reset_result_dialog import FactoryResetResultDialog
                    inventory=self.reset_inventories.pop(key,{})
                    dialog=FactoryResetResultDialog(result,inventory,page.capture_service,page)
                else:
                    dialog=MessageDialog("操作结果",result["note"],page)
                try:dialog.exec()
                finally:dialog.deleteLater()
                return True
            if not self._current(identity):
                page._message("连接已变化，请重新打开操作。")
                return True
            backup_path, expected = None, None
            dialog = MaintenanceReviewDialog(result, None, page)
            try:
                if dialog.exec() != dialog.Accepted:
                    return True
                if not self._current(identity):
                    page._message("连接已变化，未执行恢复或重置。")
                    return True
                if dialog.backup_requested:
                    operation = "恢复出厂设置" if result["operation"] == "reset" else "恢复配置"
                    picked = self._destination(before=operation)
                    if picked is None or not self._current(identity):
                        return True
                    backup_path, expected = picked
                new_key = page.manager.submit("maintenance_apply", review=result,
                                             backup_path=backup_path, backup_expected=expected)
                if result["operation"]=="reset":self.reset_inventories[new_key]=result.get("client_network",{})
                elif result["operation"]=="restore":
                    self.reset_inventories[new_key]=dict(state=result.get("restore_address_state"),target=result.get("restore_lan"),inventory=result.get("client_network",{}))
                self.pending[new_key] = ("done", identity)
                self._show_progress(new_key)
                page._message("正在备份当前配置；校验通过后执行所确认的操作，请保持供电。" if backup_path else "本次不生成当前配置备份，正在执行所确认的操作，请保持供电。")
            finally:
                dialog.deleteLater()
        except Exception as exc:
            from modules.capture_services.management_diagnostics import record_management_error
            record_management_error(page.manager.manager.runner,"maintenance_validation",result.get("operation","read"),exc)
            page._message(user_error(exc), "error")
        finally:
            page._sync()
        return True

    def failed(self, key, message):
        if self.pending.pop(key, None) is None:
            return False
        self.reset_inventories.pop(key,None)
        self._finish_progress(key)
        if not self.disposed:
            self.page._message(message, "error")
            self.page._sync()
        return True

    def _show_progress(self, key):
        from .router_task_progress import RouterTaskProgressDialog
        dialog = RouterTaskProgressDialog("\u8def\u7531\u5668\u5907\u4efd\u4e0e\u7ef4\u62a4", lambda: self.page.manager.cancel(key), self.page)
        self.progress_dialogs[key] = dialog
        dialog.show()

    def _progress(self, key, value):
        dialog = self.progress_dialogs.get(key)
        if dialog is not None: dialog.update_progress(value)

    def _finish_progress(self, key):
        dialog = self.progress_dialogs.pop(key, None)
        if dialog is not None: dialog.finish()

    def dispose(self):
        self.disposed = True
        for key in tuple(self.pending):
            self.page.manager.cancel(key)
        self.pending.clear()
        self.reset_inventories.clear()
        for key in tuple(self.progress_dialogs): self._finish_progress(key)
        signal = getattr(self.page.manager, "progress", None)
        if signal is not None: signal.disconnect(self._progress)
