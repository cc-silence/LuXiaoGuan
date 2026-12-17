# Management path failure diagnostics — 2026-12-17

## Scope and behavior

This change only adds evidence collection after the existing SSH return-path probe
cannot resolve a path. The original probe, successful result, safety decision, and
wireless takeover behavior are unchanged. On failure, the original report is retained
and one additional bounded, read-only probe records route/neighbor output, bridge FDB
and `brctl` output/help, command availability, and sysfs bridge-port mappings. The
capture operation remains blocked if the path is unknown, including when the extra
probe fails or is cancelled.

The diagnostic keeps at most eight reports, with six sections of at most 64
structured rows. IPv4/IPv6 addresses and MACs are not retained; only a boolean
peer marker and numbered interface references (`if1`, `if2`, ...) survive.
Command errors are mapped to a fixed category; arbitrary stderr and help text are
never exported.

## Compatibility evidence

- OpenWrt 19.07.10 BusyBox package Makefile identifies BusyBox 1.30.1:
  https://raw.githubusercontent.com/openwrt/openwrt/v19.07.10/package/utils/busybox/Makefile
  SHA-256: `e9174acd761b1d75de0d6c695d28984c5c623e7eccf8939d0f2d75b8647d01c4`.
- BusyBox 1.30.1 `networking/brctl.c` lacks `showmacs` in its command and help
  tables: https://raw.githubusercontent.com/mirror/busybox/1_30_1/networking/brctl.c
  SHA-256: `dcc9fb68f94e8e4602dc9442a827ccf801f42c30fe497634aa593cc63d412966`.
- OpenWrt 23.05.5 BusyBox package Makefile identifies BusyBox 1.36.1:
  https://raw.githubusercontent.com/openwrt/openwrt/v23.05.5/package/utils/busybox/Makefile
  SHA-256: `77043bf2153ddbfc8fe37aadc959a5761503d668b224b2e7016592048aa2a346`.
- BusyBox 1.36.1 `networking/brctl.c` includes `showmacs BRIDGE`:
  https://raw.githubusercontent.com/mirror/busybox/1_36_1/networking/brctl.c
  SHA-256: `8a4cb9dd4b1db29201f57a41430e747024d5c8193a8b383620db4a94e1f4aa54`.
- Linux v4.14 and v6.1 bridge sysfs `port_no` returns hexadecimal text; the
  existing parser already uses `int(value, 0)`:
  https://github.com/torvalds/linux/blob/v4.14/net/bridge/br_sysfs_if.c
  https://github.com/torvalds/linux/blob/v6.1/net/bridge/br_sysfs_if.c

These sources justify collecting runtime help and preserving tool output shape;
they do not prove the user's 19.07-SNAPSHOT behavior. No router was accessed.

## Validation

Environment: Windows 10 build 19044, AMD64, project-pinned Python 3.10.11;
2026-12-17. No desktop UI or physical router was exercised. The extra probe uses
the shared command runner and adds no host-platform-specific production code.

Focused offline checks:

```text
python -m unittest tests.test_management_link tests.test_management_link_diagnostics tests.test_management_probe_shell tests.test_operation_diagnostics tests.test_command_channel_retry tests.test_management_log_audit -v
Ran 48 tests — OK
```

An earlier script-test run hit its existing eight-second subprocess deadline,
including unchanged original-probe cases. The shell suite subsequently passed
alone (5 checks), and the final combined run passed in 17.494 seconds with the
same deadline. No production timeout or test deadline was increased.

The scope is shared runtime capability evidence for official OpenWrt 19.07,
21.02, 22.03, 23.05, 24.10 and 25.12; no model, target, architecture, package,
wireless driver, installation path or successful capture command was changed.
This does not certify the full release/model matrix. Login/dependency-only ZIPs
retain their original category filters; use the capture feedback export for this
evidence. The additional read-only command uses the existing bounded channel
retry policy, within its eight-second total budget.

The checks cover unchanged single-probe success behavior, one read-only follow-up
after failure, continued blocking, old `brctl` fallback parsing, IPv4/IPv6, and
redaction. Windows desktop acceptance, Debian 12 runtime, and real-router behavior
remain pending. Existing unrelated user edits in `main.py` and updater files were
not changed.
