from modules.capture_services.openwrt.capture_live_logs import with_capture_logs
from modules.capture_services.openwrt.radio_diagnostics import record_scan_selection, record_takeover_probe
from modules.capture_services.openwrt.password_verification import dictionary_paths
"""OpenWrt 远程抓包后端骨架。"""

import ipaddress
import json
import re
import shutil
import time
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from modules.capture_services.backends.base import CaptureBackend, CaptureBackendError
from modules.capture_services.openwrt.command_builder import quote_argument
from modules.capture_services.openwrt.command_runner import OpenWrtCommandRunner
from modules.capture_services.openwrt.dependency_manager import OpenWrtDependencyManager
from modules.capture_services.openwrt.device_probe import OpenWrtDeviceProbe
from modules.capture_services.openwrt.device_probe import read_iwdev_complete
from modules.capture_services.openwrt.handshake_capture import OpenWrtHandshakeCapture
from modules.capture_services.openwrt.handshake_capture import HandshakeCaptureResult, HandshakeCaptureUpdate
from modules.capture_services.openwrt.models import (
    AccessPointInfo,
    CaptureCleanupError,
    CaptureTaskType,
    OpenWrtConnectionResult,
    OpenWrtSessionSnapshot,
)
from modules.capture_services.openwrt.session_journal import SessionJournal
from modules.capture_services.openwrt.offline_package_repository import OfflinePackageRepository
from modules.capture_services.openwrt.password_verification import OpenWrtPasswordVerifier
from modules.capture_services.openwrt.password_verification import PasswordVerifyCancelled
from modules.capture_services.openwrt.password_reporting import PasswordVerificationReporter
from modules.capture_services.openwrt.pmkid_capture import OpenWrtPmkidCapture
from modules.capture_services.openwrt.radio_session import OpenWrtRadioSession
from modules.capture_services.openwrt.radio_policy import IdleRadioUnavailable, phy_supports_channel
from modules.capture_services.openwrt.radio_takeover import OpenWrtRadioTakeover
from modules.capture_services.openwrt.radio_usage import read_radio_usage, usage_for_phy
from modules.capture_services.openwrt.result_converter import finalize_result_file, safe_result_stem
from modules.capture_services.openwrt.result_converter import converted_output_dir
from modules.capture_services.openwrt.result_converter import unique_result_path
from modules.capture_services.openwrt.capture_products import cap_product_note
from modules.capture_services.openwrt.result_converter import analyze_handshake_cap, convertible_pairs
from modules.capture_services.openwrt.result_converter import CONVERTIBLE_VERDICTS as _CONVERTIBLE_VERDICTS
from modules.capture_services.openwrt.command_builder import normalize_bssid
from modules.capture_services.openwrt.hcx_filter import normalize_targets
from modules.capture_services.openwrt.wireless_diagnostics import (
    collect_tool_failure_diagnostics,
)
from modules.capture_services.openwrt.remote_process import RemoteProcessManager
from modules.capture_services.openwrt.remote_resources import CaptureResourceError, finished_cleanup_command
from modules.capture_services.openwrt.reconnect_cleanup import ReconnectCleanup
from modules.capture_services.openwrt.result_converter import CaptureResultConverter
from modules.capture_services.openwrt.ssh_client import OpenWrtSshClient
from modules.capture_services.openwrt.ssh_client import HostKeyChangedError
from modules.capture_services.openwrt.ssh_client import HostKeyConfirmationRequired
from modules.capture_services.openwrt.wifi_scanner import OpenWrtWifiScanner
from modules.capture_services.openwrt.wps_capture import OpenWrtWpsCapture
from modules.capture_services.openwrt.wps_capture import WpsTargetResult, WpsUpdate
from modules.capture_services.openwrt.workspace import CaptureWorkspace, CaptureWorkspaceFactory, CaptureWorkspaceManager
from modules.capture_services.openwrt.workspace import local_session_root


def _record_password_failure(journal, exc):
    import os
    from modules.log_services import sanitized_text
    from modules.display_privacy import Masker
    from modules.log_history import current_history
    active_history=current_history()
    masker=getattr(active_history,"masker",None) or Masker()
    raw_detail=str(exc)
    redacted_detail=sanitized_text(raw_detail,masker)
    if redacted_detail!=raw_detail:
        safe_detail=redacted_detail.replace("\n"," ").strip()[:256]
    elif isinstance(exc,OSError):
        number=exc.errno
        safe_detail=(f"OS error {number}: {os.strerror(number)}" if isinstance(number,int) else "OS error")
    else:
        safe_detail="[exception details omitted for privacy]"
    journal.record("workflow",operation="password_auth",stage="execute_or_restore",
                   status="failed",exception_type=type(exc).__name__,
                   error_message=safe_detail or "[error details omitted]")


def _channel_matches_band(channel, band):
    """判断单个信道整数归属 2.4G 或 5G 频段；信道未知时返回 False。"""

    try:
        channel = int(channel or 0)
    except (TypeError, ValueError):
        return False
    if channel <= 0:
        return False
    if band == "2.4G":
        return channel <= 14
    return channel > 14


def _parse_phy_frequency(line):
    """从 iw phy 频率行提取中心频率 MHz；无法识别时返回 None。

    标准输出形如 "* 2412 MHz [1] (30.0 dBm)"，其中 MHz 紧跟在频率数字之后。
    """

    from ..openwrt.phy_channels import parse_phy_channel
    row = parse_phy_channel(line)
    return row[0] if row is not None else None


# 多目标定向任务最多循环轮数；每轮跳过已出可跑包结论的目标。
_MAX_HANDSHAKE_ROUNDS = 3


def _maybe_drop_raw_cap(final_path, verdict, hc_path, settings):
    """Original captures are retained regardless of legacy settings."""
    return str(final_path)


def _convert_handshake_products(final_path, target, local_root, stem, verdict, settings):
    """Keep legacy result fields empty; report CAP status through the existing note."""
    _product, note = cap_product_note(final_path, enabled=bool(settings.get("generate_cap", True)))
    return "", note, "", ""



def _ordered_results(latest, order):
    """按原始目标顺序返回每目标最新一条结局；中断时未尝试的目标没有条目。"""

    return tuple(latest[bssid] for bssid in order if bssid in latest)


def _resolve_max_rounds(settings):
    """从配置读取多目标轮数上限；勾选无限返回 None（直到手动停止或全部完成）。

    数字非法时回退默认 3 轮，保证执行器永远有明确上限或明确的无限语义。
    """

    try:
        source = dict(settings or {})
    except (TypeError, ValueError):
        source = {}
    if source.get("handshake_rounds_infinite"):
        return None
    try:
        return max(1, min(int(source.get("handshake_rounds", _MAX_HANDSHAKE_ROUNDS)), 99))
    except (TypeError, ValueError):
        return _MAX_HANDSHAKE_ROUNDS


def _mask_name(settings, ssid, bssid):
    """\u8fd4\u56de\u539f\u59cb\u6807\u8bc6\uff0c\u8131\u654f\u7531\u663e\u793a\u5c42\u8d1f\u8d23\u3002"""
    return str(ssid or bssid or "")


def _mask_on(settings, which):
    """\u540e\u53f0\u4e0d\u518d\u51bb\u7ed3\u663e\u793a\u504f\u597d\uff1b\u4fdd\u7559\u8c03\u7528\u517c\u5bb9\u3002"""
    return False


def _session_diag_note(workspace):
    """非 SSH 失败也有现场文件时给出路径，保证导出能收录本次会话。

    save_ssh_failure 只收录带传输标记的异常；辅助自检、信道 Prep 等业务失败
    不带标记，现场诊断文件再多也不会被导出引用。消息里带上会话内诊断路径，
    信息窗的会话引用识别到后会自动收录（含无线诊断与 ssh-failure.json）。
    """

    try:
        local_dir = getattr(workspace, "local_dir", None)
        if not local_dir:
            return ""
        diags = sorted(Path(str(local_dir)).glob("*-wireless-diag.txt"))
    except Exception:
        return ""
    if not diags:
        return ""
    return f"；现场诊断已保存：{diags[0]}"


def _emit_target_message(message_callback, entry, mask_ssid=False, mask_bssid=False):
    """把单个目标结局转成信息窗一条播报，级别按结论确定性区分。

    不传 message_callback 时直接跳过，保持与旧调用完全兼容。
    """
    if message_callback is None:
        return
    name = str(entry.target.ssid or entry.target.bssid or "")
    result = entry.result
    if result is None:
        text = f"{name}：{entry.error or '本次未能完成。'}"
        level = "error"
    elif result.verdict in _CONVERTIBLE_VERDICTS:
        text = f"{name}：{result.verdict_detail}"
        level = "success"
    elif result.verdict == "none":
        text = f"{name}：{result.verdict_detail or '无有效结果，未保留文件。'}"
        level = "warning"
    elif result.verdict == "partial":
        text = f"{name}：{result.verdict_detail}"
        level = "warning"
    else:
        text = f"{name}：{result.verdict_detail}"
        level = "info"
    message_callback(text, level)


def _strip_useless_unknown(result):
    """unknown 且无可用完整帧则清空路径并注明自动复核结论；否则原样返回。

    自动复核已经数过包里一个可用帧都没有，再留就是堆垃圾；有零散帧的仍保留。
    """

    if result.verdict == "unknown" and not result.has_usable_frames:
        return replace(
            result, cap_path="",
            verdict_detail=result.verdict_detail + "包内无可用完整帧，未保留文件。")
    return result


class _BatchInterrupted(Exception):
    """批量任务被取消或 SSH 中断时的内部控制流，已完成部分保留。"""

    def __init__(self, note, status="cancelled", cleanup_errors=()):
        super().__init__(note)
        self.status = status
        self.cleanup_errors = tuple(cleanup_errors)


@dataclass(frozen=True)
class HandshakeTargetResult:
    """单个目标在本批次中的结局：成功时 result 有效，失败时 error 说明原因。"""

    target: AccessPointInfo
    result: HandshakeCaptureResult | None = None
    error: str = ""
    error_code: str = ""
    cleanup_errors: tuple = ()
    stop_reason: str = ""


@dataclass(frozen=True)
class HandshakeBatchResult:
    """一批次多目标定向任务的汇总。

    cancelled 仅表示取消；status 区分 completed/cancelled/disconnected/failed/
    idle_radio_unavailable。cleanup_errors 与主体结局并存，retained_results 保留前轮
    已落地文件；results 是各目标最后结局，清理失败也不能覆盖这些结果。
    planned_total 为去重后的计划目标数；零兼容旧调用方按返回条目计数。
    """

    cancelled: bool
    results: tuple
    note: str = ""
    status: str = "completed"
    cleanup_errors: tuple = ()
    retained_results: tuple = ()
    planned_total: int = 0


@dataclass(frozen=True)
class TakeoverProbeEntry:
    """只读射频普查的单个目标结论，与执行期选卡逻辑同口径。

    phy 是普查选中的无线网卡；busy 表示该 phy 仍有无线接口（执行期会走接管
    授权）；need_takeover 为真则本次任务必须先经主线程确认接管；error 非空
    表示该目标连选卡都失败，调用方应展示后中止启动，不进入抓包。
    """

    bssid: str
    ssid: str
    band: str
    channel: int = 0
    phy: str = ""
    phy_channel: int = 0
    busy: bool = False
    need_takeover: bool = False
    error: str = ""


def _emit_wps_message(message_callback, entry, mask_ssid=False, mask_bssid=False):
    """把单个目标的 Pin 结局转成信息窗播报，绝不携带 PIN 与密码内容。

    不传 message_callback 时直接跳过。成功只报结果文件路径。
    """

    if message_callback is None:
        return
    name = str(entry.ssid or entry.bssid or "")
    from modules.capture_services.openwrt.wps_result_text import result_message, record_detail
    record_detail(entry.note)
    text, level = result_message(entry)
    message_callback(f"{name}：{text}", level)


def _remember_wps_pin(outcome, message_callback=None, pin_callback=None):
    """Persist a PIN-only WPS result and hand the PIN to the main thread.

    The PIN never enters messages or snapshots; the popup payload is the only
    channel that carries it, and credential failures never abort the task.
    """

    if not (outcome.pin_ok and not outcome.psk_ok and outcome.pin):
        return outcome
    try:
        from modules.capture_services.openwrt.wps_remembered_pin import write_pin
        write_pin(outcome.bssid, outcome.pin)
        outcome = replace(outcome, pin_saved=True)
        if message_callback is not None:
            message_callback("PIN 已保存到本机凭据库，下次会优先尝试。", "info")
    except Exception as exc:
        if message_callback is not None:
            message_callback(
                f"PIN 已找到，但本机凭据库保存失败：{exc}。请先手动保存。",
                "warning")
    if pin_callback is not None:
        pin_callback({
            "ssid": outcome.ssid,
            "bssid": outcome.bssid,
            "pin": outcome.pin,
            "saved": outcome.pin_saved,
            "note": outcome.note,
        })
    return outcome


def _fail_with_site(exc, workspace):
    """把本地会话现场目录附到失败信息中；该目录失败时保留、成功时清理。"""
    try:
        site = str(workspace.local_dir)
    except Exception:
        return exc
    text = str(exc)
    if site and site not in text:
        if isinstance(exc, CaptureCleanupError):
            return CaptureCleanupError(f"{text}；本次现场保留在：{site}。", exc.cleanup_errors,
                                       primary_error=exc.primary_message)
        return RuntimeError(f"{text}；本次现场保留在：{site}。")
    return exc


