# LAN login handoff and Linux backup defaults

Date: 2026-12-11. User requested the same logout behavior on Windows and Linux
after a successful LAN IP change, and the desktop as the Linux backup default.

## Scope and behavior

- Router management releases the completed writer slot, cancels queued old
  requests and invokes the existing asynchronous disconnect service after a
  verified LAN address change. Login state and the in-memory password are
  cleared through the existing disconnect completion path.
- This handoff belongs to the resident service, so it works independently of
  whether the settings page is visible. It checks connection object identity
  and device fingerprint before and after queued-request cancellation.
- Save-only, unchanged addresses, system settings, failed/unverified force
  application, rollback and uncertain results do not trigger this handoff.
  No automatic login or repeated apply is added. A rejected disconnect start
  is reported explicitly instead of being presented as a completed logout.
- Linux backup save pickers use the shared system desktop-directory resolver,
  including localized desktop names. Existing generated filenames and backup
  before maintenance share the same default. Windows keeps the filename-only
  picker default. Cancellation does not submit a backup request.
- No theme, layout, remote command, capability selection, parsing or router
  apply/confirm/rollback implementation changes are included.

## Compatibility reference read

Local full-audit source cache was absent. Read the existing audit entry and
retrieved the exact rpcd source identified by that entry:

https://raw.githubusercontent.com/openwrt/rpcd/8d26a1ba3a175016b342cc5e25d340c08ae20eed/uci.c

SHA256: `84e8e3ecc502476dda227df4671473a64c22a78f34849c1987b5e064cdedfe6f`.

Inspected apply/confirm/rollback functions: confirmation cancels the rollback
timer and clears its session state. The local logout is requested only after
the existing checked-apply implementation has verified and confirmed success.
This source is not substituted for every supported release. No router protocol
change is made; the new policy consumes the existing checked result on all
supported hardware without model or version guessing. All supported router
release/hardware end-to-end acceptance remains pending.

The additional OpenWrt network-configuration web page could not be retrieved
because its TLS certificate verification failed. TLS verification was retained.
No new network command or undocumented router behavior depends on that page.

## Targeted validation

Environment: Debian 13.8 x86-64, Python 3.13.5, system PySide6 6.8.2.1,
Qt offscreen, temporary isolated environment with project `lupa==2.8`.

Final command:

```text
python -m unittest tests.test_lan_login_handoff tests.test_lan_apply
  tests.test_checked_apply tests.test_backup_desktop_default
  tests.test_maintenance_choices tests.test_common_settings_ui
  tests.test_force_apply tests.test_force_apply_ui
  tests.test_router_policy_worker -q
```

Result: 84 tests passed, no failures or skips. Python compilation, UTF-8 checks
and CRLF-aware diff whitespace checks passed.

The handoff tests cover the real management queue and real asynchronous
disconnect entry/completion methods with a simulated router transport. They
verify background execution, task-slot ordering, disconnected state, cleared
password and released workers. Platform policy cases and desktop picker inputs
are simulated; they do not certify native Windows or native Debian 12 desktops.
No real router configuration was changed. Windows and Debian 12 native runtime,
file dialogs and real-device acceptance remain pending.
