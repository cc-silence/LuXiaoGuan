# Source push and Linux build preparation (2026-12-13)

Requested scope: commit and push the current source changes, then build one local
Linux application ZIP. No binary publication or update-channel change requested.
Product version incremented once from 1.3.3_alpha to 1.3.4_alpha.

Environment: Debian 13.8 x86-64, project .venv, Python 3.13.5,
PySide6 6.8.2.1 / Qt 6.8.2, Paramiko 3.5.1. Linux build preflight passed
using the existing Debian 13 system profile and PyInstaller 6.20.0.

Validation before commits:

- Update trust, real loopback TLS, manifest and download regressions: 97 passed;
  details in update-network-review-20261212.md.
- Independent router-service review: 194 passed, no skips. Modules:
  test_connection_diagnostics, test_common_bundle_diagnostics,
  test_connection_download_export, test_ssh_channel_isolation,
  test_command_channel_retry, test_dependency_log_panels,
  test_operation_diagnostics, test_missing_bundle_resources,
  test_common_offline_bundle, test_stale_bundle_fallback, test_bundle_layout,
  test_bundle_short_paths, test_signal_runtime, test_relocation_transport,
  test_relocation_cleanup, test_relocation_discard_hotspots,
  test_relocation_json_contract, test_offline_bundle_route_fallback,
  test_bundle_archive_cleanup, test_ssh_liveness, test_relocation,
  test_signal_recovery. These are tests.* modules.
- An additional main-agent invocation passed 55 tests in six relevant modules;
  two extra module names were incorrect and could not import. Those command
  selection errors are not test passes. The correct JSON/transaction modules
  were covered by the independent review above.
- Repository source checks passed; the unchanged
  temporary_package_sources.py:97 retains its existing escape warning.
- Changed Python syntax, replacement-character scans and scoped whitespace
  checks passed. No router, system certificate store or proxy setting modified.

The locally generated native terminal .so and its matching provenance hash stay
local; they are build inputs, not application source changes in these commits.
Windows complete offline regression must be checked through the existing GitHub
CI after a successful push. Windows 实机待复测; Debian 12, actual desktop and
router acceptance remain unverified. Existing Debian 13 checks do not establish
Debian 12 compatibility. Build reports separately record the exact package
integrity, frozen source and startup results; no unperformed check is passed.
