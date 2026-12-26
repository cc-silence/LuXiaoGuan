# 抓包验收矩阵

## 2026-12-26 常规抓包残留接口准入

CAP-17：常规抓包在射频选卡前核对并清理本程序拥有的遗留 hcxmon*、hcxstub* 和 wbmon*；归属依据为接口真实 PHY、monitor 类型、内核 alias（含 hcxstub 固定标记）和接口编号。仅在核实后停止命令行绑定该接口的已知抓包程序；每次信号及删除前复查身份，删除后确认接口消失且无进程或 packet socket 使用。未知 alias、外来进程、桥接接口、非 monitor、信息读取失败、超时、取消及删除未确认都停止当前任务，不进入选卡或扫描。

离线证据：两个新增测试组共 35 项通过；另跑常规选卡、radio_usage、monitor 清理、capture preflight、扫描接管/界面、handshake 批次/轮次、自动清理和任务生命周期相关组。综合组 187 项中 186 项通过、1 项失败：既有 	ests.test_capture_monitor_cleanup.MonitorDialogTests.test_auto_capture_start_entries_wait_for_cleanup_task 假服务缺 _reject_disposed；该测试及自动抓包文件与当前 HEAD 字节一致，本轮未改自动抓包。未联网、未连接真路由器；路由器实际进程参数、procfs 读取权限与删除行为待真机验证。仅 Windows Python 3.10.11 / PySide6 6.3.2 离线 Git Bash 假 sysfs/procfs，不等于 OpenWrt 或 Linux 桌面实机通过。

## 2026-12-26 在线密码历史密钥文件存储与失败诊断

PWD-09：在线密码验证历史的 HMAC 密钥存放在历史数据库同目录的私有文件中，不再请求系统安全存储；Linux 目录/文件权限为 0700/0600，写后回读校验。缺失旧密钥时生成新密钥并清空无法验证的 `attempts` 指纹，成功结果不受影响；损坏或长度异常的密钥明确报错。失败诊断保留异常类型、固定阶段和脱敏信息，不记录凭据。

Windows Python 3.10.11 离线定向检查：`test_password_history`、`test_password_records`、`test_password_rounds`、`test_password_scan_history`、`test_password_uncertainty` 共 36 项通过；相关 Python `py_compile` 通过。测试覆盖文件生成/复用、系统安全存储未调用、旧记录迁移、Linux 权限语义、密钥损坏和诊断脱敏。无路由器命令或验证流程改动。Debian 12 原生环境与真路由器待验证；Windows 实机待复测。

## 2026-12-25 裸 SNAPSHOT 依赖安装保护

状态：离线通过；仅当设备版本精确为 `SNAPSHOT` 且修订号精确为 `unknown` 时，统一依赖、信号依赖和无线设置独立安装入口才停止自动安装，并显示原因。检测、卸载、已有固件版本、带系列的 SNAPSHOT 及真实修订号 SNAPSHOT 保持原路径。相关 164 项定向测试通过；客户设备真机复测、Windows 实机待复测。

检查依据：`tests.test_wireless_dependency_source`、`tests.test_signal_dependency_source`、`tests.test_firmware_dependency_support`、`tests.test_dependency_group_controls`、`tests.test_feedback_regressions`、`tests.test_login_dependency_prompt`、`tests.test_file_dependency_prompt`、`tests.test_management_dependency_readiness`、`tests.test_dependency_state_sync`、`tests.test_feedback_review_edges`、`tests.test_dependency_install_review`、`tests.test_dependency_install_followup`、`tests.test_dependency_install_finalaudit`、`tests.test_dependency_upgrade_scope`。

## 2026-12-17 Management path failure evidence (CAP-09)

When SSH return-path resolution is unknown, preserve the original probe and run one
bounded, read-only follow-up for route, neighbor, bridge FDB, `brctl --help` /
`showmacs`, and sysfs bridge-port ownership. Exported details use per-section field
allowlists; IP addresses, MAC addresses, custom interface names, and arbitrary tool
output are omitted. Successful resolution keeps the previous single-probe path;
unresolved paths remain blocked. 48 focused offline checks pass; real routers and
Debian 12 are pending; Windows 实机待复测.
OpenWrt 19.07 BusyBox 1.30.1 source confirms `brctl` has no `showmacs`; the runtime
help is therefore captured instead of inferring capability from the executable's
presence. See [management path evidence record](management-link-diagnostics-20261217.md).

## 2026-12-12 Relocation missing exit status

Missing SSH exit status now reaches the existing transport reconnect verification
instead of being treated as a definitive command execution failure. Cancellation,
timeout, identity and rollback guards remain; stage submission is never retried.
Offline Lua and command-boundary checks cover the reported failure shape.
Windows 实机待复测; Debian 12 and router acceptance pending.
See [evidence and scope](relocation-missing-exit-status-20261212.md).

## 2026-12-12 Missing local dependency resources

Valid signed receipts with absent resource directories now permit the existing
installation source chain to continue. Common/capture and opkg/apk signed
fixtures cover the preflight; integrity, permission and cancellation errors
still stop. Router commands and download route policies are unchanged.
Windows 实机待复测; Debian 12 and router acceptance pending.
See [scope and evidence](missing-local-bundle-fallback-20261212.md).

## 2026-12-12 Download and disconnect observations (CAP-03/04)

