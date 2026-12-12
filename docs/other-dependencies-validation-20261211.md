# Optional dependency APK installation repair

Date: 2026-12-11. Source application version: 1.3.1. Status: targeted offline
regressions and live official package download verification passed; router
installation acceptance remains pending.

The supplied Windows user log identifies OpenWrt 25.12.6 on Redmi Router AX6000
(stock layout), mediatek/filogic, aarch64_cortex-a53. The PC-assisted installer
failed before package installation while looking up librt. This is a router
package operation, so official compatibility-source review applies. The exact
source review and its limits are recorded in
[metadata audit](other-dependencies-source-audit-20261211.json) and
[upstream format contract](other-dependencies-adb-source-contract-20261211.json).

## Causes and resulting behavior

The native solver received target/base/packages/luci repositories, while PC
lookup read only the three architecture JSON indexes. In addition, the official
JSON lists libuv, but the native solver installs the binary package libuv1.
Adding target JSON alone would fail on the next dependency.

PC-assisted APK installation now reads exact binary names and versions from the
same ADB bytes already uploaded for the native plan. It retains the successful
repository URL for each feed and downloads checksums from that selected tree.
Target packages use packages/<filename> entries in the target parent checksum
table; kmods and image entries cannot match. Hashes are scoped by repository and
filename. Different branch/shared roots only retain the current plan's hashes.
Native signature checks, exact version checks, replacement refusal, proxy route
selection, cancellation and final remote cleanup remain enforced.

The shared metadata reader has optional name selection and cancellation;
existing full-reader callers retain their default behavior. Only selected rows
are materialized, and this operation retains no global index cache. Online
installation no longer downloads JSON indexes a second time. Legacy JSON and
architecture-hash APIs, opkg installation, signed local common/capture bundles,
local-only commands and their group selections retain their existing contracts.

## Other optional tools

All nine UI items were inspected against the exact official firmware metadata;
this is not a claim that every item was installed on a router.

| Item | Evidence and remaining conditions |
| --- | --- |
| Disk mounts | block-mount itself is in target; fixed by native-index lookup. |
| Web terminal | librt is in target; libuv1 needs its actual binary name. Both lookup failures are fixed. |
| File browser, web service, DNSCrypt service | Their metadata was checked. Target base-library lookup is covered when those libraries are genuinely missing. The supplied file-browser installation already succeeded. |
| UPnP | miniupnpd is a virtual dependency. Native APK still selects the compatible provider; the repair does not choose a firewall implementation. |
| ZeroTier | Target library lookup is repaired. Missing kmod-tun now uses an exact official stable APK kernel repository after live installed-kernel and running-version checks; mismatches stop installation. See follow-up below. |
| DNSCrypt and ZeroTier web plugins | luci-app-dnscrypt-proxy and luci-app-zerotier are absent from the four inspected official repositories. Complete successful reads now produce an explicit current-version and package-name explanation that reaches the final user message. No third-party replacement is selected. |

## Validation

Host: Debian 13.8 x86-64, Python 3.13.5, PySide6 6.8.2.1, offscreen Qt.
Windows remains pinned to Python 3.10.11 / PySide6 6.3.2; edited Python files also
passed Python 3.10 grammar parsing, py_compile and UTF-8 corruption scans.
This repair shares the same Python logic across desktop systems and adds no
platform branch or UI change.

One combined run of the following 16 focused test modules passed **163 tests,
zero failures, zero errors, zero skips**. Cleanup-warning output is deliberately
injected by failure-path tests.

```text
QT_QPA_PLATFORM=offscreen timeout 90s python3 -m unittest
tests.test_apk_target_repository tests.test_apk_metadata_selection
tests.test_other_dependencies tests.test_common_offline_bundle
tests.test_bundle_layout tests.test_firmware_dependency_support
tests.test_dependency_two_round_audit tests.test_package_install_guards
tests.test_dependency_install_review tests.test_dependency_install_followup
tests.test_dependency_install_finalaudit tests.test_dependency_compatibility_audit
tests.test_offline_cleanup tests.test_opkg_repeated_plan
tests.test_installation_added_regressions
scripts.openwrt_packages.test_firmware_metadata -q
```

New tests cover mixed target/architecture installation, actual binary-name
lookup, mount packages, native-index corruption, mirror/branch source retention,
scoped hashes, missing/bad hashes, no package upload after verification failure,
cancel/cleanup, bounded selected metadata and legacy API behavior. Existing
regressions protect signed local common/capture installs without network access,
no-change handling, exact versions, candidate commit boundaries and opkg paths.
Repository URL construction across the listed targets is synthetic contract
coverage, not proof those releases/targets all exist or were accepted on hardware.

The real official ADB indexes and checksum tables were read, followed by seven
actual APK downloads: libcap, librt, libuv1, libwebsockets-full, ttyd,
luci-app-ttyd and block-mount. All exact versions resolved and every downloaded
byte matched its official SHA256. Temporary download files were removed. See
[live download evidence](other-dependencies-live-download-20261211.json).
No router was contacted or modified during this verification.

## Pending acceptance

