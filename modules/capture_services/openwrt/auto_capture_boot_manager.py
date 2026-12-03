"""OpenWrt 自动抓包开机自启服务与离线成果管理。

遵循原则：
1. 采用标准 OpenWrt 服务脚本 /etc/init.d/luxiaoguan-autocap，不修改 /etc/rc.local；
2. 远端与前台产物一律落盘至 /root/cap/（Flash 持久化 overlay），严禁使用 /tmp；
3. 本地与远端脚本版本比对，支持一键更新；
4. SFTP 拉取离线成果与会话日志，提供状态与异常取消保护。
"""

from dataclasses import dataclass
from pathlib import Path
import base64
import posixpath
import re
import sys
import time

# 兼容直接从命令行独立运行该文件
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from modules.capture_services.capture_logging import LOGGER
from modules.capture_services.openwrt.boot_script_probe import BOOT_SCRIPT_RUNNING_PROBE
from modules.config_manager import BASE_DIR

REMOTE_SCRIPT_PATH = "/root/hcx_autocap.sh"
REMOTE_SERVICE_PATH = "/etc/init.d/luxiaoguan-autocap"
REMOTE_CAP_DIR = "/root/cap"
SERVICE_NAME = "luxiaoguan-autocap"

SERVICE_INIT_SCRIPT = """#!/bin/sh /etc/rc.common

START=99
STOP=10

# 注意：切勿在此定义 USE_PROCD=0，因为 /etc/rc.common 使用 [ -n "$USE_PROCD" ] 判断，
# 只要变量非空就会强制作为 procd 托管并覆盖重写 start() 为 start_service()，导致启动空转。

boot() {
    # 开机自启入口：后台延迟 15 秒拉起，确保系统网络环境、无线驱动与系统服务完全初始化稳定
    (
        logger -t luxiaoguan-autocap "Boot detected: waiting 15s startup delay before launching capture..."
        sleep 15
        start
    ) >/dev/null 2>&1 &
}

start() {
    SCRIPT=""
    if [ -f /root/hcx_autocap.sh ]; then
        SCRIPT="/root/hcx_autocap.sh"
    elif [ -f /root/autocap.sh ]; then
        SCRIPT="/root/autocap.sh"
    fi
    if [ -z "$SCRIPT" ]; then
        logger -t luxiaoguan-autocap "Error: capture script not found (/root/hcx_autocap.sh or /root/autocap.sh)"
        return 1
    fi
    chmod +x "$SCRIPT"
    export PATH="/root/.luxiaoguan-tools/bin:/root/.winbox-tools/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"

    LOCK="/tmp/.hcx_autocap.lock"
    if [ -f "$LOCK" ]; then
        PID=$(cat "$LOCK" 2>/dev/null)
        if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
            logger -t luxiaoguan-autocap "Already running with PID $PID"
            return 0
        fi
    fi

    # 以后台守护方式启动，脱离控制终端防止 SIGHUP 导致进程随启动脚本退出
    # VIEW=on 输出实时跳频仪表盘至内存文件系统 /tmp/.hcx_autocap.stdout.log (hcx_autocap.sh 内置 64KB 滚动保护)
    OUT_LOG="/tmp/.hcx_autocap.stdout.log"
    : > "$OUT_LOG" 2>/dev/null
    if [ -x /usr/bin/nohup ]; then
        VIEW=on nohup /bin/sh "$SCRIPT" </dev/null >"$OUT_LOG" 2>&1 &
    else
        ( trap '' HUP; VIEW=on /bin/sh "$SCRIPT" </dev/null >"$OUT_LOG" 2>&1 ) &
    fi
    logger -t luxiaoguan-autocap "Started $SCRIPT in background"
}

stop() {
    LOCK="/tmp/.hcx_autocap.lock"
    if [ -f "$LOCK" ]; then
        PID=$(cat "$LOCK" 2>/dev/null)
        if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
            kill -TERM "$PID" 2>/dev/null
            WAIT=0
            while [ "$WAIT" -lt 15 ]; do
                kill -0 "$PID" 2>/dev/null || break
                sleep 1
                WAIT=$((WAIT + 1))
            done
            if kill -0 "$PID" 2>/dev/null; then
                kill -9 "$PID" 2>/dev/null
            fi
        fi
        rm -f "$LOCK"
    fi
    # 兜底清理残留 monitor 接口
    for d in $(ls /sys/class/net 2>/dev/null | grep -E '^hcxmon[0-9]+'); do
        iw dev "$d" del >/dev/null 2>&1
    done
}
"""