Added bounded download-route and SSH lifecycle evidence to scoped feedback ZIPs.
No command, retry, timeout or relocation policy changes. The old feedback proves
two relocation rollbacks coincided with lost transports; the termination cause
remains unknown. Focused offline checks and actual ZIP privacy/export checks are
covered; Windows 实机待复测, Debian 12 and router acceptance pending.
See [scope and validation limits](connection-download-diagnostics-20261212.md).

## 2026-12-12 opkg optional provider follow-up

UPnP virtual dependencies now consider all explicitly declared providers and reuse
installed/planned providers with version/conflict protection and candidate rollback.
338 focused offline checks passed, including common/capture local install guards.
No capture execution or UI changes. Windows, Debian 12 and router acceptance pending.
See [new feedback evidence](other-dependencies-opkg-followup-20261212.md).

## 2026-12-12 Local snapshot callback lifetime (CAP-16 follow-up)

Offline passed: login and dependency pages drop queued scroll restoration when
destroyed, while live pages retain the latest snapshot scroll position.
Tests: tests.test_snapshot_scroll_lifetime (2), tests.test_async_credentials (21),
tests.test_linux_page_lifecycle (9), Debian 13.8 / PySide6 6.8.2.1 / offscreen.
Local UI lifetime only; no router commands or visual design changed. Windows
desktop and Debian 12 acceptance remain pending. Evidence and official Qt 6.3.2
source hash: [review record](review-followup-20261211.md).

Additional local log follow-up: base log refresh and floating-control positioning
also cancel on destruction. Six new checks plus existing memory/render/page
checks passed (27 unique tests); Windows policy class exercised on Linux only.
Windows desktop and Debian 12 acceptance remain pending; see the same review.

Login construction follow-up: immediate credential submission/read failure now
reports through the completed feedback interface instead of aborting construction.
Three new tests cover Linux rejection, Windows read failure and both memory-only
policies; 26 combined credential/lifetime checks passed locally. Native acceptance
remains pending; local-only change with no router protocol modifications.

## 2026-12-11 Optional APK dependency source consistency

Status: offline passed; Windows and Debian 12 actual-machine/router acceptance
pending. The online PC-assisted installer now locates exact binary package names
in the same native ADB indexes used by the router plan, including target packages
and ABI names such as libuv1. Selected repository paths also determine scoped
SHA256 tables. Signed local common/capture installation, group selection and
CAP-08 capture execution remain unchanged; their relevant offline installation
guards were included in 257 passing focused tests after follow-up. Seven original
APK files passed download/hash checks; the exact TUN package hash also matched
the pinned official record. Missing TUN now has an exact stable-official kernel
repository path; absent optional LuCI plugins report the exact current release
and package in the final error. Their availability is not fabricated. Native
index refresh timeouts limit the final live-flow verification.
See [scope, evidence and pending acceptance](other-dependencies-validation-20261211.md).

## 2026-12-10 Local desktop icons and output folders

Local-only scope: shared bundled button icons and file-manager launch environment;
no router operation changes. The same 46 targeted checks passed on Windows and
native Debian 12 WSL. Debian 13 desktop acceptance remains pending.
Exact limits and baseline suite failure: [validation](linux-desktop-actions-validation-20261210.md).

更新日期：2026-11-14。本轮范围：无效信道、SSH 通道失败、扫描进程停止与恢复。不代表全部抓包功能已验收。

## 使用方法

修改前选出受影响的条目，修改后执行对应检查并记录证据。新问题先记录预期行为，不必等修好才写。离线通过、实机通过、失败和未验证分开标记；实机结果必须记录软件版本、系统小版本、型号、频段、连接方式和日志。不以模拟结果代替实机结果。

## 本轮检查表

| 编号 | 检查情况 | 必须满足 | 检查依据 |
| --- | --- | --- | --- |
| CAP-01 | 混合勾选有效信道和 -1/0 | 无效目标显示信道错误并禁止勾选（含全选、反选、拖动勾选），其他目标继续；预检与启动使用同一规则 | tests/test_handshake_invalid_channels.py |
| CAP-02 | 全部信道无效 | 不创建远端任务；重扫获得有效信道后状态恢复 | tests/test_handshake_invalid_channels.py |
| CAP-03 | 命令通道打开超时 | 仅做一次有时限的只读确认；有回应则保留原登录，不重放原操作 | tests/test_ssh_channel_isolation.py; tests/test_ssh_liveness.py |
| CAP-04 | 确认命令无回应或错误回应 | 不假报连接正常；回收本次通道，保留首错 | tests/test_ssh_liveness.py; tests/test_ssh_channel_isolation.py |
| CAP-05 | 停止命令失败但进程已退出 | 独立核实本任务进程编号与启动标记；确认退出才允许后续恢复 | tests/test_process_stop_verification.py |
| CAP-06 | 进程仍存在或身份不明 | 保留恢复凭据；不误杀复用进程编号的其他程序；读取失败不等于已退出 | tests/test_process_stop_verification.py; tests/test_process_recovery_boundaries.py |
| CAP-07 | 上次清理未完成又点抓包 | 预检前阻止；提示断开后重登同一路由器，清理成功后再扫描；失败则导出日志 | tests/test_process_stop_verification.py; tests/test_initial_reconnect.py |
| CAP-08 | 取消、扫描和连续抓包 | 保留已有取消、所有权、射频恢复及已有可用包跳过行为 | tests/test_scan_takeover.py; tests/test_handshake_rounds.py; tests/test_capture_monitor_cleanup.py |
| CAP-16 | Linux 空闲窗口释放 | 离开常规抓包页后仅在服务空闲、没有弹窗/导出/探测时释放页面；再次进入重放服务快照并恢复临时参数、表格/筛选/分隔状态；Windows 保持原页面缓存 | tests.test_linux_page_lifecycle; tests.test_linux_settings_lazy |

