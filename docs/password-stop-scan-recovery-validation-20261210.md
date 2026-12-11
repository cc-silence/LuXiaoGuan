# Password stop cleanup and subsequent scan recovery

Date: 2026-12-10. Source version: 1.2.4 (not packaged). Validation host:
Windows 10 build 19041, project .venv Python 3.10.11 AMD64.

## Evidence and diagnosis

User archive: `bachong_LuXiaoGuan_抓包_20261209_153821.zip`, SHA256
`c0e0a80a31e6017193535621248a5f1b5c9d8ed85b21466b386b09ab93950592`.
Although its parent directory is named XDR6088, the exported device identifies as
TP-Link TL-WDR5620 V1, `tplink,tl-wdr5620-v1`, OpenWrt 22.03.7
`r20341-591b7e93d3`, ramips/mt76x8, mipsel_24kc, kernel 5.10.221,
application 1.2.3. This discrepancy does not establish that two routers were used.

At 2026-12-09 07:32:39 UTC, cancellation interrupted the native control status
request. Two subsequent command-channel failures report SSHException at
`exec_request`, reason `channel_closed`, while the connection remains connected.
The final request length is 194 bytes, matching the existing pending-UCI-change
probe. The exported operation name is redacted, so this match supports but does
not prove the exact failed command. Recovery then reports errors and preserves
its durable record. The retained record explains the repeated scan admission
error. On re-login at 07:35:56–57 UTC, configuration and runtime recovery checks
both report verified.

The underlying reason the router closed those channels remains unknown. Neither
the screenshot nor archive establishes a failure caused by switching routers.

## Change and scope

- Add the four read-only recovery queries to the existing bounded channel retry
  policy: at most two retries within the original deadline and connection identity.
  Recovery mutation replay policy is unchanged; no delay is added.
- Run existing device-bound pending-password recovery before scan preflight reads
  radio occupancy, and before direct scan execution creates resources. Empty
  record sets issue no recovery command. Unconfirmed recovery still blocks scans.
- Check the authenticated fingerprint at recovery entry and connection identity
  before/after recovery requests, after command queue admission and under the SSH
  client lock when capturing the connection used to send the command. Retain
  records when those checks fail.
- Reject a stale scan-confirmation fingerprint before any recovery operation.
  Check other pending task/takeover cleanup before restoring password state.
- Retain fixed recovery operation names in sanitized diagnostics. No command
  contents, credentials or router output are added to exports.

This changes router-operation orchestration, so compatibility review applies.
It introduces no remote command, UCI field, runtime parser, driver/package change,
platform branch, version branch or radio-number assumption. Existing guarded
restore/apply/read-back commands remain shared across supported systems and
hardware. Exact 22.03.7 source review below supports the reported device only;
it is not a fresh audit or real-device acceptance of all supported releases.

## Official sources read

Retrieved through the configured per-request curl proxy on 2026-12-10. Hashes are
SHA256 of the downloaded source bytes.