Windows actual-machine retest pending. Native Debian 12 startup, relevant
functionality and exit-cleanup acceptance pending; Debian 13 offscreen results
do not substitute for either platform. No build, package, publication, commit
or push is part of this repair.

On an authorized OpenWrt 25.12.6 device, retry other-tools web terminal and disk
mount installation through the configured PC proxy. Confirm both terminal
packages pass post-install checks, the original connected device remains
selected, temporary files are cleaned, and no installed unrelated package was
replaced. Then verify the existing common/capture signed local routes still
work. Other supported firmware versions and hardware remain subject to their
own native solver, installed state and exact official repository availability;
older opkg and local-bundle code paths were protected offline, not reaccepted
on every router. ZeroTier kernel installation and runtime acceptance are pending as described below.

## Follow-up: exact APK TUN support and truthful optional-plugin reporting

The ZeroTier APK path now reads the installed APK kernel record from the device
and checks its Linux version against uname -r. It requires the exact full kernel
version and package architecture to match the official target metadata, derives
the exact kmods directory, and verifies its native index against the target root
checksum table. The kmod-tun row must require precisely that installed kernel.
This route only adds missing TUN on stable official OpenWrt. Existing TUN skips
the module source; other tools and capture requests do not probe the kernel.
The older opkg kernel route and signed local APK common/capture route are unchanged.

Native planning and signature checks remain mandatory. Plans that replace an
installed package, add a kernel, add another kernel module, or select a different
TUN version are rejected. The live device identity is checked again before
installation. Package hashes match the full kmods/<exact-build>/<filename> path,
so a same-basename package from another kernel cannot satisfy the check. Lookup
also selects the exact native-plan version when different feeds share a name.
The full installed identity plus uname is the established official-stable policy;
it does not measure the running kernel's vermagic hash independently.
See [pinned official kernel source contract](zerotier-apk-kernel-sources-20261211.json).

Optional web-plugin absence is reported only after every required exact official
index was read successfully. A native unknown-package result triggers this
verification; signature and dependency errors retain their meaning. Network
failures, corrupt/incomplete indexes and cancellation never prove absence.
The structured missing-plugin error survives both real manager wrappers and
batch aggregation, so the final displayed error includes the current OpenWrt
version, plugin package and the official-source absence reason. Independent
items can continue. No visual UI changes were made.

Final example for this device:

> 当前系统版本 OpenWrt 25.12.6 的官方软件源暂未提供此网页插件：luci-app-zerotier。

Final combined run: **257 tests, zero failures, zero errors, zero skips**, on
Debian 13.8 / Python 3.13.5 / PySide6 6.8.2.1 / offscreen. It includes the original
16 modules listed above plus test_apk_kernel_feed, test_apk_kernel_installation,
test_optional_package_availability, test_optional_package_installation,
test_apk_optional_installation, test_other_dependency_install_fix and
test_dependency_partial_install. All 18 changed/new Python files passed
py_compile, Python 3.10 grammar parsing and UTF-8/mojibake scans. Diff whitespace
checks passed with the repository's original CRLF files retained.

Review found and fixed cancellation exceptions being reported as ordinary
failures, the final batch summary losing the exact missing-plugin explanation,
and a valid native-plan version being shadowed by the first same-name feed.
Two old index mocks were updated to cover the added reader alias; an existing
missing-plugin assertion now verifies the new precise error. These were test
fixture/expectation changes, not weakened installation guards. Independent
source/diff review found no additional blocker in its reviewed snapshot; the
primary agent reviewed the final cancellation and error-propagation changes.

The exact official kmod-tun-6.12.112-r1.apk was downloaded (25,862 bytes) and its
SHA256 matched be4bb73b8157c1f9cc4683ec0a09935465728ac618bae2e49528b7add45ae551.
The freshly downloaded official checksum table also matched the pinned source.
Both native-index refreshes timed out during this follow-up, so the whole live
production download sequence is **not** recorded as passed. Earlier source reads
remain separately dated evidence. See [live-download result and limits](zerotier-apk-live-validation-20261211.json).
Temporary downloads were removed; no router was contacted or modified.

Windows 实机待复测。Debian 12 实机待复测。On an authorized official APK router,
verify ZeroTier with TUN missing and present, a mismatched kernel stopping safely,
service startup after installation, correct missing-web-plugin messages,
cancellation/cleanup, configured proxy selection, and existing capture/common
installation. No application package, publication, commit or push was made.

## Additional final-diff review

On 2026-12-11 the primary agent reread the final APK kernel/repository/metadata
and installation changes, plus optional-plugin errors through the real manager,
route and batch reporting chain. No new issue was found in this reviewed scope;
no production code was changed during this review. Follow-up agents could not
read their task payloads, so this round is not claimed as independent review.

The previous 257 checks plus installation-boundary, mixed-install,
progress-reporting, protected-candidate, error-classification, signal-source and
group-control modules passed together: **322 tests, zero failures/errors/skips**.
The 18 source hashes still match the prior validation record. py_compile,
Python 3.10 grammar, UTF-8/mojibake scans and diff whitespace checks passed.
Injected cancellation and cleanup-failure logs were expected test cases.

These checks do not replace the pending Windows, Debian 12 or router acceptance.
No network refresh, build, commit, push or publication was performed in this round.