CAP-16 离线检查通过；采用 Linux offscreen Qt，不涉及路由器命令。Debian 12 实机界面与持续使用下的真实内存变化待验证；Windows 通过策略模拟核对旧的页面缓存路径，未在 Windows 实机验收。

2026-12-11 提交前复核：补充“释放前未开启隐藏、重建后才开启隐藏”的回归，确认旧日志的热点名称和无线地址仍被遮盖。历史身份沿用原有 50000 项上限，不随隐藏开关丢弃；Windows 页面缓存策略不变。相关内存、页面生命周期、设置延迟构造、日志增量和弹窗检查共 36 项通过（Debian 13.8 / PySide6 6.8.2.1 / offscreen）；Windows 和 Debian 12 实机待复测。

本轮离线结果和源码哈希见 [验证记录](capture-feedback-validation-20261114.json)。以该文件的 success、failures、errors、skips 为准，不把跳过算通过。CAP-01 至 CAP-08 的真路由器验收均待验证。

## 旧系统保护与实机复测

- OpenWrt 19.07、21.02、22.03、23.05：保留原正常扫描、抓包和停止命令；不替换依赖或无线组件。用户反馈旧系统已可用，修改后实机回归仍待验证。
- OpenWrt 24.10、25.12：不因版本号猜测驱动故障或全面兼容；精确型号和小版本实机待验证。硬件范围继承 AGENTS.md 和 offline-packages/support.json，不从一台设备推广到其他型号。
- 在已授权网络中，用有线管理连接先关闭主动断连；分别扫描 5G 与 2.4G，完成后核实工具进程退出、临时监听接口删除、被接管无线恢复。再测试抓包与手动停止。
- 主动断连单独验收，不与被动结果混用。若再超时，导出新日志，核对 verify_process_stop 进程状态、ssh_liveness 连接确认、启动标识和内核日志。不把未回应说成已确认重启。
- Windows 离线与 Qt 离屏检查不等于 Debian 12 桌面实机通过；Debian 12 导入、启动、相关功能和退出清理待验证。

## 两份反馈的已知边界

111652 日志：5G 含 -1 目标导致整批拒绝；2.4G 主动断连超时后清理通道打开超时。114546 日志：被动 2.4G 扫描停止超时后 SSH 仍可读取设备，残留监听接口导致后续预检拒绝。较早一次重登启动标识相同，该次未重启。停止超时的底层原因仍未锁定，本轮不宣称已治愈驱动或路由器故障。


2026-11-14 追加验证：CAP-01/02 禁止勾选及有效信道刷新恢复，20 项定向检查通过。见 [追加记录](capture-selection-validation-20261114.json)；此记录更新表格源码哈希，不覆盖上一轮证据。


## 2026-11-14 实机故障 CAP-09

小米 3G / OpenWrt 25.12.6 / mt7603 39c960c3：用户确认主动断连会自行重启，关闭后不重启。状态：实机失败，根因未锁定。已通过原设备指纹核对并只读获取实际版本；未改配置、未装驱动、未触发复现。详见 [实机核实记录](mi3g-active-capture-investigation-20261114.json)。需要崩溃时内核记录区分驱动异常、看门狗与其他复位；不得将类似芯片的上游报告当作本机已证实的缺陷。


## 2026-11-14 CAP-10

旧接管恢复未确认时，新任务必须在创建任务目录前拦截；不得用新任务目录恢复其他任务的凭据。无线配置发生外部变更时保留恢复记录，不覆盖未确认的用户设置。相关恢归 68 项通过；实机恢复待用户确认并验证。

CAP-09 后续：用户授权后安装了匹配当前内核的临时诊断模块；第一次复现发生在采集结束后，未获得崩溃堆栈。后续因无线恢复冲突无法再次运行任务，内核故障原因仍未确认。


## 2026-11-14 pixiewps 依赖补充

离线回归 102 项通过；原抓包包中 1930 个固件组合均加入 pixiewps，并保留原有文件。官方索引和文件校验完成；三方固件、未知 SNAPSHOT 及真机运行尚未验证。详见 [验证记录](pixiewps-dependency-validation-20261114.json)。


## 2026-11-14 CAP-11

正常收尾时先核实本任务进程和临时接口已清理，再尝试恢复接管前信号。配置已变更或信号恢复失败时保留当前设置、提示用户可手动开启，不因信号恢复未成功阻止下次任务。连接中断、资源所属设备未核实或临时资源未确认清理时仍保留记录。实机复测待完成；同时保留旧版系统原有的正常恢复流程，旧版实机复测待完成。


## 2026-11-14 秒 Pin 系统 WPS 发送方式

秒 Pin 设置新增“发送方式”开关，默认仍是 reaver 裸帧注入；选择系统 WPS 时改用路由器自带 wpa_supplicant 完成 WPS 注册。系统 WPS 不可用时不做自动回退，直接提示改回 reaver。高级 Pin 不受该开关影响。

