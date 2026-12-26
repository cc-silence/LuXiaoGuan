"""路由器依赖分组任务；复用常驻 worker、互斥和退出回收。"""
from collections import deque
from dataclasses import dataclass, replace
from threading import Event
from uuid import uuid4
from PySide6.QtCore import QObject, Signal
from .openwrt.dependency_manager import OpenWrtDependencyManager
from .openwrt.tool_catalog import TOOL_BY_KEY, TOOL_KEYS, check_tools
from .openwrt.other_tool_dependencies import OTHER_KEYS
from .openwrt.models import CaptureProgress, CaptureTaskType, DependencyInfo, DependencyState
from .openwrt.signal_package_feed import default_cache_dir
from .openwrt.dependency_groups import CAPTURE_KEYS, CAPTURE_PACKAGES, CAPTURE_REMOVABLE_PACKAGES, COMMON_ITEMS, COMMON_KEYS, REQUIRED_COMMON_ITEMS, REQUIRED_COMMON_KEYS
from modules.user_errors import human_error_text, plain_exception


@dataclass(frozen=True)
class DependencyTask:
    """页面可订阅的任务状态，不包含凭据或远端连接对象。"""
    session_id: str
    group: str
    items: tuple
    action: str
    message: str


class OpenWrtDependencyService(QObject):
    """任务绑定原连接；页面只显示状态，不拥有安装线程。"""
    taskChanged=Signal(object)
    taskFinished=Signal(str,bool,str)
    requestRejected=Signal(str)
    wpadUpgradeFinished=Signal(bool,str)

    def __init__(self,owner):
        super().__init__(owner)
        self.owner=owner
        self.manager=OpenWrtDependencyManager(owner.openwrt_backend.command_runner)
        from .dependency_confirmation import PackageConfirmationGate
        self.package_confirmation=PackageConfirmationGate(self)
        self._active=False
        self.last_rejection_reason=""
        self.task=None
        self._binding=None
        self._login_prompt_binding=None
        self._diagnostics=deque(maxlen=32)
        owner.openwrtSnapshotChanged.connect(self._reset_login_prompt)
        readiness=getattr(getattr(owner,'router_signals',None),'management_readiness',None)
        if readiness is not None:readiness.watch(self)

    def _reset_login_prompt(self, snapshot):
        if snapshot.connection_state.value != 'connected':
            self._login_prompt_binding = None

    @property
    def active(self):
        return bool(self._active)

    @staticmethod
    def installed_packages(dependencies, *, include_sftp=True):
        """确认清单按分组筛选，仅列具名工具包。"""
        names=[]
        for item in dependencies or ():
            if item.state.value!="ready" or item.key in TOOL_KEYS or item.key=="terminal" or item.key=="sftp" and not include_sftp:continue
            packages=("openssh-sftp-server",) if item.key=="sftp" else OpenWrtDependencyManager.FEATURE_PACKAGES.get(item.key,())
            for package in packages:
                if package not in names:names.append(package)
        return names

    def install_async(self,enabled_features,*,sftp_only=False,scope="all",items=None):
        """保留旧调用兼容；抓包入口显式使用 capture，文件传输使用 sftp_only。"""
        return self._start("install","common" if sftp_only else scope,enabled_features,items=items)

    def upgrade_hcx_async(self):
        return self._start("install", "capture", {"pmkid": True},
                           items=("pmkid",), upgrade_hcx=True)

    def upgrade_wpad_async(self):
        """抓包界面的独立入口：把精简版 wpad 换成完整版。"""
        return self._start("install", "wpad", {})

    def uninstall_async(self,enabled_features,packages=None,*,scope="all",items=None):
        return self._start("uninstall",scope,enabled_features,packages,items=items)

    def diagnostic_references(self):
        return tuple(self._diagnostics)

    @staticmethod
    def _save_diagnostic(session,text):
        from .openwrt.workspace import local_session_root,CaptureWorkspaceFactory
        from .local_cache_cleanup import register_session,acknowledge_session
        workspace=CaptureWorkspaceFactory.create(session,local_session_root(),"/tmp/winbox-capture")
        workspace.local_dir.mkdir(exist_ok=False)
        register_session(workspace)
        try:
            path=workspace.local_dir/"package-manager.log"
            with path.open("x",encoding="utf-8") as stream:stream.write(text)
            return str(path)
        finally:acknowledge_session(workspace,True)

    def check_other_async(self):
        return self._start("check", "other_check", {})

    def check_common_async(self):
        """重新检查仅做有界只读探测，不安装包。"""
        return self._start("check","common",{})

    def check_terminal_async(self):
        return self._start('check','terminal',{})

    def check_tool_async(self, key):
        """按目录中的常用工具项只读复测。"""
        if key not in TOOL_KEYS:raise ValueError("未知常用工具。")
        return self._start('check', key, {})

    def check_capture_async(self, features, key):
        return self._start("check", "capture", features, items=(key,))

    def cancel(self,session_id):
        """只取消所属任务，旧页面不能取消后来启动的任务。"""
        if self.task and self.task.session_id==session_id:
            cancelled=self.owner.task_controller.cancel()
            self.package_confirmation.cancel_pending()
            return cancelled
        return False

    def _same_connection(self,binding):
        ssh=self.owner.openwrt_backend.ssh_client
        return ssh.connected and ssh._client is binding[0] and ssh.host_fingerprint==binding[1]

    def _reject(self, reason, action="", group=""):
        self.last_rejection_reason = str(reason)
        from .workflow_diagnostics import record_workflow
        record_workflow(self.owner, "dependency_request", "blocked", reason=reason, stage=action, kind=group)
        self.owner.dependencyMessageGenerated.emit(reason, "warning")
        self.requestRejected.emit(reason)
        return False

    def ensure_available(self, action="", group=""):
        self.last_rejection_reason = ""
        reject = lambda reason: self._reject(reason, action, group)
        if self.owner._shutting_down:
            return reject("\u8f6f\u4ef6\u6b63\u5728\u9000\u51fa\uff0c\u4f9d\u8d56\u4efb\u52a1\u672a\u5f00\u59cb\u3002")
        if self._active or self.owner.task_controller.busy or self.owner.is_busy:
            return reject("\u5df2\u6709\u4efb\u52a1\u8fd0\u884c\uff0c\u8bf7\u7b49\u5f85\u5b8c\u6210\u6216\u505c\u6b62\u540e\u518d\u64cd\u4f5c\u3002")
        backend = self.owner.openwrt_backend
        if action in {'install', 'uninstall'}:
            from .openwrt.password_recovery_admission import require_ready
            try:
                require_ready(backend)
            except RuntimeError as error:
                return reject(str(error))
        if backend.snapshot.connection_state.value != "connected" or not backend.ssh_client.connected:
            return reject("\u8def\u7531\u5668\u672a\u8fde\u63a5\uff0c\u8bf7\u5148\u767b\u5f55\u540e\u518d\u64cd\u4f5c\u3002")
        if not backend.ssh_client.host_fingerprint:
            return reject("\u65e0\u6cd5\u786e\u8ba4\u5f53\u524d\u8bbe\u5907\u8eab\u4efd\uff0c\u8bf7\u91cd\u65b0\u767b\u5f55\u540e\u518d\u64cd\u4f5c\u3002")
        return True

    def _start(self,action,group,enabled_features,packages=None,*,items=None,upgrade_hcx=False):
        if group not in {"all","capture","common","common_all","login_all","auto_capture","terminal","other_check","wpad"} | TOOL_KEYS:raise ValueError("未知依赖分组。")
        if group == "other_check" and action != "check":
            raise ValueError("Other bulk scope only checks optional features")
        if group == "wpad" and (action != "install" or packages is not None
                                or enabled_features or items is not None):
            raise ValueError("wpad 升级只接受一个明确的无线组件升级请求。")
        selection = tuple(items) if items is not None else None
        if upgrade_hcx and (action != "install" or group != "capture" or selection != ("pmkid",)):
            raise ValueError("Explicit hcx upgrades require the pmkid capture selection")
        if selection is not None and (group not in {"capture", "auto_capture"} or not selection or (group == "capture" and set(selection) - CAPTURE_KEYS)):
            raise ValueError("抓包依赖选择无效。")
        if group in {"login_all", "auto_capture"} and (action != "install" or packages is not None):
            raise ValueError("Login/AutoCapture dependency scope only supports installing missing dependencies.")
        if group == "login_all" and selection is not None:
            raise ValueError("Login dependency scope only supports installing missing dependencies.")
        if group == "common_all" and action != "install":
            raise ValueError("常用依赖批量入口仅支持检查并安装。")
        if group == "capture" and packages and set(packages) - {p for key in (selection or CAPTURE_KEYS) for p in CAPTURE_PACKAGES[key]}:
            raise ValueError("卸载包超出了选中抓包功能的范围。")
        if group in TOOL_KEYS and action=="uninstall":
            if not TOOL_BY_KEY[group].removable:raise ValueError('信号管理组件与系统共用，不提供一键卸载。')
            allowed=TOOL_BY_KEY[group].package_names
            if packages is not None and tuple(packages)!=allowed:raise ValueError("常用工具项只能卸载自己的软件包。")
            packages=allowed
        if group == "capture" and packages and set(packages) - {
                package for key in (selection or CAPTURE_KEYS) for package in CAPTURE_REMOVABLE_PACKAGES[key]}:
            raise ValueError("\u6293\u5305\u5206\u7ec4\u53ea\u80fd\u5378\u8f7d\u6240\u9009\u529f\u80fd\u7684\u72ec\u7acb\u5de5\u5177\uff0c\u4e0d\u5378\u8f7d\u7cfb\u7edf\u5171\u7528\u7ec4\u4ef6\u3002")
        if group=="terminal" and action=="uninstall":
            if packages is not None and tuple(packages)!=("tmux",):raise ValueError("Terminal scope only removes tmux.")
            packages=("tmux",)
        if group=="capture" and packages and "tmux" in packages:raise ValueError("Capture scope cannot uninstall tmux.")
        if group=="common" and action=="uninstall":
            if packages is not None and tuple(packages)!=("openssh-sftp-server",):
                raise ValueError("常用工具分组只能卸载文件传输支持。")
            packages=("openssh-sftp-server",)
        if not self.ensure_available(action, group):return False
        if action == "install":
            from .openwrt.firmware_profile import (
                UNIDENTIFIED_SNAPSHOT_INSTALL_MESSAGE,
                is_unidentified_snapshot,
            )
            snapshot = getattr(self.owner.openwrt_backend, "snapshot", None)
            device = getattr(snapshot, "device", None)
            if device is not None and is_unidentified_snapshot(getattr(device, "version", ""),
                                        getattr(device, "revision", "")):
                return self._reject(UNIDENTIFIED_SNAPSHOT_INSTALL_MESSAGE, action, group)
        backend=self.owner.openwrt_backend
        ssh=backend.ssh_client
        binding=(ssh._client,ssh.host_fingerprint)
        features={group:True} if group in TOOL_KEYS else {"terminal":True} if group=="terminal" else {} if group=="common" else {k:v for k,v in dict(enabled_features or {}).items() if k!="terminal" and k not in TOOL_KEYS}
        if group == "common_all":features = {key: True for key in REQUIRED_COMMON_ITEMS if key != "sftp"}
        if group == "login_all":
            features = {key: bool(dict(enabled_features or {}).get(key, False)) for key in CAPTURE_KEYS}
            features.update({key: True for key in REQUIRED_COMMON_ITEMS if key != "sftp"})
        if group == "auto_capture":
            features = {"pmkid": True, "signal": True, "iw": True}
        if group == "capture":features = {key: bool(value) for key, value in features.items() if key in CAPTURE_KEYS}
        if group == "other_check":features = {key: True for key in OTHER_KEYS}
        refresh_features = dict(features)
        if selection is not None:features = {key: True for key in selection}
        items=REQUIRED_COMMON_ITEMS if group=="common_all" else ("sftp",) if group=="common" else ("pmkid", "sftp", "signal", "iw") if group=="auto_capture" else ("wpad",) if group=="wpad" else selection or tuple(key for key,value in features.items() if value)
        if group == "login_all":items = REQUIRED_COMMON_ITEMS + tuple(key for key in CAPTURE_KEYS if features.get(key))
        session=uuid4().hex
        kind={"install":CaptureTaskType.DEPENDENCY_INSTALL,"uninstall":CaptureTaskType.DEPENDENCY_UNINSTALL,"check":CaptureTaskType.DEPENDENCY_CHECK}[action]
        event=self.owner.task_controller.begin(kind.value,session)
        if event is None:return self._reject("\u4efb\u52a1\u901a\u9053\u6b63\u5728\u4ea4\u63a5\uff0c\u8bf7\u7b49\u5f85\u5f53\u524d\u4efb\u52a1\u7ed3\u675f\u540e\u91cd\u8bd5\u3002", action, group)
        from .workflow_diagnostics import record_workflow
        record_workflow(self.owner, "dependency_request", "started", stage=action, kind=group)
        self._active=True
        self._binding=binding
        label="终端会话保留支持" if group=="terminal" else "文件传输支持" if group=="common" else "抓包依赖" if group=="capture" else "系统 WPS 无线组件" if group=="wpad" else "全部常用依赖" if group=="common_all" else "自动抓包核心工具、文件传输、信号管理与 iw" if group=="auto_capture" else "路由器依赖"
        if group in TOOL_KEYS:label=TOOL_BY_KEY[group].title
        if group == "other_check":label="其他依赖"
        if group == "login_all":label="\u767b\u5f55\u540e\u7f3a\u5931\u4f9d\u8d56"
        managed=group in {"common","common_all","login_all","auto_capture","terminal"} or group in TOOL_KEYS or group == "other_check" or selection is not None
        verb={"install":"安装","uninstall":"卸载","check":"检查"}[action]
        self.task=DependencyTask(session,group,items,action,"正在"+verb+label+"…")
        self.taskChanged.emit(self.task)
        previous_dependencies = backend.snapshot
        device=backend.snapshot.device
        removal_packages=set(packages if packages is not None else
            self.installed_packages(backend.snapshot.dependencies,include_sftp=group in {"all","common","common_all","login_all","auto_capture"}))
        backend.snapshot=replace(backend.snapshot,progress=CaptureProgress(self.task.message,0,0,"",True))
        if group=="common":self._merge((DependencyInfo("sftp","文件传输",DependencyState.CHECKING),),group,binding)
        elif group=="terminal":self._merge((DependencyInfo("terminal","终端会话保留",DependencyState.CHECKING),),group,binding)
        elif group in TOOL_KEYS:self._merge((DependencyInfo(group,label,DependencyState.CHECKING),),group,binding)
        elif group=="auto_capture":self._merge((
            DependencyInfo("pmkid","PMKID (hcxdumptool)",DependencyState.CHECKING),
            DependencyInfo("sftp","文件传输",DependencyState.CHECKING),
            DependencyInfo("signal","信号管理",DependencyState.CHECKING),
            DependencyInfo("iw","无线工具",DependencyState.CHECKING),
        ),group,binding)
        self.owner.openwrtSnapshotChanged.emit(backend.snapshot)

        def operation(cancel,message):
            if not self._same_connection(binding):raise RuntimeError("连接已变化，请重新登录。")
            error=""
            diagnostic_path=""
            checked=()
            try:
                if action=="check" and group=="capture":checked=self.manager.check(features, device.sftp_available, cancel, device=device)
                elif action=="check" and group=="other_check":checked=check_tools(self.manager.command_runner,OTHER_KEYS,cancel)
                elif action=="check" and group in TOOL_KEYS:
                    checked=check_tools(self.manager.command_runner,(group,),cancel)
                    if group == 'curl' and checked and checked[0].state == DependencyState.UNKNOWN and 'curl_multi_get_offt' in checked[0].detail:
                        from .openwrt.curl_repair import repair
                        repair(self.manager, device, cancel, message)
                        checked=check_tools(self.manager.command_runner,(group,),cancel)
                elif action=="check":checked=(self.manager.check_terminal(cancel),) if group=="terminal" else (self.manager.check_sftp(cancel,fresh=True),)
                elif action=="install" and upgrade_hcx:
                    from .openwrt.hcx_upgrade import upgrade_hcx as run_upgrade
                    checked=run_upgrade(self.manager, device, default_cache_dir(), cancel, message)
                elif action=="install" and group=="wpad":
                    from .openwrt.wpad_upgrade import upgrade_wpad
                    summary=upgrade_wpad(self.manager, device, default_cache_dir(),
                                         cancel, message)
                    try:
                        wps_support=self.owner.openwrt_backend._probe_wps_system_support(cancel)
                    except Exception:
                        wps_support="unknown"
                    return dict(checked=(), error="", diagnostic_path="",
                                wpad_summary=summary, wps_support=wps_support)
                elif action=="install":
                    checked=self.manager.install_all(features,device.sftp_available,device,
                        default_cache_dir(),cancel,message,include_sftp=group in {"all","common","common_all","login_all","auto_capture"},
                        **({"allow_local_bundle": False} if group in OTHER_KEYS else {}))
                else:
                    checked=self.manager.uninstall_packages(features,device.sftp_available,
                        cancel,message,packages,include_sftp=group in {"all","common","common_all","login_all","auto_capture"})
                if group=="capture" and selection is not None:
                    if action=="check":checked=tuple(item for item in checked if item.key in selection)
                    else:checked=self.manager.check(refresh_features, device.sftp_available, cancel, device=device)
                if group in TOOL_KEYS and action!="check":
                    checked=check_tools(self.manager.command_runner,(group,),cancel)
            except Exception as exc:
                import logging
                logging.getLogger("routermanager.dependency").exception("Dependency %s failed: %s", action, exc)
                error=str(exc) or type(exc).__name__
                checked=tuple(getattr(exc, "checked_dependencies", ()))
                diagnostic=getattr(exc,"package_diagnostic","")
                if diagnostic:
                    try:diagnostic_path=self._save_diagnostic(session,diagnostic)
                    except (OSError,ValueError):message("\u8be6\u7ec6\u8bca\u65ad\u6587\u4ef6\u672a\u80fd\u4fdd\u5b58\uff0c\u5df2\u4fdd\u7559\u539f\u5b89\u88c5\u9519\u8bef\uff1b\u8bf7\u68c0\u67e5\u672c\u673a\u76ee\u5f55\u4e0e\u6743\u9650\u3002","warning")
                # 取消安装后允许一次只读复测；不继续安装、不忽略安装首错。
                if managed and not checked and self._same_connection(binding) and not self.owner._shutting_down:
                    try:
                        if group=="capture":checked=self.manager.check(refresh_features,device.sftp_available,Event(),device=device)
                        elif group in {"common_all","login_all","auto_capture"}:checked=self.manager.check(features,self.manager._probe_sftp(Event(),device.sftp_available),Event(),device=device)
                        elif group=="other_check":checked=check_tools(self.manager.command_runner,OTHER_KEYS,Event())
                        elif group in TOOL_KEYS:checked=check_tools(self.manager.command_runner,(group,),Event())
                        else:checked=(self.manager.check_terminal(Event()),) if group=="terminal" else (self.manager.check_sftp(Event(),fresh=True),)
                    except Exception as probe_error:
                        checked=(DependencyInfo(items[0],label,DependencyState.UNKNOWN,detail=str(probe_error)),)
            if not self._same_connection(binding):
                return dict(checked=(),error=(error+"；" if error else "")+"连接已断开或变化，任务已停止。已安装部分需重新登录后核对。",diagnostic_path=diagnostic_path)
            if group == "capture" and selection is not None:
                # Omitted feature flags produce synthetic DISABLED rows. Publish
                # only selected or explicitly supplied feature states; full-scope
                # callers still refresh shared dependencies and explicit opt-outs.
                checked = tuple(item for item in checked if item.key not in CAPTURE_KEYS
                                or item.key in refresh_features or item.key in selection)
            if group == "other_check" and set(OTHER_KEYS)-{item.key for item in checked}:
                error=error or "Optional dependency checks incomplete"
            if group=="terminal":
                checked=tuple(item for item in checked if item.key=="terminal")
                if not checked:error=error or "Terminal dependency check returned no result."
            if group=="common":
                checked=tuple(item for item in checked if item.key=="sftp")
                if not checked:error=error or "未获取文件传输检测结果，请重新检查。"
            if group in TOOL_KEYS and not any(item.key==group for item in checked):
                error=error or "未获取本项检测结果，请重新检查。"
            if group=="common_all":
                checked=tuple(item for item in checked if item.key in REQUIRED_COMMON_KEYS)
                if set(REQUIRED_COMMON_ITEMS)-{item.key for item in checked}:error=error or "未获取全部常用依赖检测结果，请重新检查。"
            if group=="capture" and selection is not None and set(selection) - {item.key for item in checked}:
                error=error or "未获取选中抓包依赖的检测结果，请重新检查。"
            if group=="login_all":
                checked=tuple(item for item in checked if item.key in REQUIRED_COMMON_KEYS | CAPTURE_KEYS)
            if group=="login_all" and set(items)-{item.key for item in checked}:
                error=error or "\u4f9d\u8d56\u590d\u6d4b\u4e0d\u5b8c\u6574\uff0c\u8bf7\u91cd\u65b0\u68c0\u67e5\u3002"
            if group=="auto_capture":
                checked=tuple(item for item in checked if item.key in {"pmkid", "sftp", "signal", "iw"})
                if set(items)-{item.key for item in checked}:
                    error=error or "未能获取自动抓包依赖状态。"
            verification=tuple(item for item in checked if item.key!="converter"
                and (group!="capture" or selection is None or item.key in selection)
                and (group not in TOOL_KEYS or item.key==group)
                and (group!="auto_capture" or item.key in {"pmkid", "sftp", "signal", "iw"}))
            if action=="uninstall":
                verification=tuple(item for item in verification
                    if removal_packages.intersection(("openssh-sftp-server",) if item.key=="sftp"
                        else self.manager.FEATURE_PACKAGES.get(item.key,())))
            # Common-tool removal is verified against exact package names by the
            # manager. A different provider may legitimately keep a command usable.
            if action=="uninstall" and (group in TOOL_KEYS or group=="capture" and packages is not None):
                verification=()
            expected=DependencyState.MISSING if action=="uninstall" else DependencyState.READY
            from .openwrt.hcx_policy import installation_satisfied
            if not error and any(
                    item.state in {DependencyState.UNKNOWN, DependencyState.CHECKING} if action == "check"
                    else not installation_satisfied(item) if action == "install"
                    else item.state not in {expected, DependencyState.DISABLED}
                    for item in verification):
                error=("\u5378\u8f7d\u540e\u5de5\u5177\u4ecd\u53ef\u7528\u6216\u72b6\u6001\u65e0\u6cd5\u786e\u8ba4\uff0c\u8bf7\u67e5\u770b\u8be6\u60c5\u5e76\u91cd\u65b0\u68c0\u67e5\u3002"
                       if action=="uninstall" else "\u68c0\u6d4b\u5c1a\u672a\u901a\u8fc7\uff0c\u8bf7\u67e5\u770b\u8be6\u60c5\u5e76\u91cd\u65b0\u68c0\u67e5\u3002")
            if action in {"check", "install"} and error:
                uncertain = [item for item in verification
                             if (item.state in {DependencyState.UNKNOWN, DependencyState.CHECKING}
                                 if action == "check" else not installation_satisfied(item))]
                if uncertain and (action == "check" or error == "\u68c0\u6d4b\u5c1a\u672a\u901a\u8fc7\uff0c\u8bf7\u67e5\u770b\u8be6\u60c5\u5e76\u91cd\u65b0\u68c0\u67e5\u3002"):
                    prefix = "\u4ee5\u4e0b\u9879\u76ee\u72b6\u6001\u65e0\u6cd5\u786e\u8ba4\uff1a" if action == "check" else "\u5b89\u88c5\u540e\u68c0\u67e5\u672a\u901a\u8fc7\uff1a"
                    error = prefix + "\uff1b".join(
                        item.display_name + "\uff1a" + (item.detail or "\u8bf7\u91cd\u65b0\u68c0\u67e5") for item in uncertain)
            related = ()
            if action in {"install", "uninstall"} and group != "wpad" and self._same_connection(binding):
                from .dependency_state_sync import refresh_related
                changed = removal_packages if action == "uninstall" else {
                    package for key, enabled in features.items() if enabled
                    for package in OpenWrtDependencyManager.FEATURE_PACKAGES.get(key, ())}
                if action == "install" and group in {"all", "common", "common_all", "login_all", "auto_capture"}:
                    changed = set(changed) | {"openssh-sftp-server"}
                related = refresh_related(self.manager, changed, previous_dependencies, cancel,
                                          checked=checked, message=message, include_capture=group != "capture")
            return dict(checked=tuple(checked),related_checked=related,error=error,diagnostic_path=diagnostic_path)

        def confirmed_operation(cancel,message):
            from .openwrt.hcx_candidate import candidate_confirmation
            connected=lambda: self._same_connection(binding) and not self.owner._shutting_down
            with candidate_confirmation(lambda review:self.package_confirmation.request(review,cancel,connected)):
                return operation(cancel,message)

        try:
            self.owner._start_openwrt_worker(session,confirmed_operation,event,
                lambda result:self._complete(session,result),
                lambda summary,detail:self._complete(session,dict(checked=(),error=summary)),
                None,self._emit_dependency_message)
        except Exception as exc:
            self._complete(session,dict(checked=(),error="无法启动依赖任务："+plain_exception(exc)))
            return False
        return True

    def publish_verified(self, checked, binding, *, notify=False):
        """Publish fresh cross-entrypoint results only to the originating connection."""
        if not self._same_connection(binding):
            return False
        self._merge(checked, "all", binding)
        if notify:
            self.owner.openwrtSnapshotChanged.emit(self.owner.openwrt_backend.snapshot)
        return True

    def _merge(self,checked,group,binding):
        """只替换本组结果；换设备或断连后不发布旧结果。"""
        if not self._same_connection(binding):return
        backend=self.owner.openwrt_backend
        checked=tuple(checked)
        if group=="common":checked=tuple(item for item in checked if item.key=="sftp")
        elif group=="terminal":checked=tuple(item for item in checked if item.key=="terminal")
        elif group == "other_check":checked=tuple(item for item in checked if item.key in OTHER_KEYS)
        elif group in TOOL_KEYS:checked=tuple(item for item in checked if item.key==group)
        elif group=="common_all":checked=tuple(item for item in checked if item.key in REQUIRED_COMMON_KEYS)
        elif group=="login_all":checked=tuple(item for item in checked if item.key in REQUIRED_COMMON_KEYS | CAPTURE_KEYS)
        elif group=="auto_capture":checked=tuple(item for item in checked if item.key in {"pmkid", "sftp", "signal", "iw"})
        elif group=="capture":checked=tuple(item for item in checked if item.key not in {"sftp","terminal"} | TOOL_KEYS)
        keys={item.key for item in checked}
        merged=tuple(item for item in backend.snapshot.dependencies if item.key not in keys)+checked
        backend.snapshot=replace(backend.snapshot,dependencies=merged)
        sftp=next((item for item in checked if item.key=="sftp"),None)
        if sftp is not None:
            available=True if sftp.state==DependencyState.READY else False if sftp.state==DependencyState.MISSING else None
            backend.snapshot=replace(backend.snapshot,device=replace(backend.snapshot.device,sftp_available=available))

    def _emit_dependency_message(self,text,level):
        self.owner.dependencyMessageGenerated.emit(str(text),str(level))
        if level=="diagnostic":return
        if self.task:
            self.task=replace(self.task,message=str(text))
            self.taskChanged.emit(self.task)

    def _complete(self,session,result):
        if self.task is None or self.task.session_id!=session:return
        task=self.task
        path=result.get("diagnostic_path")
        if path:
            from pathlib import Path
            from modules.log_services import DiagnosticReference
            self._diagnostics.append(DiagnosticReference(Path(path),Path(path).parent))
        error=str(result.get("error",""))
        display_error=human_error_text(error) if error else ""
        if self._same_connection(self._binding):
            checked=result.get("checked",())
            if (task.group in {"common","terminal"} or task.group in TOOL_KEYS) and not checked:
                checked=(DependencyInfo(task.items[0],TOOL_BY_KEY[task.group].title if task.group in TOOL_KEYS else "终端会话保留" if task.group=="terminal" else "文件传输",DependencyState.UNKNOWN,detail=display_error),)
            if task.group in {"common_all","login_all","auto_capture","other_check"}:
                seen={item.key for item in checked}
                checked=tuple(checked)+tuple(DependencyInfo(key,key,DependencyState.UNKNOWN,detail=display_error)
                    for key in task.items if key not in seen)
            if task.group in TOOL_KEYS and not any(item.key==task.group for item in checked):
                checked=tuple(checked)+(DependencyInfo(task.group,TOOL_BY_KEY[task.group].title,DependencyState.UNKNOWN,detail=display_error),)
            self._merge(checked,task.group,self._binding)
            self.publish_verified(result.get("related_checked", ()), self._binding)
            support = str(result.get("wps_support", "") or "")
            if support:
                backend = self.owner.openwrt_backend
                backend.snapshot = replace(backend.snapshot, wps_system_support=support)
        else:error=error or "连接已变化，结果未应用到其他设备。"
        success=not error
        from .workflow_diagnostics import record_workflow
        record_workflow(self.owner, "dependency_request", "completed" if success else "failed",
                        stage=task.action, kind=task.group, reason=error or "verified")
        message=display_error or ("文件传输支持已卸载，SSH 登录不受影响。" if task.group=="common" and task.action=="uninstall" else "文件传输检测通过。" if task.group=="common" else "依赖清单已更新。")
        if not error and task.group == "wpad":
            message = "无线组件已升级为完整版，系统 WPS 可以用了。"
        if not error and task.group=='terminal':message='终端会话保留支持已卸载，普通终端仍可使用。' if task.action=='uninstall' else '终端会话保留支持检测通过。'
        if not error and task.group in TOOL_KEYS:
            message=TOOL_BY_KEY[task.group].title+("已卸载。" if task.action=="uninstall" else "检测通过。")
        if not error and task.action == "check" and (task.group == "other_check" or task.group in OTHER_KEYS):
            rows = tuple(item for item in result.get("checked", ()) if item.key in task.items)
            ready = sum(item.state == DependencyState.READY for item in rows)
            missing = sum(item.state == DependencyState.MISSING for item in rows)
            message = f"检查完成：已安装 {ready} 项，未安装 {missing} 项；可按需安装。"
        if not error and task.group=="auto_capture":
            message="自动抓包依赖（含核心工具、文件传输、信号管理与 iw）检测通过。"
        self._active=False
        self.task=None
        self._binding=None
        self.taskChanged.emit(None)
        self.owner.openwrtSnapshotChanged.emit(self.owner.openwrt_backend.snapshot)
        self.owner.dependencyMessageGenerated.emit(message,"success" if success else "info" if "已取消" in error else "error")
        self.owner.task_controller.finish(failed=not success and "已取消" not in error)
        self.taskFinished.emit(session,success,message)
        if task.group == "wpad":
            self.wpadUpgradeFinished.emit(success, message)

    def _sftp_install_succeeded(self,checked):
        """旧结果入口兼容：只合并文件传输状态，保留抓包开关。"""
        backend=self.owner.openwrt_backend
        sftp=next((item for item in checked if item.key=="sftp"),None)
        merged=tuple(item for item in backend.snapshot.dependencies if item.key!="sftp")
        if sftp is not None:
            merged+=(sftp,)
            backend.snapshot=replace(backend.snapshot,device=replace(backend.snapshot.device,sftp_available=sftp.state.value=="ready"))
        self._install_succeeded(merged)

    def _install_succeeded(self,checked):
        """兼容早期结果入口；新任务统一由连接绑定的完成入口处理。"""
        backend=self.owner.openwrt_backend
        backend.snapshot=replace(backend.snapshot,dependencies=tuple(checked))
        self.owner.openwrtSnapshotChanged.emit(backend.snapshot)
        self.owner.task_controller.finish()
        self._active=False
