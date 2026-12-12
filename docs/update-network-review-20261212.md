# 更新通信修改复核（2026-12-12）

本次只涉及电脑端更新检查和下载，不执行路由器命令，适用 OpenWrt 资料核对豁免。未打包、发布、提交或推送。

## 发现并修正

1. 下载证书缓存只按源文件修改时间和大小判断是否刷新。证书自然到期、派生文件被改写时都可能继续复用错误内容。已取消进程级缓存，每个新下载任务重新读取和过滤；写文件前比较实际字节，相同内容不重复写入。
2. 检查器只在首次请求准备证书配置。重复检查时无法反映应用证书配置的变化。现每次新检查准备一次，当前任务内复用，结束或取消时清理。
3. 原实现直接使用系统证书列表替换配置，会丢失应用通过 Qt 默认配置指定的证书。现基于默认配置过滤，保留原有信任选择和其他加密连接选项；不修改全局配置。
4. 证书准备失败原先直接回退，缺少原因记录。现记录不含路径或异常明文的诊断信息。下载和 Qt 更新检查准备失败均会终止本次任务，不改用另一信任来源；Qt 路径在创建网络管理器前报告失败。两条路径均不关闭证书校验。
5. 下载任务曾共用一个可被其他任务覆盖的证书文件。最终实现改用 `session_trust()`：每个使用证书文件的会话保留独立快照，使用结束或取消时恢复原配置并删除临时目录。证书来源遵循该下载会话原本使用的 Requests 配置，显式指定的证书文件继续作为来源；显式指定的证书目录保留原路径和 Requests 原生严格校验，不转换成文件或承诺过滤其中的过期条目。生产下载关闭环境信任，不额外采用 `SSL_CERT_FILE`、`REQUESTS_CA_BUNDLE` 或 `CURL_CA_BUNDLE`。

原响应头兼容修改保留：优先使用字符串读取，旧版接口要求字节时只转换参数类型。

新增 Linux 专用加密连接测试已登记 Windows 允许跳过的精确数量（3 项），防止正常平台跳过被完整验收流程误判为失败；Linux 仍不允许跳过。这项验收规则也有定向回归。测试不使用 Python 3.10 缺少的 `TestCase.enterContext()`。

## 验证证据

环境：Debian GNU/Linux 13，x86-64，Python 3.13.5，Qt 6.8.2 / PySide6 6.8.2.1，cryptography 43.0.0。使用项目 `.venv`；本次未运行公开服务器请求。

| 检查 | 结果 |
| --- | --- |
| 证书过滤、跨过到期时间、不同信任来源的会话隔离与清理、证书来源选择、空文件/错误文件/缺失/不可写、取消收尾、Windows 分支保留默认值、保留 Qt 自定义信任 | 首轮 `tests.test_ca_trust` 8 项通过；最终增至 11 项，见末节 |
| 真实本地加密连接：重现过期交叉证书失败并验证过滤后成功；拒绝错误域名及陌生签发者；读取 Linux 签名更新清单；同一检查器更改信任后立即拒绝原服务器；整包下载及文件摘要校验 | `tests.test_update_tls`，3 项通过 |
| Linux 下载、取消、错误收尾、缓存、完整 ZIP 校验与事务 | `tests.test_linux_update_pipeline` 与 `tests.test_linux_full_package`，35 项通过 |
| 原有清单、异步 HTTP、访问限制、更新来源和路线失败回归 | `tests.test_app_updates`、`tests.test_release_sources`、`tests.test_update_route_failure`，41 项通过 |
| 原分块下载断点续传、代理失败后切换直连并校验文件 | `tests.test_resumable_download.ResumeTests.test_updater_resumes_signed_blob_after_failed_invocation`、`tests.test_proxy_direct_fallback.UpdateFileFallbackTests.test_real_blob_verification_after_proxy_failure`，2 项通过 |
| 源码校验及按操作系统限制允许跳过的数量 | `tests.test_ci_source_validation`，5 项通过 |

以上 94 项定向检查通过。修改的 Python 文件通过语法检查；差异检查按仓库现有 CRLF 换行处理。`scripts/ci_repository_check.py` 源码检查通过；它同时提示未修改文件 `modules/capture_services/openwrt/temporary_package_sources.py:97` 存在既有 Python 转义警告，本次未修改该文件。

后两组使用 Windows 更新清单样例，在 Linux 上通过测试替身指定 `win-x64`；读取内测码用空值替身，未访问真实凭据库。这属于公共逻辑回归，不能作为 Windows 实机证据。上轮直接运行出现的平台不匹配错误，在明确匹配这些测试样例的平台后消失。

Linux 文件事务测试要求缓存目录不可被其他用户写入，因此在测试子进程使用 `os.umask(0o077)` 创建样例目录；不修改生产目录权限检查或系统设置。默认创建权限允许同组写入时，相关样例会被原有安全检查拒绝。

从仓库根目录用项目解释器执行下列测试入口，可重复上述 94 项检查（平台替身仅在第二组生效）：