- 必需满足：默认值不变；选项持久化并只接受 reaver/system；“系统 WPS 用不了”时必须说清原因且不静默切换路径；临时接口、专属进程和临时配置在本目标结束时清理。
- 检查依据：tests/test_wps_system_sender.py、tests/test_wps_configuration_flow.py、tests/test_wps_quick_and_radio.py、tests/test_wps_lifecycle.py；离屏截图核对秒 Pin 设置与高级 Pin 工具（亮/暗、置灰状态）。
- 状态：离线通过；真机对比两种发送方式待验证，未验证前不宣称系统 WPS 可用。精简版 wpad 不含 WPS 已按 19.07、21.02、23.05、24.10 官方包核实，22.03 未逐包核对，实际以运行期探测为准。详见 [验证记录](wps-system-sender-20261114.json)。

## 2026-11-15 系统 WPS 实测修复与 wpad 升级入口

真机实测暴露两类问题：一是 wpa_supplicant 配置里的 `update_config=1` 在 25.12 精简版 wpad 上直接报 `unknown global field` 并退出；二是 reaver 注入在 MT7603E 上导致整机无线/SSH 掉线。本轮按实测结果修正系统 WPS 客户端，并把“精简版换完整版 wpad”做成显式、可回滚的独立流程。

- 系统 WPS 客户端：去掉 `update_config=1`；启动参数加 `-K`，从调试日志的 `WPS: Network Key` 读取密码；精简版失败原因写明“换完整版 wpad 或改回 reaver”；逐目标失败原因进入主日志。
- 开始前探测：登录时只读判断无线组件是否带 `WPS_REG`，分为完整版/精简版/缺失；秒 Pin 选系统 WPS 且为精简版时，开始前弹窗让用户改回 reaver、仍试一次或取消。
- 离线 Pixie：系统 WPS 模式下默认关闭；仅在选择系统 WPS 时显示勾选项，勾选后才跑 reaver 的离线 Pixie，算出的 PIN 仍用系统 WPS 验证。reaver 模式行为不变。
- wpad 升级：抓包界面独立入口，仅在探测到精简版时显示。两步确认（说明 + 风险）后执行：有线管理检查 → 官方源定位完整包与当前精简包 → 电脑侧下载两包并校验 SHA256 → 上传并复校 → 备份 `/etc/config/wireless` → 卸载精简包 → 本地安装完整包 → 验证 `WPS_REG`；失败自动装回精简包并恢复配置，回滚失败时保留临时包并明确提示。
- 必需满足：不得自动替换无线组件；无网线管理、源不可达、空间不足、找不到同版本回滚包时直接拒绝；不升级其他包、不改软件源、不动引导/内核/固件。
- 检查依据：tests/test_wps_system_sender.py（16 项）、tests/test_wps_start_controller.py（13 项）、tests/test_wpad_upgrade.py（7 项，假命令执行器）、tests/test_wps_configuration_flow.py、tests/test_capture_tool_cards.py；全量 WPS 定向 171 项通过。
- 状态：离线通过；真机升级与系统 WPS 成功发送待完整版 wpad 环境验证。真机已确认 25.12.6 精简版的 `update_config` 报错和 reaver 注入掉线现象；未验证前不宣称升级流程已在真机通过。


## 2026-11-15 Directed capture timeout isolation

- Status: offline passed (101 focused tests); router and native Debian 12 acceptance pending.
- Preserve the directed aireplay-ng command, positive bounded burst count, target selection and wireless configuration. The wait budget is now based on burst count rather than treating it as seconds.
- On execution timeout, confirm the owned sender stopped using PID plus start token, then skip only that target for this round. Continue other targets, retain any already usable result, and permit configured later rounds. Cancellation, disconnect, unknown ownership or cleanup failure must not continue sending.
- Normal completion, nonzero tool exit, missing beacon, grouped target isolation, retries, cancellation, verified stop failure and shared connection behavior are covered. A harmless POSIX shell smoke test verifies exit/output preservation; it is not router acceptance.
- Evidence and source hashes: [validation record](deauth-timeout-validation-20261115.json). Retest the failing Redmi AC2100 and a previously working router before claiming real-device compatibility. No package, driver, firmware or UI visual changes were made.


## 2026-11-15 Quick PIN upgrade entry relocation

The full-wpad upgrade button now belongs to the quick PIN start/settings dialog instead of the capture toolbar. It is available only for a connected, idle session identified as basic wpad. Clicking it exits quick settings and opens the existing two upgrade confirmations; it does not save settings or launch PIN capture. Router commands, upgrade checks and rollback are unchanged, so this is a local UI relocation. Offline validation: 29 focused tests passed; actual Qt renders inspected in light/dark at 100/150 percent. Native Debian and router upgrade execution were not performed for this placement change. Renders: build/validation-wpad-button-move.


## 2026-11-15 终端会话与滚动修复

| 编号 | 预期行为 | 验证状态 |
| --- | --- | --- |
| TERM-01 | 重置结束旧终端会话后建立新命令行；普通断开仍保留原会话保留行为 | 离线通过；路由器实机待验证 |
| TERM-02 | 文件管理操作确认重建会话，等旧线程结束后再发送，不向旧脚本输入命令 | 离线通过；路由器实机待验证 |
| TERM-03 | 首次连接及探测期间改变窗口均使用当前行列数；Ctrl+C 正确传递 | 离线通过；路由器实机待验证 |
| TERM-04 | 普通终端滚轮翻本地历史，不被远端残留鼠标模式截走；会话保留仍使用远端历史 | Windows 原生控件离线通过；现场待验证 |

