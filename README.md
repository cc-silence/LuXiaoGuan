# 路小管

OpenWrt 路由器桌面管理工具，提供路由器登录、无线信号配置、无线桥接、抓包、文件管理和终端功能。

## 项目定位与使用边界

路小管是一款**自己路由器的桌面管理工具**，供用户管理自己拥有或已获授权的 OpenWrt 路由器：登录配置、无线信号与桥接设置、文件管理、终端维护，以及用于**自己网络排障诊断**的数据包捕获与分析。

- 仅限在自己设备、自己网络或已获明确授权的维护场景中使用。
- 不得用于未经授权访问或监听他人网络与设备；使用者须自行确保用途合法合规。
- 本工具不提供入侵、破解或绕过认证的功能；所有操作都需要用户先用自己的账号登录路由器。

## 开发运行

开发环境使用 Windows、Python 3.10 和 PySide6。

```powershell
python -m pip install -r requirements.txt
python main.py
```

打包入口为 `python scripts/build_release.py`，需要准备 PyInstaller 和原生更新程序的构建工具。Linux 版分 `linux_debian`（Debian 12/13）和 `linux_mint`（Linux Mint 21/22）两个变体，见 [Linux 发布变体](docs/linux-variants.md)。发布流程见 [发布说明](docs/release-delivery.md)，维护要求见 [AGENTS.md](AGENTS.md)。

## 兼容范围

官方 OpenWrt 19.07、21.02、22.03、23.05、24.10、25.12。具体组件要求、已完成的检查和待真机验证的项目见 [兼容核查报告](docs/openwrt-compatibility.md)。

## 软件包

[下载 1.0.11_alpha 完整包](https://routermanager-updates.routermanager-update-gateway.workers.dev/files/0c5049c011190da0163db09456d7e01507eec8756400050fe6da78d56bbb8f1b/LuXiaoGuan_v1.0.11_alpha_20261022_172112.zip)。已有版本可通过软件内的“检测更新”获取更新。

## 源码范围

仓库包含程序源码、界面资源、测试、原生组件及构建和发布脚本。本机配置、路由器数据、发布凭证、下载的依赖和构建缓存由 `.gitignore` 排除。


[参与开发](CONTRIBUTING.md) · [自动检查](https://github.com/cc-silence/LuXiaoGuan/actions/workflows/ci.yml)
