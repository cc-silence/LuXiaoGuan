# Linux alpha packaging validation (2026-12-12)

Version: 1.3.3_alpha. This task changes local packaging and build admission;
it does not change router execution commands or UI appearance.

The default bin/crack_password.txt is now selected as an exact tracked Linux
asset and required by directory/archive validation. ZIP regression checks
verify its bytes and 0644 permissions; a matching baseline cannot hide its absence.

The existing Debian 13 system-runtime profile is now admitted by the application
builder. It requires the verified Debian system Python 3.13 (or a system-site-packages
virtual environment based on that interpreter), the matching Qt 6.8.2 terminal
provenance, and PyInstaller 6.20.0. The Debian 12 private-runtime checks remain.
Build children use umask 0022 without changing the parent process, preventing
login umask 0002 from creating unsafe group-writable update test directories.
Tracked and pending source inputs are hashed before and after freezing, in
addition to comparing frozen project bytecode and the entrypoint with source.

## Evidence

- Debian 13.8 x86-64, Python 3.13.5, PySide6 6.8.2.1 / Qt 6.8.2, GNOME X11.
- 48 initial packaging/runtime/registry checks: 47 passed, one Windows-only skip.
- Four frozen-source checks and nine terminal/process checks passed.
- Required native update regression: 129 tests passed, no skips.
- Frozen SSH dependencies and six-page/settings startup passed offscreen.
- Real inherited X11 display: temporary installation, startup and uninstall
  passed; the external user-data preservation marker survived.
- Acceptance used private temporary settings/runtime directories and permission
  to create local IPC sockets; the running user application was preserved.
- Complete ZIP size: 86,704,608 bytes; all members and hashes verified.
- SHA256: 877268c71a308640e897bb253b194475c23549f6c5461943e54b6963ee9b2450.
- Included default dictionary: 297 bytes, mode 0644, equal to the source file.
- 815 frozen project modules and the versioned entrypoint matched source.

The local release records under build/release-metadata retain exact source
hashes, dependency inventory, native acceptance logs and cache cleanup results.
Build artifacts and the newly generated terminal binary remain local.

## Limits

Windows actual-machine revalidation pending. Debian 12 actual-machine acceptance
pending. These Debian 13 results do not certify other desktop sessions or physical
routers. Existing pending dependency-installation edits were included in the
recorded build source identity; their own validation reports retain their limits.
GitHub Windows offline CI is checked separately after source push.