66 项定向检查通过，无跳过。版本、源码哈希和固定版本 tmux 官方依据见 [验证记录](terminal-session-validation-20261115.json)。明暗主题在 Windows Qt 离屏绘制下检查了 1000 像素宽度的控件布局。Debian 12 现有系统 Python 缺少 PySide6，且未安装 tmux；未执行其桌面启动、交互和退出验收。未对任何真路由器执行重置或脚本。重置不撤销配置，不保证结束已脱离终端的后台任务。


## 2026-11-15 Originally disabled verification radio

Selection may use a uniquely identified disabled radio when no enabled candidate exists. Temporary enablement must not broadcast an original hotspot. Original exact radio flags are saved before mutation and restored on band changes and all exit paths, using the existing device-bound recovery journal and read-back verification. Existing enabled radios retain the previous path; ambiguous identity remains blocked. Old schema-1 recovery records remain readable.

Status: offline core checks passed (142 passed, 1 local-reference skip); final 12 new cases passed. A broader run also found 3 table-status label/color failures outside this change; they are recorded separately. No live router or native Debian verification. Exact 25.12 upstream source remains unverified due source availability/certificate errors; TLS verification was not weakened. Evidence: [validation record](password-disabled-radio-validation-20261115.json).


## 2026-11-16 猜密码未确认与通道自愈

| 编号 | 预期行为 | 验证状态 |
| --- | --- | --- |
| PWD-01 | 候选时间预算耗尽时判为“未确认”，不再用剩余毫秒发起状态查询；状态查询至少保留 1 秒 | 离线通过；路由器实机待验证 |
| PWD-02 | 未确认不判密码错误、不写永久跳过记录，继续下一个候选；下次重跑会重新试 | 离线通过；路由器实机待验证 |
| PWD-03 | 快速通道断开先重启一次并重试当前密码；重启失败切兼容通道，只影响当前信号 | 离线通过；路由器实机待验证 |
| PWD-04 | 下一个信号仍先尝试快速通道，不沿用兼容通道 | 离线通过；路由器实机待验证 |
| PWD-05 | 单个目标超时只跳过该目标，批量继续；SSH 断开、用户取消、配置恢复失败仍整体停止 | 离线通过；路由器实机待验证 |
| PWD-06 | 记录页“已试记录”新增“未确认”列，显示最近一次运行数量，并说明下次重跑会重新试 | 离线通过；明暗主题离屏截图已核对；实机待验证 |
| PWD-07 | 目标开始时快速通道能力探测超时或传输中断，改用兼容通道，不结束整批 | 离线通过；路由器实机待验证 |

Status: 97 项定向检查通过 96 项，1 项为既有基线失败（`test_password_records.FilterTests` 的表格筛选，与本改动无关）；旧数据库缺列时自动补 `unconfirmed` 列已验证。已按官方 wpa_supplicant 2.9/2.10/2.11 源码核对 STATUS 字段、WRONG_KEY 事件、disable_network 与 pmksa_flush，未发现与改法冲突；核对中发现并修复了“能力探测超时导致整批结束”的漏洞。无真路由器验证，Debian 12 桌面未验证。未新增路由器命令或参数。证据：[验证记录](password-unconfirmed-recovery-validation-20261116.json)。



## 2026-11-16 Batch capture continuation

Current batch continuation requires matching workspace session, runtime session and physical radio ownership. Previous-task recovery, password recovery and pending cleanup remain blocking. Channel tuning failure continues other targets before retry, with at most three attempts and the configured round limit. A genuine cleanup failure still stops the batch.

Validation: 27 core and 108 adjacent recovery tests passed. No live router verification; underlying channel-switch refusal remains undetermined. No router commands, timeout values or UI changes. Evidence: [validation record](batch-capture-continuation-validation-20261116.json).


## 2026-11-17 Channel tune failure evidence

Failure-only evidence now retains the exact capture command, requested channel/interface, timestamp, process liveness and up to 8192 characters of combined tool output. Existing channel readback traces provide initial/final observed channel; existing wireless diagnostics preserve interface, driver and kernel scene before cleanup. One further bounded log read after the owned process stops retains shutdown-flushed output. Empty/unavailable output is explicitly marked and does not imply a driver error. No additional normal-path queries, timers, radio mutations or command parameters. Existing diagnostic export redaction is retained.

Validation: 32 capture/evidence tests and 16 diagnostic/export tests passed on Windows. Live-router overhead and Debian native execution remain unverified; this is diagnostic enrichment, not a channel-switch root-cause fix. No new release package built.


## 2026-11-18 Native backup and restore scope

| 编号 | 预期行为 | 验证状态 |
| --- | --- | --- |
| BAK-01 | 生成备份和恢复都不再用软件自加的 etc/root 目录限制，允许路由器原生清单中的自定义目录 | 离线通过；真机恢复待用户确认后验证 |
| BAK-02 | 不再限制符号链接目标必须在 etc/root，也不保留 nginx、collectd 专用白名单；普通绝对链接和父级相对链接都按原生 `tar -C / -xzf` 处理 | 离线通过；真机待验证 |
| BAK-03 | 生成备份和恢复使用同一套 `inspect_archive` 检查，不再出现“备份能生成、恢复却被自己拦截” | 离线通过 |
| BAK-04 | 保留文件大小、解压上限、条目数、路径穿越、重复项、特殊文件、损坏文件和哈希校验；上传后仍核对 tar 清单 | 离线通过 |
| BAK-05 | 恢复前确认保留，继续提示仅使用可信备份，并说明管理地址、登录密码和 Wi-Fi 可能改变 | 现有弹窗已覆盖；未改界面 |
| BAK-06 | 用用户提供的 `配置备份_20261118_091023.tar.gz` 做只读预检 | 通过：48 项、14312 字节、SHA256 2791f233…、1 个 nginx 运行时链接 |

