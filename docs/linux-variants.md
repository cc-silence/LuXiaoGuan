# Linux 发布变体：linux_debian 与 linux_mint

路小管的 Linux 版有两个发布变体，共用同一套程序代码和同一内部更新平台
标识 `linux-x64`（更新清单、基线目录和已发布客户端的校验都按这个标识，
不能改）。变体只决定构建主机准入、打包配置文件、构建目录和压缩包命名。

| 变体 | 目标系统 | 构建环境 | 压缩包命名 |
| --- | --- | --- | --- |
| `linux_debian` | Debian 12/13 x86-64 | WSL `RouterManager-Debian12`，私有 Python 3.10.22+（或 Debian 13 系统 Python 3.13 / Qt 6.8.2） | `LuXiaoGuan_v<版本>_linux_debian-x64_<时间>.zip` |
| `linux_mint` | Linux Mint 21/22 x86-64 | WSL `Ubuntu-22.04`（Mint 21 底子，glibc 2.35），系统 Python 3.10；在 Ubuntu 24.04（Mint 22 底子）上构建的包只保证 Mint 22，不保证 Mint 21 | `LuXiaoGuan_v<版本>_linux_mint-x64_<时间>.zip` |

`linux_debian` 是原先无后缀的 Linux 版改名而来，包内文件与改名前一致；
改名前的构建目录 `build/debian12/releases` 仍可被清理逻辑识别，不会被
新变体的构建误删。两个变体的依赖钉版完全相同
（`requirements-linux_debian.txt` 与 `requirements-linux_mint.txt`），
PyInstaller 配置除首行说明外完全相同
（`RouterManager-linux_debian.spec` 与 `RouterManager-linux_mint.spec`）。

## 构建

在 Windows 上同步源码到 WSL 并构建、把 ZIP 拷回 `dist/`：

```powershell
python scripts/build_linux_wsl_fast.py                  # linux_debian（默认）
python scripts/build_linux_wsl_fast.py --variant linux_mint
```

`linux_mint` 首次构建前，在 WSL `Ubuntu-22.04` 里准备虚拟环境
（不改系统 Python、不需要 sudo）：

```bash
python3 -m venv ~/routermanager-linux_mint-build/venv
~/routermanager-linux_mint-build/venv/bin/python -m pip install -r requirements-linux_mint-ci.txt
```

终端原生库 `bin/router_terminal/libroutermanager_terminal.so` 在每个构建
环境里用对应 Qt 6.3.2 SDK 单独编译并冒烟验证：

```bash
python scripts/build_linux_terminal.py --variant linux_mint --qt-prefix <Qt-6.3.2-gcc_64>
python scripts/build_linux_release.py --build --variant linux_mint
python scripts/accept_linux_release.py --variant linux_mint --candidate-report <report.json>
```

变体定义集中在 `scripts/linux_variants.py`；主机准入在
`scripts/linux_runtime_check.py`（`--variant`）。CI：
`.github/workflows/linux_debian-platform.yml` 与
`.github/workflows/linux_mint-platform.yml`（手动触发）。
