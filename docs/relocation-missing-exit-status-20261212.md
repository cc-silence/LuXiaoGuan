# Relocation verification missing exit status

The December 9 v1.1.0 feedback contains two relocation verification commands
with exit_code=-1, no exception markers and connected_after=false. The signal
execution boundary previously classified these as execution failures, bypassing
the existing bounded reconnect verification and entering rollback immediately.

The shared boundary now classifies missing exit status as disconnected only
when the observed connection is explicitly false, otherwise as transport.
Cancellation and timeout retain precedence. Genuine nonzero command statuses
remain execution failures. No command, Lua transaction, timeout, identity check,
reconnect loop or rollback policy was changed. Stage submission is not retried.

Compatibility review follows the actual ApplyChannel -> WirelessSetupManager ->
RouterSignalManager path. This is a PC-side SSH result interpretation change,
independent of OpenWrt release, CPU or router model; it adds no router capability
requirements or commands. Reviewed local Paramiko 3.5.1 channel.py and the
existing official-source index in password-control-124718-review-20261105.json.
The exact source bytes match the recorded upstream 5.0.0 channel.py SHA256:
3173be0b9762a72f10d12861f5c791f823cf88107eb2c4fff68220c3306143fa.
recv_exit_status documents -1 when no exit status was provided; this alone does
not establish a disconnected login. No online lookup was needed.

Tests cover missing-status classification with active, inactive and unknown
connections, cancellation/timeout precedence, actual Lua relocation verification
after a missing-status response, single stage submission, genuine nonzero-status
rollback, lost stage/confirmation replies, cancellation, identity rejection and
restored configuration verification. The Lua substitutes execute production Lua
against isolated configuration fixtures, not a real router.

Environment: Debian 13.8, project .venv / Python 3.13 / Paramiko 3.5.1. Installed
the project-pinned test dependency lupa==2.8 from the cached wheel. Initial tests
could not execute Lua scenarios due to its absence; these were rerun afterwards.
Windows 实机待复测; Debian 12 and actual router relocation remain unverified.
The underlying reason for the original transport termination remains unknown.
No application package, publication, commit or push was performed.

Validation: 54 signal/relocation/cleanup tests passed, followed by 32 transport,
preserve/discard-hotspot and JSON-contract tests passed (12 overlap, 74 unique).
No skips or failures after installing the pinned Lua test dependency. Python
compilation and the scoped diff whitespace check passed.