Status: 66 项相关检查通过，0 失败；用户备份只做本地只读解析和离线预览，未向任何路由器发送恢复命令。已核对 OpenWrt 19.07 / 23.05 / 25.12 分支的官方 `sysupgrade`：备份清单允许任意目录和符号链接，恢复为 `tar -C / -xzf`，因此移除应用层范围限制与原生行为一致。无真机恢复验证，Debian 12 未验证；硬链接和特殊文件仍按安全边界拒绝。证据：[验证记录](router-backup-native-scope-validation-20261118.json)。


## 2026-11-18 Command channel retry and target isolation

Audited read-only queries retry channel-closed or channel-not-open failures at most twice, within the original deadline and only on the same authenticated connection identity. Before-command channel-open failures are replay-safe. No new mutation replay after submission; the existing owner-authorized single Channel-closed retry remains intact. No retry delay or new router command is introduced. Retry failures remain visible in operation diagnostics. Existing target failure isolation continues other targets after confirmed cleanup; actual disconnect, cancellation and unconfirmed cleanup remain fatal.

80 targeted tests passed, including real loopback SSH rejection/reopen and subsequent command execution. No router or Debian native validation; no package built. Two additional radio-preflight fixture errors are recorded separately. Evidence: [validation](command-channel-retry-validation-20261118.json).


## 2026-11-18 Offline report display privacy

Offline intelligent-analysis summary, AP SSID/MAC table and report labels now follow the existing window-owned privacy controller, including toggles while open and new live targets. Raw report objects and capture files remain unchanged. Summary storage is bounded to 200000 characters; no network or file reads were added to rendering. Existing browser, layout and styles remain intact. Exempt from OpenWrt command compatibility review because this change only projects existing PC-side report data.

24 targeted tests passed. Dark AP and light summary renders inspected; both themes rendered. No Debian native desktop test and no new package built. Evidence: [validation](offline-report-privacy-validation-20261118.json).


## 2026-11-19 Regular capture defaults and completion reset

Scan and per-target timeout defaults are both 60 seconds; persisted custom values and PMKID-specific settings remain unchanged. Bulk clear now resets all CAPTURED targets including those with current-session artifacts, consistent with single-target clear. Files and artifact entries remain intact; revision invalidation and snapshot/history signals are retained. Privacy-on and privacy-off table updates verified.

39 checks passed, 1 existing environment skip; includes settings save/reopen and status/result-presence regressions. No live router or native Debian validation, no package built. Evidence: [validation](capture-defaults-clear-validation-20261119.json).


## 2026-11-19 秒 Pin 提速与候选时长

秒 Pin 现在固定带 `-S`（小 DH）和 `-N`（不回 NACK），与社区秒 Pin 脚本一致；附加参数里再写 `-S -N` 会被忽略，不会重复拼接。单个候选默认不再按 60 秒放弃，`0` 表示等 reaver 给出明确结果（被拒、超时、终止或拿到凭据），用户仍可在秒 Pin 设置里设上限。

- 必需满足：`-S/-N` 不能被用户附加参数覆盖或重复；附加参数仍拒绝 `-i/-b/-c/-s/-p/-m/-K`；`-g 1` 继续保证每个候选只试一次；系统 WPS 发送方式对单次注册仍最多等 120 秒。
- 旧配置迁移：没有新版本标记且 `quick_seconds == 60` 的配置一次性改为 `0`；迁移后用户主动改回 60 会保留。
- 检查依据：17 个 WPS 测试模块共 174 项通过；新增覆盖默认不限时、命令行含 `-S/-N`、附加参数去重、显式时长仍有限、旧配置迁移一次；秒 Pin 设置亮/暗离屏截图核对，文案无裁切。
- 资料：reaver t6x 源码 `argsparser.c`（`-S`/`-N` 语义）、`exchange.c`（关闭 NACK 时手动起定时器，不会无限等待）、`pixie.c`（开启小 DH 时给 pixiewps 传 `-S`）、pixiewps README（`-S` 即私钥=1、公钥=2，兼容离线 Pin）。固定提交与文件哈希见证据文件。
- 状态：离线通过；真机与脚本的速度对比、WPS 锁定行为待验证。证据：[验证记录](wps-quick-speed-unlimited-validation-20261119.json)。


## 2026-11-21 CAP-12

自动抓包前台和离线报告统一按已识别的帧类型判断：M1+M2、M2+M3 和完整四次握手显示可用；M1+M4 、M3+M4 不计入可用。此判断不确认同一会话或口令。真机和 Debian 12 待验证。

补充：两个结果窗口支持表头排序，实时刷新和隐私切换后保持数据对应。Windows 离线定向回归 45 项通过；真机和 Debian 12 待验证。

补充：核对 hcxdumptool 6.3.4/6.3.5 源码，将状态表 3 列的握手完成信号与单个 M3 区分，客户端 E 不再误作 M2。用实际状态行格式做前台更新与离线测试，Windows 47 项通过；无该用户的实时终端日志，真机和 Debian 12 待复测。

