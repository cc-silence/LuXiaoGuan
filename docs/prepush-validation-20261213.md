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

## Local Linux delivery

Source snapshot: 24de3a2 (five functional/preparation commits above origin/main).
The build finished successfully using the existing locked Linux builder; its
prior verified Linux staging directory was retired only after ZIP verification.

- Archive: dist/LuXiaoGuan_v1.3.4_alpha_linux-x64_20261212_234007.zip.
- Size: 86,722,121 bytes.
- SHA256: f073db87755f57666af9edadc77774243d6e3b89eda84e0cf8edaa9eafff5b10.
- Independent verify_archive and complete ZIP CRC checks passed (974 members).
- 818 frozen project modules and the entrypoint match current source; update
  ca_trust/checker also match the recorded build input identities.
- Main executable and terminal library are x86-64 ELF with mode 0755; all member
  permissions match the baseline. OpenSSL TLS plugin, libssl.so.3 and
  libcrypto.so.3 are present.
- All 129 native Linux updater checks passed in 10 modules without skips.
  Frozen SSH dependency and six-page/settings offscreen startup checks passed.
  Offscreen output has expected tray/window-mask plugin warnings.
- This is a Debian 13 build. Debian 12, actual desktop and Windows acceptance
  remain unverified. No binary upload or update channel change occurred.

GitHub source push is currently blocked by authentication. Existing gh credentials
return HTTP 401; the configured Git helper requires browser OAuth login, which
did not finish during the bounded push attempt. No credentials, accounts, remotes
or TLS-verification settings were changed. This host supports GnuTLS only, so
the documented Linux fallback to the default Git TLS backend was used. Windows
CI cannot be reported as passed before a successful push and CI result.
