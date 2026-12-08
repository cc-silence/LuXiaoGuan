"""OpenWrt 自动抓包多路前台直连控制器与全局资源守卫服务。

职责：
1. 射频智能接管与多路并发：
   - 识别「空闲」与「正在使用」射频；
   - 对「正在使用」射频经用户授权后执行原子级无线接管与回滚；
   - 通过独立 SSH PTY/Exec 通道流式接收 hcxdumptool 输出；
2. 零 Flash 磨损日志落盘：
   - 前台模式下流式输出由 PC 客户端追加写入本地日志文件，远端不写日志；
3. 全局资源双重守卫 (SpaceGuard & MemGuard)：
   - 探针监控远端内存与磁盘余量；
   - 内存 < 12MB 或磁盘 < 5MB 黄色预警；
   - 内存 < 6MB 或磁盘 < 2MB 触发紧急停机并拉包保护；
4. 开机自启服务管理集成。
"""

from .capture_live_logs import with_capture_logs
from modules.user_errors import plain_exception
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
import secrets
import socket
import threading
import time
from typing import Dict, List, Optional
from uuid import uuid4

from PySide6.QtCore import QObject, Signal, QTimer

from modules.capture_services.capture_logging import LOGGER
from modules.capture_services.openwrt.models import OpenWrtRadioInfo
from .auto_capture_boot_manager import AutoCaptureBootManager, AutoCaptureBootStatus
from .auto_capture_log_analyzer import AutoCaptureLogAnalyzer, AutoCaptureDiagnosticReport
from .radio_takeover import OpenWrtRadioTakeover, RadioTakeoverRecord
from .radio_usage import read_radio_usage, usage_for_phy


from .auto_capture_startup import CaptureStartupCoordinator


@dataclass
class RadioCaptureStats:
    """单路射频实时指标数据。"""

    duration_seconds: int = 0
    pmkid_count: int = 0
    eapol_count: int = 0
    file_size_bytes: int = 0
    current_channel: str = ""
    pid: Optional[int] = None
    state: str = "idle"  # idle | starting | capturing | stopping | error
    error_message: str = ""
    recovery_report: str = ""
    recovery_message: str = ""


