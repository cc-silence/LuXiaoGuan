# Common settings dialog result compatibility

- Date: 2026-12-11.
- Evidence: user diagnostic ZIP `cc_LuXiaoGuan_常用设置_20261211_165636.zip`.
- The three `common_read` requests completed successfully. Their dialogs failed
  during construction at `router_config_dialog:148` (`CommonComboBox.NoInsert`).
  The two initial-policy requests failed at `router_policy_actions:126`
  (`InitialPolicyDialog.Accepted`). No apply request appears in these workflows.
- Reproduced both failures with Python 3.13.5 / PySide6 6.8.2.1 on Debian 13.8.
- Shared dialog result aliases now explicitly use `QDialog.DialogCode`.
  LAN combo construction uses `QComboBox.InsertPolicy.NoInsert`.
- Scope: local widget enum access only. No remote command, argument, parser,
  capability selection, confirmation requirement, save/apply/rollback contract,
  theme or layout changes. OpenWrt protocol compatibility is unchanged; this is
  not evidence of acceptance on any router release or hardware.

## Official references read

Qt for Python 6.8 documentation, retrieved 2026-12-11:

- https://doc.qt.io/qtforpython-6.8/PySide6/QtWidgets/QDialog.html
  documents `QDialog.DialogCode.Accepted` and `Rejected`.
  SHA256: `3c86c88672bf67b0ac052e2b057c4d31bcb5ded6c8a06b01dc16b26e32ce1e8f`.
- https://doc.qt.io/qtforpython-6.8/PySide6/QtWidgets/QComboBox.html
  documents `QComboBox.InsertPolicy.NoInsert`.
  SHA256: `c463624688beea2092f0a75fee5fa7137eda62980390647632ea72fc3062ba63`.

## Targeted verification

Before the change, the existing LAN save-only and shared-dialog Enter tests
both failed with the reported missing attributes.

After the change:

```text
QT_QPA_PLATFORM=offscreen python3 -m unittest \
  tests.test_dialog_result_compatibility tests.test_common_settings_ui \
  tests.test_dialog_button_keyboard tests.test_initial_policy_feedback -q
Ran 32 tests: 25 passed, 7 skipped.
```

Python compilation, UTF-8 checks and CRLF-aware diff whitespace checks passed.
Skipped tests are not acceptance evidence. Windows, native Debian 12, real
desktop rendering and router end-to-end acceptance remain unverified.

## Follow-up common settings audit

The owner requested protection of working Windows behavior during Linux fixes.
This requirement is now explicit in `AGENTS.md` under dual-platform development.

- Windows pins PySide6 6.3.2 in `requirements.txt`; this Debian 13 desktop uses
  system PySide6 6.8.2.1. Both official API versions document the scoped enums.
- Versioned documentation URLs requested on 2026-12-11 (the server may redirect
  them to newer documentation; these hashes alone do not prove 6.3.2 support):
  https://doc.qt.io/qtforpython-6.3/PySide6/QtWidgets/QDialog.html
  SHA256 `d2038a347d4415db5c3a5254342b279a6440fa8741e6190e1148568bb0df1fe5`;
  https://doc.qt.io/qtforpython-6.3/PySide6/QtWidgets/QComboBox.html
  SHA256 `70c1e192877af39f340b4ced77bc18ab0e6dea225a80d275fd11c56eb6df6269`.
- Exact 6.3.2 binding source was additionally read and confirms both enum types:
  https://raw.githubusercontent.com/pyside/pyside-setup/v6.3.2/sources/pyside6/PySide6/QtWidgets/typesystem_widgets_common.xml
  SHA256 `c4dbc264e72d686d3d57531a3eaa9a0f4759bf0092e8e840191c4de20ac8557c`.
- Read-only review covered 54 related UI files and 262 Qt class/namespace
  attributes. No additional missing enum access was found in this scope.
- The shared fix also covers password, homepage, AP identity, maintenance,
  relocation, orphan-interface and monitor-cleanup dialog result access.
  No additional production changes were necessary.
- Added real modal two/three-button result checks, close/Escape rejection and
  custom LAN netmask input without insertion into the preset list.

Expanded verification used an isolated temporary virtual environment with
system PySide6 and `lupa==2.8` (project CI dependency). The initial system-only
run lacked lupa: 90 tests, 4 dependency errors and 29 skips; it was not a pass.
A test cleanup issue in the new modal test was corrected to respect the shared
dialog's existing automatic deletion. The final run passed all 142 tests with
no failures or skips across these modules:

```text
test_common_settings_ui, test_common_settings_feedback,
test_common_settings_layout, test_common_settings_audit_fixes,
test_common_settings_compatibility_fixes, test_common_settings_recheck,
test_common_settings_second_audit, test_router_policy_ui,
test_dialog_button_keyboard, test_transient_dialog_lifetime,
test_initial_policy_feedback, test_lan_ipv4_form,
test_dialog_result_compatibility, test_maintenance_ui,
test_maintenance_choices, test_ap_batch_editor,
test_homepage_and_proxy_defaults, test_relocation_ui, test_signal_actions_ui
```

These are local offscreen and simulated-device checks, not live router writes.
Windows runtime acceptance, native Debian 12 and real desktop interaction remain
pending. API compatibility evidence is not Windows runtime acceptance.

## Two additional review rounds requested by the owner

Both rounds used Debian 13.8, Python 3.13.5, PySide6 6.8.2.1, offscreen Qt
and the same isolated lupa-enabled environment. No further production changes.

### Round 1: common settings entry points

Ran 97 tests: 94 passed, one assertion failed and two raised errors; no skips.
Included common settings UI, maintenance UI/choices, policy UI, AP editing,
homepage, relocation, shared signal actions, monitor dialogs, router password
and the new dialog-result regression tests.

The three failures were reproduced identically in a separate process after
loading both affected production modules from Git HEAD instead of the working
copies. This comparison does not restore or overwrite workspace files, and
does not claim that all other workspace changes match HEAD.

- `test_auto_capture_start_entries_wait_for_cleanup_task`: the test's
  `SimpleNamespace` service lacks `_reject_disposed`, now required by the real
  service entry point. This fails before any dialog result is involved.
- `test_success_handoff_clears_secret_and_finishes_writer`: the test's owner
  lacks the Linux async `credentials` service.
- `test_credentials_update_only_the_original_connection`: the test expects a
  Windows credential function while the real host selects the Linux path.

These pre-existing test/fixture mismatches remain unresolved; this round must
not be reported as entirely passing or as proof of a live feature defect.

### Round 2: shared behavior and platform boundaries

- 45 tests passed with no skips: Qt runtime version admission, real modal
  results, Enter/Escape/close handling, transient dialog release, management
  diagnostics, LAN boolean/form behavior, common settings layout/feedback and
  Linux combo popup rendering.
- 12 additional tests passed: current Linux password handoff and factory-reset
  credential contracts, including original-target ownership and error paths.
- Two password tests passed when both business and credential-dispatch layers
  consistently selected the Windows branch; credential operations remained
  mocked. An initial business-layer-only simulation passed one and failed one
  because credential dispatch still selected Linux. Neither simulation is a
  Windows runtime check.
- Independent read-only review found no changes to 0/1 dialog results,
  three-button `ActionNo=2`, AP `Discarded=2`, subtype overrides, imports or
  resource ownership. Scoped enums match the exact 6.3.2 binding API.
- Python compilation and CRLF-aware diff checks passed. Windows native runtime,
  native Debian 12, desktop interaction and real router operations remain
  unverified. No claim of full Windows acceptance is made.
