# Linux 发布变体：linux_debian 与 linux_mint

路小管的 Linux 版有两个发布变体，共用同一套程序代码。更新通道已拆分：
`linux_debian` 走 `linux_debian-x64` 通道，`linux_mint` 走 `linux_mint-x64`
通道，发布一边的包不会顶掉另一边的更新位。签名清单里的平台标识仍是
`linux-x64`（已发布客户端严格校验这个值，不能改），变体写在签名清单的
`variant` 字段、包内基线 `resources/app-update-baseline.json` 的 `variant`
字段和包内更新配置的清单地址里，客户端按自己包里的变体查对应通道并校验
清单变体一致。拆分前的旧客户端和旧包没有变体字段，一律按 Debian 处理：
旧的 `?platform=linux-x64` 请求和旧通道键 `channel/linux-x64/*` 归
`linux_debian`，旧客户端继续收到 Debian 更新，更新到新包后自动切到
`linux_debian-x64` 通道。变体还决定构建主机准入、打包配置文件、构建目录
和压缩包命名。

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

整包自动更新的运行时准入按变体放行：`linux_debian` 包只在 Debian 12/13
（私有 Python 3.10.22+ 或 Debian 13 系统 Python 3.13）启用更新，
`linux_mint` 包只在 Linux Mint 21/22（Mint 构建的系统 Python 3.10.12
起）启用更新；包变体以包内基线 `variant` 为准，缺失按旧 Debian 包处理，
写错或基线损坏时更新降级为不可用、不崩启动。内测码/alpha 与正式版走
同一准入门。

发布时四方对账，任一不一致在切通道前拒绝：发布描述的 `variant`、
包内基线 `variant`、压缩包文件名的变体标签段（整段匹配，子串不算）、
包内更新配置 `resources/app-update-channel.json` 清单地址的通道标识。
描述的 `platform` 只允许 `win-x64`/`linux-x64`，通道标识
（如 `linux_mint-x64`）不能写进描述。`mint_compatibility` 为
`linux-mint-22-only` 或未知构建主机的 Mint 包不能发进 Mint 21/22
共用通道，发布会显式拦截；只有 `linux-mint-21-and-22` 可发布。

旧客户端兼容：Debian 发布时同步把 GitHub 旧通道资产
`linux-x64-stable.json`/`linux-x64-alpha.json` 切到同一份 Debian
签名清单，并退役旧 `app-linux-x64-*` 发布；无代理的旧客户端因此
不断更。Cloudflare 网关优先读新键 `channel/linux_debian-x64/*.json`，
新键尚不存在时回退读旧键 `channel/linux-x64/*.json`（仅 Debian）；
新键写入后旧键不再被读、无需迁移。远端共六个槽：Windows、
linux_debian、linux_mint 各正式版/alpha 一版。

变体定义集中在 `scripts/linux_variants.py`；主机准入在
`scripts/linux_runtime_check.py`（`--variant`）。CI：
`.github/workflows/linux_debian-platform.yml` 与
`.github/workflows/linux_mint-platform.yml`（手动触发）。