def frequency_to_channel(freq: int) -> str:
    """根据频率(MHz)换算 Wi-Fi 信道编号。"""
    try:
        freq = int(freq)
    except (ValueError, TypeError):
        return str(freq)

    # 2.4 GHz
    if freq == 2484:
        return "14"
    if 2412 <= freq <= 2472 and (freq - 2407) % 5 == 0:
        return str((freq - 2407) // 5)

    # 5 GHz
    if 5000 <= freq <= 5900 and (freq - 5000) % 5 == 0:
        return str((freq - 5000) // 5)

    # 6 GHz (Wi-Fi 6E)
    if 5955 <= freq <= 7115 and (freq - 5950) % 5 == 0:
        return str((freq - 5950) // 5)

    return str(freq)


def format_mac(raw: str) -> str:
    """归一化 MAC 地址为标准大写冒号格式 (如 AA:BB:CC:DD:EE:FF)。"""
    cleaned = re.sub(r"[^0-9a-fA-F]", "", raw)
    if len(cleaned) == 12:
        return ":".join(cleaned[i : i + 2].upper() for i in range(0, 12, 2))
    return raw.upper()


class AutoCaptureRadioSession:
    """管理单路射频前台实时抓包的 SSH 通道、流式读取与本地日志落盘。"""

    def __init__(self, radio_info: OpenWrtRadioInfo, runner, ssh_client, output_dir: Path, service):
        self.radio_info = radio_info
        self._requested_radio_info = radio_info
        self._channel_plan = None
        self.runner = runner
        self.ssh_client = ssh_client
        self.output_dir = output_dir
        self.service = service
        self.radio_name = radio_info.name

        # 智能判定底层物理 phy 与监听口名称
        idx_match = re.search(r"\d+", self.radio_name)
        self.idx = idx_match.group(0) if idx_match else "0"
        self.mon_iface = f"hcxmon{self.idx}"
        self.phy = radio_info.interface or ""
        self._hcx_bin = "hcxdumptool"
        self.remote_cap_file = ""

        self.stats = RadioCaptureStats()
        self.takeover_record: Optional[RadioTakeoverRecord] = None
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._start_time: float = 0
        self._channel = None
        self._pmkid_set = set()
        self._eapol_set = set()
        self._unknown_pmkid = False
        self._unknown_eapol = False
        from .live_capture_details import LiveCaptureDetails
        self._live_details = LiveCaptureDetails()
        import codecs
        self._stream_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._created_stubs: list[str] = []
        self._monitor_creation_attempted = False
        self._initialization_failed = False
        self._recovery = None
        self._bound_client = getattr(ssh_client, "_client", None)
        self._capture_evidence_epoch = getattr(getattr(runner, "operation_diagnostics", None), "epoch", -1)
        self._bound_fingerprint = getattr(ssh_client, "host_fingerprint", "")
        self._coordinator: Optional[CaptureStartupCoordinator] = None

    def start(self, channels: str, allow_takeover: bool, coordinator: Optional[CaptureStartupCoordinator] = None):
        """启动该路抓包会话。"""
        if getattr(self.service, "_disposed", False) is True:
            self.service.messageGenerated.emit("自动抓包服务正在关闭，无法启动新任务。", "warning")
            return
        if self.stats.state in {"starting", "capturing", "stopping"}:
            return

        if self._worker_thread is not None and self._worker_thread.is_alive():
            if coordinator is not None:
                coordinator.cancel()
            self.service.messageGenerated.emit(
                "\u4e0a\u6b21\u6293\u5305\u4ecd\u5728\u6536\u5c3e\uff0c\u8bf7\u7b49\u6536\u5c3e\u7ed3\u675f\u540e\u518d\u542f\u52a8\u3002", "warning")
            return

        if self._recovery is not None and not self._recovery.recovered_on_reconnect():
            self.service.messageGenerated.emit(
                "\u4e0a\u6b21\u63a5\u7ba1\u6062\u590d\u672a\u786e\u8ba4\uff0c\u8bf7\u5148\u91cd\u65b0\u8fde\u63a5\u540c\u4e00\u8def\u7531\u5668\u5b8c\u6210\u6062\u590d\u3002", "error")
            return
        if self._created_stubs and (not self._bound_fingerprint or
                getattr(self.ssh_client, "host_fingerprint", "") != self._bound_fingerprint):
            if coordinator is not None:
                coordinator.cancel()
            self.service.messageGenerated.emit(
                "\u4e0a\u6b21\u4e34\u65f6\u63a5\u53e3\u5c1a\u672a\u786e\u8ba4\u6e05\u7406\uff0c\u8bbe\u5907\u8eab\u4efd\u5df2\u53d8\u5316\uff0c\u5df2\u963b\u6b62\u672c\u6b21\u542f\u52a8\u3002", "error")
            return
        if self._created_stubs and self._requested_radio_info.interface != self.phy:
            if coordinator is not None: coordinator.cancel()
            self.service.messageGenerated.emit(
                "\u4e0a\u6b21\u4e34\u65f6\u63a5\u53e3\u5c1a\u672a\u786e\u8ba4\u6e05\u7406\uff0c\u7269\u7406\u7f51\u5361\u5f52\u5c5e\u5df2\u53d8\u5316\uff0c\u8bf7\u5148\u91cd\u65b0\u767b\u5f55\u5b8c\u6210\u6062\u590d\u3002", "error")
            return
        self.radio_info = self._requested_radio_info
        self.phy = self.radio_info.interface or ""
        self._channel_plan = None
        if hasattr(self.service, 'diagnostics'):
            self.service.diagnostics.begin(self.radio_name)
        # Attempt-local state must not authorize cleanup of the previous attempt.
        self.remote_cap_file = ""
        self._monitor_creation_attempted = False
        self._initialization_failed = False
        self._recovery = None
        self._start_time = 0
        self.stats = RadioCaptureStats()
        self.takeover_record = None
        self._bound_client = getattr(self.ssh_client, "_client", None)
        self._bound_fingerprint = getattr(self.ssh_client, "host_fingerprint", "")
        self.stats.state = "starting"
        self.stats.error_message = ""
        self.service.radioStateChanged.emit(self.radio_name, "starting")

        self._stop_event.clear()
        self._pmkid_set.clear()
        self._eapol_set.clear()
        self._unknown_pmkid = False
        self._unknown_eapol = False
        from .live_capture_details import LiveCaptureDetails
        self._live_details = LiveCaptureDetails()
        self._stream_decoder.reset()

        self._coordinator = coordinator
        # 启动后台工作线程
        self._worker_thread = threading.Thread(
            target=self._run_capture_pipeline,
            args=(channels, allow_takeover),
            name=f"AutoCapture_{self.radio_name}",
            daemon=True,
        )
        # Keep the worker owned until its finally block (remote stop, radio
        # restore and result pull) has returned; shutdown must not close SSH
        # merely because the radio state changed.
        lifecycle = getattr(self.service, "lifecycle", None)
        if lifecycle is not None:
            lifecycle.start_thread(self._worker_thread)
        else:
            self._worker_thread.start()

    def stop(self):
        """请求停止该路会话。"""
        if self.stats.state in {"idle", "error"}:
            return
        self.stats.state = "stopping"
        self.service.radioStreamOutput.emit(
            self.radio_name,
            "\n⏹ [提示] 收到停止抓包请求，正在终止抓包进程并安全收尾...\n",
        )
        self.service.radioStateChanged.emit(self.radio_name, "stopping")
        self._stop_event.set()
        if self._coordinator is not None:
            self._coordinator.cancel()

    def _build_sweep_stale_script(self) -> str:
        from .capture_placeholders import placeholder_removal_command
        stub_name = "hcxstub" + self.phy[3:] if re.fullmatch(r"phy[0-9]+", self.phy) else ""
        stub_cleanup = ""
        if stub_name and stub_name in self._created_stubs:
            stub_cleanup = placeholder_removal_command(stub_name, self.phy) + "; "
        from .auto_capture_cleanup import CAPTURE_PROCESS_NAMES
        process_names = "|".join(CAPTURE_PROCESS_NAMES)
        cleanup_script = (
            f"stale_pids=$(ps w 2>/dev/null | grep -E '{process_names}' | grep -w '{self.mon_iface}' | grep -v grep | awk '{{print $1}}'); "
            f"if [ -n \"$stale_pids\" ]; then "
            f"  for p in $stale_pids; do kill -TERM \"$p\" 2>/dev/null; done; "
            f"  sleep 1; "
            f"  for p in $stale_pids; do kill -KILL \"$p\" 2>/dev/null; done; "
            f"fi; "
            f"{stub_cleanup}"
        )
        from .auto_capture_cleanup import monitor_removal_command
        cleanup_script += monitor_removal_command(self.mon_iface, self.phy)
        return cleanup_script

    def _build_ensure_phy_stubs_script(self) -> str:
        from .capture_placeholders import build_placeholder_script
        return build_placeholder_script(self.phy)

    def _open_capture_or_recover(self, client, command):
        """Open the capture channel; at most one verified reopen after refusal."""
        try:
            return self.ssh_client.open_capture_stream(
                client, command, self._stop_event, timeout=10)
        except Exception as exc:
            stage = getattr(exc, "ssh_stage", "unknown")
            if not self._channel_refused_after_exec(exc):
                raise RuntimeError("\u6293\u5305\u901a\u9053\u8bf7\u6c42\u5931\u8d25\uff0c\u9636\u6bb5=" + stage + ": " + str(exc)) from exc
            channel, retry_error = self._recover_capture_channel(client, command)
            if channel is not None:
                return channel
            if retry_error is not None:
                exc = retry_error
                stage = getattr(exc, "ssh_stage", "unknown")
            raise RuntimeError("\u6293\u5305\u901a\u9053\u8bf7\u6c42\u5931\u8d25\uff0c\u9636\u6bb5=" + stage + ": " + str(exc)) from exc

    def _channel_refused_after_exec(self, exc) -> bool:
        """Whether the router refused the capture exec request itself.

        Paramiko raises SSHException("Channel closed.") for a closed channel
        and also for SSH_MSG_CHANNEL_FAILURE, which it closes locally
        (paramiko channel._request_failed). Dropbear replies CHANNEL_FAILURE
        when exec cannot spawn the command (svr-chansession.c
        sessioncommand/ptycommand). Retrying is only safe after proving that
        no capture process survived.
        """
        from paramiko.ssh_exception import SSHException
        if not isinstance(exc, SSHException):
            return False
        if getattr(exc, "ssh_stage", "") != "exec_request":
            return False
        if self._stop_event.is_set():
            return False
        return any(marker in str(exc).lower()
                   for marker in ("channel closed", "channel is not open"))

    def _recover_capture_channel(self, client, command):
        """One verified reopen after a refused capture exec request.

        Returns (channel, retry_error); never raises, so the caller keeps its
        original failure message. The retry runs only after the owned PID file
        and the monitor interface prove that nothing survived the refusal.
        """
        from .capture_transport_evidence import collect_transport_failure
        collect_transport_failure(self.runner, self.radio_name, "exec_request", self._stop_event)
        if (getattr(self.ssh_client, "_client", None) is not client
                or not getattr(self.ssh_client, "connected", False)
                or self._stop_event.is_set()):
            return None, None
        self.service.radioStreamOutput.emit(
            self.radio_name,
            "\n⚠️ [通道恢复] 路由器在确认抓包命令时关闭了通道（可能是 Dropbear 拒绝启动）。"
            "正在核实远端没有残留抓包进程，随后重试一次...\n",
        )
        from .capture_takeover import takeover_transaction
        from .command_runner import require_command_completion
        try:
            with takeover_transaction(cancel_event=self._stop_event):
                from .auto_capture_cleanup import (
                    owned_capture_stop_command, reset_finished_attempt,
                    verified_capture_process_absent)
                stopped = self.runner.run(
                    "recover_capture_channel", owned_capture_stop_command(self.mon_iface),
                    timeout=8, cancel_event=self._stop_event)
                require_command_completion(stopped)
                if stopped.exit_code != 0:
                    raise RuntimeError("capture process identity unconfirmed")
                if not verified_capture_process_absent(
                        self.runner, self.mon_iface, self._stop_event):
                    raise RuntimeError("a capture process still holds the monitor interface")
                reset_finished_attempt(self.runner, self.mon_iface, self.phy,
                                       self.remote_cap_file, self._stop_event)
        except Exception as exc:
            if hasattr(self.service, 'diagnostics'):
                self.service.diagnostics.recovery(
                    self.radio_name, "capture channel recovery aborted: " + str(exc))
            return None, None
        if (self._stop_event.is_set()
                or getattr(self.ssh_client, "_client", None) is not client):
            return None, None
        try:
            channel = self.ssh_client.open_capture_stream(
                client, command, self._stop_event, timeout=10)
        except Exception as exc:
            collect_transport_failure(self.runner, self.radio_name,
                                      getattr(exc, "ssh_stage", "exec_request"), self._stop_event)
            return None, exc
        self.service.radioStreamOutput.emit(
            self.radio_name, "✅ [通道恢复] 已确认无残留进程，抓包命令已重新提交。\n")
        return channel, None

    @with_capture_logs
    def _run_capture_pipeline(self, channels: str, allow_takeover: bool):
        """抓包完整流程：接管 -> 建口 -> 起 hcxdumptool -> 读流 -> 收尾回滚 -> 拉成果。"""
        coordinator = self._coordinator
        takeover = OpenWrtRadioTakeover(self.runner)
        try:
            self.service.radioStreamOutput.emit(
                self.radio_name,
                f"\n============================================================\n"
                f"🚀 [流水线启动] 正在初始化射频 {self.radio_name} 前台抓包流水线...\n"
                f"============================================================\n",
            )
            # 0. 前置环境与连接检查
            client = getattr(self.ssh_client, "_client", None)
            if client is None or not getattr(self.ssh_client, "connected", False):
                raise RuntimeError("路由器尚未建立 SSH 连接，无法启动抓包。请确认连接状态。")

            self.service.radioStreamOutput.emit(
                self.radio_name,
                "📁 [目录准备] 检查并创建远端抓包文件保存目录 /root/cap...\n",
            )
            # 确保远端 /root/cap 目录存在，防止 hcxdumptool 报 No such file or directory
            mkdir_res = self.runner.run("mkdir_cap", "mkdir -p /root/cap", timeout=8, cancel_event=self._stop_event)
            if mkdir_res.exit_code != 0:
                raise RuntimeError(f"创建远端抓包目录 /root/cap 失败: {mkdir_res.stderr or mkdir_res.stdout}")

            # 探测远端是否存在 hcxdumptool 抓包二进制，并记录绝对/可用路径
            from .hcx_compat_runtime import build_hcx_bin_probe_command, ensure_compatible_engine
            bin_res = self.runner.run(
                "find_hcx_bin",
                build_hcx_bin_probe_command(fail_if_missing=False),
                timeout=8,
                cancel_event=self._stop_event,
            )
            found_bin = (bin_res.stdout or "").strip()
            if not found_bin:
                raise RuntimeError("路由器尚未安装抓包工具 hcxdumptool！\n请先在页面部署自启脚本，或在【工具管理】页面安装兼容的 hcxdumptool。")
            device = getattr(self.service.owner.openwrt_backend.snapshot, "device", None)
            compatible = ensure_compatible_engine(self.runner, self.ssh_client, device,
                                                   self._stop_event, source_bin=found_bin)
            self._hcx_bin = compatible or found_bin
            found_bin = self._hcx_bin
            self.service.radioStreamOutput.emit(
                self.radio_name,
                f"🔍 [工具就绪] 定位抓包工具路径: {found_bin}\n",
            )
            from .capture_takeover import takeover_transaction
            with takeover_transaction(self._stop_event):
                # 动态核准该射频对应的真实底层物理 phy (对齐 hcx_autocap.sh 三级动态探测)
                snapshot = takeover.snapshot_wireless(self._stop_event)
                self.phy, _interfaces = takeover.resolve_phy(self.radio_name, snapshot)
                from .auto_capture_channels import prepare_session_channels
                channels = prepare_session_channels(self, channels, snapshot)
                self.service.radioStreamOutput.emit(
                    self.radio_name,
                    f"📡 [射频绑定] 物理设备: {self.phy} (对应配置: wireless.{self.radio_name})\n",
                )

                # 1. 如果射频正在承载实际业务接口，且用户允许接管，才执行无线安全接管事务；
                # 若当前没有任何业务接口（例如重置后未开启无线或处于空闲），本身即无需接管
                # 传入 owned_interface=self.mon_iface，避免本任务计划创建或持有的监听网卡被误判为未确认冲突
                usage = usage_for_phy(read_radio_usage(self.runner, self._stop_event, snapshot=snapshot, owned_interface=self.mon_iface), self.phy, runner=self.runner, cancel_event=self._stop_event)
                is_free = usage.free
                if not is_free:
                    if not allow_takeover:
                        raise RuntimeError(f"射频 {self.radio_name} 当前正在使用，且未勾选允许接管，已拒绝启动。")
                    self.service.messageGenerated.emit(f"正在安全接管无线射频 {self.radio_name}...", "info")
                    self.service.radioStreamOutput.emit(
                        self.radio_name,
                        f"🛡️ [安全接管] 射频 {self.radio_name} 正在承载无线业务，正在执行临时安全接管隔离...\n",
                    )
                    from .auto_capture_recovery import AutoCaptureRecovery
                    self._recovery = AutoCaptureRecovery(self.service.owner.openwrt_backend, takeover)
                    try:
                        self._recovery.prepare(self.phy, self.radio_name, self.mon_iface, self._stop_event)
                    finally:
                        self.takeover_record = self._recovery.record
                        if self._recovery.workspace is not None:
                            self.service.record_recovery_diagnostic(self._recovery.workspace)

                self.service.radioStreamOutput.emit(
                    self.radio_name,
                    f"🧹 [环境净化] 扫描并清理残留旧监听接口与冲突进程...\n",
                )
                # 2. 清理旧残留监听口与残留外部抓包进程 (严格对齐 hcx_autocap.sh，绝不误伤或关闭同 PHY 其他接口，不误杀其它路抓包)
                cleanup_script = self._build_sweep_stale_script()
                from .auto_capture_cleanup import verified_monitor_result
                sweep_result = self.runner.run("sweep_stale",cleanup_script,timeout=8,cancel_event=self._stop_event)
                try:
                    monitor_state = verified_monitor_result(sweep_result)
                except Exception as exc:
                    if hasattr(self.service, 'diagnostics'):
                        self.service.diagnostics.recovery(self.radio_name, "preflight monitor cleanup: " + str(exc))
                    raise
                if hasattr(self.service, 'diagnostics'):
                    self.service.diagnostics.recovery(self.radio_name, "preflight monitor cleanup: " + monitor_state)

                # 3. 下发标准内核纯净白名单 BPF 过滤器规则 (仅放行信标与四次握手，过滤大流量视频/下载数据帧)
                bpf_payload = (
                    "48 0 0 0\n21 1 0 0\n6 0 0 0\n48 0 0 3\n100 0 0 8\n7 0 0 0\n48 0 0 2\n"
                    "76 0 0 0\n53 1 0 8\n6 0 0 0\n2 0 0 0\n7 0 0 0\n80 0 0 0\n21 4 0 128\n"
                    "21 3 0 80\n21 8 0 8\n21 7 0 136\n6 0 0 0\n80 0 0 1\n84 0 0 199\n"
                    "21 1 0 0\n6 0 0 0\n80 0 0 35\n5 0 0 35\n80 0 0 1\n84 0 0 196\n"
                    "21 1 0 0\n6 0 0 0\n80 0 0 1\n84 0 0 3\n21 0 1 3\n6 0 0 0\n"
                    "80 0 0 22\n84 0 0 15\n21 1 0 0\n6 0 0 0\n80 0 0 0\n21 1 0 136\n"
                    "5 0 0 7\n80 0 0 24\n84 0 0 128\n21 1 0 0\n6 0 0 0\n135 0 0 0\n"
                    "4 0 0 2\n7 0 0 0\n64 0 0 24\n21 1 0 2863268608\n6 0 0 0\n"
                    "64 0 0 28\n21 1 0 34958\n6 0 0 0\n80 0 0 33\n21 1 0 3\n"
                    "6 0 0 0\n72 0 0 34\n53 1 0 95\n6 0 0 0\n80 0 0 130\n97 0 0 0\n"
                    "80 0 0 22\n84 0 0 15\n21 1 0 0\n6 0 0 0\n6 0 0 4294967295\n"
                )
                self.service.radioStreamOutput.emit(
                    self.radio_name,
                    f"🛡️ [内核过滤] 下发内核标准 BPF 纯净白名单 (仅放行信标与握手包，阻断高频数据流量)...\n",
                )
                bpf_file = f"/tmp/.hcx_{self.mon_iface}.bpf"
                self.runner.run("init_bpf", f"cat << 'EOF' > {bpf_file}\n{bpf_payload}EOF", timeout=6)

                # 4. 生成有效单播 MAC 并创建监控接口 (严格对齐 hcx_autocap.sh 原生原子命令与 1 秒稳定延时)
                self.service.radioStreamOutput.emit(
                    self.radio_name,
                    f"🌐 [网卡创建] 正在为 {self.phy} 创建专属虚拟监听网卡 {self.mon_iface}...\n",
                )
                rand_bytes = secrets.token_bytes(5)
                wlan_mac = f"02:{rand_bytes[0]:02x}:{rand_bytes[1]:02x}:{rand_bytes[2]:02x}:{rand_bytes[3]:02x}:{rand_bytes[4]:02x}"

                create_cmd = (
                    f"iw phy {self.phy} interface add {self.mon_iface} type monitor addr {wlan_mac} && "
                    f"ip link set {self.mon_iface} up && sleep 1"
                )
                # Recheck after preparation and before touching the radio.
                # 传入 owned_interface=self.mon_iface，确保创建前的最终状态校验认可本会话专属接口
                latest = usage_for_phy(read_radio_usage(self.runner, self._stop_event, owned_interface=self.mon_iface), self.phy, runner=self.runner, cancel_event=self._stop_event)
                if not latest.free:
                    raise RuntimeError(latest.reason)
                from .capture_placeholders import release_owned_placeholder
                release_owned_placeholder(self)
                self._monitor_creation_attempted = True
                create_res = self.runner.run(
                    "add_mon_iface",
                    create_cmd,
                    timeout=12,
                    cancel_event=self._stop_event,
                )
                if create_res.exit_code != 0:
                    fallback_cmd = (
                        f"iw phy {self.phy} interface add {self.mon_iface} type monitor && "
                        f"ip link set {self.mon_iface} up && sleep 1"
                    )
                    create_res = self.runner.run("add_mon_iface_fallback", fallback_cmd, timeout=12, cancel_event=self._stop_event)
                    if create_res.exit_code != 0:
                        raise RuntimeError(f"创建监听网卡 {self.mon_iface} 失败: {create_res.stderr or create_res.stdout}")

            # 走出硬件拓扑变更串行锁；多射频并发启动时在此同步等待全射频就绪，杜绝 wifi reload 瞬态打断
            if coordinator is not None:
                coordinator.mark_ready(self.radio_name)
                if len(coordinator._expected) > 1:
                    self.service.radioStreamOutput.emit(
                        self.radio_name,
                        f"⏳ [阶段同步] 射频 {self.radio_name} 接口已就绪，等待其他射频完成准备并稳定无线状态...\n",
                    )
                if not coordinator.wait_ready(self.radio_name, timeout=30.0, cancel_event=self._stop_event):
                    raise RuntimeError("Capture startup coordination was cancelled or timed out.")

                # 防御 hcxdumptool 6.3.x 内部 Multi-PHY 枚举 Bug：
                # 若系统中其他空闲物理卡处于零接口状态，hcxdumptool 会在 get_interfacelist 时
                # 误判首个 PHY index 为 0 并直接报 failed to get interface list 崩溃退出。
                # 为零接口物理卡挂载极轻量占位 stub 接口，保证工具正确枚举系统无线卡列表。
                # 注意：排除正在本次任务中进行抓包的 PHY，避免给即将创建监听网卡的 PHY 造成双监听口冲突。
            from .capture_placeholders import prepare_placeholders
            with takeover_transaction(cancel_event=self._stop_event):
                prepare_placeholders(self, exclude_phy=self.phy)
            from .capture_initialization_evidence import collect_scene
            collect_scene(self, "prepared")

            # 5. 准备输出文件与本地日志文件
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.remote_cap_file = f"/root/cap/{self.mon_iface}_{stamp}.pcapng"

            # Text evidence is owned by the bounded, redacted history store.
            self.service.radioStreamOutput.emit(
                self.radio_name,
                f"📄 [目标路径] 远端抓包文件: {self.remote_cap_file}\n"
                f"🎯 [信道规划] 目标信道范围: {channels or '全信道跳频'}\n",
            )

            # 6. 对齐 hcx_autocap.sh 多档尝试阶梯 (next_attempt) 自愈驱动兼容问题
            attempts = self._build_attempt_commands(channels, bpf_file)

            transport = client.get_transport()
            if transport is None or not transport.is_active():
                raise RuntimeError("SSH 传输通道失效，请重新连接路由器")

            started = False
            diagnostics: list[str] = []
            for desc, cmd_str in attempts:
                if self._stop_event.is_set():
                    return

                self.service.radioStreamOutput.emit(
                    self.radio_name,
                    f"▶ 正在尝试启动抓包引擎 (档位: {desc})...\n",
                )
                wrapped_cmd = f"sh -c 'echo $$ > /tmp/.hcx_{self.mon_iface}.pid; exec {cmd_str}'"

                self._channel = self._open_capture_or_recover(client, wrapped_cmd)

                # 耐心等待 3.5 秒检验是否闪退 (对齐 hcx_autocap.sh verify_captures 与 netlink 物理能力探测耗时)
                crashed = False
                err_text = ""
                exit_code = 0
                for _ in range(7):
                    time.sleep(0.5)
                    if self._channel.exit_status_ready():
                        crashed = True
                        exit_code = self._channel.recv_exit_status()
                        break

                if self._stop_event.is_set():
                    return

                if crashed:
                    from .capture_channel_state import drain_capture_tail, require_capture_exit_status
                    err_text = drain_capture_tail(self._channel).strip()
                    if exit_code < 0 and err_text:
                        self.service.radioStreamOutput.emit(self.radio_name, err_text + "\n")
                    require_capture_exit_status(exit_code)
                    if (not self._initialization_failed and any(marker in err_text for marker in
                            ("failed to arm interface", "failed to get interface list", "failed to open control sockets"))):
                        self._initialization_failed = True
                        from .capture_initialization_evidence import collect_scene
                        collect_scene(self, "engine_failed", enumerate_engine=True)
                    core_lines = [
                        l.strip() for l in err_text.splitlines()
                        if l.strip()
                        and not l.startswith("This is")
                        and not l.startswith("usage")
                        and not l.startswith("Please be")
                        and not l.startswith("Requesting")
                        and not l.startswith("$ hcxdumptool")
                    ]
                    core_err = " | ".join(core_lines[:3]) if core_lines else (err_text[:200] or "进程异常退出")
                    diag_entry = f"• [{desc}] (代码 {exit_code}): {core_err}"
                    diagnostics.append(diag_entry)
                    LOGGER.warning("Auto capture attempt failed on %s: %s", self.radio_name, diag_entry)

                    self.service.radioStreamOutput.emit(
                        self.radio_name,
                        f"⚠️ {desc} 未能稳定运行 (代码 {exit_code}):\n{err_text or '驱动异常退出'}\n正在自动切换下一档自愈...\n",
                    )
                    try:
                        self._channel.close()
                    except Exception:
                        pass
                    from .auto_capture_cleanup import reset_finished_attempt
                    reset_finished_attempt(self.runner, self.mon_iface, self.phy,
                                           self.remote_cap_file, self._stop_event)
                    continue

                # The process survived initial observation; stream failures remain monitored.
                started = True
                break

            if not started:
                diag_summary = "\n".join(diagnostics) if diagnostics else "网卡驱动拒绝 monitor 模式或接口正忙"
                raise RuntimeError(
                    f"已试遍所有抓包档位，hcxdumptool 仍未能稳定运行。\n"
                    f"各档位运行诊断详情:\n{diag_summary}"
                )

            first_ch = channels.split(",")[0].strip() if channels else ""
            if first_ch:
                self.stats.current_channel = first_ch
            else:
                self.stats.current_channel = "正在探测..."

            self._start_time = time.monotonic()
            self.stats.state = "capturing"
            self.service.radioStateChanged.emit(self.radio_name, "capturing")
            self.service.messageGenerated.emit(f"射频 {self.radio_name} 抓包已启动 ({self.mon_iface})", "success")
            self.service.radioStatsUpdated.emit(self.radio_name, self._build_stats_dict())
            self.service.radioStreamOutput.emit(
                self.radio_name,
                f"⚡ [引擎就绪] 抓包工具已稳定运行，正在实时接收抓包数据流...\n"
                f"------------------------------------------------------------\n",
            )

            # 7. 实时流式读取输出并写入本地日志
            self._stream_loop()

        except Exception as exc:
            if coordinator is not None:
                coordinator.mark_failed(self.radio_name, str(exc))
            LOGGER.exception("Auto capture session failed on %s", self.radio_name)
            self.stats.state = "stopping"
            self.stats.error_message = str(exc)
            if (getattr(self.ssh_client,"_client",None) is self._bound_client and
                    getattr(self.ssh_client,"host_fingerprint","")==self._bound_fingerprint):
                from .wireless_failure_evidence import collect_wireless_failure
                collect_wireless_failure(self.runner,self.radio_name,"","auto_capture",self._stop_event)
            # 在对应卡片的控制台醒目打印错误日志
            self.service.radioStreamOutput.emit(
                self.radio_name,
                f"\n❌ [抓包启动失败] {exc}\n",
            )
            self.service.radioStateChanged.emit(self.radio_name, "stopping")
            self.service.messageGenerated.emit(f"射频 {self.radio_name} 抓包失败：{plain_exception(exc)}", "error")
        finally:
            cleanup_confirmed = False
            try:
                cleanup_confirmed = self._cleanup_session(takeover)
            finally:
                if coordinator is not None:
                    coordinator.cleanup_finished(self.radio_name, cleanup_confirmed)

    def _probe_dialect(self) -> str:
        """探测远端 hcxdumptool 方言版本：'modern' (>= 6.3.x) 或 'legacy' (6.2.x/6.0.x)。"""
        hcx_bin = getattr(self, "_hcx_bin", "hcxdumptool")
        try:
            # 1. 优先探测帮助文本与版本行 (读取前 300 行对齐 hcx_autocap.sh，杜绝长帮助项被截断)
            res = self.runner.run("probe_hcx_dialect", f"{hcx_bin} -h 2>&1 | head -n 300", timeout=8)
            out = res.stdout or ""
            if not out:
                v_res = self.runner.run("probe_hcx_ver_fallback", f"{hcx_bin} -v 2>&1 || {hcx_bin} --version 2>&1", timeout=5)
                out = v_res.stdout or ""

            # 2. 精准匹配版本号（如 hcxdumptool 6.2.4、hcxdumptool 6.0.1、hcxdumptool 6.3.4 等）
            m_ver = re.search(r"hcxdumptool\s+v?(\d+)\.(\d+)(?:\.(\d+))?", out, re.IGNORECASE)
            if m_ver:
                major = int(m_ver.group(1))
                minor = int(m_ver.group(2))
                if (major, minor) < (6, 3):
                    return "legacy"
                return "modern"

            # 3. 若版本号未暴露，基于选项特征严格判定 (-w 与 -o 互斥)
            has_w = bool(
                re.search(r"^\s*-w[\s=:]", out, re.MULTILINE)
                or "-w <" in out
                or "--attemptapmax" in out
            )
            has_o = bool(
                re.search(r"^\s*-o[\s=:]", out, re.MULTILINE)
                or "-o <" in out
                or "--enable_status" in out
            )

            if has_o and not has_w:
                return "legacy"
            if has_w and not has_o:
                return "modern"
        except Exception:
            pass
        return "modern"

    def _detect_phy_channels(self, target_band: str) -> str:
        """Read enabled frequencies; band headings and radio IDs are not band evidence."""
        from .auto_capture_channels import physical_inventory, SUFFIX
        try:
            res = self.runner.run("detect_phy_channels", f"iw phy {self.phy} info 2>/dev/null", timeout=6,
                                  cancel_event=self._stop_event)
            from .command_runner import require_command_completion
            require_command_completion(res)
            if res.exit_code != 0: return ""
            values = physical_inventory(res.stdout).get(target_band, ())
            return ",".join(str(n) + SUFFIX[target_band] for n in sorted(values)[:14])
        except (InterruptedError, TimeoutError):
            raise
        except Exception:
            return ""

    def _build_attempt_commands(self, user_channels: str, bpf_file: str) -> List[tuple[str, str]]:
        """与 hcx_autocap.sh next_attempt 严格对齐，构建多档自愈阶梯命令列表 (全程启用受控 Deauth 踢线重连)。"""
        dialect = self._probe_dialect()
        hcx_bin = getattr(self, "_hcx_bin", "hcxdumptool")

        # 检查是否支持 --bpf 标志
        bpf_opt = ""
        try:
            h_res = self.runner.run("probe_bpf_flag", f"{hcx_bin} -h 2>&1 | grep -q -- '--bpf' && echo YES", timeout=5)
            if "YES" in (h_res.stdout or ""):
                bpf_opt = f"--bpf={bpf_file}"
        except Exception:
            pass

        from .auto_capture_channels import radio_band, normalize_channels, channel_plan
        plan = self._channel_plan
        band = plan.band if plan is not None else radio_band(self.radio_info.bands)
        if band is None:
            phy_info = self.runner.run("detect_phy_band", f"iw phy {self.phy} info 2>/dev/null", timeout=6,
                                       cancel_event=self._stop_event)
            from .command_runner import require_command_completion
            require_command_completion(phy_info)
            band = channel_plan(phy_info.stdout, self.radio_info.bands, user_channels).band
        is_5g, is_6g = band == "5g", band == "6g"
        channels = normalize_channels(user_channels, band, plan.available if plan is not None else None)
        if not channels:
            if plan is not None:
                channels = plan.channels
            elif is_5g:
                channels = self._detect_phy_channels("5g") or "36b,40b,44b,48b"
            elif is_6g:
                channels = "5c,21c,37c,53c,69c,85c,101c,117c"
            else:
                channels = self._detect_phy_channels("2g") or "1a,2a,3a,4a,5a,6a,7a,8a,9a,10a,11a,12a,13a"

        pure_ch = re.sub(r"[a-zA-Z]", "", channels).strip(",")
        clean_ch = ",".join(ch for ch in pure_ch.split(",") if ch.strip())

        legacy_cmds = []
        if clean_ch:
            legacy_cmds.append((
                "legacy-chan (旧版方言指定信道)",
                f"{hcx_bin} -i {self.mon_iface} -o {self.remote_cap_file} -c {clean_ch} --enable_status=15",
            ))
        legacy_cmds.append((
            "legacy-nochan (旧版方言自适应全频)",
            f"{hcx_bin} -i {self.mon_iface} -o {self.remote_cap_file} --enable_status=15",
        ))
        legacy_cmds.append((
            "legacy-min (旧版极简模式)",
            f"{hcx_bin} -i {self.mon_iface} -o {self.remote_cap_file}",
        ))

        cmd_list = []
        if dialect == "legacy":
            cmd_list = list(legacy_cmds)
        else:
            # modern 方言 (>= 6.3.x，严禁混入旧版 -o 参数；全程开启受控 Deauth 踢线，坚决禁用假信标)
            if not is_5g and not is_6g:
                # 2.4G 专属阶梯：强化容错与驱动兼容自愈 (严格对齐 hcx_autocap.sh)
                # 档位 1: 双轨主动加速与重连 + 信道表 + BPF
                cmd_list.append((
                    "modern-chan (双轨主动加速+信道表)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -c {channels} {bpf_opt} "
                    f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                ))
                # 档位 2: 无 BPF 模式 (解决个别 2.4G 网卡驱动挂载 BPF 时报错 PACKET_STATISTICS failed)
                cmd_list.append((
                    "modern-nobpf (无BPF安全模式)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -c {channels} "
                    f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                ))
                # 档位 3: 2.4G 基础通用信道 1~11 (某些老旧或美规固件不支持 12/13 信道)
                if channels != "1a,2a,3a,4a,5a,6a,7a,8a,9a,10a,11a":
                    cmd_list.append((
                        "modern-safe2g (2.4G通用信道1~11)",
                        f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -c 1a,2a,3a,4a,5a,6a,7a,8a,9a,10a,11a "
                        f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                    ))
                # 档位 4: 全频自适应跳频 (-F) 模式 (让驱动与 hcxdumptool 自适应跳频)
                cmd_list.append((
                    "modern-full (双轨主动加速+全频跳频)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -F {bpf_opt} "
                    f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                ))
                # 档位 5: 无 BPF 全频自适应跳频 (-F) 模式
                cmd_list.append((
                    "modern-full-nobpf (无BPF全频跳频)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -F "
                    f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                ))
                # 档位 6: 极简防扰模式 (去除跳频与主动参数，最基础纯净抓包)
                cmd_list.append((
                    "modern-min (极简防扰模式)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} "
                    f"--disable_beacon --disable_proberequest",
                ))
            else:
                # 5G / 6G 阶梯 (保持现有经实测验证成功的 5G 完美表现)
                cmd_list.append((
                    "modern-chan (双轨主动加速+信道表)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -c {channels} {bpf_opt} "
                    f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                ))
                cmd_list.append((
                    "modern-full (双轨主动加速+全频跳频)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -F {bpf_opt} "
                    f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                ))
                if is_5g and channels != "36b,40b,44b,48b":
                    cmd_list.append((
                        "modern-base5g (5G低频安全信道)",
                        f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -c 36b,40b,44b,48b {bpf_opt} "
                        f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                    ))
                cmd_list.append((
                    "modern-nobpf (无BPF安全模式)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} -c {channels} "
                    f"--attemptapmax=3 --attemptclientmax=3 --disable_beacon --disable_proberequest",
                ))
                cmd_list.append((
                    "modern-min (极简防扰模式)",
                    f"{hcx_bin} -i {self.mon_iface} -w {self.remote_cap_file} "
                    f"--disable_beacon --disable_proberequest",
                ))

        return cmd_list

    def _stream_loop(self):
        """Read PTY output and distinguish manual stop from unexpected EOF."""
        from .capture_channel_state import drain_capture_tail, require_capture_exit_status
        while not self._stop_event.is_set():
            channel = self._channel
            if channel is None:
                raise RuntimeError("\u6293\u5305\u6570\u636e\u901a\u9053\u4e0d\u5b58\u5728\u3002")
            if channel.exit_status_ready():
                tail = drain_capture_tail(channel)
                if tail:
                    self.service.radioStreamOutput.emit(self.radio_name, tail)
                    self._parse_stream_stats(tail)
                if self._stop_event.is_set():
                    break
                from .capture_evidence import record_auto_exit
                raw_code = channel.recv_exit_status()
                record_auto_exit(self, reason="process_exit", exit_code=raw_code)
                code = require_capture_exit_status(raw_code)
                raise RuntimeError("\u6293\u5305\u8fdb\u7a0b\u610f\u5916\u9000\u51fa\uff0c\u9000\u51fa\u7801=" + str(code))
            try:
                data = channel.recv(2048)
                if not data:
                    if self._stop_event.is_set():
                        break
                    from .capture_evidence import record_auto_exit
                    record_auto_exit(self, reason="unexpected_eof")
                    raise RuntimeError("\u6293\u5305\u6570\u636e\u901a\u9053\u63d0\u524d\u7ed3\u675f\uff0c\u8fdb\u7a0b\u9000\u51fa\u72b6\u6001\u5c1a\u672a\u786e\u8ba4\u3002")
                text = self._stream_decoder.decode(data)
                self.service.radioStreamOutput.emit(self.radio_name, text)
                self._parse_stream_stats(text)
            except socket.timeout:
                pass
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                if hasattr(self.service, 'diagnostics'):
                    self.service.diagnostics.recovery(self.radio_name, "stream exception: " + type(exc).__name__)
                raise
            self.stats.duration_seconds = int(time.monotonic() - self._start_time)
            self.service.radioStatsUpdated.emit(self.radio_name, self._build_stats_dict())

    def _parse_stream_stats(self, text: str):
        """从流式文本解析信道、PMKID 和 EAPOL。"""
        text = self._live_details.feed(text)
        hcx_ap_tbl_pat = re.compile(
            r"^\s*(\d+[a-zA-Z]?)\s+(\d{2}:\d{2}:\d{2})\s+([+ ]{9})\s+([0-9a-fA-F]{12})\s*(.*)$"
        )
        hcx_sta_tbl_pat = re.compile(
            r"^\s*(\d{2}:\d{2}:\d{2})\s+([+ ]{3,5})\s+([0-9a-fA-F]{12})\s+([0-9a-fA-F]{12})\s*(.*)$"
        )

        for raw_line in text.splitlines():
            line = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", raw_line).strip("\r")

            # 1. 匹配 hcxdumptool 6.3.x AP 表格行
            m_ap = hcx_ap_tbl_pat.match(line)
            if m_ap:
                ch, _time, flags, hex_mac, _essid = m_ap.groups()
                b_norm = format_mac(hex_mac)
                if ch:
                    self.stats.current_channel = ch
                # flags: 1(2)=M1, 3(4)=M3, P(6)=PMKID
                has_m1 = len(flags) > 2 and flags[2] == "+"
                has_m3 = len(flags) > 4 and flags[4] == "+"
                has_p = len(flags) > 6 and flags[6] == "+"
                if has_p:
                    self._pmkid_set.add(b_norm)
                if has_m1 or has_m3:
                    self._eapol_set.add(b_norm)
                continue

            # 2. 匹配 hcxdumptool 6.3.x 客户端握手行
            m_sta = hcx_sta_tbl_pat.match(line)
            if m_sta:
                _time, flags, ap_hex, _sta_hex, _essid = m_sta.groups()
                if len(flags) > 2 and flags[2] == "+":
                    self._eapol_set.add(format_mac(ap_hex))
                continue

            # 3. 匹配现代 hcxdumptool 的 SCAN-FREQUENCY: 2412 / 5180
            sf_m = re.search(r"SCAN-FREQUENCY:\s*(\d+)", line, re.IGNORECASE)
            if sf_m:
                freq = int(sf_m.group(1))
                ch = frequency_to_channel(freq)
                self.stats.current_channel = f"{ch} ({freq}MHz)"
            else:
                # 4. 匹配 [CH 36b] 或 [CH 1] 格式
                ch_m = re.search(r"\[CH\s*([0-9a-zA-Z]+)\]", line, re.IGNORECASE)
                if ch_m:
                    self.stats.current_channel = ch_m.group(1)
                else:
                    # 5. 匹配频率表格式: 2412 [  1]
                    ch_tbl = re.search(r"\b(\d{4})\s*\[\s*(\d+)\s*\]", line)
                    if ch_tbl:
                        freq = int(ch_tbl.group(1))
                        ch = ch_tbl.group(2)
                        self.stats.current_channel = f"{ch} ({freq}MHz)"
                    else:
                        ch_alt = re.search(r"\b(?:channel|cha)\s*[:=]?\s*([0-9a-zA-Z]+)\b", line, re.IGNORECASE)
                        if ch_alt and ch_alt.group(1).lower() not in {"hopping", "info", "set", "width", "of", "the"}:
                            self.stats.current_channel = ch_alt.group(1)

            # 6. 传统 PMKID 行解析 (支持 17 位或 12 位 MAC)
            if "PMKID" in line:
                m = re.search(r"([0-9a-fA-F:]{17}|[0-9a-fA-F]{12})", line)
                if m:
                    self._pmkid_set.add(format_mac(m.group(1)))
                else:
                    self._unknown_pmkid = True

            # 7. 传统握手包行解析
            if "EAPOL" in line or "handshake" in line.lower():
                m = re.search(r"([0-9a-fA-F:]{17}|[0-9a-fA-F]{12})", line)
                if m:
                    self._eapol_set.add(format_mac(m.group(1)))
                else:
                    self._unknown_eapol = True

        self.stats.pmkid_count = len(self._pmkid_set) + int(self._unknown_pmkid)
        self.stats.eapol_count = len(self._eapol_set) + int(self._unknown_eapol)

    def _cleanup_session(self, takeover: OpenWrtRadioTakeover):
        """清理远端通道、精准终止 hcx 进程、删除监控接口、原子恢复被接管无线并拉回成果。"""
        cleanup_errors = []
        connection_unchanged = True
        if self._bound_client is not None and (
                getattr(self.ssh_client, "_client", None) is not self._bound_client or
                getattr(self.ssh_client, "host_fingerprint", "") != self._bound_fingerprint):
            connection_unchanged = False
            cleanup_errors.append("\u8fde\u63a5\u6216\u8bbe\u5907\u8eab\u4efd\u5df2\u53d8\u5316\uff0c\u672a\u5411\u65b0\u8fde\u63a5\u53d1\u9001\u6e05\u7406\u547d\u4ee4\u3002")

        from .capture_takeover import takeover_transaction
        # 全局串行化保护收尾过程，杜绝多射频同时向同一个 Dropbear 连接发起并发 channel 开关冲突
        with takeover_transaction(cancel_event=None):
            # 1. 关闭 SSH 管道并优雅中断 hcxdumptool
            if self._channel is not None:
                try:
                    self._channel.send("\x03")  # 发送 Ctrl+C
                    time.sleep(0.3)
                    self._channel.close()
                except Exception:
                    pass
                self._channel = None
                time.sleep(0.2)  # 给 Dropbear 传输线程平稳回收通道的时间

            # 2. 精准停止本射频对应的远端 PID，确保进程彻底退出后再删网卡接口（杜绝 Device or resource busy -16）
            from .auto_capture_cleanup import owned_capture_stop_command
            kill_cmd = owned_capture_stop_command(self.mon_iface)
            for attempt in range(2):
                try:
                    if self.remote_cap_file and not cleanup_errors:
                        from .command_runner import require_command_completion
                        killed = self.runner.run("kill_hcx_pid", kill_cmd, timeout=8)
                        require_command_completion(killed)
                        if killed.exit_code != 0:
                            raise RuntimeError(killed.stderr or "Capture process cleanup failed")
                    break
                except Exception as exc:
                    if attempt == 0 and "channel closed" in str(exc).lower() and getattr(self.ssh_client, "connected", False):
                        time.sleep(0.4)
                        continue
                    LOGGER.warning("Kill hcx pid failed: %s", exc)
                    cleanup_errors.append(str(exc))
                    break

            self.service.radioStreamOutput.emit(
                self.radio_name,
                f"\n⏹ [收尾流程] 正在安全停止抓包进程并释放占用资源...\n",
            )
            can_cleanup_interfaces = connection_unchanged and not cleanup_errors
            # 3. 删除监控接口与本会话创建的 Multi-PHY 占位 stub 接口
            if self._monitor_creation_attempted and can_cleanup_interfaces:
                for attempt in range(2):
                    try:
                        from .auto_capture_cleanup import remove_monitor
                        removed = remove_monitor(self.runner, self.mon_iface, self.phy)
                        self._monitor_creation_attempted = False
                        detail = "\u5df2\u5220\u9664\u5e76\u786e\u8ba4\u4e0d\u5b58\u5728" if removed == "REMOVED" else "\u5df2\u786e\u8ba4\u4e0d\u5b58\u5728"
                        self.service.radioStreamOutput.emit(
                            self.radio_name, f"[\u7f51\u5361\u91ca\u653e] {self.mon_iface} {detail}\n")
                        break
                    except Exception as exc:
                        if attempt == 0 and "channel closed" in str(exc).lower() and getattr(self.ssh_client, "connected", False):
                            time.sleep(0.4)
                            continue
                        LOGGER.warning("Delete monitor iface failed: %s", exc)
                        cleanup_errors.append(str(exc))
                        self.service.radioStreamOutput.emit(
                            self.radio_name, f"[\u7f51\u5361\u91ca\u653e\u672a\u786e\u8ba4] {self.mon_iface}: {exc}\n")
                        break
            elif not self._monitor_creation_attempted:
                self.service.radioStreamOutput.emit(
                    self.radio_name, "[\u7f51\u5361\u91ca\u653e] \u672c\u6b21\u672a\u8fdb\u5165\u76d1\u542c\u7f51\u5361\u521b\u5efa\u9636\u6bb5\uff0c\u65e0\u9700\u5220\u9664\u3002\n")

            for stub in (list(self._created_stubs) if can_cleanup_interfaces else []):
                try:
                    from .command_runner import require_command_completion
                    from .capture_placeholders import placeholder_removal_command
                    del_cmd = placeholder_removal_command(stub, "phy" + stub[7:])
                    result = self.runner.run("del_stub_iface", del_cmd, timeout=6)
                    require_command_completion(result)
                    if result.exit_code != 0:
                        raise RuntimeError(result.stderr or f"Stub interface {stub} removal could not be verified")
                    self._created_stubs.remove(stub)
                except Exception as exc:
                    LOGGER.warning("Delete stub iface %s failed: %s", stub, exc)
                    cleanup_errors.append(str(exc))

            if self._initialization_failed:
                from .capture_initialization_evidence import collect_scene
                collect_scene(self, "after_cleanup")

            if self._recovery is not None:
                try:
                    had_takeover = self._recovery.record is not None
                    errors = self._recovery.finish(resources_confirmed=not cleanup_errors, detail="; ".join(cleanup_errors) if cleanup_errors else "")
                    cleanup_errors.extend(errors)
                    self.takeover_record = self._recovery.record
                    self.stats.recovery_report = self._recovery.publish(self.output_dir, self.radio_name)
                    self.stats.recovery_message = "; ".join(errors) if errors else "\u672c\u6b21\u672a\u6267\u884c\u65e0\u7ebf\u63a5\u7ba1\uff0c\u65e0\u9700\u6062\u590d\u3002" if not had_takeover else "\u65e0\u7ebf\u6062\u590d\u5df2\u6838\u5bf9\uff0c\u68c0\u67e5\u901a\u8fc7\u3002"
                    if self._recovery.warnings and not errors:
                        self.stats.recovery_message = "; ".join(self._recovery.warnings)
                        self.service.messageGenerated.emit(self.stats.recovery_message, "warning")
                    report = self.stats.recovery_report
                    detail = self.stats.recovery_message + ("\n\u68c0\u67e5\u8bb0\u5f55: " + report if report else "")
                    if hasattr(self.service, 'diagnostics'):
                        self.service.diagnostics.recovery(self.radio_name, detail, self._recovery.workspace)
                    if errors:
                        self.service.messageGenerated.emit("\u65e0\u7ebf\u6062\u590d\u672a\u786e\u8ba4\uff0c\u8bf7\u91cd\u8fde\u539f\u8def\u7531\u5668\uff1b\u53ef\u5bfc\u51fa\u65e5\u5fd7\u6392\u67e5\u3002", "error")
                except Exception as exc:
                    cleanup_errors.append(str(exc))
                    LOGGER.exception("Auto capture recovery reporting failed")
                    if hasattr(self.service, 'diagnostics'):
                        self.service.diagnostics.recovery(self.radio_name, str(exc))
                    self.service.messageGenerated.emit("\u65e0\u7ebf\u6062\u590d\u672a\u786e\u8ba4\uff0c\u53ef\u5bfc\u51fa\u65e5\u5fd7\u6392\u67e5\u3002", "error")
            elif self.takeover_record is not None:
                cleanup_errors.append("\u65e0\u7ebf\u6062\u590d\u8bb0\u5f55\u7f3a\u5c11\u6301\u4e45\u5316\u4e0a\u4e0b\u6587\uff0c\u672a\u6267\u884c\u6062\u590d\u3002")

        # 4. 尝试拉回本次抓包产物 .pcapng
        pulled_dest = None
        if self.remote_cap_file and connection_unchanged:
            pulled_dest = self._pull_capture_result()

        if cleanup_errors:
            self.stats.error_message = (self.stats.error_message + "; " if self.stats.error_message else "") + "; ".join(cleanup_errors)
        self.service.radioStreamOutput.emit(
            self.radio_name,
            "[\u6536\u5c3e\u672a\u5b8c\u6210] \u4ecd\u6709\u8d44\u6e90\u6216\u4e1a\u52a1\u6062\u590d\u672a\u786e\u8ba4\uff0c\u8bf7\u67e5\u770b\u4e0a\u65b9\u9519\u8bef\u3002\n" if cleanup_errors
            else "[\u6536\u5c3e\u5b8c\u6210] \u672c\u6b21\u6536\u5c3e\u5df2\u7ed3\u675f\uff1b\u6293\u5305\u5931\u8d25\u539f\u56e0\u4ecd\u4fdd\u7559\u3002\n" if self.stats.error_message
            else "[\u6536\u5c3e\u5b8c\u6210] \u672c\u6b21\u8d44\u6e90\u6536\u5c3e\u5df2\u7ed3\u675f\u3002\n")

        # 5. 更新状态 (若有未解决的异常，保留 error 状态供用户知晓)
        final_state = "error" if self.stats.error_message else "idle"
        self.stats.state = final_state
        if final_state == "idle":
            self.service.radioStreamOutput.emit(
                self.radio_name,
                "\u2705 [\u63d0\u793a] \u6293\u5305\u5df2\u5b89\u5168\u505c\u6b62\uff0c\u65e0\u7ebf\u76d1\u542c\u63a5\u53e3\u5df2\u6e05\u7406\uff0cWi-Fi \u4e1a\u52a1\u5df2\u6062\u590d\u6b63\u5e38\u3002\n",
            )
        self.service.radioStateChanged.emit(self.radio_name, final_state)
        self.service.radioStatsUpdated.emit(self.radio_name, self._build_stats_dict())
        if pulled_dest and Path(pulled_dest).is_file():
            self.service.foregroundCapturePulled.emit(str(pulled_dest))
        return not cleanup_errors

    def _pull_capture_result(self):
        """将生成的 .pcapng 拉回本地。"""
        from .capture_products import cap_product_note
        from .result_converter import unique_result_path
        from paramiko import SSHException
        dest_file = None
        stable = False
        try:
            pcap_name = Path(self.remote_cap_file).name
            dest_file = unique_result_path(self.output_dir, Path(pcap_name).stem, ".pcapng")
            temp_dest = dest_file.with_name(dest_file.name + "." + uuid4().hex + ".part")
            try:
                with self.ssh_client.transfer(None, timeout=30):
                    sftp = self.ssh_client.open_sftp(timeout=10)
                    try:
                        before = sftp.stat(self.remote_cap_file)
                        self.stats.file_size_bytes = before.st_size
                        if before.st_size > 0:
                            sftp.get(self.remote_cap_file, str(temp_dest))
                            after = sftp.stat(self.remote_cap_file)
                            stable = before.st_size == after.st_size == temp_dest.stat().st_size
                            stable = stable and getattr(before, "st_mtime", None) == getattr(after, "st_mtime", None)
                            temp_dest.rename(dest_file)
                    except (FileNotFoundError, PermissionError):
                        raise
                    except (OSError, EOFError, SSHException):
                        # Only the connection owner disposes a failed shared session.
                        self.ssh_client.drop_sftp()
                        raise
            finally:
                temp_dest.unlink(missing_ok=True)
            if dest_file.exists():
                if stable:
                    if getattr(self.service, "should_generate_cap", lambda: False)():
                        _product, note = cap_product_note(dest_file, enabled=True)
                    else:
                        _product, note = None, "原始抓包已安全保存至本地（未开启同时输出 CAP 格式）。"
                else:
                    note = "CAP 未生成：下载期间原始包仍在变化或未下载完整，本地原包已保留。"
                self.service.radioStreamOutput.emit(self.radio_name, note + "\n")
                self.service.messageGenerated.emit(
                    note,
                    "success" if stable and (_product or not getattr(self.service, "should_generate_cap", lambda: False)()) else "warning"
                )
                if stable:
                    return dest_file
        except FileNotFoundError:
            return
        except Exception as exc:
            LOGGER.warning("Pull capture result failed: %s", exc)
            detail = "\u6293\u5305\u6210\u679c\u4e0b\u8f7d\u5931\u8d25\uff0c\u8bf7\u91cd\u65b0\u62c9\u53d6\uff1a" + str(exc)
            self.stats.error_message = (self.stats.error_message + "; " if self.stats.error_message else "") + detail
            self.service.radioStreamOutput.emit(self.radio_name, detail + "\n")

    def _build_stats_dict(self) -> dict:
        return {
            "duration_seconds": self.stats.duration_seconds,
            "pmkid_count": self.stats.pmkid_count,
            "eapol_count": self.stats.eapol_count,
            "file_size_bytes": self.stats.file_size_bytes,
            "current_channel": self.stats.current_channel,
            "state": self.stats.state,
            "error_message": self.stats.error_message,
            "recovery_report": self.stats.recovery_report,
            "recovery_message": self.stats.recovery_message,
            "capture_details": self._live_details.snapshot(),
            "output_dir": str(self.output_dir),
        }


class AutoCaptureService(QObject):
    """自动抓包后台常驻服务。"""

    resourceStatsUpdated = Signal(int, int, int, int, str)  # mem_avail, mem_total, disk_avail, disk_total, level
    radioStatsUpdated = Signal(str, dict)                   # radio_name, stats_dict
    radioStreamOutput = Signal(str, str)                    # radio_name, text_chunk
    radioStateChanged = Signal(str, str)                    # radio_name, state
    bootStatusChecking = Signal()                           # 开始探测自启与抓包环境
    bootScriptStarted = Signal()                           # Our background script identity verified
    bootStatusChanged = Signal(object)                      # AutoCaptureBootStatus
    offlineArtifactsPulled = Signal(list, str)              # pulled_files, local_dir
    offlinePullFailed = Signal(str)                         # error_message
    offlineAnalysisFinished = Signal(object, str)            # report, error
    messageGenerated = Signal(str, str)                     # message, level
    radioIdleStatusUpdated = Signal(dict)                   # {radio_name: RadioUsage}; accepts legacy bool/None values in receivers
    bootLogUpdated = Signal(str)                            # 最新后台会话日志文本
    remoteCapDirCleared = Signal(bool, str)                 # success, message
    foregroundCapturePulled = Signal(str)                   # pulled_file_path

    def __init__(self, owner):
        super().__init__(owner if isinstance(owner, QObject) else None)
        self.owner = owner
        backend = owner.openwrt_backend
        self.runner = backend.command_runner
        self.ssh = backend.ssh_client

        self.boot_manager = AutoCaptureBootManager(self.runner, self.ssh,
            device_provider=lambda: self.owner.openwrt_backend.snapshot.device)
        self.sessions: Dict[str, AutoCaptureRadioSession] = {}

        # 资源守卫轮询定时器
        self._resource_timer = QTimer(self)
        self._resource_timer.setInterval(2500)
        self._resource_timer.timeout.connect(self._poll_resources)

        self._boot_status: Optional[AutoCaptureBootStatus] = None
        self._is_probing_boot = False
        self._boot_probe_lock = threading.Lock()
        self._is_polling_boot_log = False
        self._boot_connection = None
        self._diagnostic_lock = threading.Lock()
        self._setup_lock = threading.Lock()
        self._recovery_diagnostics = deque(maxlen=32)
        backend.capture_diagnostic_callback = self.record_recovery_diagnostic
        self._disposed = False
        self._boot_log_thread: Optional[threading.Thread] = None
        self._boot_log_channel = None
        self._boot_log_stop_event = threading.Event()
        self._boot_log_lock = threading.Lock()
        self._boot_log_generation = 0
        self._boot_operation_lock = threading.Lock()
        from .offline_analysis_job import OfflineAnalysisJob
        self.offline_analysis = OfflineAnalysisJob(self)
        self.offline_analysis.completed.connect(self.offlineAnalysisFinished)

        from .auto_capture_idle_refresh import RadioIdleRefresh
        self._idle_refresh = RadioIdleRefresh(self)
        owner.openwrtSnapshotChanged.connect(self._on_snapshot_changed)
        from modules.capture_services.local_capture_diagnostics import AutoCaptureDiagnostics
        self.diagnostics = AutoCaptureDiagnostics(self)

    def record_recovery_diagnostic(self, workspace):
        from modules.log_services import DiagnosticReference
        ref = DiagnosticReference(workspace.local_dir, workspace.local_dir.parent, "session")
        with self._diagnostic_lock:
            if not any(item.path == ref.path for item in self._recovery_diagnostics):
                self._recovery_diagnostics.append(ref)

    def _start_background_thread(self, thread):
        """Start an SSH-owning worker through the resident lifecycle registry."""
        lifecycle = getattr(self, "lifecycle", None)
        if lifecycle is None:
            thread.start()
        else:
            lifecycle.start_thread(thread)
        return thread

    def _reject_disposed(self):
        """Reject new SSH operations after shutdown admission is closed."""
        if not self._disposed:
            return False
        self.messageGenerated.emit("自动抓包服务正在关闭，无法启动新任务。", "warning")
        return True

    def diagnostic_references(self):
        with self._diagnostic_lock:
            return tuple(self._recovery_diagnostics)

    @property
    def boot_status(self) -> Optional[AutoCaptureBootStatus]:
        """获取最近一次探测到的远端自启与服务状态快照。"""
        return self._boot_status

    @property
    def is_probing_boot(self) -> bool:
        """是否正在探测远端自启与服务状态。"""
        return self._is_probing_boot

    @property
    def is_busy(self) -> bool:
        """检查是否有正在抓包的会话。"""
        return any(s.stats.state in {"starting", "capturing", "stopping"} for s in self.sessions.values())

    def should_generate_cap(self) -> bool:
        """检查是否启用了自动抓包同时输出 CAP 格式。"""
        settings = getattr(self.owner, "settings", None)
        if isinstance(settings, dict) and "auto_capture_generate_cap" in settings:
            return bool(settings["auto_capture_generate_cap"])
        try:
            from modules.config_services.capture_settings_manager import CaptureSettingsManager
            return bool(CaptureSettingsManager().load().get("openwrt", {}).get("auto_capture_generate_cap", False))
        except Exception:
            return False

    def is_any_capture_running(self) -> bool:
        """检查前台或后台是否有任何正在运行的抓包任务。"""
        fg_running = any(
            s.stats.state in {"starting", "capturing", "stopping"}
            for s in self.sessions.values()
        )
        bg_running = bool(self.boot_status and self.boot_status.is_running)
        return fg_running or bg_running

    def clear_remote_cap_artifacts_async(self):
        """异步清空远端 /root/cap/ 目录下的所有抓包成果与日志。"""
        if self._reject_disposed():
            return False
        def _task():
            try:
                if self.is_any_capture_running():
                    msg = "检测到当前有抓包任务正在运行，已跳过清空路由器抓包目录以防数据丢失。"
                    self.messageGenerated.emit(msg, "warning")
                    self.remoteCapDirCleared.emit(False, msg)
                    return
                success, msg = self.boot_manager.clear_remote_capture_artifacts()
                level = "success" if success else "error"
                self.messageGenerated.emit(msg, level)
                self.remoteCapDirCleared.emit(success, msg)
                self.refresh_boot_status()
            except Exception as exc:
                LOGGER.warning("Clear remote cap artifacts failed: %s", exc)
                self.messageGenerated.emit(f"清空路由器抓包目录失败：{plain_exception(exc)}", "error")
                self.remoteCapDirCleared.emit(False, str(exc))

        t = threading.Thread(target=_task, name="ClearRemoteCapArtifacts", daemon=True)
        self._start_background_thread(t)

    def get_output_dir(self) -> Path:
        """获取本地抓包成果存储目录。"""
        settings = getattr(self.owner, "settings", {}) or {}
        custom = settings.get("output_dir", "")
        if custom and Path(custom).is_dir():
            out = Path(custom)
        else:
            repo_root = Path(__file__).resolve().parents[3]
            from modules.platform_services.application_paths import automatic_capture_directory
            out = automatic_capture_directory(repo_root)
        from modules.platform_services.application_paths import ensure_directory
        ensure_directory(out)
        return out

    def get_or_create_session(self, radio_info: OpenWrtRadioInfo) -> AutoCaptureRadioSession:
        """获取或创建单路射频会话。"""
        if radio_info.name not in self.sessions:
            session = AutoCaptureRadioSession(
                radio_info=radio_info,
                runner=self.runner,
                ssh_client=self.ssh,
                output_dir=self.get_output_dir(),
                service=self,
            )
            self.sessions[radio_info.name] = session
        # The next start adopts fresh data only after old recovery/worker gates pass.
        self.sessions[radio_info.name]._requested_radio_info = radio_info
        return self.sessions[radio_info.name]

    def _other_router_task_active(self):
        controller = getattr(self.owner, "task_controller", None)
        if getattr(controller, "busy", False) is True:
            self.messageGenerated.emit("\u8bf7\u7b49\u5f85\u5f53\u524d\u8def\u7531\u5668\u4efb\u52a1\u7ed3\u675f\u540e\u518d\u542f\u52a8\u6293\u5305\u3002", "warning")
            return True
        return False

    def start_radio_capture(self, radio_info: OpenWrtRadioInfo, channels: str = "", allow_takeover: bool = False, coordinator: Optional[CaptureStartupCoordinator] = None):
        """启动单路射频抓包。"""
        if self._reject_disposed():
            return False
        if self._other_router_task_active():return
        if bool(self.boot_status and self.boot_status.is_running):
            self.messageGenerated.emit("后台抓包正在运行中，前后台抓包互斥，无法启动前台抓包。", "warning")
            return
        session = self.get_or_create_session(radio_info)
        session.start(channels, allow_takeover, coordinator=coordinator)
        if not self._resource_timer.isActive():
            self._resource_timer.start()

    def stop_radio_capture(self, radio_name: str):
        """停止单路射频抓包。"""
        if radio_name in self.sessions:
            self.sessions[radio_name].stop()
        if not self.is_busy:
            self._resource_timer.stop()

    def start_all(self, radio_configs: List[dict]):
        """批量启动各路射频抓包。"""
        valid_configs = [item for item in radio_configs if item.get("radio_info")]
        coordinator = CaptureStartupCoordinator([item["radio_info"].name for item in valid_configs]) if len(valid_configs) > 1 else None
        self._active_coordinator = coordinator
        for item in valid_configs:
            radio_info = item.get("radio_info")
            channels = item.get("channels", "")
            allow_takeover = item.get("allow_takeover", False)
            self.start_radio_capture(radio_info, channels, allow_takeover, coordinator=coordinator)

    def stop_all(self):
        """停止所有正在抓包的射频。"""
        cancel = getattr(self, "_idle_probe_cancel", None)
        if cancel is not None:
            cancel.set()
        if getattr(self, "_active_coordinator", None) is not None:
            self._active_coordinator.cancel()
            self._active_coordinator = None
        for session in list(self.sessions.values()):
            session.stop()
        self.stop_boot_log_stream()
        self._resource_timer.stop()

    def poll_boot_log(self, max_lines: int = 35):
        """Read one bounded background log snapshot; coalesce concurrent requests."""
        connection = getattr(self.ssh, "_client", None)
        if self._disposed or connection is None or not self.ssh.connected:
            return False
        with self._boot_probe_lock:
            if self._is_polling_boot_log:
                return False
            self._is_polling_boot_log = True

        def _task():
            try:
                log_text = self.boot_manager.read_recent_session_log(max_lines=max_lines)
                if (log_text and not self._disposed and self.ssh.connected
                        and getattr(self.ssh, "_client", None) is connection):
                    self.bootLogUpdated.emit(log_text)
            except Exception as exc:
                LOGGER.debug("Read background log failed: %s", type(exc).__name__)
            finally:
                with self._boot_probe_lock:
                    self._is_polling_boot_log = False

        try:
            self._start_background_thread(
                threading.Thread(target=_task, name="PollBootLog", daemon=True)
            )
        except Exception:
            with self._boot_probe_lock:
                self._is_polling_boot_log = False
            raise
        return True

    def is_boot_log_streaming(self) -> bool:
        """检查后台日志实时流式监听线程是否处于活跃状态。"""
        with self._boot_log_lock:
            return bool(
                self._boot_log_thread is not None
                and self._boot_log_thread.is_alive()
                and not self._boot_log_stop_event.is_set()
            )

    def start_boot_log_stream(self, restart: bool = False):
        """Start an isolated log stream without waiting on the UI thread."""
        client = getattr(self.ssh, "_client", None)
        if self._disposed or client is None or not self.ssh.connected:
            return False
        with self._boot_log_lock:
            running = self._boot_log_thread is not None and self._boot_log_thread.is_alive()
            if running and not self._boot_log_stop_event.is_set() and not restart:
                return False
            old_thread = self._boot_log_thread if running else None
            self._boot_log_stop_event.set()
            self._boot_log_generation += 1
            generation = self._boot_log_generation
            if old_thread is not None:
                # The old worker owns and closes its channel. A small
                # coordinator waits off the UI thread before opening a new
                # stream, so restart never overlaps SSH log channels.
                restart_thread = threading.Thread(
                    target=self._restart_boot_log_stream,
                    args=(old_thread, client, generation),
                    name="RestartBootLogStream", daemon=True,
                )
                self._start_background_thread(restart_thread)
                return True
            self._boot_log_thread = self._new_boot_log_thread(client)
            try:
                self._start_background_thread(self._boot_log_thread)
            except Exception:
                self._boot_log_stop_event.set()
                self._boot_log_thread = None
                raise
        return True

    def _new_boot_log_thread(self, client):
        cancel = threading.Event()
        self._boot_log_stop_event = cancel
        return threading.Thread(
            target=self._run_boot_log_stream, args=(cancel, client),
            name="BootLogStreamWorker", daemon=True,
        )

    def _restart_boot_log_stream(self, old_thread, client, generation):
        old_thread.join(timeout=15)
        if old_thread.is_alive():
            self.messageGenerated.emit("日志通道仍在关闭，请稍后重新打开控制台。", "warning")
            return
        with self._boot_log_lock:
            if (self._disposed or generation != self._boot_log_generation
                    or getattr(self.ssh, "_client", None) is not client
                    or not self.ssh.connected):
                return
            self._boot_log_thread = self._new_boot_log_thread(client)
            try:
                self._start_background_thread(self._boot_log_thread)
            except RuntimeError:
                self._boot_log_stop_event.set()
                self._boot_log_thread = None

    def stop_boot_log_stream(self):
        """停止后台会话日志的流式推送，安全关闭 channel。"""
        self._boot_log_stop_event.set()
        with self._boot_log_lock:
            self._boot_log_generation += 1
            self._boot_log_channel = None
        # The worker owns channel.close().  Avoid doing transport cleanup on
        # the UI thread; its bounded recv timeout observes the stop event.

    def _run_boot_log_stream(self, cancel=None, client=None):
        """后台日志流式读取工作线程循环。"""
        import socket
        import codecs
        cancel = cancel if cancel is not None else self._boot_log_stop_event
        client = client if client is not None else getattr(self.ssh, "_client", None)
        if client is None or not getattr(self.ssh, "connected", False):
            return
        if cancel.is_set():
            return

        cmd = (
            "if pidof hcxdumptool >/dev/null 2>&1 || [ -f /tmp/.hcx_autocap.lock ]; then "
            "  touch /tmp/.hcx_autocap.stdout.log 2>/dev/null; "
            "  exec tail -f -n 50 /tmp/.hcx_autocap.stdout.log 2>/dev/null; "
            "else "
            "  LATEST=$(ls -1t /root/cap/script_*.log 2>/dev/null | head -n 1); "
            "  if [ -n \"$LATEST\" ] && [ -f \"$LATEST\" ]; then "
            "    exec tail -f -n 50 \"$LATEST\" 2>/dev/null; "
            "  else "
            "    touch /tmp/.hcx_autocap.stdout.log 2>/dev/null; "
            "    exec tail -f -n 50 /tmp/.hcx_autocap.stdout.log 2>/dev/null; "
            "  fi; "
            "fi"
        )
        try:
            chan = self.ssh.open_capture_stream(
                client, cmd, cancel, timeout=10
            )
        except Exception:
            return

        with self._boot_log_lock:
            stale = (cancel.is_set() or self._disposed
                     or getattr(self.ssh, "_client", None) is not client)
            if not stale:
                self._boot_log_channel = chan
        if stale:
            # Transport close can block. Never hold the lock also acquired by
            # UI stop/restart while releasing an obsolete channel.
            try:
                chan.close()
            except Exception as exc:
                LOGGER.debug("Close obsolete log channel failed: %s", type(exc).__name__)
            return

        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while (not cancel.is_set() and not self._disposed
                   and getattr(self.ssh, "_client", None) is client):
                if chan.exit_status_ready():
                    break
                try:
                    data = chan.recv(2048)
                    if not data:
                        break
                    text = decoder.decode(data)
                    if not cancel.is_set() and getattr(self.ssh, "_client", None) is client:
                        self.bootLogUpdated.emit(text)
                except socket.timeout:
                    continue
                except Exception:
                    break
        finally:
            try:
                chan.close()
            except Exception:
                pass
            with self._boot_log_lock:
                if self._boot_log_channel is chan:
                    self._boot_log_channel = None

    def refresh_boot_status(self):
        """在后台异步刷新开机自启状态。"""
        connection = getattr(self.ssh, "_client", None)
        controller = getattr(self.owner, "task_controller", None)
        if (self._disposed or connection is None or not self.ssh.connected
                or getattr(controller, "busy", False) is True):
            return False
        with self._boot_probe_lock:
            if self._is_probing_boot:
                return False
            self._is_probing_boot = True
            self._boot_connection = connection
        self.bootStatusChecking.emit()

        def _task():
            try:
                status = self.boot_manager.probe_boot_status()
                if not self._disposed and getattr(self.ssh, "_client", None) is connection and self.ssh.connected:
                    self._boot_status = status
                    self.bootStatusChanged.emit(status)
            except Exception as exc:
                LOGGER.warning("Probe boot status failed: %s", exc)
            finally:
                with self._boot_probe_lock:
                    self._is_probing_boot = False

        t = threading.Thread(target=_task, name="ProbeBootStatus", daemon=True)
        try:
            self._start_background_thread(t)
        except Exception:
            with self._boot_probe_lock:
                self._is_probing_boot = False
                if self._boot_connection is connection:
                    self._boot_connection = None
            raise
        return True

    def _verify_boot_script_started(self) -> bool:
        """在后台线程中验证抓包脚本是否已顺利拉起并处于运行状态。

        由于 OpenWrt 端脚本启动为后台异步任务，需要 1~2 秒完成初始化、检测射频及写入 /tmp/.hcx_autocap.lock，
        此处给予合理的验证窗口，确认真实状态后再行报告。
        """
        import time
        connection = getattr(self.ssh, "_client", None)
        started = False
        for _ in range(6):
            if self._disposed or not self.ssh.connected or getattr(self.ssh, "_client", None) is not connection:
                break
            time.sleep(0.5)
            status = self.boot_manager.probe_boot_status()
            if status.is_running:
                started = True
                self._boot_status = status
                self.bootStatusChanged.emit(status)
                break
        return started

    def _diagnose_boot_script_exit(self):
        """当抓包脚本未能持续运行时，读取远端会话日志分析具体原因并向用户提示。"""
        try:
            log_text = self.boot_manager.read_recent_session_log(max_lines=20)
            if "没有检测到空闲射频" in log_text or "当前无线均在使用中" in log_text:
                self.messageGenerated.emit(
                    "后台抓包未启动：路由器当前所有无线频段均正在发射 Wi-Fi 提供上网（未检测到空闲射频）。\n"
                    "后台抓包遵循【不干扰现有正常业务 Wi-Fi】安全原则，请在路由器后台先停用一个不用的无线频段，或切换到【前台抓包】使用接管模式。",
                    "warning"
                )
            elif log_text.strip():
                lines = [l.strip() for l in log_text.strip().splitlines() if l.strip()]
                last_line = lines[-1] if lines else ""
                self.messageGenerated.emit(f"后台抓包脚本未持续运行: {last_line}", "warning")
            else:
                self.messageGenerated.emit("后台抓包脚本未持续运行，请检查路由器无线状态与系统日志。", "warning")
        except Exception as exc:
            LOGGER.warning("Diagnose boot script exit failed: %s", exc)
            self.messageGenerated.emit(f"后台抓包未能保持运行：{plain_exception(exc)}", "warning")

    def start_boot_script(self):
        """异步手动启动后台抓包脚本。"""
        if self._reject_disposed():
            return False
        if self._other_router_task_active():return
        if self.is_busy:
            self.messageGenerated.emit("前台抓包正在运行中，前后台抓包互斥，无法启动后台抓包。", "warning")
            return

        def _task():
            try:
                self.messageGenerated.emit("正在启动后台抓包脚本（仅启用空闲射频）...", "info")
                startup_log = self.boot_manager.start_script()
                if startup_log:
                    self.bootLogUpdated.emit(startup_log)
                if self._verify_boot_script_started():
                    self.bootScriptStarted.emit()
                    self.messageGenerated.emit("后台脚本已运行；是否已开始抓包尚未确认，请查看后台会话日志。", "info")
                    self.poll_boot_log()
                else:
                    self._diagnose_boot_script_exit()
                    self.refresh_boot_status()
            except Exception as exc:
                self.messageGenerated.emit(f"启动后台抓包脚本失败：{plain_exception(exc)}", "error")
                self.refresh_boot_status()

        t = threading.Thread(target=_task, name="StartBootScript", daemon=True)
        self._start_background_thread(t)

    def install_and_start_boot_script(self):
        """异步安装部署自启脚本与服务，并在部署完成后立即启动抓包脚本。"""
        if self._reject_disposed():
            return False
        if self._other_router_task_active():return
        if self.is_busy:
            self.messageGenerated.emit("前台抓包正在运行中，前后台抓包互斥，无法启动后台抓包。", "warning")
            return
        if not self._boot_operation_lock.acquire(blocking=False):
            self.messageGenerated.emit("后台抓包部署操作正在进行中，请等待完成。", "warning")
            return

        def _task():
            try:
                self.messageGenerated.emit("正在部署自启脚本与系统服务...", "info")
                self.boot_manager.install_or_update()
                self.messageGenerated.emit("脚本部署完成，正在启动后台抓包脚本（仅启用空闲射频）...", "info")
                startup_log = self.boot_manager.start_script()
                if startup_log:
                    self.bootLogUpdated.emit(startup_log)
                if self._verify_boot_script_started():
                    self.bootScriptStarted.emit()
                    self.messageGenerated.emit("后台脚本已运行；是否已开始抓包尚未确认，请查看后台会话日志。", "info")
                    self.poll_boot_log()
                else:
                    self._diagnose_boot_script_exit()
                    self.refresh_boot_status()
            except Exception as exc:
                self.messageGenerated.emit(f"部署或启动脚本失败：{plain_exception(exc)}", "error")
                self.refresh_boot_status()
            finally:
                self._boot_operation_lock.release()

        t = threading.Thread(target=_task, name="InstallAndStartBootScript", daemon=True)
        try:
            self._start_background_thread(t)
        except BaseException:
            self._boot_operation_lock.release()
            raise

    def install_or_update_boot_service(self, enable_after: bool = False):
        """异步安装或更新自启脚本。可选在部署成功后直接开启自启。"""
        if self._reject_disposed():
            return False
        if not self._boot_operation_lock.acquire(blocking=False):
            self.messageGenerated.emit("后台抓包部署操作正在进行中，请等待完成。", "warning")
            return
        def _task():
            try:
                self.messageGenerated.emit("正在部署自启脚本与系统服务...", "info")
                self.boot_manager.install_or_update()
                if enable_after:
                    self.messageGenerated.emit("脚本与服务部署完成，正在开启开机自启...", "info")
                    self.boot_manager.set_autostart_enabled(True)
                    self.messageGenerated.emit("自启脚本部署完成并已开启开机自启！", "success")
                else:
                    self.messageGenerated.emit("自启脚本部署完成！", "success")
                self.refresh_boot_status()
            except Exception as exc:
                self.messageGenerated.emit(f"部署自启脚本失败：{plain_exception(exc)}", "error")
                self.refresh_boot_status()
            finally:
                self._boot_operation_lock.release()

        t = threading.Thread(target=_task, name="InstallBootService", daemon=True)
        try:
            self._start_background_thread(t)
        except BaseException:
            self._boot_operation_lock.release()
            raise

    def toggle_autostart(self, enabled: bool):
        """切换开机自启开关。"""
        if self._reject_disposed():
            return False
        def _task():
            try:
                action_str = "开启" if enabled else "关闭"
                self.messageGenerated.emit(f"正在{action_str}开机自启...", "info")
                self.boot_manager.set_autostart_enabled(enabled)
                self.messageGenerated.emit(f"已{action_str}开机自启", "success")
                self.refresh_boot_status()
            except Exception as exc:
                self.messageGenerated.emit(f"切换开机自启失败：{plain_exception(exc)}", "error")
                self.refresh_boot_status()

        self._start_background_thread(
            threading.Thread(target=_task, name="ToggleAutostart", daemon=True)
        )

    def uninstall_boot_service(self):
        """异步卸载自启服务。"""
        if self._reject_disposed():
            return False
        def _task():
            try:
                self.messageGenerated.emit("正在卸载开机自启服务...", "info")
                self.boot_manager.uninstall()
                self.messageGenerated.emit("已完全卸载自启服务与脚本", "success")
                self.refresh_boot_status()
            except Exception as exc:
                self.messageGenerated.emit(f"卸载失败：{plain_exception(exc)}", "error")
                self.refresh_boot_status()

        self._start_background_thread(
            threading.Thread(target=_task, name="UninstallBootService", daemon=True)
        )

    def stop_and_cleanup_capture(self):
        """异步结束并收尾后台抓包进程（安全封包、清理残留进程与监听接口）。"""
        if self._reject_disposed():
            return False
        def _task():
            try:
                self.stop_boot_log_stream()
                self.messageGenerated.emit("正在结束并收尾后台抓包操作...", "info")
                self.boot_manager.stop_and_cleanup_capture()
                import time
                for _ in range(6):
                    time.sleep(0.5)
                    status = self.boot_manager.probe_boot_status()
                    if not status.is_running:
                        self._boot_status = status
                        self.bootStatusChanged.emit(status)
                        break
                self.messageGenerated.emit("后台抓包已成功结束！抓包数据已安全保存至 /root/cap/ 目录。", "success")
                self.refresh_boot_status()
            except Exception as exc:
                self.messageGenerated.emit(f"收尾抓包失败：{plain_exception(exc)}", "error")
                self.refresh_boot_status()

        self._start_background_thread(
            threading.Thread(target=_task, name="StopAndCleanupCapture", daemon=True)
        )

    def pull_offline_artifacts(self, dest_dir: Optional[str] = None) -> list[str]:
        """从远端 /root/cap/ 拉取所有离线成果与日志到本地，返回成功拉取的文件绝对路径列表。"""
        target_dir = dest_dir or str(self.get_output_dir())
        from .capture_products import cap_product_note
        stable_captures = set()
        pulled = self.boot_manager.pull_offline_artifacts(target_dir, stable_captures=stable_captures)
        products = list(pulled)
        for filename in pulled:
            if Path(filename).suffix.lower() != ".pcapng":
                continue
            gen_cap = self.should_generate_cap()
            if filename in stable_captures:
                if gen_cap:
                    product, note = cap_product_note(filename, enabled=True)
                else:
                    product, note = None, "原始抓包已拉取并保存（未开启同时输出 CAP 格式）。"
            else:
                product, note = None, "CAP 未生成：原始包仍在变化或下载不完整，已保留，请停止抓包后重新拉取。"
            self.messageGenerated.emit(
                note,
                "success" if product or (filename in stable_captures and not gen_cap) else "warning"
            )
            if product is not None:
                products.append(str(product))
        return products

    def pull_offline_artifacts_async(self, dest_dir: Optional[str] = None):
        """异步从远端 /root/cap/ 拉取所有离线成果与日志到本地，并通过 Qt 信号在主线程通知完成。"""
        if self._reject_disposed():
            return False
        target_dir = dest_dir or str(self.get_output_dir())

        def _task():
            try:
                self.messageGenerated.emit("正在从路由器拉取离线抓包文件与日志...", "info")
                pulled = self.pull_offline_artifacts(target_dir)
                self.offlineArtifactsPulled.emit(pulled, target_dir)
            except Exception as exc:
                LOGGER.warning("Pull offline artifacts failed: %s", exc)
                self.offlinePullFailed.emit(str(exc))

        self._start_background_thread(
            threading.Thread(target=_task, name="PullOfflineArtifacts", daemon=True)
        )

    def analyze_offline_artifacts(self, dest_dir: Optional[str] = None) -> AutoCaptureDiagnosticReport:
        """调用分析引擎对本地成果目录中的离线抓包与日志进行智能健康诊断。"""
        target_dir = dest_dir or str(self.get_output_dir())
        return AutoCaptureLogAnalyzer.analyze_directory(target_dir)

    def analyze_offline_artifacts_async(self, dest_dir: Optional[str] = None):
        """在后台分析本地成果，避免大日志或抓包文件阻塞界面线程。"""
        if self._reject_disposed():
            return False
        return self.offline_analysis.start(dest_dir or str(self.get_output_dir()))

    def poll_resources(self, force: bool = False):
        """轻量探针读取内存与 Flash 剩余空间。若 force=True 则在连接建立时无条件查询一次。"""
        if self._disposed:
            return False
        if not force and not self.is_busy:
            return

        snapshot = getattr(self.owner, "openwrt_snapshot", None)
        conn_state = getattr(snapshot, "connection_state", None)
        if getattr(conn_state, "value", conn_state) != "connected":
            return

        def _query():
            try:
                cmd = (
                    "awk '/MemAvailable/ {avail=$2} /MemTotal/ {total=$2} END {printf \"%d:%d:\", avail/1024, total/1024}' /proc/meminfo; "
                    "df -k /root | tail -n 1 | awk '{printf \"%d:%d\\n\", $(NF-2)/1024, $(NF-4)/1024}'"
                )
                from .router_health_evidence import SAMPLE_COMMAND, accept_guard
                journal = getattr(self.runner, "operation_diagnostics", None)
                epoch = getattr(journal, "epoch", None)
                connection = getattr(self.ssh, "_client", None)
                res = self.runner.run("guard_probe", cmd + "\n" + SAMPLE_COMMAND, timeout=5)
                if res.exit_code == 0 and res.stdout:
                    parts = accept_guard(self.runner, res.stdout, epoch, connection).strip().split(":")
                    if len(parts) == 4:
                        mem_avail = int(parts[0])
                        mem_total = int(parts[1])
                        disk_avail = int(parts[2])
                        disk_total = int(parts[3])

                        level = "normal"
                        if mem_avail < 6 or disk_avail < 2:
                            level = "danger"
                        elif mem_avail < 12 or disk_avail < 5:
                            level = "warning"

                        self.resourceStatsUpdated.emit(mem_avail, mem_total, disk_avail, disk_total, level)

                        # 触发危险红线紧急停机保护！仅在真正前台抓包运行时执行停止
                        if level == "danger" and self.is_busy:
                            self.messageGenerated.emit(
                                f"【资源危险预警】远端内存({mem_avail}MB)或磁盘({disk_avail}MB)已逼近极限！触发紧急优雅停机保护...",
                                "error",
                            )
                            self.stop_all()
            except Exception as exc:
                LOGGER.debug("Guard probe failed: %s", exc)

        self._start_background_thread(
            threading.Thread(target=_query, name="GuardProbe", daemon=True)
        )

    def _poll_resources(self):
        self.poll_resources(force=False)

    def refresh_radio_idle_status(self):
        """Request one fresh read; overlapping requests are coalesced after cleanup."""
        return self._idle_refresh.request()

    def _on_snapshot_changed(self, snapshot):
        """连接状态变化时同步自启状态。"""
        if snapshot is None or not hasattr(snapshot, "connection_state"):
            self.stop_all()
            self._boot_status = None
            return

        state_val = getattr(snapshot.connection_state, "value", "")
        if state_val == "connected":
            connection = getattr(self.ssh, "_client", None)
            if connection is not self._boot_connection and self.refresh_boot_status():
                self._boot_connection = connection
        elif state_val in {"disconnected", "failed"}:
            self._boot_connection = None
            self.stop_all()
            self._boot_status = None