补充：前台和报告区分工具报告的 M1+M2+M3 与 M1+M2，不再把第三列展示成容易误解的 M1+M3。原始包 hcxmon1_20261121_113857 已做只读解析，离线回归 47 项通过；真机实时输出和 Debian 12 待验证。

补充：常规抓包扫描时间默认 120 秒，原有已保存时长保留。Windows 离线回归 15 项通过；真机与 Debian 12 待验证。

## 2026-12-10 Linux 常规抓包零结果反馈

| 编号 | 预期行为 | 验证状态 |
| --- | --- | --- |
| CAP-13 | 常规抓包在路由器端生成 classic CAP，经 SFTP 下载并由本地解析；失败时保留可核对的任务阶段和产物信息 | 根因待验证；Debian 现场未发现 CAP，仅有可解析的扫描/抓包 CSV |

当前代码中的 airodump-ng 命令和无线监听运行于路由器，Linux 客户端负责 SSH/SFTP、CAP 分析和结果显示。现场 CSV 均能解析；没有同一失败任务的 CAP，无法区分无握手帧、下载未发生或本地解析/保存问题。未修改路由器命令，未操作真机。下一步需对一次复现任务保留诊断日志和该任务的 CAP 文件或其文件格式/大小元信息，再按控制、下载、分析阶段定因。Debian 13/X11 的离线回归不能代替 Debian 12 和路由器验收。


## 2026-12-10 Linux 分隔条与本机密码存储

| 编号 | 预期行为 | 验证状态 |
| --- | --- | --- |
| UI-01 | 卡片分隔条在普通、悬停、按住时透明，保留拖动区域、尺寸调整和方向光标 | Debian 13/X11 本机绘制与鼠标交互通过；Windows、Debian 12、Wayland 未验证 |
| LOCAL-01 | 源码启动的密码工作进程能使用桌面的持久加密密钥环 | Debian 13/XFCE 本机读、写、删除通过；未执行真实路由器登录 |

源码版本 1.2.4，PySide6 6.8.2.1。公共亮暗主题统一分隔条绘制，删除抓包主题的蓝色悬停规则；没有改变远端命令、登录流程或抓包执行，属于电脑本地绘制及依赖修复，豁免 OpenWrt 命令兼容核对。Windows 与 Linux 共用同一套 QSS，不增加系统分支。

`tests.test_splitter_render` 覆盖亮暗、100%/150%、横竖方向及四种分隔条名称的 32 种组合，检查悬停/按住像素与背景一致、拖动改变尺寸、方向光标保留，并验证滚动条悬停仍可见。与真实登录卡片调宽、信息面板调高、下拉弹窗和信息面板显隐检查合计 6 项通过；另在 offscreen 下重跑新增 2 项通过，不代替桌面验收。

补装 Debian 系统包 python3-secretstorage、python3-jeepney 后，通过源码启动脚本执行密码工作进程读取检查，再用公共凭据接口在独立随机测试项上完成写入、读取、删除并确认删除。未读取真实密码，未保留测试项。排查终端使用的 D-Bus 会话与 XFCE 桌面不同，验证子进程临时使用桌面会话；没有修改应用、用户或系统的会话环境设置。真实路由器登录、Windows 和 Debian 12 仍待对应环境验收。

## 2026-11-21 Stop radio before local result drain

Cancellation interrupts only the wait for downloaded result processing; queued/running local jobs remain available for save. Owned wireless resources are released before waiting for those jobs in final drain. Final session cleanup remains after saving to preserve local input files. Restoring/saving-existing stages update the progress display even while stopping. No realtime hint integration or parallel analysis redesign included.

67 targeted tests passed, including blocked-job restore-before-save ordering and process ownership/recovery boundaries. Live router and Debian desktop unverified; no package built. Evidence: [validation](handshake-stop-drain-validation-20261121.json).

## 2026-12-10 Password stop and scan recovery

PWD-08: after cancelled verification, retry only audited read-only recovery
queries under the existing deadline. If final cleanup remains unconfirmed, the
next scan first attempts recovery for the current authenticated router before
reading radio occupancy or creating resources. Failed recovery preserves the
record and blocks scanning. Another router must not consume the original record.

Review corrected connection changes during queue/submission, stale confirmation
ordering and recovery before other task cleanup. Status: 131 focused Windows tests
passed; 64 overlapping adjacent tests also passed after isolating one pre-existing
local-record-dependent test fixture. No skips. Reported-device logs establish
the cleanup failure and successful recovery on re-login; the cause of the remote
channel closure remains unknown. Real-router validation of the change and native
Debian 12 acceptance remain pending. No package built. Evidence and exact upstream
source references: [validation](password-stop-scan-recovery-validation-20261210.md).

## 2026-12-08 Performance and local lifecycle safeguards

Two additional review rounds: static lock/cancellation/ownership review found an
obsolete log-channel close holding the same lock used by UI stop/restart. Close
now runs after releasing that lock; a regression checks lock availability inside
the close callback. Round 1: 23 targeted tests passed. Round 2: 184 focused tests
passed in 17.669 seconds on Windows, covering deployment admission/execution,
shutdown ordering, privacy, background capture integration, stream restart,
analysis cancellation/budgets and update transfer boundaries. Exceptions printed
by injected failure scenarios were expected; the run ended OK with no skips.
No live router or native Debian 12 validation was performed in these rounds.