@dataclass(frozen=True)
class AutoCaptureBootStatus:
    """开机自启与脚本版本状态快照。"""

    installed: bool = False
    service_installed: bool = False
    autostart_enabled: bool = False
    is_running: bool = False
    remote_script_exists: bool = False
    remote_script_path: str = "/root/hcx_autocap.sh"
    remote_version: str = ""
    local_version: str = ""
    has_update: bool = False
    error_message: str = ""


def get_local_script_path() -> Path:
    """定位本地内置的 hcx_autocap.sh 脚本路径。"""
    from modules.platform_services.bundled_tools import bundled_tools
    return bundled_tools(BASE_DIR) / "scripts" / "hcx_autocap.sh"


def read_local_script_content() -> str:
    """读取本地内置脚本内容。"""
    path = get_local_script_path()
    if not path.is_file():
        raise FileNotFoundError(f"本地抓包脚本不存在: {path}")
    return path.read_text(encoding="utf-8")


def read_local_script_version() -> str:
    """解析本地内置脚本头部 SCRIPT_VER 常量。"""
    try:
        content = read_local_script_content()
        match = re.search(r'(?m)^SCRIPT_VER=["\']?([^"\']+)["\']?', content)
        if match:
            return match.group(1).strip()
    except Exception as exc:
        LOGGER.warning("Failed to read local script version: %s", exc)
    return "v2610"