# 传输层已死的典型签名：异常瞬间 is_active() 可能还没翻转，不能只看连接状态，
# 见到这些直接判连接已断开，避免英文原文捅到界面。
_LOST_SOCKET_MARKERS = (
    "socket is closed",
    "socket exception",
    "connection reset",
    "broken pipe",
    "connection aborted",
    "session not active",
    "transport is closed",
    "no existing session",
)


def _ssh_lost_error(ssh_client, exc):
    """SSH 已断开时把级联报错翻译成明确结论，附带原始错误；连接正常则原样返回。"""

    try:
        connected = ssh_client.connected
    except Exception:
        connected = True
    text = f"{type(exc).__name__}: {exc}".lower()
    if connected and not any(marker in text for marker in _LOST_SOCKET_MARKERS):
        if "channel closed" in text:
            note = "本次路由器命令通道已关闭，任务未完成；SSH 登录连接仍可用。请重试任务，若再次失败请导出日志。"
            error = (CaptureCleanupError(note, exc.cleanup_errors, primary_error=exc.primary_error)
                     if isinstance(exc, CaptureCleanupError) else RuntimeError(note))
            error.__cause__ = exc
            return error
        return exc
    note = f"OpenWrt SSH 连接已断开，任务被迫中断。请到“路由器登录”重新登录后再重试。（原错误：{exc}）。"
    return CaptureCleanupError(note, exc.cleanup_errors, primary_error=exc.primary_message) if isinstance(exc, CaptureCleanupError) else RuntimeError(note)