Review follow-up: restored missing worker construction in both deployment
entries; closed service actions now reject new work before touching output paths
or starting threads. Completion observers are reserved before side-effect workers
start, so observer startup failure cannot release a live deployment's lock.
Offline analysis uses its own Qt finished notification rather than a second
observer that could race with Qt object disposal. Log-stream restart waits at
most 15 seconds for the previous worker and reports failure without overlapping
channels. Focused regression evidence is in `test_auto_capture_deploy_guards`,
`test_auto_capture_shutdown` and `test_capture_performance_boundaries`.

- Automatic-capture local workers are retained through actual thread completion
  before shared SSH shutdown; deployment admission rejects duplicate in-flight
  operations. Addressless PMKID/EAPOL lines contribute one bounded counter
  instead of allocating one synthetic set entry per line.
- Offline report analysis runs outside the UI thread with cancellation,
  file-count, log-byte and deadline budgets. Capture-console trimming evicts a
  larger batch while preserving the existing raw-text and privacy limits.
- Offline evidence: `tests.test_capture_performance_boundaries`,
  `tests.test_auto_capture_shutdown`, `tests.test_auto_capture_feature`,
  `tests.test_auto_capture_display_privacy`, and
  `tests.test_cracker_transfer_limits` are focused checks. Native Debian 12,
  real-router cleanup, and real-screen sustained-load validation remain
  pending; this entry does not claim router compatibility.

### 2026-12-08 resumed regression review

- Empty radio snapshots invalidate the layout cache. Restoring the same radios
  shows the existing cards again in split and tabbed modes; unchanged snapshots
  still avoid repeated layout construction.
- Closed automatic-capture services reject result downloads, local analysis and
  forced resource probes before starting workers or resolving output paths.
  Existing deployment and capture button guards are covered by the same test.
- Background-log fixtures use the shared worker admission interface. A real
  controlled-thread test checks that restart returns without joining on the UI
  thread and opens the next reader only after the old worker exits.
- Windows local checks: 65 tests passed across deployment admission, shutdown,
  performance boundaries, background integration and automatic capture. A
  separate adjacent group of 58 checks passed (overlapping counts, not additive).
  All 19 changed Python files compiled; replacement-character and repeated
  question-mark scans found no matches. An initial shell-log timeout passed on
  isolated rerun; no timeout or production shell behavior was changed.
- This follow-up changes local admission and UI state restoration only, with no
  router command, argument, package or radio behavior changes; OpenWrt command
  compatibility review is therefore not expanded. Native Debian 12 desktop,
  real-router operation and sustained real-screen load remain unverified.

## 2026-12-11 Capture defaults and initial security policy

- Regular single-target capture defaults to 120 seconds. Legacy persisted
  settings whose old default was 60 seconds return to 120 seconds; a temporary
  value changed through the session control is not persisted.
- Initial security defaults to country CN only when the device explicitly
  reports CN and the country-setting capability is explicitly `true`. Recheck
  both conditions immediately before applying. If either check fails, do not
  change router configuration and do not delete the original hotspot.
- Offline evidence: `tests.test_capture_defaults_and_clear`,
  `tests.test_router_policy` and `tests.test_router_policy_cn` passed, 29 tests
  total, using the project `.venv` unittest environment. Additional runtime
  fallback coverage in `tests.test_capture_runtime_timeout_defaults` passed 3
  tests; 32 tests are recorded for this change.
- Final focused reruns also passed 55 tests covering reconnect behavior and 20
  adjacent capture/policy UI and apply checks. These overlapping regression
  checks are evidence only and are not added to the 32 direct checks above.
- OpenWrt official-source review status: no verified source reference or hash
  is recorded for this round, so compatibility review is incomplete. This is
  not an acceptance claim for all supported hardware or OpenWrt releases.
- Real-router and Debian 12 validation remain pending. No release package was
  built.

67 targeted tests passed, including blocked-job restore-before-save ordering and process ownership/recovery boundaries. Live router and Debian desktop unverified; no package built. Evidence: [validation](handshake-stop-drain-validation-20261121.json).

## 2026-12-10 常规抓包单目标超时默认与临时化

| 编号 | 预期行为 | 验证状态 |
| --- | --- | --- |
| CAP-14 | 主窗口「握手抓取」的单目标超时默认 120 秒；面板修改只在本次运行内生效，不写回配置，下次启动恢复 120 秒 | 离线通过；真机与 Debian 12 待验证 |
| CAP-15 | 旧版本保存过 60 秒或其他自定义值的配置，升级读取时分别清理用户副本与镜像并写回 120；只修改该字段，保留其他字段与副本时间戳 | 离线通过；真机与 Debian 12 待验证 |

验证：`tests.test_capture_timeout_migration` 覆盖双副本新旧值冲突、保留其他字段/时间戳、主副本或镜像写入失败后的重试、Windows 单文件、坏值、损坏文件和缺失文件；另有 `tests.test_capture_defaults_and_clear` 与 `tests.test_capture_settings_dialog` 覆盖面板默认、临时值执行和不落盘。改动只涉及电脑本地配置与界面，不新增或修改路由器命令、参数或执行超时；Windows 与 Linux 共用同一代码路径。单独运行 `test_round_controls...` 时，现有 combo/主题改动会造成 34 与 35 的控件高度基线差异；不带本次改动的基线同样失败，整文件顺序运行通过。