```python
import logging, os, unittest
from unittest.mock import patch
from modules.platform_services import app_update_support
from modules.app_update_services import checker

os.umask(0o077)
logging.disable(logging.CRITICAL)
loader = unittest.defaultTestLoader
first = unittest.TextTestRunner().run(loader.loadTestsFromNames([
    'tests.test_ca_trust', 'tests.test_update_tls',
    'tests.test_linux_update_pipeline', 'tests.test_linux_full_package',
    'tests.test_ci_source_validation',
]))
with patch.object(app_update_support, 'require_package_platform', return_value='win-x64'), \
     patch.object(checker, 'require_package_platform', return_value='win-x64'), \
     patch('modules.platform_services.app_update_access.read_code', return_value=''):
    second = unittest.TextTestRunner().run(loader.loadTestsFromNames([
        'tests.test_app_updates', 'tests.test_release_sources',
        'tests.test_update_route_failure',
        'tests.test_resumable_download.ResumeTests.test_updater_resumes_signed_blob_after_failed_invocation',
        'tests.test_proxy_direct_fallback.UpdateFileFallbackTests.test_real_blob_verification_after_proxy_failure',
    ]))
raise SystemExit(not (first.wasSuccessful() and second.wasSuccessful()))
```

## 边界

- 当前方案过滤现有可信证书，没有随软件新增独立证书库。系统缺少所需有效根证书、加密运行库无法加载等情况，仍无法靠过滤解决；不能称为覆盖所有用户环境的完整证书交付方案。
- Qt 6.3 的响应头参数兼容有模拟接口回归，本轮没有真实 Qt 6.3 运行证据。旧版安装包的加密运行库缺陷不因本次源码修改自动消失。
- Windows 实机待复测；Debian 12 实机待复测。当前 Debian 13 的结果不代表这两个环境已验收，也不代表新打包产物已验收。
- 没有重新构建软件包，也没有发布版本。

## 第二轮复核（中途结果，最终结果见下节）

再次按本文给出的入口执行：51 项 Linux/证书/验收规则检查和 43 项公共更新逻辑检查均通过，共 94 项。独立补查结果：

- 8 个工作线程并发执行共 32 次证书准备，所有结果均为完整且一致的过滤内容，输出文件权限为 `0600`，没有遗留临时文件。
- 证书目标是符号链接时拒绝写入，原文件内容保持不变；模拟最终替换失败后，异常正常传播且临时文件已清理。
- 核对实际入口：Linux 完整 ZIP 和旧分块下载均调用过滤入口；Windows 分支不启用该过滤，保留既有完整 ZIP 下载路径。
- 修改文件语法和差异检查、仓库源码检查再次通过；仍有上述未修改文件的既有转义警告。测试中重复 ZIP 文件名样例和中止网络读取会产生预期警告，测试结果通过。

这些结果不扩大前述平台、运行库、独立证书库及打包验收范围。

## 中断恢复后的最终复核（2026-12-13）

上个会话在最后两项修复后达到模型轮数上限，未完成最终验收。独立复核发现共享证书文件可被不同信任来源的任务互相覆盖，且准备失败后的回退可能改变信任来源；现已按上文第 4、5 项收敛。旧实现的共享文件、符号链接和最终替换检查不作为当前临时快照实现的证据。

在 Debian 13.8 x86-64、项目 `.venv`、Python 3.13.5、PySide6 6.8.2.1 / Qt 6.8.2、Requests 2.32.3、cryptography 43.0.0 下，重新执行本文测试入口：第一组 54 项、第二组 43 项，共 97 项全部通过。包括真实本地 TLS 更新检查和整包接收，未请求公开更新服务器。重复 ZIP 文件名与中止读取的测试样例仍产生预期警告。运行前后核对证书实现及两份直接相关测试的 SHA256，确认此次运行期间文件未变化。

最终增量覆盖：Qt 无有效信任时立即失败且不创建网络管理器；临时目录创建、临时证书打开与写入失败均有脱敏诊断且无残留；显式证书目录通过真实 Requests 设置合并和适配器验证，仍要求有效证书且不采用环境指定的另一来源。当前过滤也排除尚未生效的证书。中间一次回归的有效期样例原先使用未来才生效的证书，与此行为不符，出现 1 项失败；最终样例改为已生效且 20 天后过期，保留跨越第 11 天重新过滤的断言后通过，不计中间失败为通过。

另用 8 个线程各持有不同的可信证书来源，同时准备快照并模拟取消：8 个文件路径均不同，内容各自保持正确，文件/目录权限分别为 `0600` / `0700`，取消后原配置恢复且临时目录全部清理。线程同步和任务汇总均设有超时。

15 个相关 Python 文件通过语法检查和替换字符扫描。仓库源码检查通过，仍提示前述未修改文件的既有转义警告。Windows 实机待复测；Debian 12、真实 Qt 6.3 与新打包产物未验证。本次未修改代理设置、系统证书或其他路由器任务的代码，未打包、发布、提交或推送。
