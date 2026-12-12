# Download and SSH disconnect diagnostic evidence

Scope: add observations and feedback ZIP fields only. No router command,
dependency source order, timeout, relocation retry or rollback policy changes.
OpenWrt command compatibility audit is exempt because execution is unchanged.

The December 9 feedback reports five SSH disconnects. Two coincide with
relocation status commands that receive no exit status and observe a disconnected
transport. Both relocation transactions restore their prior configuration.
The router boot identity is unchanged across reconnects. The existing logs do
not establish who terminated the transport or why; they do not prove Wi-Fi loss.

New evidence:

- `bundle_downloads`: bounded route attempts for manifests and archives, with
  route category, sanitized destination, stage, HTTP status, byte counts,
  elapsed time and safe exception information.
- `ssh_connections`: bounded device-scoped connection lifecycle, including
  explicit close, invalidation, transport termination, saved transport exception,
  operation failure and missing command exit status. Keepalive configuration
  is not interpreted as proof of a received response.
- Login and dependency feedback scopes retain connection and router-health
  evidence; dependency feedback also retains download route evidence.

No passwords, raw exception messages, command contents or proxy credentials are
added. Feedback export validates the fields again. Missing transport exceptions
remain explicitly unknown; new logging cannot reconstruct old missing evidence.

Validation environment: Debian 13.8, project virtual environment, Python 3.13,
Paramiko 3.5.1. Focused lifecycle, download and real feedback-ZIP export checks
are recorded in the task delivery. Windows 实机待复测; Debian 12 and real-router
acceptance were not performed. No release package was built or published.

Final integrated checks: 51 tests passed (31 lifecycle/channel/scoped-panel
checks plus 20 download/export/operation checks). Modified Python files compile;
the scoped diff whitespace check passes. The additional baseline failures below
are not counted as passing checks.

Existing unrelated failures encountered during focused checks:

- `tests.test_router_health_evidence.RouterHealthTests.test_real_resource_probe_preserves_stats_and_emergency_threshold`
  constructs a SimpleNamespace without `_disposed`, which the existing
  `AutoCaptureService.poll_resources` reads. Neither file was changed.
- `test_ensure_ssh_compatibility_registers_ssh_rsa` fails its existing algorithm
  ordering assertion under the installed Paramiko 3.5.1; compatibility setup was
  not changed.
- `tests.test_resumable_download.ResumeTests.test_updater_resumes_signed_blob_after_failed_invocation`
  supplies an update manifest rejected by the existing platform-aware parser
  on this Linux environment. The test and manifest parser were not changed.

The inspected local Paramiko source is Debian `python3-paramiko 3.5.1-3`,
`/usr/lib/python3/dist-packages/paramiko/transport.py`, SHA256
`71e479a198ec205f7b17de654046d8b147fe3897445ad40f5382560757030262`.
Diagnostics read the stored exception without calling the consuming getter.