class AutoCaptureBootManager:
    """管理 OpenWrt 端 /root/ 抓包脚本及 /etc/init.d/ 自启服务。"""

    def __init__(self, command_runner, ssh_client, device_provider=None):
        self.runner = command_runner
        self.ssh = ssh_client
        self.device_provider = device_provider

    def _ensure_compatible_engine(self, cancel_event=None):
        if self.device_provider is None:return
        from .hcx_compat_runtime import ensure_compatible_engine
        ensure_compatible_engine(self.runner,self.ssh,self.device_provider(),cancel_event)

    def probe_boot_status(self, cancel_event=None) -> AutoCaptureBootStatus:
        """轻量探针检测远端自启与脚本状态。"""
        local_ver = read_local_script_version()
        cmd = (
            "R_PATH=\"\"; "
            "if [ -f /root/hcx_autocap.sh ]; then R_PATH=\"/root/hcx_autocap.sh\"; "
            "elif [ -f /root/autocap.sh ]; then R_PATH=\"/root/autocap.sh\"; fi; "
            "if [ -n \"$R_PATH\" ]; then "
            "R_VER=$(awk -F= '$1==\"SCRIPT_VER\"{gsub(/[ \"\\x27]/, \"\", $2); print $2; exit}' \"$R_PATH\" 2>/dev/null); "
            "[ -z \"$R_VER\" ] && R_VER=$(head -n 60 \"$R_PATH\" 2>/dev/null | grep -m 1 '^SCRIPT_VER=' | tr -cd '0-9a-zA-Z._' | sed 's/^SCRIPT_VER//'); "
            "R_EXIST=1; "
            "else R_VER=\"\"; R_EXIST=0; fi; "
            "[ -f /etc/init.d/luxiaoguan-autocap ] && S_INSTALLED=1 || S_INSTALLED=0; "
            "ls /etc/rc.d/S*luxiaoguan-autocap >/dev/null 2>&1 && S_ENABLED=1 || S_ENABLED=0; "
            + BOOT_SCRIPT_RUNNING_PROBE +
            "printf '__AUTOCAP_STATUS__:%s:%s:%s:%s:%s:%s\\n' \"$R_EXIST\" \"$R_VER\" \"$S_INSTALLED\" \"$S_ENABLED\" \"$R_RUNNING\" \"$R_PATH\""
        )
        res = self.runner.run("probe_autocap_status", cmd, timeout=12, cancel_event=cancel_event)
        if res.cancelled or res.timed_out or res.exit_code != 0:
            err = "探测超时" if res.timed_out else ("已取消" if res.cancelled else res.stderr or "执行失败")
            return AutoCaptureBootStatus(local_version=local_ver, error_message=err)

        match = re.search(r"__AUTOCAP_STATUS__:(\d):([^:]*):(\d):(\d):(\d):?([^\r\n]*)", res.stdout or "")
        if not match:
            return AutoCaptureBootStatus(local_version=local_ver, error_message="探针输出解析失败")

        r_exist = match.group(1) == "1"
        r_ver = match.group(2).strip()
        s_installed = match.group(3) == "1"
        s_enabled = match.group(4) == "1"
        r_running = match.group(5) == "1"
        r_path = (match.group(6) or "").strip() or "/root/hcx_autocap.sh"

        has_update = False
        if r_exist and r_ver and local_ver:
            has_update = r_ver != local_ver

        return AutoCaptureBootStatus(
            installed=s_installed and r_exist,
            service_installed=s_installed,
            autostart_enabled=s_enabled,
            is_running=r_running,
            remote_script_exists=r_exist,
            remote_script_path=r_path,
            remote_version=r_ver,
            local_version=local_ver,
            has_update=has_update,
        )

    def _upload_file(self, remote_path: str, content: str | bytes, mode: int = 0o755, cancel_event=None) -> None:
        """安全上传文件到远端：优先 SFTP；若 SFTP 不可用，自动降级为 base64 分片写入。"""
        data = content.encode("utf-8") if isinstance(content, str) else content

        # 1. 尝试 SFTP
        try:
            with self.ssh.transfer(cancel_event, timeout=30):
                sftp = self.ssh.open_sftp(timeout=10, cancel_event=cancel_event)
                sftp.get_channel().settimeout(10)
                with sftp.open(remote_path, "wb") as f:
                    f.write(data)
                sftp.chmod(remote_path, mode)
                return
        except Exception as exc:
            LOGGER.info("SFTP upload to %s failed (%s), fallback to base64 chunked upload", remote_path, exc)

        # 2. 降级为分片写入，彻底规避命令行溢出与 stdin 缺失
        rm_res = self.runner.run("rm_target", f"rm -f {remote_path}", timeout=10, cancel_event=cancel_event)
        if rm_res.cancelled:
            raise InterruptedError("上传已被用户取消。")

        # 探测路由器是否支持 base64 命令
        check_b64 = self.runner.run(
            "check_b64",
            "if command -v base64 >/dev/null 2>&1; then echo base64; else echo none; fi",
            timeout=10,
            cancel_event=cancel_event,
        )
        if check_b64.cancelled:
            raise InterruptedError("上传已被用户取消。")
        use_base64 = (check_b64.stdout or "").strip() == "base64"

        if use_base64:
            b64_str = base64.b64encode(data).decode("ascii")
            chunk_size = 4096
            total_chunks = (len(b64_str) + chunk_size - 1) // chunk_size

            for i in range(total_chunks):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("上传已被用户取消。")
                chunk = b64_str[i * chunk_size : (i + 1) * chunk_size]
                append_cmd = f"printf '%s' '{chunk}' | base64 -d >> {remote_path}"
                res = self.runner.run("upload_chunk", append_cmd, timeout=15, cancel_event=cancel_event)
                if res.cancelled:
                    raise InterruptedError("上传已被用户取消。")
                if res.exit_code != 0:
                    err = (res.stderr or res.stdout or "").strip()
                    hint = "（提示：路由器精简环境缺少命令，建议在页面中点击“一键安装抓包依赖”以安装“文件传输(SFTP)”服务）" if "not found" in err else ""
                    raise RuntimeError(f"写入分片 {i + 1}/{total_chunks} 失败: {err} {hint}".strip())
        else:
            # POSIX printf '%b' 八进制转义，BusyBox/ash 原生内置，无需外部 base64 工具
            # 每 1024 字节转为八进制 (\0xxx)，保证单条 shell 命令请求远低于 Dropbear 缓冲区限制
            step = 1024
            total_chunks = max(1, (len(data) + step - 1) // step)
            for i in range(total_chunks):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("上传已被用户取消。")
                chunk = data[i * step : (i + 1) * step]
                encoded = "".join(f"\\0{byte:03o}" for byte in chunk)
                append_cmd = f"printf '%b' '{encoded}' >> {remote_path}"
                res = self.runner.run("upload_chunk", append_cmd, timeout=15, cancel_event=cancel_event)
                if res.cancelled:
                    raise InterruptedError("上传已被用户取消。")
                if res.exit_code != 0:
                    err = (res.stderr or res.stdout or "").strip()
                    hint = "（提示：路由器精简环境缺少命令，建议在页面中点击“一键安装抓包依赖”以安装“文件传输(SFTP)”服务）" if "not found" in err else ""
                    raise RuntimeError(f"写入分片 {i + 1}/{total_chunks} 失败: {err} {hint}".strip())

        chmod_res = self.runner.run("chmod_target", f"chmod {oct(mode)[2:]} {remote_path}", timeout=10, cancel_event=cancel_event)
        if chmod_res.exit_code != 0:
            raise RuntimeError(f"设置文件权限失败: {chmod_res.stderr or chmod_res.stdout}")

    def install_or_update(self, cancel_event=None) -> None:
        """上传/更新 /root/hcx_autocap.sh 并部署 /etc/init.d/luxiaoguan-autocap。"""
        self._ensure_compatible_engine(cancel_event)
        script_content = read_local_script_content()
        # 确保目录存在
        mkdir_res = self.runner.run(
            "mkdir_root_cap",
            "mkdir -p /root/cap /etc/init.d",
            timeout=10,
            cancel_event=cancel_event,
        )
        if mkdir_res.exit_code != 0:
            raise RuntimeError(f"创建目录失败: {mkdir_res.stderr or mkdir_res.stdout}")

        # 上传 /root/hcx_autocap.sh
        self._upload_file(REMOTE_SCRIPT_PATH, script_content, mode=0o755, cancel_event=cancel_event)

        # 写入 /etc/init.d/luxiaoguan-autocap
        self._upload_file(REMOTE_SERVICE_PATH, SERVICE_INIT_SCRIPT, mode=0o755, cancel_event=cancel_event)

    def set_autostart_enabled(self, enable: bool, cancel_event=None) -> None:
        """设置开机自启开关状态。"""
        action = "enable" if enable else "disable"
        link_cmd = "[ ! -f /root/hcx_autocap.sh ] && [ -f /root/autocap.sh ] && ln -sf /root/autocap.sh /root/hcx_autocap.sh 2>/dev/null; "
        cmd = f"{link_cmd}chmod +x /etc/init.d/{SERVICE_NAME} 2>/dev/null; /etc/init.d/{SERVICE_NAME} {action}"
        res = self.runner.run(
            f"autocap_set_{action}",
            cmd,
            timeout=15,
            cancel_event=cancel_event,
        )
        if res.cancelled:
            raise InterruptedError("设置开机自启已取消。")
        if res.timed_out or res.exit_code != 0:
            raise RuntimeError(f"设置开机自启失败: {res.stderr or res.stdout}")

    def uninstall(self, cancel_event=None) -> None:
        """完全卸载自启服务与抓包脚本。保留 /root/cap/ 成果文件。"""
        cmd = (
            f"/etc/init.d/{SERVICE_NAME} stop 2>/dev/null; "
            f"/etc/init.d/{SERVICE_NAME} disable 2>/dev/null; "
            f"rm -f /etc/init.d/{SERVICE_NAME} /etc/rc.d/S*{SERVICE_NAME} {REMOTE_SCRIPT_PATH} /tmp/.hcx_autocap.*"
        )
        res = self.runner.run("uninstall_autocap", cmd, timeout=20, cancel_event=cancel_event)
        if res.cancelled:
            raise InterruptedError("卸载已取消。")
        if res.timed_out or res.exit_code != 0:
            raise RuntimeError(f"卸载失败: {res.stderr or res.stdout}")

    def start_script(self, cancel_event=None) -> str:
        """手动启动后台抓包脚本，启用 VIEW=on 捕获启动与实时运行输出。"""
        self._ensure_compatible_engine(cancel_event)
        cmd = (
            "SCRIPT=\"\"; "
            "if [ -f /root/hcx_autocap.sh ]; then SCRIPT=\"/root/hcx_autocap.sh\"; "
            "elif [ -f /root/autocap.sh ]; then SCRIPT=\"/root/autocap.sh\"; fi; "
            "if [ -z \"$SCRIPT\" ]; then "
            "  echo 'Error: 抓包脚本不存在' >&2; exit 1; "
            "fi; "
            "chmod +x \"$SCRIPT\"; "
            "export PATH=\"/root/.luxiaoguan-tools/bin:/root/.winbox-tools/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH\"; "
            "LOCK='/tmp/.hcx_autocap.lock'; "
            "OUT_LOG='/tmp/.hcx_autocap.stdout.log'; "
            "if [ -f \"$LOCK\" ]; then "
            "  PID=$(cat \"$LOCK\" 2>/dev/null); "
            "  if [ -n \"$PID\" ] && kill -0 \"$PID\" 2>/dev/null; then "
            "    if [ -f \"$OUT_LOG\" ] && [ -s \"$OUT_LOG\" ]; then "
            "      echo \"抓包脚本已在运行中 (PID=$PID)\"; "
            "      tail -c 65536 \"$OUT_LOG\" 2>/dev/null; "
            "      exit 0; "
            "    fi; "
            "    kill -TERM \"$PID\" 2>/dev/null; "
            "    wait_count=0; "
            "    while kill -0 \"$PID\" 2>/dev/null && [ \"$wait_count\" -lt 10 ]; do sleep 1; wait_count=$((wait_count+1)); done; "
            "    if kill -0 \"$PID\" 2>/dev/null; then echo \"Existing capture is still stopping\" >&2; exit 1; fi; "
            "  fi; "
            "fi; "
            ": > \"$OUT_LOG\" || exit 1; "
            "if [ -x /usr/bin/nohup ]; then "
            "  VIEW=on nohup /bin/sh \"$SCRIPT\" </dev/null >> \"$OUT_LOG\" 2>&1 & "
            "else "
            "  ( trap '' HUP; VIEW=on /bin/sh \"$SCRIPT\" </dev/null >> \"$OUT_LOG\" 2>&1 ) & "
            "fi; "
            "LOCK='/tmp/.hcx_autocap.lock'; "
            "OUT_LOG='/tmp/.hcx_autocap.stdout.log'; "
            "i=0; "
            "while [ $i -lt 8 ]; do "
            "  sleep 0.5; "
            "  i=$((i + 1)); "
            "  if [ -f \"$LOCK\" ]; then "
            "    PID=$(cat \"$LOCK\" 2>/dev/null); "
            "    if [ -n \"$PID\" ] && ! kill -0 \"$PID\" 2>/dev/null; then break; fi; "
            "  fi; "
            "  if grep -q '正在并行抓包\\|没有检测到空闲射频\\|全部抓包进程未能运行\\|退出码:' \"$OUT_LOG\" 2>/dev/null; then "
            "    break; "
            "  fi; "
            "done; "
            "if [ -f \"$OUT_LOG\" ]; then tail -c 65536 \"$OUT_LOG\" 2>/dev/null; fi"
        )
        res = self.runner.run("start_autocap_script", cmd, timeout=20, cancel_event=cancel_event)
        if res.cancelled:
            raise InterruptedError("启动抓包脚本已取消。")
        if res.timed_out or res.exit_code != 0:
            raise RuntimeError(f"启动抓包脚本失败: {res.stderr or res.stdout}")
        return (res.stdout or "").strip()

    def start_service(self, cancel_event=None) -> None:
        """手动启动后台自启抓包服务。"""
        self.start_script(cancel_event=cancel_event)

    def stop_service(self, cancel_event=None) -> None:
        """手动停止后台自启抓包服务。"""
        cmd = f"/etc/init.d/{SERVICE_NAME} stop"
        res = self.runner.run("stop_autocap_service", cmd, timeout=25, cancel_event=cancel_event)
        if res.cancelled:
            raise InterruptedError("停止服务已取消。")
        if res.timed_out or res.exit_code != 0:
            raise RuntimeError(f"停止服务失败: {res.stderr or res.stdout}")

    def stop_and_cleanup_capture(self, cancel_event=None) -> None:
        """收尾并结束后台抓包：优雅收尾、安全封包、强力清理残留进程与监听接口（与启动脚本时的收尾规范完全一致）。"""
        cmd = (
            "LOCK='/tmp/.hcx_autocap.lock'; "
            "if [ -f \"$LOCK\" ]; then "
            "  PID=$(cat \"$LOCK\" 2>/dev/null); "
            "  if [ -n \"$PID\" ] && kill -0 \"$PID\" 2>/dev/null; then "
            "    kill -TERM \"$PID\" 2>/dev/null; "
            "    WAIT=0; "
            "    while [ \"$WAIT\" -lt 10 ]; do "
            "      kill -0 \"$PID\" 2>/dev/null || break; "
            "      sleep 1; "
            "      WAIT=$((WAIT + 1)); "
            "    done; "
            "    if kill -0 \"$PID\" 2>/dev/null; then kill -9 \"$PID\" 2>/dev/null; fi; "
            "  fi; "
            "fi; "
            "stale_pids=$(ps w 2>/dev/null | grep 'hcxdumptool' | grep -v grep | awk '{print $1}'); "
            "if [ -n \"$stale_pids\" ]; then "
            "  for p in $stale_pids; do kill -TERM \"$p\" 2>/dev/null; done; "
            "  sleep 1; "
            "  for p in $stale_pids; do kill -KILL \"$p\" 2>/dev/null; done; "
            "fi; "
            "for d in $(ls /sys/class/net 2>/dev/null | grep -E '^hcxmon[0-9]+'); do "
            "  iw dev \"$d\" del >/dev/null 2>&1; "
            "done; "
            "rm -f /tmp/.hcx_autocap.* /tmp/.hcx_*.pid"
        )
        res = self.runner.run("stop_and_cleanup_capture", cmd, timeout=25, cancel_event=cancel_event)
        if res.cancelled:
            raise InterruptedError("结束并收尾抓包已取消。")
        if res.timed_out or res.exit_code != 0:
            raise RuntimeError(f"收尾抓包失败: {res.stderr or res.stdout}")

    def pull_offline_artifacts(self, local_dest_dir: str, cancel_event=None, *, stable_captures=None) -> list[str]:
        """通过 SFTP 从 /root/cap/ 拉取所有 .pcapng 原始包与日志到本地 PC。"""
        local_path = Path(local_dest_dir)
        local_path.mkdir(parents=True, exist_ok=True)

        # 检查 /root/cap 目录
        check_res = self.runner.run(
            "list_cap_files",
            "ls -1 /root/cap 2>/dev/null",
            timeout=15,
            cancel_event=cancel_event,
        )
        if check_res.cancelled:
            raise InterruptedError("拉取已取消。")
        if check_res.exit_code != 0:
            return []

        filenames = [line.strip() for line in (check_res.stdout or "").splitlines() if line.strip()]
        target_files = [f for f in filenames if f.endswith(".pcapng") or f.endswith(".log") or f.endswith(".txt")]
        if not target_files:
            return []

        pulled_files = []
        with self.ssh.transfer(cancel_event, timeout=300):
            sftp = self.ssh.open_sftp(timeout=15, cancel_event=cancel_event)
            sftp.get_channel().settimeout(15)
            for fname in target_files:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("拉取文件已取消。")
                if Path(fname).name != fname or any(char in fname for char in ("/", "\\", ":")):
                    continue
                from .result_converter import unique_result_path
                from uuid import uuid4
                remote_file = posixpath.join(REMOTE_CAP_DIR, fname)
                dest_file = unique_result_path(local_path, Path(fname).stem, Path(fname).suffix)
                temp_file = dest_file.with_name(dest_file.name + "." + uuid4().hex + ".part")
                try:
                    before = sftp.stat(remote_file)
                    sftp.get(remote_file, str(temp_file))
                    after = sftp.stat(remote_file)
                    if temp_file.exists():
                        stable = before.st_size == after.st_size == temp_file.stat().st_size
                        stable = stable and getattr(before, "st_mtime", None) == getattr(after, "st_mtime", None)
                        temp_file.rename(dest_file)
                        pulled_files.append(str(dest_file))
                        if stable and stable_captures is not None:
                            stable_captures.add(str(dest_file))
                except Exception as exc:
                    LOGGER.warning("Pull file %s failed: %s", fname, exc)
                    if temp_file.exists():
                        try:
                            temp_file.unlink()
                        except Exception:
                            pass
        return pulled_files


    def clear_remote_capture_artifacts(self, cancel_event=None) -> tuple[bool, str]:
        """安全清空路由器 /root/cap/ 目录下的所有抓包与日志文件。"""
        status = self.probe_boot_status(cancel_event=cancel_event)
        if status.is_running:
            return False, "检测到后台抓包任务正在运行，已终止清理操作以防数据丢失。"

        cmd = (
            "mkdir -p /root/cap && "
            "rm -f /root/cap/*.pcapng /root/cap/*.cap /root/cap/*.log /root/cap/*.txt 2>/dev/null; "
            "echo CLEAR_OK"
        )
        res = self.runner.run("clear_cap_dir", cmd, timeout=15, cancel_event=cancel_event)
        if res.cancelled:
            return False, "清理操作已取消。"
        if res.exit_code != 0 or "CLEAR_OK" not in (res.stdout or ""):
            return False, f"清空抓包目录失败: {res.stderr or res.stdout}"
        return True, "已成功清空路由器抓包目录 (/root/cap/)。"

    def read_recent_session_log(self, max_lines: int = 35, cancel_event=None) -> str:
        """读取远端最新的抓包会话日志末尾文本。"""
        max_lines = max(1, min(int(max_lines), 200))
        cmd = (
            "if [ -f /tmp/.hcx_autocap.stdout.log ] && [ -s /tmp/.hcx_autocap.stdout.log ]; then "
            f"  tail -c 65536 /tmp/.hcx_autocap.stdout.log | tail -n {max_lines} 2>/dev/null; "
            "else "
            "  LATEST=$(ls -1t /root/cap/script_*.log 2>/dev/null | head -n 1); "
            f"  if [ -n \"$LATEST\" ] && [ -f \"$LATEST\" ]; then tail -c 65536 \"$LATEST\" | tail -n {max_lines} 2>/dev/null; fi; "
            "fi"
        )
        res = self.runner.run("read_autocap_log", cmd, timeout=6, cancel_event=cancel_event)
        return (res.stdout or "").strip()


if __name__ == "__main__":
    print(f"本地内置抓包脚本: {get_local_script_path()}")
    print(f"本地脚本版本: {read_local_script_version()}")
