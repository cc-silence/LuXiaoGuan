"""Explorer navigation helpers; desktop shortcuts live in desktop_shortcut."""
from pathlib import Path
import os
import shutil
import sys



def open_folder_in_explorer(directory, *, on_error=None, create=True):
    """在资源管理器中打开指定目录，默认自动创建；定位已有文件时传 create=False。

    返回值：是否已提交打开请求；Linux 后续启动失败通过 on_error 回报。
    副作用：可能创建目录并打开资源管理器窗口。
    """
    path = Path(directory).expanduser().resolve()
    if create:
        path.mkdir(parents=True, exist_ok=True)
    elif not path.is_dir():
        raise FileNotFoundError("目录不存在或无法访问。")
    if os.name == "nt":
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
    from .desktop_launcher import launch_desktop_command

    for program in ("xdg-open", "gio"):
        executable = shutil.which(program)
        if not executable:
            continue
        command = [executable, "open", str(path)] if program == "gio" else [executable, str(path)]
        try:
            return launch_desktop_command(command, on_error)
        except OSError:
            continue
    raise OSError("未找到可用的 Linux 文件管理器（需要 xdg-open 或 gio）。")


def open_download_location(filename, *, on_error=None):
    """定位已下载文件，不创建目录。"""
    path = Path(filename)
    if not path.is_file():
        raise FileNotFoundError("下载文件不存在，请重新下载。")
    if sys.platform == "win32":
        select_file_in_explorer(path)
        return True
    return open_folder_in_explorer(path.parent, on_error=on_error, create=False)


def select_file_in_explorer(filename):
    """校验现有文件后以 Explorer 原生参数定位；不创建或回退到其他目录。"""

    from PySide6.QtCore import QProcess

    path = Path(filename).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"文件不存在：{path}，请重新选择文件。")
    process = QProcess()
    process.setProgram("explorer.exe")
    # Explorer 的逗号是命令语法，必须与带引号的路径连续传入。
    process.setNativeArguments(f'/select,"{path}"')
    started, _pid = process.startDetached()
    if not started:
        raise OSError(f"无法打开文件所在位置：{path}，请检查资源管理器。")