class OpenWrtCaptureBackend(CaptureBackend):
    """定义 OpenWrt 远程抓包执行边界并校验连接配置。

    当前架构阶段不发起 SSH，也不修改路由器。后续 SSH、设备探测、远程 PID、配置
    备份恢复和 SFTP 下载都必须封装在此后端及其同目录协作者中，页面只传普通字典。
    """

    key = "openwrt"

    def __init__(self, *, ssh_client=None):
        self._running = False
        self.snapshot = OpenWrtSessionSnapshot.initial()
        from threading import Event
        self.shutdown_event = Event()
        self.ssh_client = ssh_client if ssh_client is not None else OpenWrtSshClient()
        self.command_runner = OpenWrtCommandRunner(self.ssh_client)
        self.process_manager = RemoteProcessManager(self.command_runner)
        self.device_probe = OpenWrtDeviceProbe(self.command_runner)
        self.dependency_manager = OpenWrtDependencyManager(self.command_runner)
        self.radio_session = OpenWrtRadioSession(self.command_runner)
        self.radio_takeover = OpenWrtRadioTakeover(self.command_runner)
        self.workspace_manager = CaptureWorkspaceManager(self.ssh_client, self.command_runner)
        self.wifi_scanner = OpenWrtWifiScanner(self.command_runner, self.process_manager)
        self.pmkid_capture = OpenWrtPmkidCapture(self.command_runner, self.process_manager)
        self.handshake_capture = OpenWrtHandshakeCapture(self.command_runner, self.process_manager)
        self.wps_capture = OpenWrtWpsCapture(self.command_runner, self.process_manager)
        self.password_verifier = OpenWrtPasswordVerifier(self.command_runner)
        self.result_converter = CaptureResultConverter()
        self.offline_packages = OfflinePackageRepository()
        # 本机已结束任务的会话 ID：其接管残留不等 10 分钟，下次连接立即重放；
        # 陌生新鲜记录仍跳过（可能是同机另一实例的活会话）。重启后清空，回到保守规则。
        self._finished_sessions = set()
        self.reconnect_cleanup = ReconnectCleanup(self)
        from ..openwrt.password_recovery_store import RecoveryStore
        self.password_recovery_store = RecoveryStore()
        # 信号清单推送回调，由常驻服务装配（抓包 worker 在接管/恢复后顺手刷新
        # 信号页）。默认 None 即关闭，不影响任何抓包流程。
        self.signal_refresh_callback = None

    def _notify_signal_changed(self, cancel_event):
        """接管/恢复后推一次信号清单；返回页面是否已经接收最新快照。"""
        callback = self.signal_refresh_callback
        if callback is None:
            return True
        try:
            return callback(cancel_event) is not False
        except Exception:
            return False

    @staticmethod
    def validate_settings(settings):
        """校验 OpenWrt 地址、端口和用户。

        参数：settings 是配置管理器标准化后的 openwrt 字典。
        返回值：标准化后的 host、port、user 字典。
        副作用：无，不连接网络。主机名允许使用域名，IP 地址会额外做格式确认。
        """

        host = str(settings.get("host", "")).strip()
        user = str(settings.get("user", "")).strip()
        try:
            port = int(settings.get("port", 22))
        except (TypeError, ValueError) as exc:
            raise CaptureBackendError("SSH 端口必须是 1 到 65535 之间的数字。") from exc
        if not host:
            raise CaptureBackendError("请填写 OpenWrt 的 IP 地址或主机名。")
        if not user:
            raise CaptureBackendError("请填写 OpenWrt 的 SSH 用户名。")
        if not 1 <= port <= 65535:
            raise CaptureBackendError("SSH 端口必须是 1 到 65535 之间的数字。")
        if all(char.isdigit() or char in ".:" for char in host):
            try:
                ipaddress.ip_address(host)
            except ValueError as exc:
                raise CaptureBackendError(f"OpenWrt IP 地址格式不正确：{host}") from exc
        return {"host": host, "port": port, "user": user}

    def set_access_points(self, access_points):
        """替换共享 AP 快照；只更新内存模型，不执行扫描或远端命令。"""

        self.snapshot = replace(self.snapshot, access_points=tuple(access_points))
        return self.snapshot

    def update_radio_idle_status(self, free_map):
        """更新快照中射频的业务空闲/使用中状态。"""
        if not self.snapshot or not getattr(self.snapshot, "device", None):
            return self.snapshot
        device = self.snapshot.device
        if not getattr(device, "radios", None):
            return self.snapshot

        from modules.capture_services.openwrt.radio_usage_state import radio_usage_fields
        radios = []
        changed = False
        for r in device.radios:
            fields = radio_usage_fields(free_map[r.name]) if r.name in free_map else {}
            if any(getattr(r, key) != value for key, value in fields.items()):
                changed = True
                radios.append(replace(r, **fields))
            else:
                radios.append(r)

        if changed:
            self.snapshot = replace(self.snapshot, device=replace(device, radios=tuple(radios)))
        return self.snapshot

    def set_selected_bssids(self, bssids):
        """按 BSSID 更新 AP 选择状态，供多个动作共用同一目标集合。"""

        selected = {str(value).upper() for value in bssids}
        points = tuple(
            point.with_selected(point.bssid.upper() in selected)
            for point in self.snapshot.access_points
        )
        return self.set_access_points(points)

    def _probe_wps_system_support(self, cancel_event=None):
        """只读判断无线组件是完整版还是精简版；失败不影响登录。

        完整版 wpad 的二进制里带 WPS_REG 命令，精简版没有；这里只读文件，
        不改配置、不启动进程。真正可用性仍由运行时 wps_reg 探测决定。
        """

        command = (
            "if command -v wpad >/dev/null 2>&1; then t=$(command -v wpad); "
            "elif command -v wpa_supplicant >/dev/null 2>&1; then "
            "t=$(command -v wpa_supplicant); else echo WPS_MISSING; exit 0; fi; "
            "if grep -q 'WPS_REG' \"$t\" 2>/dev/null; then echo WPS_FULL; "
            "else echo WPS_BASIC; fi"
        )
        try:
            result = self.command_runner.run(
                "wps_system_capability", command, timeout=10, cancel_event=cancel_event)
        except Exception:
            return "unknown"
        if getattr(result, "exit_code", 1) != 0:
            return "unknown"
        text = str(getattr(result, "stdout", "") or "")
        if "WPS_FULL" in text:
            return "full"
        if "WPS_BASIC" in text:
            return "basic"
        if "WPS_MISSING" in text:
            return "missing"
        return "unknown"

    def connect(self, settings, password, expected_fingerprint="", cancel_event=None, progress_callback=None, network_repair=None):
        """建立 SSH，随后执行设备、SFTP 和依赖只读探测。

        参数：settings 是标准化 OpenWrt 配置；password 仅用于本次认证；expected_fingerprint
        是已保存或刚确认的 SHA256 指纹。返回 OpenWrtConnectionResult。
        副作用：建立连接、探测和清理残留；仅重放身份匹配的恢复记录，可能恢复无线配置。
        """

        normalized = self.validate_settings(settings)
        self.ssh_client.configure(
            normalized["host"],
            normalized["port"],
            normalized["user"],
        )
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("OpenWrt 登录已取消。")
        network_options = {'network_repair': network_repair} if network_repair is not None else {}
        try:
            key_info = self.ssh_client.connect(
                password=password,
                expected_fingerprint=expected_fingerprint,
                timeout=15,
                auth_method=settings.get("auth_method", "password"),
                private_key_path=settings.get("private_key_path", ""),
                cancel_event=cancel_event,
                **network_options,
            )
        except HostKeyConfirmationRequired as exc:
            return OpenWrtConnectionResult(
                status="fingerprint_required",
                detail="首次连接此设备，需要确认 SSH 主机指纹。",
                fingerprint=exc.fingerprint,
                key_type=exc.key_type,
            )
        except HostKeyChangedError as exc:
            return OpenWrtConnectionResult(
                status="fingerprint_changed",
                detail="已保存的 SSH 主机指纹与当前设备不一致，需要确认是否为你的设备。",
                fingerprint=exc.actual_fingerprint,
                key_type=exc.key_type,
                expected_fingerprint=exc.expected_fingerprint,
            )
        self.command_runner.radio_diagnostics.bind_connection(key_info.fingerprint)
        self.command_runner.operation_diagnostics.bind_connection(key_info.fingerprint)
        from ..openwrt.router_health_evidence import collect_connection
        collect_connection(self.command_runner, cancel_event)
        if progress_callback is not None:
            try:
                progress_callback("正在读取路由器信息...")
            except Exception:
                pass
        try:
            from ..openwrt.password_recovery_admission import prepare_login
            password_recovered, recovery_warning = prepare_login(
                self, key_info.fingerprint, cancel_event, progress_callback)
            recovery_note = recovery_warning
            if not recovery_warning:
                recovery_note, cleanup_deferred = self.reconnect_cleanup.recover_for_login(
                    key_info.fingerprint, cancel_event)
                if cleanup_deferred:
                    recovery_warning = recovery_note
                else:
                    from ..openwrt.monitor_residuals import login_monitor_cleanup
                    recovery_note += login_monitor_cleanup(self, cancel_event)
            if password_recovered:
                recovery_note += "\u4e0a\u6b21\u5bc6\u7801\u9a8c\u8bc1\u7684\u4e34\u65f6\u914d\u7f6e\u5df2\u81ea\u52a8\u6062\u590d\u5e76\u6838\u5b9e\u6e05\u7406\u3002"
            device = self.device_probe.probe(cancel_event)
            sftp=self.dependency_manager.check_sftp(cancel_event)
            sftp_available=True if sftp.state.value=="ready" else False if sftp.state.value=="missing" else None
            device = replace(device, sftp_available=sftp_available)
            dependencies = self.dependency_manager.check(
                dict(settings.get("enabled_features", {})),
                sftp_available, cancel_event, device=device)
            from modules.capture_services.openwrt.tool_catalog import TOOL_KEYS, check_tools
            from modules.capture_services.openwrt.other_tool_dependencies import OTHER_KEYS
            dependencies=tuple(sftp if item.key=="sftp" else item for item in dependencies)
            checked_keys = {item.key for item in dependencies}
            unchecked_tools = tuple(key for key in TOOL_KEYS if key not in checked_keys)
            dependencies += check_tools(self.command_runner, unchecked_tools, cancel_event)
            if not any(item.key == "terminal" for item in dependencies):
                dependencies += (self.dependency_manager.check_terminal(cancel_event),)
            dependencies = tuple(
                replace(item, detail=item.detail + "\uff1b\u5b89\u88c5\u65f6\u4f18\u5148\u68c0\u67e5\u5df2\u4e0b\u8f7d\u7684\u672c\u5730\u79bb\u7ebf\u5305\uff0c\u5e76\u6838\u5bf9\u5b9e\u9645\u4f9d\u8d56\u662f\u5426\u5339\u914d\u3002")
                if item.state.value == "missing" and item.missing_packages and item.key not in OTHER_KEYS else item
                for item in dependencies
            )
            wps_system_support = self._probe_wps_system_support(cancel_event)
            detail = "OpenWrt SSH 登录和设备探测完成."
            if recovery_note:
                detail += recovery_note
            if not recovery_warning:
                reaped_procs = self.process_manager.reap_stale_processes(
                    cancel_event, force_sids=self._finished_sessions)
                if reaped_procs > 0:
                    detail += f"另停止了{reaped_procs}个残留抓包进程。"
                residual_note = self._recycle_remote_residuals(cancel_event)
                if residual_note:
                    detail += residual_note
                recover_note = self._recover_crashed_takeovers(cancel_event)
                if recover_note:
                    detail += recover_note
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("SSH login cancelled")
            return OpenWrtConnectionResult(
                status="connected",
                detail=detail,
                fingerprint=key_info.fingerprint,
                key_type=key_info.key_type,
                device=device,
                dependencies=dependencies,
                wps_system_support=wps_system_support,
            )
        except Exception:
            self.ssh_client.close()
            raise

    _TMP_MIN_FREE_MB = 8

    def _check_remote_tmp(self, cancel_event=None):
        """读取远端 /tmp 可用 MB；读不到按未知放行，不因探测失败误杀任务。"""

        try:
            result = self.command_runner.run(
                "check_remote_tmp",
                "df -m /tmp 2>/dev/null | awk 'NR==2 {print $4}'",
                timeout=10,
                cancel_event=cancel_event,
            )
        except Exception:
            return None
        if result.cancelled or result.timed_out or result.exit_code != 0:
            return None
        try:
            return max(0, int(str(result.stdout or "").strip().split()[0]))
        except (ValueError, IndexError):
            return None

    def _ensure_remote_tmp(self, cancel_event=None, *, allow_unavailable_password_record=False, active_session_id=""):
        """保证远端 /tmp 可用空间；不足先做一次自家残留清理再复核，仍不足拒绝。

        真机证据：/tmp 写满会导致 netifd 无线配置重载生成空接口（嘴上说 up，
        实际什么都没建起来），随后所有恢复核实必败、整批 0/N。宁可在动无线
        之前就拦下，给出明确清理指引。
        """

        self.reconnect_cleanup.require_ready(allow_unavailable_password_record=allow_unavailable_password_record,
            **({"active_session_id": active_session_id} if active_session_id else {}))
        free_mb = self._check_remote_tmp(cancel_event)
        if free_mb is None or free_mb >= self._TMP_MIN_FREE_MB:
            return
        # 可能是自家残留（跑飞进程/旧会话目录）占着：复用连接期同款清理再看一次。
        # 自家刚死的会话不等 10 分钟（连跑场景），陌生会话仍保守。
        try:
            self.process_manager.reap_stale_processes(
                cancel_event, force_sids=self._finished_sessions)
        except Exception:
            pass
        try:
            self._recycle_remote_residuals(cancel_event)
        except Exception:
            pass
        free_mb = self._check_remote_tmp(cancel_event)
        if free_mb is None or free_mb >= self._TMP_MIN_FREE_MB:
            return
        raise CaptureResourceError(
            f"路由器 /tmp 仅剩约 {free_mb} MB（需要至少 {self._TMP_MIN_FREE_MB} MB），"
            "无线配置重载与抓包都要写 /tmp，硬上会失败并可能留下半残信号。"
            "请重启路由器释放空间（多半是跑飞的抓包进程在持续写盘），"
            "或断开重连触发自动清理后重试。")

    def _recycle_remote_residuals(self, cancel_event):
        """只删除明确结束且没有进程或打开文件引用的自有目录，保留未知任务。"""

        try:
            result = self.command_runner.run(
                "recycle_residual_dirs",
                finished_cleanup_command(self._finished_sessions),
                timeout=30,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            return f"远端残留清理未执行：{exc}"
        if result.cancelled or result.timed_out or result.exit_code != 0:
            return "远端残留清理未完成，下次连接重试。"
        return ""

    def note_capture_finished(self, session_id):
        self._finished_sessions.add(str(session_id))
        if len(self._finished_sessions) > 256:
            self._finished_sessions.clear()
            self._finished_sessions.add(str(session_id))

    def _is_own_finished_session(self, journal_path):
        """判断 journal 是否属于本机已结束任务；是则新鲜也不用等 10 分钟。

        新鲜记录默认跳过是给同机另一实例的活会话留余量；本机已结束的任务不
        可能还活着，立即重放才能尽快修好半残 radio。解析失败按陌生处理。
        """

        try:
            data = json.loads(journal_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        return str(data.get("session_id", "")) in self._finished_sessions

    def _recover_crashed_takeovers(self, cancel_event):
        """仅重放当前设备身份匹配的接管记录，并核对恢复结果。

        只处理 10 分钟以上的 journal（新鲜的可能是同机另一实例活会话的），
        本机已结束任务的残留除外（见 _finished_sessions，下次连接立即重放）。
        旧记录缺少身份或属于其他设备时保留且跳过；成功删除记录，失败保留并记因。
        """

        from modules.capture_services.openwrt.session_journal import SessionJournal

        try:
            journals = sorted(local_session_root().rglob("takeover-journal*.json"))
        except OSError:
            return ""
        now = time.time()
        recovered = 0
        released = 0
        problems = []
        unidentified = 0
        for path in journals:
            if (cancel_event is not None and cancel_event.is_set()) or not self.ssh_client.connected:
                problems.append("恢复核实已停止，未处理记录保留。")
                break
            try:
                journal_fresh = now - path.stat().st_mtime < 600
            except OSError:
                continue
            try:
                journal = SessionJournal.from_dict(
                    json.loads(path.read_text(encoding="utf-8", errors="replace"))
                )
            except (OSError, ValueError):
                problems.append(f"{path.name} 无法解析，已保留。")
                continue
            if journal is None or not journal.radio or (not journal.interfaces and not journal.config_token):
                continue
            if journal.cleanup_stage in ("restored", "released"):
                continue
            if not journal.device_fingerprint:
                unidentified += 1
                continue
            if journal.device_fingerprint != self.ssh_client.host_fingerprint:
                continue
            observer = getattr(self, "capture_diagnostic_callback", None)
            if journal.task_type == "auto_capture" and callable(observer):
                observer(CaptureWorkspace(journal.session_id, path.parent, PurePosixPath(journal.remote_work_dir)))
            if journal_fresh and not self._is_own_finished_session(path):
                continue
            recovery_journal = journal
            if journal.config_token and journal.backup_path:
                snapshot_name = Path(journal.backup_path).name
                if snapshot_name == journal.backup_path:
                    try:
                        snapshot_text = (path.parent / snapshot_name).read_text(
                            encoding="utf-8", errors="strict")
                        recovered_phy, recovered_ifaces = self.radio_takeover.resolve_phy(
                            journal.radio, snapshot_text)
                        recovery_journal = replace(
                            journal, phy=recovered_phy, interfaces=tuple(recovered_ifaces))
                    except (OSError, UnicodeError, RuntimeError, ValueError):
                        pass
            error = self._recover_single_takeover(recovery_journal, cancel_event, journal_path=path)
            if error is None:
                recovered += 1
                try:
                    if json.loads(path.read_text(encoding="utf-8")).get("cleanup_stage") == "released":
                        released += 1
                except (OSError, ValueError, TypeError):
                    pass
                note = "" if recovery_journal.config_token else self._audit_recovered_takeover(recovery_journal, path, cancel_event)
                if note:
                    problems.append(note)
                    continue
                try:
                    path.unlink()
                except OSError:
                    pass
            else:
                problems.append(error)
        note = ""
        if unidentified:
            note += f"{unidentified} 条旧恢复记录无法核实所属设备，已保留且未执行自动恢复。"
        if recovered - released:
            note += f"\u53e6\u6062\u590d\u4e86{recovered - released}\u4e2a\u5f02\u5e38\u4e2d\u65ad\u7684\u65e0\u7ebf\u63a5\u7ba1\u3002"
        if released:
            note += "\u90e8\u5206\u65e0\u7ebf\u4fe1\u53f7\u672a\u80fd\u6062\u590d\uff0c\u5df2\u4fdd\u7559\u5f53\u524d\u8bbe\u7f6e\uff0c\u8bf7\u5728\u4fe1\u53f7\u7ba1\u7406\u4e2d\u6309\u9700\u5f00\u542f\u3002"
        if problems:
            note += "恢复异常：" + "；".join(problems)
        return note

    def _recover_single_takeover(self, journal, cancel_event, journal_path=None):
        """恢复单个接管：wifi up 后 30 秒内核对接口名回来，返回错误或 None。"""

        if not journal.device_fingerprint or journal.device_fingerprint != self.ssh_client.host_fingerprint:
            return "恢复记录与当前设备身份未核实，未执行恢复，记录已保留。"
        if journal.config_token:
            from modules.capture_services.openwrt.radio_takeover import RadioTakeoverRecord
            try:
                record = RadioTakeoverRecord(journal.session_id, journal.radio, journal.phy,
                                             journal.interfaces, journal.config_token)
                if journal_path is not None:
                    from modules.capture_services.openwrt.capture_takeover import restore_takeover
                    workspace = CaptureWorkspace(journal.session_id, journal_path.parent, PurePosixPath(journal.remote_work_dir))
                    if journal.task_type == "auto_capture" and journal.monitor_section:
                        from modules.capture_services.openwrt.auto_capture_recovery import check_reconnect_resources
                        check_reconnect_resources(self.command_runner, journal)
                    errors = restore_takeover(self.radio_takeover, self.ssh_client, workspace, record, cancel_event)
                    return "; ".join(errors) if errors else None
                self.radio_takeover.restore(record, cancel_event)
                return None
            except Exception as exc:
                return f"{journal.radio} \u4fe1\u53f7\u914d\u7f6e\u6062\u590d\u672a\u5b8c\u6210: {exc}"
        try:
            result = self.command_runner.run(
                "recover_wifi_up",
                f"wifi up {quote_argument(journal.radio)}",
                timeout=60,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            return f"{journal.radio} 恢复命令失败：{exc}"
        if result.cancelled or result.timed_out or result.exit_code != 0:
            return f"{journal.radio} 重新启用失败，请手动执行 `wifi up {journal.radio}`。"
        deadline = time.monotonic() + 30
        while True:
            try:
                phy_interfaces, _channels, _diag = read_iwdev_complete(
                    self.command_runner, "recover_verify_ifaces", cancel_event
                )
            except Exception as exc:
                return f"{journal.radio} 已启用但接口核对失败：{exc}"
            present = set()
            for ifaces in phy_interfaces.values():
                present.update(ifaces)
            missing = [name for name in journal.interfaces if name not in present]
            if not missing:
                return None
            if time.monotonic() >= deadline:
                return (
                    f"{journal.radio} 已启用，但以下接口未回来：{', '.join(missing)}。"
                    f"请手动执行 `wifi up {journal.radio}` 并确认客户端重新上线。"
                )
            time.sleep(2)

    def _audit_recovered_takeover(self, journal, journal_path, cancel_event):
        """崩溃恢复成功后做一次只读自检并落盘取证。

        journal 无 phy 字段，由 radio 序号推导；自检失败按无差异处理，
        返回中文差异说明或空字符串，不影响恢复成功结论。
        """

        if not journal.radio:
            return ""
        from types import SimpleNamespace

        record = SimpleNamespace(
            radio=journal.radio, phy="", interfaces=journal.interfaces
        )
        try:
            note = self.radio_takeover.audit_restore(record, cancel_event)
        except Exception:
            return ""
        if not note:
            return ""
        try:
            (journal_path.parent / "takeover-restore-audit.txt").write_text(
                note + "\n", encoding="utf-8", errors="replace"
            )
        except OSError:
            pass
        return note

    def disconnect(self):
        """关闭 SFTP/SSH并返回初始页面快照，不修改路由器配置。"""

        self.ssh_client.close()
        self._running = False
        self.snapshot = OpenWrtSessionSnapshot.initial()
        return self.snapshot

    @with_capture_logs
    def scan_wifi(self, session_id, settings, cancel_event=None, progress_callback=None, message_callback=None,
                  *, recover_regular_residuals=False):
        """执行单次受控 Wi-Fi 扫描，并在 finally 精确恢复远端临时资源。

        参数：settings 是已保存的普通扫描配置。返回 WifiScanResult。
        When a confirmed single-channel radio is busy and the user agrees, the
        shared takeover flow temporarily changes wireless state and restores it.
        """

        if not self.ssh_client.connected:
            raise RuntimeError("OpenWrt 尚未连接，不能开始 Wi-Fi 扫描。")
        fingerprint = self.ssh_client.host_fingerprint
        expected_fingerprint = settings.get("management_scan_fingerprint", "")
        if expected_fingerprint and expected_fingerprint != fingerprint:
            raise RuntimeError("\u626b\u63cf\u6761\u4ef6\u6216\u767b\u5f55\u8fde\u63a5\u5df2\u53d8\u5316\uff0c\u8bf7\u91cd\u65b0\u5f00\u59cb\u626b\u63cf\u3002")
        from ..openwrt.password_recovery_admission import prepare_scan
        prepare_scan(self, fingerprint, cancel_event)
        self._ensure_remote_tmp(cancel_event, allow_unavailable_password_record=True)
        band = "5G" if settings.get("band") == "5G" else "2.4G"
        self.reconnect_cleanup.require_ready(allow_unavailable_password_record=True)
        workspace = CaptureWorkspaceFactory.create(session_id, local_session_root(), "/tmp/winbox-capture")
        self._running = True
        primary_error = None
        takeover_record = None
        try:
            if recover_regular_residuals:
                from ..openwrt.regular_capture_cleanup import prepare_regular_capture_selection
                prepare_regular_capture_selection(self, cancel_event)
            radio = self._find_scan_radio(
                band, cancel_event, idle_radio_only=bool(settings.get("idle_radio_only", False)),
                message_callback=message_callback,
            )
            from modules.capture_services.openwrt.management_link import require_management_link
            expected_phy = settings.get("management_scan_phy", "")
            expected_fingerprint = settings.get("management_scan_fingerprint", "")
            if ((expected_phy and expected_phy != radio) or
                    (expected_fingerprint and expected_fingerprint != self.ssh_client.host_fingerprint)):
                raise RuntimeError("扫描条件或登录连接已变化，请重新开始扫描。")
            require_management_link(self.command_runner, radio, cancel_event)
            from modules.capture_services.openwrt.scan_channel_policy import scan_takeover_needed
            takeover_needed = scan_takeover_needed(self.command_runner, radio, cancel_event)
            if takeover_needed:
                if not (settings.get("scan_single_channel_confirmed") is True
                        and expected_phy == radio and expected_fingerprint == self.ssh_client.host_fingerprint):
                    raise RuntimeError('\u65e0\u7ebf\u7f51\u5361\u72b6\u6001\u5df2\u53d8\u5316\uff0c\u672c\u6b21\u626b\u63cf\u9700\u8981\u91cd\u65b0\u786e\u8ba4\u63a5\u7ba1\u3002\u8bf7\u91cd\u65b0\u5f00\u59cb\u626b\u63cf\u3002')
                # Scanning may bypass an unreadable password recovery record; wireless
                # configuration changes must retain the stricter recovery admission.
                self.reconnect_cleanup.require_ready()
            self.workspace_manager.create(workspace, cancel_event)
            if takeover_needed:
                takeover_record = self._maybe_takeover(
                    workspace, session_id, radio,
                    dict(settings, allow_radio_takeover=True), cancel_event,
                    task_type="scan", message_callback=message_callback, expected_band=band)
            record = self.radio_session.create(
                session_id, radio, band, cancel_event=cancel_event,
                idle_radio_only=bool(settings.get("idle_radio_only", False)),
            )
            from ..password_scan_history import scan_with_password_history
            return scan_with_password_history(
                self.wifi_scanner.scan,
                workspace,
                record.interface,
                session_id,
                band,
                settings.get("scan_seconds", 120),
                settings.get("refresh_seconds", 10),
                self.workspace_manager,
                cancel_event=cancel_event,
                progress_callback=progress_callback,
                message_callback=message_callback,
            )
        except Exception as exc:
            primary_error = _ssh_lost_error(self.ssh_client, exc)
            raise _fail_with_site(primary_error, workspace) from exc
        finally:
            self._finish_capture_task(workspace, primary_error, takeover_record, message_callback)

    @with_capture_logs
    def capture_pmkid(
        self,
        session_id,
        settings,
        selected_bssids=(),
        cancel_event=None,
        progress_callback=None,
        message_callback=None,
    ):
        """先按实际工具能力准入，再采集 PMKID 并清理本任务临时资源。

        参数：手动过滤模式由 selected_bssids 指定目标；全局模式传空集合。返回
        PmkidCaptureResult。副作用：创建专属 monitor、运行本任务 hcxdumptool PID、同步
        原始 PCAPNG；beacon 按版本能力与当次确认执行，不发送 deauth，不修改 UCI。settings 中
        allow_radio_takeover 为真且目标频段无空闲 radio 时同样先快照再接管（跳频需要
        信道自由），确认必须由页面层在主线程提前完成。
        """

        if not self.ssh_client.connected:
            raise RuntimeError("OpenWrt 尚未连接，不能开始 PMKID 任务。")
        band = settings.get("band", "2.4G")
        selected_bssids = normalize_targets(selected_bssids)
        mode = settings.get("mode", "filter" if selected_bssids else "global")
        if mode not in {"filter", "global"} or (mode == "filter" and not selected_bssids):
            raise ValueError("PMKID 模式或目标无效，手动过滤必须选择至少一个目标。")
        if mode == "global" and selected_bssids:
            raise ValueError("PMKID 全局模式与所选目标冲突，请重新确认范围。")
        local_root = settings.get("resolved_output_dir")
        if not local_root:
            raise RuntimeError("结果目录无效，请重新选择 Windows 本地保存位置。")
        from modules.capture_services.openwrt.hcx_capabilities import validate_pmkid_mode
        validate_pmkid_mode(mode, bool(settings.get("pmkid_active_beacon", False)))
        command_options = self.pmkid_capture.prepare(
            band, settings.get("pmkid_active_beacon", False), selected_bssids, cancel_event,
            session_id=session_id,
        )
        Path(local_root).mkdir(parents=True, exist_ok=True)
        self.reconnect_cleanup.require_ready()
        workspace = CaptureWorkspaceFactory.create(session_id, local_session_root(), "/tmp/winbox-capture")
        self._running = True
        primary_error = None
        takeover_record = None
        try:
            from ..openwrt.regular_capture_cleanup import prepare_regular_capture_selection
            prepare_regular_capture_selection(self, cancel_event)
            phy = self._find_scan_radio(
                band, cancel_event, idle_radio_only=bool(settings.get("idle_radio_only", False)),
                message_callback=message_callback,
            )
            self.workspace_manager.create(workspace, cancel_event)
            takeover_record = self._maybe_takeover(
                workspace, session_id, phy, settings, cancel_event,
                message_callback=message_callback, expected_band=band,
            )
            record = self.radio_session.create(
                session_id, phy, band, cancel_event=cancel_event,
                idle_radio_only=bool(settings.get("idle_radio_only", False)),
                tool_managed=True,
            )
            if message_callback is not None:
                message_callback("正在检查 PMKID 工具启动和无线接口；检查通过后开始采集。", "info")
            result = self.pmkid_capture.capture(
                workspace,
                record.interface,
                session_id,
                int(settings.get("pmkid_duration_seconds", 0)),
                selected_bssids,
                self.workspace_manager,
                cancel_event,
                progress_callback,
                bool(settings.get("pmkid_active_beacon", False)),
                int(settings.get("pmkid_idle_timeout_seconds", 180) or 0),
                None,
                band=band, command_options=command_options,
                finalization_cancel_event=self.shutdown_event,
            )
            return self._analyze_pmkid_result(
                result, result.pcapng_path, local_root, settings,
                result_stem=self._pmkid_final_stem(band, session_id, result.filtered_bssids),
            )
        except Exception as exc:
            from modules.capture_services.capture_logging import save_ssh_failure
            save_ssh_failure(workspace.local_dir, exc, self.ssh_client.connected)
            primary_error = _ssh_lost_error(self.ssh_client, exc)
            raise _fail_with_site(primary_error, workspace) from exc
        finally:
            self._finish_capture_task(workspace, primary_error, takeover_record,
                                      message_callback=message_callback)

    def _analyze_pmkid_result(self, result, final_path, local_root, settings, *, result_stem=None):
        """先检查内容，只发布含可用组合的结果。

        result_stem 指定时从本任务临时目录发布；省略时分析调用方提供的路径。
        无效内容返回空产物路径，临时文件由会话收尾回收；无法判断时报检查失败。
        """
        try:
            analysis, pairs = analyze_handshake_cap(final_path)
        except Exception as exc:
            raise RuntimeError(f"抓包内容检查失败，未生成可用结果：{exc}") from exc
        combos = convertible_pairs(pairs)
        if result.filtered_bssids:
            allowed = set(normalize_targets(result.filtered_bssids))
            combos = {key: value for key, value in combos.items() if str(key[0]).upper() in allowed}
        if not combos:
            if analysis.status == "unknown":
                raise RuntimeError("抓包内容未能完成检查，未生成可用结果。")
            verdict = analysis.status if analysis.status in {"none", "partial"} else "none"
            return replace(result, pcapng_path="", verdict=verdict,
                           verdict_detail="本轮未抓到可用包，未保存文件。")
        if result_stem is not None:
            final_path = str(finalize_result_file(
                final_path, local_root, result_stem, ".pcapng",
            ))
        pmkid_count = sum(1 for verdict in combos.values() if verdict == "pmkid")
        hc_files = []
        _product, cap_note = cap_product_note(final_path, enabled=bool(settings.get("generate_cap", True)))
        hc_notes = [cap_note]
        completed_bssids = tuple(dict.fromkeys(str(ap).upper() for ap, _sta in combos))
        detail = f"发现 {len(combos)} 个可跑包组合（PMKID {pmkid_count} 个）。"
        verdict = "convertible"
        return replace(
            result,
            pcapng_path=final_path,
            verdict=verdict,
            verdict_detail=detail,
            convertible_count=len(combos),
            pmkid_count=pmkid_count,
            hc22000_files=tuple(hc_files),
            hc22000_note="".join(hc_notes),
            completed_bssids=completed_bssids,
        )

    def _pmkid_final_stem(self, band, session_id, filtered_bssids):
        """决定 PMKID 最终文件名词干：单目标用其信号名，否则用 band + 会话短 ID。"""

        ssid_by_bssid = {
            point.bssid.upper(): (point.ssid or "")
            for point in self.snapshot.access_points
        }
        names = {
            ssid_by_bssid.get(str(value).upper(), "")
            for value in (filtered_bssids or ())
        }
        if len(names) == 1:
            only = next(iter(names))
            if only:
                first = str((filtered_bssids or ("",))[0])
                return safe_result_stem(only, first)
        return f"pmkid-{band}-{str(session_id)[:8]}"

    @with_capture_logs
    def capture_handshake_passive(
        self,
        session_id,
        settings,
        target,
        cancel_event=None,
        progress_callback=None,
        message_callback=None,
    ):
        """对一个已扫描目标执行有限时长的被动 H 任务。

        返回 HandshakeCaptureResult。副作用：创建本任务 M 接口和目录、运行本任务 A 工具
        并同步原始 CAP；不执行 D 操作、不删除或修改任何 UCI 配置，任何退出路径都尝试
        精确清理。settings 中 allow_radio_takeover 为真且目标频段无空闲 radio 时，会先
        快照无线状态再临时关闭对应 radio（抓完自动恢复）；settings 中 active_deauth
        为真时，会按间隔对目标已发现客户端逐个发送定点去认证小包（需用户在设置页开启
        并在启动确认中授权）；两个确认都必须由页面层在主线程提前完成，本方法不创建弹窗。
        """

        if not self.ssh_client.connected:
            raise RuntimeError("OpenWrt 尚未连接，不能开始定向握手任务。")
        local_root = settings.get("resolved_output_dir")
        if not local_root:
            raise RuntimeError("结果目录无效，请重新选择 Windows 本地保存位置。")
        Path(local_root).mkdir(parents=True, exist_ok=True)
        self._ensure_remote_tmp(cancel_event)
        self.reconnect_cleanup.require_ready()
        workspace = CaptureWorkspaceFactory.create(session_id, local_session_root(), "/tmp/winbox-capture")
        self._running = True
        primary_error = None
        takeover_record = None
        try:
            from ..openwrt.regular_capture_cleanup import prepare_regular_capture_selection
            prepare_regular_capture_selection(self, cancel_event)
            phy = self._find_scan_radio(
                target.band, cancel_event, target.channel,
                bool(settings.get("idle_radio_only", False)), message_callback,
            )
            self.workspace_manager.create(workspace, cancel_event)
            takeover_record = self._maybe_takeover(
                workspace, session_id, phy, settings, cancel_event,
                target_channel=target.channel,
                expected_band=target.band,
                message_callback=message_callback,
            )
            record = self.radio_session.create(
                session_id,
                phy,
                target.band,
                cancel_event=cancel_event,
                idle_radio_only=bool(settings.get("idle_radio_only", False)),
            )
            result = self.handshake_capture.capture_passive(
                workspace,
                record.interface,
                session_id,
                target,
                settings.get("idle_timeout_seconds", 120) or 120,
                self.workspace_manager,
                cancel_event,
                progress_callback,
                bool(settings.get("active_deauth", False)),
                "",
                lambda: self.radio_session.heal_link(cancel_event),
                deauth_batches=settings.get("deauth_batches", 10),
                no_client_observation_seconds=settings.get("no_client_observation_seconds", 10),
            )
            if result.verdict in ("none", "partial", "unknown"):
                # 包里没有 EAPOL，或有 EAPOL 但凑不出可跑包组合，密码学上无价值，
                # 不落盘；会话临时目录在成功清理时一并消失。
                return replace(result, cap_path="")
            result = _strip_useless_unknown(result)
            if result.verdict == "unknown" and not result.cap_path:
                return result
            stem = safe_result_stem(target.ssid, target.bssid)
            final_path = finalize_result_file(
                result.cap_path,
                local_root,
                stem,
                ".cap",
            )
            hc_path, hc_note, hcx_path, hcx_note = _convert_handshake_products(
                final_path, target, local_root, stem, result.verdict, settings
            )
            # 原始包删除看“有没有转换产物剩下”，22000 与 HCCAPX 任一成功即可。
            kept_cap = _maybe_drop_raw_cap(
                final_path, result.verdict, hc_path or hcx_path, settings
            )
            return replace(
                result,
                cap_path=kept_cap,
                hc22000_path=hc_path,
                hc22000_note=hc_note,
                hccapx_path=hcx_path,
                hccapx_note=hcx_note,
            )
        except Exception as exc:
            primary_error = _ssh_lost_error(self.ssh_client, exc)
            raise _fail_with_site(primary_error, workspace) from exc
        finally:
            self._finish_capture_task(workspace, primary_error, takeover_record)

    def verify_passwords(
        self,
        session_id,
        settings,
        targets,
        cancel_event=None,
        progress_callback=None,
        message_callback=None,
        pause_control=None,
    ):
        """对多个已扫描目标逐个在线试密码，返回 (结局元组, 恢复异常说明)。

        高风险任务：临时 STA 会改动路由器 wireless/network/firewall，验证器先唯一
        备份、finally 手术恢复；本方法不做 radio 接管（STA 需在业务 radio 上关联），
        确认必须由页面层在主线程提前完成。字典为空直接抛错，已试部分保留计数。
        """

        targets = tuple(targets or ())
        if not targets:
            raise ValueError("在线密码验证至少需要一个已扫描目标。")
        if not self.ssh_client.connected:
            raise RuntimeError("OpenWrt 尚未连接，不能开始在线密码验证。")
        local_root = settings.get("resolved_output_dir")
        if not local_root:
            raise RuntimeError("结果目录无效，请重新选择 Windows 本地保存位置。")
        dictionary = dictionary_paths(settings)
        if not dictionary or any(not Path(path).is_file() for path in dictionary):
            raise RuntimeError("密码字典不存在，请先在抓包设置中选择字典文件。")
        Path(local_root).mkdir(parents=True, exist_ok=True)
        self.reconnect_cleanup.require_ready()
        workspace = CaptureWorkspaceFactory.create(session_id, local_session_root(), "/tmp/winbox-capture")
        self._running = True
        primary_error = None
        restore_errors = ""
        reporter = PasswordVerificationReporter(targets, settings, message_callback, progress_callback)
        candidates = ()
        try:
            self.workspace_manager.create(workspace, cancel_event)
            try:
                from modules.capture_services.openwrt.password_rounds import load_rounds,verify_with_history
                rounds, skipped = load_rounds(dictionary, cancel_event)
                candidates = tuple(candidate for group in rounds for candidate in group.candidates)
            except InterruptedError as exc:
                raise PasswordVerifyCancelled("在线密码验证已取消。") from exc
            if not candidates:
                raise RuntimeError("字典中没有可用候选（需要 8-63 字节口令或 64 位十六进制密钥）。")
            if message_callback is not None:
                skip_note = f"，跳过 {skipped} 行" if skipped else ""
                message_callback(
                    f"字典载入 {len(candidates)} 个候选{skip_note}，开始逐个试连。",
                    "info",
                )
            from ..openwrt.password_recovery import PasswordRecoveryJournal
            self.password_verifier.recovery_journal = PasswordRecoveryJournal(
                self.password_recovery_store, session_id, self.ssh_client.host_fingerprint)
            results = verify_with_history(
                self.password_verifier,
                targets,
                candidates,
                session_id,
                Path(local_root),
                cancel_event,
                reporter.progress,
                reporter.target_event,
                pause_control=pause_control,
                rounds=rounds,
                dictionary_first=bool(settings.get("password_dictionary_rounds", False)),
                round_callback=reporter.dictionary_round,
            )
            restore_errors = self.password_verifier.last_restore_errors
            if cancel_event is not None and cancel_event.is_set():
                raise PasswordVerifyCancelled("在线密码验证已取消。")
            if restore_errors:
                restore_errors = "\u914d\u7f6e\u6062\u590d\u672a\u786e\u8ba4\uff0c\u6062\u590d\u8bb0\u5f55\u5df2\u4fdd\u7559\uff1b\u91cd\u65b0\u767b\u5f55\u540c\u4e00\u8def\u7531\u5668\u540e\u5c06\u81ea\u52a8\u6062\u590d\u5e76\u6838\u5b9e\u3002"
        except Exception as exc:
            reporter.interrupted(isinstance(exc, PasswordVerifyCancelled))
            primary_error = _ssh_lost_error(self.ssh_client, exc)
            from modules.capture_services.openwrt.password_control import ControlRequestTimeout
            from modules.capture_services.openwrt.password_verification import (
                PasswordVerifyPreparationError,
            )
            # 验证期间的异常可能回显含 key 的命令，禁止转发到 worker 消息/诊断。
            if candidates:
                if isinstance(exc, PasswordVerifyCancelled):
                    primary_error = RuntimeError("在线密码验证已取消。")
                    if self.password_verifier.last_restore_errors:
                        primary_error = RuntimeError(
                            "在线密码验证已取消；路由器配置恢复未完成，请重新连接并检查无线配置和网络状态。"
                        )
                elif isinstance(exc, ControlRequestTimeout):
                    primary_error = RuntimeError(f"路由器无线认证控制请求超时（{exc.operation}），已停止验证并尝试恢复配置；当前候选未被记为错误密码。" + ("配置恢复未确认，请重新连接后检查。" if self.password_verifier.last_restore_errors else ""))
                elif isinstance(exc, PasswordVerifyPreparationError):
                    # 准备阶段的说明由程序自己写，只含频段和配置段名，可以直接展示。
                    primary_error = RuntimeError(str(exc))
                elif primary_error is not exc:
                    primary_error = RuntimeError("OpenWrt SSH 连接已断开，请重新登录后检查配置恢复情况。")
                else:
                    _record_password_failure(self.command_runner.operation_diagnostics,exc)
                    primary_error = RuntimeError(
                        "在线密码验证执行或恢复出错，请检查路由器连接、无线配置和结果目录权限。"
                    )
            raise _fail_with_site(primary_error, workspace) from exc
        finally:
            # V 结尾的网络重启本来就可能闪断 SSH：主体成功时远端临时目录清不掉
            # 只记入恢复备注，不推翻“已找到密码”的成功结论；主体失败仍按原链路抛错。
            if pause_control is not None:
                pause_control.finish()
            try:
                self._finish_capture_task(workspace, primary_error)
            except RuntimeError as cleanup_exc:
                if primary_error is None:
                    restore_errors = "；".join(
                        filter(None, [restore_errors, "远端临时目录未清理，请重新连接并检查配置恢复情况。"])
                    )
                else:
                    raise RuntimeError(
                        f"{primary_error}；清理临时资源失败，请重新连接并检查配置恢复情况。"
                    ) from cleanup_exc
        return results, restore_errors

    def run_wps(
        self,
        session_id,
        settings,
        targets,
        mode,
        cancel_event=None,
        progress_callback=None,
        message_callback=None,
        pin_callback=None,
    ):
        """对多个已扫描目标逐个跑 Pin，返回结局元组。

        参数 mode 是 normal/second/offline/combo。每个目标独立建 monitor（占用则
        按确认走接管）、跑完精确恢复；单个目标失败记因继续下一个，只有取消或 SSH
        中断才整体中断（已完成部分保留）。确认必须由页面层在主线程提前完成。
        """

        from modules.capture_services.openwrt.wps_options import prepare_wps_options
        settings = dict(settings, wps_defaults=prepare_wps_options(settings.get("wps_defaults"), mode=mode))
        targets = tuple(targets or ())
        if not targets:
            raise ValueError("WPS 任务至少需要一个已扫描目标。")
        if mode not in ("normal", "second", "offline", "combo"):
            raise ValueError(f"不支持的 Pin 模式：{mode}。")
        if not self.ssh_client.connected:
            raise RuntimeError("OpenWrt 尚未连接，不能开始 WPS 任务。")
        local_root = settings.get("resolved_output_dir")
        if not local_root:
            raise RuntimeError("结果目录无效，请重新选择 Windows 本地保存位置。")
        Path(local_root).mkdir(parents=True, exist_ok=True)
        self.reconnect_cleanup.require_ready()
        workspace = CaptureWorkspaceFactory.create(session_id, local_session_root(), "/tmp/winbox-capture")
        self._running = True
        primary_error = None
        options = dict(settings.get("wps_defaults", {}) or {})
        results = []

        def report_target(target, index, phase):
            if progress_callback is not None:
                progress_callback(WpsUpdate(
                    elapsed=0, total=0, target_label=_mask_name(settings, target.ssid, target.bssid),
                    target_index=index, target_total=len(targets), phase=phase,
                    target_bssid=target.bssid,
                ))

        try:
            if mode == "normal" and message_callback is not None:
                seconds = max(0, min(int(options.get("attack_seconds", 0) or 0), 3600))
                rounds = max(1, min(int(options.get("attack_rounds", 1) or 1), 20))
                if seconds == 0:
                    message_callback("\u5e38\u89c4 Pin \u4e0d\u9650\u5236\u603b\u65f6\u957f\uff1b\u6210\u529f\u3001\u5de5\u5177\u7ed3\u675f\u6216\u624b\u52a8\u505c\u6b62\u65f6\u7ed3\u675f\u3002", "info")
                else:
                    message_callback(f"\u5e38\u89c4 Pin \u6bcf\u4e2a\u76ee\u6807\u7684\u8fd0\u884c\u4e0a\u9650\u4e3a {seconds} \u79d2 \u00d7 {rounds} \u8f6e\uff1b\u5230\u65f6\u7531\u8f6f\u4ef6\u505c\u6b62\uff0c\u4e0d\u8868\u793a\u5df2\u8bd5\u5b8c\u5168\u90e8 PIN\u3002", "info")
            self.workspace_manager.create(workspace, cancel_event)
            for index, target in enumerate(targets):
                if cancel_event is not None and cancel_event.is_set():
                    raise _BatchInterrupted("任务已取消。")
                if not self.ssh_client.connected:
                    raise _BatchInterrupted(
                        "OpenWrt SSH 连接已断开，任务被迫中断。"
                    )
                label = _mask_name(settings, target.ssid, target.bssid)
                if message_callback is not None:
                    message_callback(
                        f"正在 Pin 第 {index + 1}/{len(targets)} 个：{label}。",
                        "info",
                    )
                from modules.capture_services.openwrt.wps_diagnostics import WpsDiagnosticTrace
                trace = WpsDiagnosticTrace(session_id, index, len(targets), target, mode, options)
                skipped = self.wps_capture.skipped_result(target, mode, options)
                if skipped is not None:
                    trace.skipped(target)
                    trace.finish(skipped)
                    results.append(skipped)
                    _emit_wps_message(message_callback, skipped, mask_ssid=_mask_on(settings,"ssid"), mask_bssid=_mask_on(settings,"bssid"))
                    continue
                report_target(target, index, "准备")
                takeover_record = None
                errors = []
                preparation_stage = "radio_selection"
                try:
                    trace.event("preparation_stage", stage=preparation_stage)
                    phy = self._find_scan_radio(
                        target.band, cancel_event, idle_radio_only=bool(settings.get("idle_radio_only", False)),
                        message_callback=message_callback,
                    )
                    preparation_stage = "takeover"
                    trace.event("preparation_stage", stage=preparation_stage)
                    takeover_record = self._maybe_takeover(
                        workspace, session_id, phy, settings, cancel_event,
                        f"w{index}", task_type="wps",
                        expected_band=target.band,
                        message_callback=message_callback,
                    )
                    preparation_stage = "monitor_creation"
                    trace.event("preparation_stage", stage=preparation_stage)
                    record = self.radio_session.create(
                        session_id, phy, target.band, cancel_event=cancel_event,
                        idle_radio_only=bool(settings.get("idle_radio_only", False)),
                    )
                    from modules.capture_services.openwrt.wps_source import ensure_wps_source
                    preparation_stage = "source_verification"
                    trace.event("preparation_stage", stage=preparation_stage)
                    target_options = options
                    if options.get("rotate_mac_each_pin"):
                        from modules.capture_services.openwrt.wps_options import random_source_mac
                        target_options = dict(options, spoof_mac=random_source_mac())
                    try:
                        from modules.capture_services.openwrt.wps_remembered_pin import read_pin
                        remembered_pin = read_pin(target.bssid)
                    except Exception as exc:
                        remembered_pin = ""
                        if message_callback is not None:
                            message_callback(
                                f"读取本机记住的 PIN 失败：{exc}；本次仍会正常尝试。", "warning")
                    if remembered_pin:
                        target_options = dict(target_options, remembered_pin=remembered_pin)
                        if message_callback is not None:
                            message_callback("已读取本机记住的 PIN，将优先验证。", "info")
                    source_verified = ensure_wps_source(self.command_runner, record, target_options, cancel_event)
                    if message_callback is not None and source_verified:
                        message_callback("Pin \u4f2a\u88c5 MAC \u5df2\u8bbe\u7f6e\u5230\u4e34\u65f6\u63a5\u53e3\u5e76\u8bfb\u56de\u6838\u5b9e\u3002", "info")
                    from modules.capture_services.openwrt.wps_radio import ensure_wps_channel
                    preparation_stage = "channel_verification"
                    trace.event("preparation_stage", stage=preparation_stage)
                    ensure_wps_channel(self.command_runner, record, target, cancel_event)
                    if message_callback is not None:
                        message_callback(f"Pin 监听接口已核实在目标信道 {target.channel}。", "info")
                except Exception as exc:
                    trace.event("preparation_failed", stage=preparation_stage)
                    trace.finish(error=exc, cancelled=bool(cancel_event is not None and cancel_event.is_set()))
                    # 接管完成后 M 接口准备失败也必须恢复 radio，不能让后续手动
                    # 启停看到“配置已启用、运行接口未回来”的半恢复状态。
                    errors.extend(self._restore_task_wireless(workspace, takeover_record, message_callback))
                    trace.event("wireless_cleanup", confirmed=not bool(errors))
                    if cancel_event is not None and cancel_event.is_set():
                        detail = "；".join(errors)
                        if detail:
                            raise _BatchInterrupted(f"任务已取消；清理异常：{detail}") from exc
                        raise _BatchInterrupted("任务已取消。") from exc
                    if not self.ssh_client.connected:
                        detail = "；".join(errors)
                        suffix = f"；清理异常：{detail}" if detail else ""
                        raise _BatchInterrupted(
                            f"OpenWrt SSH 连接已断开，任务被迫中断（原错误：{exc}）。{suffix}"
                        ) from exc
                    results.append(WpsTargetResult(
                        bssid=str(target.bssid or ""), ssid=str(target.ssid or ""),
                        mode=mode,
                        note="；".join(
                            filter(None, [f"准备 monitor 失败：{exc}"] + errors)
                        ),
                    ))
                    _emit_wps_message(message_callback, results[-1], mask_ssid=_mask_on(settings,"ssid"), mask_bssid=_mask_on(settings,"bssid"))
                    report_target(target, index, "结束")
                    continue
                try:
                    source_rotation = None
                    if options.get("rotate_mac_each_pin"):
                        from modules.capture_services.openwrt.wps_rotation import WpsSourceRotation
                        source_rotation = WpsSourceRotation(self.command_runner, record, target, target_options["spoof_mac"])
                    trace.event("interface_verified", channel=int(target.channel), source_verified=bool(source_verified))
                    outcome = self.wps_capture.run_targets(
                        workspace,
                        record.interface,
                        session_id,
                        (target,),
                        mode,
                        target_options,
                        Path(local_root),
                        self.workspace_manager,
                        cancel_event,
                        (lambda update: progress_callback(replace(update, target_index=index, target_total=len(targets), target_label=label, target_bssid=target.bssid))) if progress_callback is not None else None,
                        diagnostic_index=index, diagnostic_total=len(targets), diagnostic_trace=trace,
                        source_rotation=source_rotation,
                    )[0]
                except Exception as exc:
                    if cancel_event is not None and cancel_event.is_set():
                        raise _BatchInterrupted(str(exc)) from exc
                    if not self.ssh_client.connected:
                        raise _BatchInterrupted(
                            f"OpenWrt SSH 连接已断开，任务被迫中断（原错误：{exc}）。"
                        ) from exc
                    outcome = WpsTargetResult(
                        bssid=str(target.bssid or ""), ssid=str(target.ssid or ""),
                        mode=mode, note=str(exc),
                    )
                finally:
                    errors.extend(self._restore_task_wireless(workspace, takeover_record, message_callback))
                    trace.event("wireless_cleanup", confirmed=not bool(errors))
                if errors:
                    outcome = replace(
                        outcome,
                        note="；".join(filter(None, [outcome.note] + errors)),
                    )
                outcome = _remember_wps_pin(outcome, message_callback, pin_callback)
                results.append(outcome)
                _emit_wps_message(message_callback, outcome, mask_ssid=_mask_on(settings, "ssid"),
                      mask_bssid=_mask_on(settings, "bssid"))
                report_target(target, index, "结束")
            return tuple(results)
        except Exception as exc:
            primary_error = _ssh_lost_error(self.ssh_client, exc)
            raise _fail_with_site(primary_error, workspace) from exc
        finally:
            self._finish_capture_task(workspace, primary_error, None, message_callback)

    @with_capture_logs
    def capture_handshakes_passive(
        self,
        session_id,
        settings,
        targets,
        cancel_event=None,
        progress_callback=None,
        message_callback=None,
        *,
        target_callback=None,
        stop_on_idle_unavailable=False,
        group_same_channel=False,
        recover_regular_residuals=False,
    ):
        """对多个已扫描目标逐个执行定向任务，最多循环指定轮数。

        每轮跳过已出可跑包结论的目标；普通目标失败继续，取消/断连/恢复失败整体中断。
        自动调用方通过 stop_on_idle_unavailable 要求空闲拒绝停整轮；手动默认继续。
        target_callback 在目标落盘后、下一目标与最终清理前回传结构化结果。
        同频段连续目标复用已核实的临时接口和接管；切换频段或任务结束时恢复，
        远端目录最后统一清理；任一确认都必须由页面层在主线程提前完成，本方法不创建弹窗。
        message_callback(text, level) 是线程安全的过程播报，目标开始与结束时逐条通知。
        """

        unique = {}
        for target in targets or ():
            key = normalize_bssid(target.bssid)
            normalized = replace(target, bssid=key)
            if key in unique and unique[key] != normalized:
                raise ValueError("目标存在重复且冲突的记录，请重新扫描后确认。")
            unique[key] = normalized
        targets = tuple(unique.values())
        from modules.capture_services.openwrt.channel_capture import group_channel_targets
        if group_same_channel:
            group_channel_targets(targets)
        if not targets:
            raise ValueError("多目标定向任务至少需要一个已扫描目标。")
        if not self.ssh_client.connected:
            raise RuntimeError("OpenWrt 尚未连接，不能开始定向握手任务。")
        local_root = settings.get("resolved_output_dir")
        if not local_root:
            raise RuntimeError("结果目录无效，请重新选择 Windows 本地保存位置。")
        Path(local_root).mkdir(parents=True, exist_ok=True)
        self._ensure_remote_tmp(cancel_event)
        self.reconnect_cleanup.require_ready()
        if recover_regular_residuals:
            from ..openwrt.regular_capture_cleanup import prepare_regular_capture_selection
            prepare_regular_capture_selection(self, cancel_event)
        workspace = CaptureWorkspaceFactory.create(session_id, local_session_root(), "/tmp/winbox-capture")
        self._running = True
        primary_error = None
        latest = {}
        tune_failures = {}
        retained = []
        cleanup_errors = []
        status = "completed"
        note = ""
        order = [target.bssid for target in targets]
        from modules.capture_services.handshake_processing import DeferredHandshake, HandshakeProcessingQueue
        from modules.capture_services.openwrt.capture_capacity import bounded_groups, read_target_capacity
        processing = HandshakeProcessingQueue()
        from modules.capture_services.openwrt.handshake_batch_radio import HandshakeBatchRadio
        batch_radio = HandshakeBatchRadio(self, workspace)

        from threading import Lock
        publication_lock = Lock()
        from weakref import WeakValueDictionary
        published = WeakValueDictionary()

        def publish(entry):
            with publication_lock:
                if id(entry) not in published:
                    if target_callback is not None:
                        target_callback(entry)
                    _emit_target_message(message_callback, entry, mask_ssid=_mask_on(settings, "ssid"),
                         mask_bssid=_mask_on(settings, "bssid"))
                    published[id(entry)] = entry

        def publish_ready(entries):
            for entry, _retry in entries:
                publish(entry)

        def consume(group, entries, terminal=False):
            nonlocal primary_error
            group_interruption = None
            for target, (entry, retry) in zip(group, entries):
                previous = latest.get(target.bssid)
                if entry.result is not None:
                    tune_failures.pop(target.bssid, None)
                if entry.result is not None and entry.result.verdict in _CONVERTIBLE_VERDICTS:
                    retry = False
                elif entry.error_code == "channel_tune_failed":
                    tune_failures[target.bssid] = tune_failures.get(target.bssid, 0) + 1
                    retry = (tune_failures[target.bssid] < 3
                        and (max_rounds is None or round_no < max_rounds))
                    suffix = (f"\uff1b\u4fe1\u9053\u5207\u6362\u5931\u8d25 {tune_failures[target.bssid]}/3 "
                              + ("\uff0c\u672c\u8f6e\u5148\u7ee7\u7eed\u5176\u4ed6\u76ee\u6807\uff0c\u4e0b\u4e00\u8f6e\u518d\u8bd5" if retry else "\uff0c\u672c\u76ee\u6807\u505c\u6b62\u91cd\u8bd5\uff0c\u7ee7\u7eed\u5176\u4ed6\u76ee\u6807"))
                    entry = replace(entry, error=entry.error + suffix)
                elif entry.error_code == "deauth_timeout":
                    retry = True
                elif entry.error or entry.error_code or entry.result is None:
                    retry = False
                elif entry.result.verdict == "unknown" and max_rounds is None:
                    entry = replace(entry, stop_reason="unknown", result=replace(
                        entry.result, verdict_detail="包文件无法完成检查，本目标已停止。"
                        + ("原始记录已保留。" if entry.result.cap_path else "未保留文件。")))
                    retry = False
                if previous and previous.result and any((
                    previous.result.cap_path, previous.result.hc22000_path, previous.result.hccapx_path,
                )):
                    retained.append(previous)
                latest[target.bssid] = entry
                if entry.error or entry.error_code:
                    primary_error = RuntimeError(entry.error or entry.error_code)
                cleanup_errors.extend(entry.cleanup_errors)
                publish(entry)
                if entry.cleanup_errors:
                    group_interruption = _BatchInterrupted("目标清理失败，已停止后续目标。", "failed")
                if stop_on_idle_unavailable and entry.error_code == "idle_radio_unavailable":
                    group_interruption = _BatchInterrupted(entry.error, "idle_radio_unavailable")
                if cancel_event is not None and cancel_event.is_set():
                    group_interruption = _BatchInterrupted("任务已取消。")
                if group_interruption is not None and len(group) == 1 and not terminal:
                    raise group_interruption
                if retry:
                    pending.append(target)
            if group_interruption is not None and not terminal:
                raise group_interruption

        try:
            self.workspace_manager.create(workspace, cancel_event)
            pending = list(targets)
            total = len(pending)
            max_rounds = _resolve_max_rounds(settings)
            round_no = 0
            while True:
                round_no += 1
                if max_rounds is not None and round_no > max_rounds:
                    break
                if not pending:
                    break
                if message_callback is not None:
                    message_callback(
                        f"进入第 {round_no} 轮，还有 {len(pending)} 个目标未出可跑包结果。",
                        "info",
                    )
                current = list(pending)
                pending = []
                groups = group_channel_targets(current) if group_same_channel else tuple((t,) for t in current)
                index = 0
                for group in bounded_groups(groups, lambda: read_target_capacity(self.command_runner, cancel_event)):
                    ready = processing.pop(wait=processing.full, cancel_event=cancel_event)
                    while ready is not None:
                        consume(*ready)
                        ready = processing.pop()
                    if cancel_event is not None and cancel_event.is_set():
                        raise _BatchInterrupted("任务已取消。")
                    if not self.ssh_client.connected:
                        raise _BatchInterrupted("OpenWrt SSH 连接已断开。", "disconnected")
                    if message_callback is not None:
                        labels = '、'.join(_mask_name(settings, t.ssid, t.bssid) for t in group)
                        message_callback(f"第 {round_no} 轮：{group[0].band} 信道 {group[0].channel}，同时采集 {len(group)} 个目标：{labels}", "info")
                    args = (workspace, session_id, settings, local_root, group[0], index,
                            total, round_no, cancel_event, progress_callback, message_callback)
                    captured = self._capture_single_handshake(
                        *args, group_targets=group if len(group) > 1 else (), defer_processing=True,
                        batch_radio=batch_radio, observe_clients=group_same_channel)
                    index += len(group)
                    if isinstance(captured, DeferredHandshake):
                        processing.submit(group, captured, on_ready=publish_ready)
                    else:
                        consume(group, captured if len(group) > 1 else (captured,))
                # Retry and no-progress decisions use finalized results from this round.
                ready = processing.pop(wait=True, cancel_event=cancel_event)
                while ready is not None:
                    consume(*ready)
                    ready = processing.pop(wait=True, cancel_event=cancel_event)
                if cancel_event is not None and cancel_event.is_set():
                    raise _BatchInterrupted("任务已取消。")
            if not any(item.error or item.error_code for item in latest.values()):
                primary_error = None
        except _BatchInterrupted as exc:
            status, note = exc.status, str(exc)
            cleanup_errors.extend(exc.cleanup_errors)
            primary_error = exc
        except Exception as exc:
            primary_error = _ssh_lost_error(self.ssh_client, exc)
            status = "cancelled" if cancel_event is not None and cancel_event.is_set() else "failed"
            note = str(_fail_with_site(primary_error, workspace))
        finally:
            # Stop/restore radio ownership before waiting for local-only downloaded jobs.
            if batch_radio.record is not None or batch_radio.takeover is not None:
                try:
                    if progress_callback is not None:
                        progress_callback(HandshakeCaptureUpdate(0, 0, stage="restoring"))
                except Exception:
                    pass
                try:
                    cleanup_errors.extend(batch_radio.release(message_callback))
                except Exception as exc:
                    cleanup_errors.extend(getattr(exc, "cleanup_errors", (str(exc),)))
            if processing.pending:
                try:
                    if progress_callback is not None:
                        progress_callback(HandshakeCaptureUpdate(0, 0, stage="saving_existing"))
                except Exception:
                    pass
            # Drain downloaded jobs even after cancellation/failure, before workspace cleanup.
            try:
                ready = processing.pop(wait=True)
                while ready is not None:
                    consume(*ready, terminal=True)
                    ready = processing.pop(wait=True)
            except Exception as exc:
                status = "failed"
                note = str(exc)
            finally:
                processing.close()
            try:
                if progress_callback is not None:
                    progress_callback(HandshakeCaptureUpdate(0, 0, stage="cleaning"))
            except Exception as exc:
                status = "failed"
                note = "；".join(filter(None, (note, f"发布清理进度失败：{exc}")))
            finally:
                try:
                    self._finish_capture_task(workspace, primary_error, batch_radio.takeover, message_callback)
                except Exception as exc:
                    cleanup_errors.extend(getattr(exc, "cleanup_errors", (str(exc),)))
        cancelled = cancel_event is not None and cancel_event.is_set()
        if cancelled:
            status = "cancelled"
            note = "任务已取消。" + note if "已取消" not in note else note
        elif cleanup_errors and status == "completed":
            status = "failed"
        if primary_error is not None and not note:
            note = str(_fail_with_site(primary_error, workspace))
        return HandshakeBatchResult(
            cancelled or status == "cancelled", _ordered_results(latest, order), note,
            status, tuple(dict.fromkeys(cleanup_errors)), tuple(retained), len(targets),
        )

    def _capture_single_handshake(
        self,
        workspace,
        session_id,
        settings,
        local_root,
        target,
        index,
        total,
        round_no,
        cancel_event,
        progress_callback,
        message_callback=None,
        *, group_targets=(), defer_processing=False, batch_radio=None, observe_clients=False,
    ):
        """执行批次中的单个目标，返回 (HandshakeTargetResult, 是否值得再试)。

        取消与 SSH 中断直接抛出，由批量循环转为部分返回；其他异常记入该目标后
        继续下一个目标。恢复错误结构化返回，由外层停止批次；已落地产物仍保留。
        """

        group = tuple(group_targets) or (target,)
        def failed_entries(entry, retry):
            return tuple((replace(entry, target=t), retry) for t in group) if group_targets else (entry, retry)
        label = '、'.join(_mask_name(settings, t.ssid, t.bssid) for t in group)
        takeover_record = None
        try:
            active_session_id = (workspace.session_id if batch_radio is not None
                and batch_radio.workspace is workspace and batch_radio.record is not None else "")
            self._ensure_remote_tmp(cancel_event,
                **({"active_session_id": active_session_id} if active_session_id else {}))
            if batch_radio is not None:
                record = batch_radio.acquire(session_id, settings, target, round_no,
                                             index, cancel_event, message_callback)
                takeover_record = batch_radio.takeover
            else:
                phy = self._find_scan_radio(
                    target.band, cancel_event, target.channel,
                    bool(settings.get("idle_radio_only", False)), message_callback,
                )
                takeover_record = self._maybe_takeover(
                    workspace,
                    session_id,
                    phy,
                    settings,
                    cancel_event,
                    f"r{round_no}t{index}",
                    target_channel=target.channel,
                    expected_band=target.band,
                    message_callback=message_callback,
                )
                record = self.radio_session.create(
                    session_id,
                    phy,
                    target.band,
                    cancel_event=cancel_event,
                    idle_radio_only=bool(settings.get("idle_radio_only", False)),
                )
        except Exception as exc:
            # 接管成功后，创建 M 接口仍可能因驱动、取消或连接中断失败。此前此分支
            # 直接返回，漏掉 radio 恢复，导致 UCI 显示“已启用”但运行接口未回来。
            # 准备阶段也必须按正常收尾顺序精确恢复本任务动过的对象。
            from modules.capture_services.capture_logging import save_ssh_failure
            local_dir = getattr(workspace, "local_dir", None)
            diagnostic = (
                save_ssh_failure(local_dir, exc, self.ssh_client.connected)
                if local_dir is not None else ""
            )
            primary_message = str(exc).strip() or type(exc).__name__
            if diagnostic:
                primary_message += f"；连接诊断已保存：{diagnostic}"
            else:
                primary_message += _session_diag_note(workspace)
            if batch_radio is not None:
                from modules.capture_services.openwrt.handshake_batch_radio import BatchRadioCleanupError
                if isinstance(exc, BatchRadioCleanupError):
                    raise _BatchInterrupted(str(exc), "failed", exc.cleanup_errors) from exc
                preparation_errors = batch_radio.release()
            else:
                preparation_errors = self._restore_task_wireless(workspace, takeover_record)
            if isinstance(exc, CaptureResourceError):
                raise _BatchInterrupted(primary_message, "resource_limit", preparation_errors) from exc
            if cancel_event is not None and cancel_event.is_set():
                raise _BatchInterrupted("任务已取消。", cleanup_errors=preparation_errors) from exc
            if not self.ssh_client.connected:
                raise _BatchInterrupted(
                    f"OpenWrt SSH 会话不可用，任务被迫中断（原错误：{primary_message}）。",
                    "disconnected", preparation_errors,
                ) from exc
            return failed_entries(HandshakeTargetResult(
                target, None, primary_message,
                "idle_radio_unavailable" if isinstance(exc, IdleRadioUnavailable) else "preparation_failed",
                tuple(preparation_errors),
            ), False)

        def labeled(progress):
            if progress_callback is None:
                return
            progress_callback(
                replace(
                    progress,
                    target_label=label,
                    target_index=index,
                    target_total=total,
                    round_no=round_no,
                    target_bssid=target.bssid,
                    target_bssids=tuple(t.bssid for t in group),
                )
            )

        errors = []
        try:
            result = self.handshake_capture.capture_passive(
                workspace,
                record.interface,
                session_id,
                target,
                settings.get("idle_timeout_seconds", 120) or 120,
                self.workspace_manager,
                cancel_event,
                labeled,
                bool(settings.get("active_deauth", False)),
                f"r{round_no}t{index}",
                lambda: self.radio_session.heal_link(cancel_event),
                deauth_batches=settings.get("deauth_batches", 10),
                stop_on_missing_beacon=True,
                **({"no_client_observation_seconds": settings.get("no_client_observation_seconds", 10)} if observe_clients else {}),
                **({"group_targets": group} if group_targets else {}),
                defer_analysis=True,
            )
        except Exception as exc:
            errors.extend(getattr(exc, "cleanup_errors", ()))
            from modules.capture_services.capture_logging import save_ssh_failure
            diagnostic = save_ssh_failure(workspace.local_dir, exc, self.ssh_client.connected)
            errors.extend(batch_radio.release(message_callback) if batch_radio is not None else
                          self._restore_task_wireless(workspace, takeover_record, message_callback))
            primary_message = getattr(exc, "primary_message", str(exc)) or type(exc).__name__
            if diagnostic:
                primary_message += f"；连接诊断已保存：{diagnostic}"
            else:
                primary_message += _session_diag_note(workspace)
            if cancel_event is not None and cancel_event.is_set():
                raise _BatchInterrupted("任务已取消。" + _session_diag_note(workspace), cleanup_errors=errors) from exc
            if not self.ssh_client.connected:
                raise _BatchInterrupted(f"OpenWrt SSH 会话不可用，任务被迫中断（原错误：{primary_message}）。", "disconnected", errors) from exc
            from modules.capture_services.openwrt.command_runner import CommandExecutionTimeout
            primary = getattr(exc, "primary_error", None) or exc
            if isinstance(primary, CaptureResourceError):
                raise _BatchInterrupted(primary_message, "resource_limit", errors) from exc
            if isinstance(primary, CommandExecutionTimeout):
                raise _BatchInterrupted(primary_message, "command_timeout", errors) from exc
            from modules.capture_services.openwrt.handshake_capture import ChannelTuneError
            return failed_entries(HandshakeTargetResult(
                target, None, primary_message,
                "idle_radio_unavailable" if isinstance(exc, IdleRadioUnavailable) else
                "channel_tune_failed" if isinstance(primary, ChannelTuneError) else "capture_failed",
                tuple(errors),
            ), False)
        if batch_radio is None:
            errors.extend(self._restore_task_wireless(workspace, takeover_record))
        from modules.capture_services.handshake_processing import DeferredHandshake
        from modules.capture_services.openwrt.handshake_capture import DownloadedHandshake

        def finish():
            # All remote work and restoration have finished before this handoff.
            analyzed = result.analyze() if isinstance(result, DownloadedHandshake) else result
            items = analyzed if group_targets else (analyzed,)
            callback = (lambda update: None) if defer_processing else labeled
            entries = []
            for t, item in zip(group, items):
                try:
                    entries.append(self._save_handshake_entry(item, settings, local_root, t, errors, callback))
                except Exception as exc:
                    entries.append((HandshakeTargetResult(t, error=str(exc) or type(exc).__name__,
                                    error_code="processing_failed", cleanup_errors=tuple(errors)), False))
            if isinstance(result, DownloadedHandshake) and not any(entry.error for entry, _ in entries):
                try:
                    result.release()
                except OSError as exc:
                    entries = [(replace(entry, cleanup_errors=entry.cleanup_errors + (str(exc),)), retry)
                               for entry, retry in entries]
            return tuple(entries)

        if defer_processing and not errors:
            return DeferredHandshake(finish)
        entries = finish()
        return entries if group_targets else entries[0]

    def _save_handshake_entry(self, result, settings, local_root, target, errors, labeled):
        """Apply the shared verdict and retention policy to one target."""
        if getattr(result, "deauth_timed_out", False) and result.verdict not in _CONVERTIBLE_VERDICTS:
            from modules.capture_services.openwrt.deauth_command import DEAUTH_TIMEOUT_NOTE
            note = DEAUTH_TIMEOUT_NOTE
            return (HandshakeTargetResult(target, replace(result, cap_path="", verdict_detail=note),
                note, "deauth_timeout", tuple(errors)), True)
        if result.verdict in ("none", "partial"):
            # 无 EAPOL 或凑不出可跑包组合都不落盘（无密码学价值），但都值得再试；
            # 调用方按 verdict 区分显示，partial 标“有反应、值得再试”。
            note = "；".join(errors)
            return (
                HandshakeTargetResult(target, replace(result, cap_path="",
                    verdict_detail=result.verdict_detail if getattr(result, "no_clients_observed", False)
                    else "本轮未抓到可用包。"), note, cleanup_errors=tuple(errors)),
                True,
            )
        if result.verdict == "unknown":
            # 自动复核过了：一个可用完整帧都没有，再留就是堆垃圾，不落盘但值得再试。
            note = "；".join(errors)
            return (
                HandshakeTargetResult(target, replace(result, cap_path=""), note,
                                      cleanup_errors=tuple(errors)),
                True,
            )
        stem = safe_result_stem(target.ssid, target.bssid)
        labeled(HandshakeCaptureUpdate(0, 0, stage="saving"))
        try:
            final_path = finalize_result_file(
                result.cap_path, local_root, stem, ".cap"
            )
        except Exception as exc:
            return HandshakeTargetResult(target, None, str(exc), "save_failed", tuple(errors)), False
        hc_path, hc_note, hcx_path, hcx_note = _convert_handshake_products(
            final_path, target, local_root, stem, result.verdict, settings
        )
        final_result = replace(
            result,
            cap_path=_maybe_drop_raw_cap(
                final_path, result.verdict, hc_path or hcx_path, settings
            ),
            hc22000_path=hc_path,
            hc22000_note=hc_note,
            hccapx_path=hcx_path,
            hccapx_note=hcx_note,
        )
        error_text = "；".join(errors)
        retry = result.verdict not in _CONVERTIBLE_VERDICTS
        return HandshakeTargetResult(target, final_result, error_text, cleanup_errors=tuple(errors)), retry

    def _maybe_takeover(self, workspace, session_id, phy, settings, cancel_event, tag="", task_type="handshake", target_channel=0, message_callback=None, expected_band=""):
        """用户已在主线程确认且 phy 被占用时快照并接管，否则返回 None。

        确认必须由页面层提前完成，本方法不创建弹窗；仅已核实空闲时直接返回 None，
        不做任何事。tag 用于区分同一会话内多个目标的快照文件名，task_type 写入
        接管记录供恢复流程识别任务类型。target_channel 仅用于定向 H；批次授权
        不代表每个目标都需接管，执行前重新核对实际选中 phy 的占用状态。"""

        if bool(settings.get("idle_radio_only", False)):
            # 创建接口前由 RadioSession 再次核实；任何接管授权均不能覆盖严格模式。
            return None
        authorized = bool(settings.get("allow_radio_takeover"))
        usage = usage_for_phy(read_radio_usage(self.command_runner, cancel_event), phy, runner=self.command_runner, cancel_event=cancel_event)
        if usage.free:
            return None
        if not authorized:
            raise RuntimeError(
                "所选无线网卡仍有业务接口，同信道也需要临时接管，但本次尚未授权。"
                "请重新连接更新设备信息，再确认接管后重试。"
            )
        if message_callback is not None:
            reason = "定向采集需要独立使用射频，同信道不豁免接管" if target_channel else "任务需要独立使用射频/跳频"
            message_callback(f"选卡复核：{phy} 存在业务接口，{reason}，按本次确认临时接管，结束后恢复。", "warning")
        expected_band = expected_band or (
            "2.4G" if target_channel and target_channel <= 14 else
            "5G" if target_channel else ""
        )
        record = self._takeover_phy_for_session(
            workspace, session_id, phy, cancel_event, tag, task_type, expected_band)
        if message_callback is not None:
            try:
                message_callback(
                    f"已临时接管 {record.radio}（同频段信号短暂中断），信号管理页已同步最新状态。",
                    "info",
                )
            except Exception:
                pass
        return record

    def _takeover_phy_for_session(self, workspace, session_id, phy, cancel_event, tag="", task_type="handshake", expected_band=""):
        """为本次任务快照并接管被占用的 phy，返回恢复凭据。

        参数 tag 区分同一会话内多个目标，避免快照与记录文件名互相覆盖；为空时
        沿用旧文件名。副作用：抓取无线快照并写入本次本地目录（wireless-snapshot
        与 takeover-journal，前缀按 tag 区分，供失败排查与下次连接恢复）；随后临
        时禁用对应 radio 原本启用的信号。任一步失败都直接抛异常，不进入抓包。
        """

        from modules.capture_services.openwrt.capture_takeover import prepare_takeover
        return prepare_takeover(self.radio_takeover, self.ssh_client, workspace,
            session_id, phy, cancel_event, self._notify_signal_changed,
            tag=tag, task_type=task_type, expected_band=expected_band)

    def _restore_task_wireless(self, workspace, takeover_record, message_callback=None, cancel_event=None):
        """恢复本任务 monitor 与接管 radio，返回清理错误列表，不抛异常。

        供单目标收尾与多目标逐个收尾共用；调用方决定错误如何合并上报。
        SSH 已中断时不再逐条发命令碰运气（此前每条都会吃满超时再报
        Timeout opening channel），直接记一条推迟说明，残留由下次连接
        的 journal 重放与 wbmon 收尸自动处理。
        """

        from modules.capture_services.openwrt.radio_takeover import RadioTakeoverRecord
        pending = getattr(self.radio_takeover, "pending_record", None)
        if (takeover_record is None and isinstance(pending, RadioTakeoverRecord)
                and pending.session_id == workspace.session_id):
            takeover_record = pending

        def _say(text):
            if message_callback is not None:
                try:
                    message_callback(text, "info")
                except Exception:
                    pass

        if not self.ssh_client.connected:
            if self.radio_session.active or takeover_record is not None:
                return ["SSH 会话不可用，临时接口与接管恢复待下次连接后核实清理。"]
            return []
        errors = []
        if any(h.program in ("airbase-ng", "hcxdumptool", "airodump-ng") and str(h.remote_work_dir) == str(workspace.remote_dir)
               for h in self.process_manager.handles()):
            return ["辅助采集进程停止尚未确认，无线恢复暂缓；请重新登录后清理。"]
        _say("正在删除临时无线接口…")
        try:
            self.radio_session.restore(cancel_event=cancel_event)
        except Exception as exc:
            errors.append(f"临时无线接口：{exc}")
        if not self.ssh_client.connected:
            errors.append("SSH 会话不可用，临时接口与接管恢复待下次连接后核实清理。")
            return errors
        if errors:
            return errors
        if takeover_record is not None:
            _say("正在恢复被接管的无线…")
            from modules.capture_services.openwrt.capture_takeover import restore_takeover
            errors.extend(restore_takeover(self.radio_takeover, self.ssh_client,
                                           workspace, takeover_record, cancel_event,
                                           notify=self._notify_signal_changed, warning_callback=_say))
        elif self.ssh_client.connected:
            self._notify_signal_changed(cancel_event=cancel_event)
        return errors

    def _finish_capture_task(self, workspace, primary_error=None, takeover_record=None,
                               message_callback=None):
        """收尾本任务资源，并在失败时同时保留主错误和清理错误。

        参数：workspace 是本次唯一目录；primary_error 是任务主体异常或 None；
        takeover_record 是本次接管的恢复凭据或 None。返回值：无。副作用：先删除本
        任务 M 接口，再恢复被接管的 radio，最后清理远端目录；清理失败会抛出包含资源
        名称的异常，M 接口删除失败时保留 radio_session.record，供后续恢复流程重试。
        """

        # 任务结束即登记会话：其接管残留下次连接不等 10 分钟直接重放（陌生会话仍保守）。
        try:
            finished_sid = str(getattr(workspace, "session_id", "") or "")
            if finished_sid:
                self._finished_sessions.add(finished_sid)
                if len(self._finished_sessions) > 256:
                    self._finished_sessions.clear()
        except Exception:
            pass

        def _say(text):
            if message_callback is not None:
                try:
                    message_callback(text, "info")
                except Exception:
                    pass

        if primary_error is not None:
            from ..openwrt.router_health_evidence import collect_capture
            collect_capture(self.command_runner, 'capture_failure', self.shutdown_event, failed=True)
        _say("正在清理路由器临时资源…")
        journal = self.command_runner.operation_diagnostics
        journal.record("cleanup", operation="restore_wireless", status="started",
            connected_before=bool(self.ssh_client.connected), takeover=takeover_record is not None,
            primary_failed=primary_error is not None,
            pending_processes=len(self.process_manager.handles()))
        cleanup_errors = self._restore_task_wireless(workspace, takeover_record, message_callback)
        wireless_cleanup_confirmed = not cleanup_errors
        journal.record("cleanup", operation="restore_wireless",
            status="failed" if cleanup_errors else "completed",
            connected_after=bool(self.ssh_client.connected),
            reason="restore_unconfirmed" if cleanup_errors else "restore_confirmed")
        if not self.ssh_client.connected:
            cleanup_errors.append("SSH 会话不可用，远端工作目录待下次连接后核实清理。")
        elif any(h.program in ("airbase-ng", "hcxdumptool", "airodump-ng") and str(h.remote_work_dir) == str(workspace.remote_dir)
                 for h in self.process_manager.handles()):
            cleanup_errors.append("辅助进程停止未确认，保留远端任务目录等待重连清理。")
        else:
            _say("正在清理远端工作目录…")
            try:
                if not self.workspace_manager.cleanup_remote(workspace, cancel_event=None):
                    cleanup_errors.append("远端工作目录：设备拒绝删除或命令执行失败")
            except Exception as exc:
                cleanup_errors.append(f"远端工作目录：{exc}")
        from modules.capture_services.local_cache_cleanup import acknowledge_session
        safe_local_cleanup = not cleanup_errors and not self.process_manager.handles()
        try:
            acknowledge_session(workspace, safe_local_cleanup)
        except (OSError, ValueError) as exc:
            cleanup_errors.append(f"本地安全凭据：{exc}")
        if primary_error is None and not cleanup_errors and safe_local_cleanup:
            # 成功时清理本机会话临时目录；失败时保留现场，位置已附在错误信息中。
            # 最终产物此前已搬运到输出根目录，不受影响。
            from modules.platform_services.owned_cache import inventory, delete_inventory
            if workspace.local_dir.exists():
                try:
                    delete_inventory(workspace.local_dir.parent,
                                     inventory(workspace.local_dir.parent, workspace.local_dir))
                except (OSError, ValueError) as exc:
                    cleanup_errors.append(f"本地工作目录：{exc}")
        if cleanup_errors or self.process_manager.handles():
            self.reconnect_cleanup.remember(workspace, takeover_record)
        self._running = False
        if not cleanup_errors:
            journal.record("cleanup", operation="finish_capture", status="completed",
                primary_failed=primary_error is not None, wireless_cleanup_confirmed=True,
                connected_after=bool(self.ssh_client.connected))
            return
        journal.record("cleanup", operation="finish_capture", status="failed",
            primary_failed=primary_error is not None,
            wireless_cleanup_confirmed=wireless_cleanup_confirmed,
            monitor_active=bool(self.radio_session.active),
            connected_after=bool(self.ssh_client.connected),
            pending_processes=len(self.process_manager.handles()), reason="reconnect_recovery_pending")
        cleanup_detail = "\uff1b".join(cleanup_errors)
        if primary_error is not None:
            raise CaptureCleanupError(
                f"{primary_error}；清理临时资源时又发生错误：{cleanup_detail}。"
                "建议保持设备在线并重新连接，让 \u8def\u5c0f\u7ba1 重试恢复。",
                tuple(getattr(primary_error, "cleanup_errors", ())) + tuple(cleanup_errors),
            ) from primary_error
        raise CaptureCleanupError(
            f"任务主体已结束，但清理临时资源失败：{cleanup_detail}。"
            "建议保持设备在线并重新连接，让 \u8def\u5c0f\u7ba1 重试恢复。", cleanup_errors,
        )

    @record_scan_selection
    def _find_scan_radio(self, band, cancel_event, target_channel=0, idle_radio_only=False, message_callback=None):
        """选择用于抓包的 phy：优先空闲，其次定向目标同信道，最后按频段回退。

        返回值：单个 phy（如 phy0）。空闲 radio（无任何无线接口）可自由切换抓包信道而不
        影响路由器自身业务；只有全部 radio 都被占用时才回退到按目标频段的业务信道选择，
        此时长时守信道可能与业务冲突，由 radio_session 在实际切信道时给出诊断。`iw dev`
        读取自带 sysfs 完整性校验，缺 phy 会自动重读。
        """

        try:
            phy_interfaces, phy_channels, diag = read_iwdev_complete(
                self.command_runner, "find_scan_radio", cancel_event
            )
        except Exception as exc:
            if not idle_radio_only or (cancel_event is not None and cancel_event.is_set()):
                raise
            raise IdleRadioUnavailable(
                "仅使用空闲网卡已开启，但无法读取无线硬件/接口清单，已拒绝使用。"
                "请检查设备连接并刷新无线信息后再试。"
            ) from exc

        return self._select_scan_radio(
            phy_interfaces, phy_channels, diag, band, cancel_event,
            idle_radio_only, message_callback, target_channel,
        )

    def _select_scan_radio(self, phy_interfaces, phy_channels, diag, band, cancel_event,
                           idle_radio_only=False, message_callback=None, target_channel=0,
                           usages=None):
        """Select by shared business evidence, with one fresh snapshot per decision."""
        usages = read_radio_usage(self.command_runner, cancel_event) if usages is None else usages
        notes = []
        ordered = sorted(usages.values(), key=lambda row: (row.state != "idle",
                         bool(target_channel) and phy_channels.get(row.phy) != target_channel, row.phy))
        for usage in ordered:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Radio selection cancelled.")
            if usage.state not in ("idle", "business") or (idle_radio_only and not usage.free):
                notes.append(usage.reason)
                continue
            if not self._phy_supports_band(usage.phy, band, cancel_event, rejection_reasons=notes):
                continue
            if target_channel and not self._phy_supports_channel(usage.phy, target_channel, cancel_event):
                continue
            if message_callback is not None:
                message_callback(usage.phy + ": " + usage.reason, "info")
            return usage.phy
        error = IdleRadioUnavailable if idle_radio_only else RuntimeError
        from modules.capture_services.openwrt.radio_usage_evidence import record_usage_conflicts
        record_usage_conflicts(self.command_runner, usages, cancel_event)
        raise error("\u6ca1\u6709\u7b26\u5408\u672c\u6b21\u6293\u5305\u6761\u4ef6\u7684\u5c04\u9891\u3002 " + " ".join(notes))

    @record_takeover_probe
    def probe_handshake_takeover(self, targets, settings, cancel_event=None):
        """Share one business snapshot across targets; recheck again at execution.

        Unknown evidence and foreign capture interfaces refuse admission. Only enabled
        or running wireless business requires takeover consent. Cancellation propagates.
        """

        self.reconnect_cleanup.require_ready()
        options = settings or {}
        idle_radio_only = bool(options.get("idle_radio_only", False))
        try:
            from ..openwrt.regular_capture_cleanup import prepare_regular_capture_selection
            prepare_regular_capture_selection(self, cancel_event)
            phy_interfaces, phy_channels, diag = read_iwdev_complete(
                self.command_runner, "probe_takeover_needs", cancel_event
            )
        except InterruptedError:
            raise
        except Exception as exc:
            message = str(exc).strip() or type(exc).__name__
            return tuple(
                TakeoverProbeEntry(
                    target.bssid, target.ssid, target.band,
                    int(target.channel or 0), error=message,
                )
                for target in targets or ()
            )
        try:
            usages = read_radio_usage(self.command_runner, cancel_event)
        except Exception as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Radio inspection cancelled.") from exc
            return tuple(TakeoverProbeEntry(t.bssid, t.ssid, t.band, int(t.channel or 0),
                         error=str(exc) or type(exc).__name__) for t in targets or ())
        entries = []
        for target in targets or ():
            channel = int(target.channel or 0)
            try:
                phy = self._select_scan_radio(
                    phy_interfaces, phy_channels, diag, target.band,
                    cancel_event, idle_radio_only, None, channel, usages,
                )
            except InterruptedError:
                raise
            except Exception as exc:
                entries.append(TakeoverProbeEntry(
                    target.bssid, target.ssid, target.band, channel,
                    error=str(exc).strip() or type(exc).__name__,
                ))
                continue
            usage = usage_for_phy(usages, phy)
            entries.append(TakeoverProbeEntry(
                target.bssid, target.ssid, target.band, channel,
                phy=phy, phy_channel=int(phy_channels.get(phy) or 0),
                busy=not usage.free, need_takeover=not usage.free and not idle_radio_only,
            ))
        return tuple(entries)

    def _phy_supports_channel(self, phy, channel, cancel_event):
        """复用公共只读信道核验，拒绝双 5G 射频不支持的目标信道。"""
        return phy_supports_channel(self.command_runner, phy, channel, cancel_event)

    def _phy_supports_band(self, phy, band, cancel_event, *, rejection_reasons=None):
        """只读探测单个 phy 的频段能力，能力读取失败时不猜测支持。"""

        result = self.command_runner.run(
            "probe_phy_band",
            f"iw phy {quote_argument(phy)} info",
            timeout=10,
            cancel_event=cancel_event,
        )
        if result.cancelled or (cancel_event is not None and cancel_event.is_set()):
            raise RuntimeError("无线频段能力检查已取消。")
        if result.timed_out:
            raise RuntimeError("无线频段能力检查超时，请刷新无线信息后再试。")
        if result.exit_code != 0:
            return False
        from modules.capture_services.openwrt.device_probe import monitor_capability_from_text
        supported, reason = monitor_capability_from_text(result.stdout)
        if supported is not True:
            if rejection_reasons is not None:
                rejection_reasons.append(phy + ": " + reason)
            return False
        low = (2400, 2500) if band == "2.4G" else (5000, 6000)
        for line in result.stdout.splitlines():
            # freqs 行形如 "* 2412 MHz [1] (30.0 dBm)"，取第一个 MHz 频率判断频段。
            freq = _parse_phy_frequency(line)
            if freq is None:
                continue
            if low[0] <= freq <= low[1] and "disabled" not in line.lower():
                return True
        return False

    def is_running(self):
        """返回是否存在本后端启动的远程抓包任务。"""

        return self._running

    def stop(self):
        """幂等停止入口；后续实现必须按本次记录的远程 PID 清理。"""

        self._running = False
        self.ssh_client.close()