- [22.03.7 netifd package](https://raw.githubusercontent.com/openwrt/openwrt/v22.03.7/package/network/config/netifd/Makefile): pins netifd to `76d2d41b7355e02f95fbfa79affbd232fb090595`.
  Hash: `6246c148b799ce9ec35806a496b638f5d37025dae98c152d7149efef0af622b3`.
- [22.03.7 UCI package](https://raw.githubusercontent.com/openwrt/openwrt/v22.03.7/package/system/uci/Makefile): pins UCI to `f84f49f00fb70364f58b4cce72f1796a7190d370`.
  Hash: `5633f42556245af576b2964c37ee1a01cd13933cc2259e7db12e0002585fa50c`.
- [Pinned UCI CLI](https://raw.githubusercontent.com/openwrt/uci/f84f49f00fb70364f58b4cce72f1796a7190d370/cli.c): changes displays pending deltas; delete stages changes; commit persists them. The added retry names perform reads, not commits or deletions.
  Hash: `39e1cc18a36172fb80d9b37f0af77d78ae935bd8a020978a7895d9e76a24e112`.
- [Pinned netifd ubus](https://raw.githubusercontent.com/openwrt/netifd/76d2d41b7355e02f95fbfa79affbd232fb090595/ubus.c): existing reload/status entry points.
  Hash: `8242c94830a4ad2a26a0362a5bdb09ee2b64c687d17592b1177d8d69d837c502`.
- [Pinned netifd wireless](https://raw.githubusercontent.com/openwrt/netifd/76d2d41b7355e02f95fbfa79affbd232fb090595/wireless.c): status includes up, pending, disabled and interfaces with section/ifname identity, used by existing read-back checks.
  Hash: `07f82ff6dd085dc4561f3a8f1fc821fcc671e5057d7e707d4e455d2ecbe8fe3d`.

## Offline validation

Initial combined run: **103 tests passed**, 0 failures/errors/skips, 7.808 seconds.
Executed with `.venv/Scripts/python.exe -X utf8 -m unittest` and these modules:

```text
tests.test_password_stop_scan_recovery
tests.test_password_recovery
tests.test_password_recovery_boundaries
tests.test_command_channel_retry
tests.test_management_execution
tests.test_scan_takeover
tests.test_login_recovery_admission
tests.test_password_transport
tests.test_verification_cleanup
tests.test_password_control
```

New cases exercise cancellation cleanup after two read failures, exhausted cleanup
followed by same-connection scan recovery, direct scan recovery ordering, recovery
failure blocking resource creation, cancelled admission, another device preserving
the original record, connection replacement during reads, sanitized operation
identity, and read-only versus mutation retry boundaries. Existing login tests
include local loopback SSH. Router recovery responses in the new tests are mocks.
Changed Python files pass py_compile and contain no Unicode replacement characters.

## Follow-up code review

Review found three gaps in the initial change and reproduced them before fixing:

1. Connection checks surrounding `runner.run()` did not protect the queue wait or
   transport entry. Loopback SSH tests showed that an obsolete recovery command
   could be sent before the post-check rejected the result. The admitted identity
   now reaches command execution and the locked SSH connection capture. Each retry
   also checks the expected identity. A later login cannot receive that command.
2. Direct scanning checked its saved confirmation fingerprint after recovery.
   A stale confirmation now fails before any recovery read or write.
3. Pending non-password task cleanup was checked after password recovery, and was
   absent from the scan preflight. Both entries now share `prepare_scan()`, which
   checks pending task/takeover ownership before attempting password recovery.

The reviewed production changes passed **131 focused tests**, no skips, in
23.238 seconds. This run adds `tests.test_recovery_connection_binding`,
`tests.test_ssh_channel_isolation`, `tests.test_ssh_liveness` and
`tests.test_ssh_compatibility` to the initial module list. The new transport cases
use actual local SSH and harmless fixture commands, not a router. They verify
that a replacement connection receives no obsolete command, while a matching
connection still works. Follow-up cases additionally cover connection replacement
between retries, lock release to a different thread, and pending radio takeover.

An adjacent run initially found one existing baseline failure:
`PendingRecoveryAdmissionTests.test_pending_message_explains_relogin_scan_and_failure_steps`
read the workstation's real password-record directory before checking its pending
task message. Executing the unmodified HEAD version of `ReconnectCleanup` reproduced
the same `RecoveryRecordsUnavailable` error. The test now supplies an empty mock
password record store so it checks the intended task-cleanup message independently.
After that fixture correction, **64 adjacent tests passed**, no skips, in
20.161 seconds: `test_password_stop_scan_recovery`, `test_recovery_connection_binding`,
`test_initial_reconnect`, `test_process_stop_verification`,
`test_process_recovery_boundaries` and `test_capture_channel_recovery`. This run
overlaps the 131-test run; the totals must not be added as distinct tests.

No live router operations, build, publication or native Debian 12 validation were
performed. Shared Python orchestration has no new operating-system dependency;
this is not evidence of Debian acceptance. Remaining acceptance: on the reported
device, cancel password verification, confirm temporary configuration/runtime
cleanup, scan again without re-login, and verify restored original radio flags.
Repeat the affected workflow on a previously working older OpenWrt device. On
Debian 12, check dependencies, imports, startup, cancellation/recovery/scan and
clean shutdown in its native desktop environment.
