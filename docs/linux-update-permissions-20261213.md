# Linux update directory permissions (2026-12-13)

Scope: resolve the reported Linux update failure. No new package, version bump,
installation, restart or hosted release is requested. This is local computer
update storage; router operations are unchanged and OpenWrt research is exempt.

The installed root /home/software/LuXiaoGuan belonged to the current user but
had mode 0775. The update cache had mode 0755. The existing updater correctly
rejected group-writable installation storage before receiving the ZIP. The
generic PermissionError translation incorrectly described this as lacking write
access. Keep the ownership and permission checks, distinguish their failures,
and give actionable messages. Future ZIPs explicitly declare their root as 0755
instead of leaving its creation permissions to the extracting environment.

The current installation root was changed through its validated directory file
descriptor from 0775 to 0755, removing only group/other write bits. No recursive
permissions, file contents, pending install or running process were changed.
Both root and cache pass the real ownership check; no pending-linux handoff exists.

Environment: Debian 13.8 x86-64, project .venv Python 3.13.5. Sixteen archive
layout checks passed, including system unzip under umask 0002. Forty-one tests
in test_linux_full_package, test_linux_update_pipeline and test_linux_update_handoff
passed with umask 0022 and an isolated writable XDG_STATE_HOME under /tmp. Initial
test invocations exposed group-writable fixtures and sandbox read-only user state;
they are not recorded as passes. The passing run emitted an interpreter shutdown
resource warning. Repository source checks passed with the existing unrelated
temporary_package_sources.py escape warning.

Four targeted permission diagnostic tests also passed, covering accepted modes,
foreign ownership, group/other write rejection and ordinary permission errors.
Changed Python syntax and UTF-8 scans passed.

Follow-up review found and corrected a Windows test portability issue: os.geteuid
does not exist on Windows, so the test mock now permits the missing attribute.
The four diagnostic tests also pass with that attribute removed to model its
absence; this is not Windows actual-machine acceptance. A six-module isolated
review passed 78 tests without skips, including 17 Linux build checks. A further
regression confirms the unchanged full-package reader produces the same inventory
for older ZIPs and ZIPs with the new explicit root directory. Python 3.10 syntax
parsing and UTF-8 checks passed for all changed Python files.

Second review: 36 pre-existing error-classification cases match HEAD exactly,
including ordinary Windows-style access-denied errors and their user messages.
Windows installer, transfer, dispatch, dependency pins and spec have no diff.
The 12 user-error tests passed. Broader shared checks were not all runnable on
Linux: test_update_diagnostics_audit hit the pre-existing Windows-only
subprocess.CREATE_NO_WINDOW path; test_public_branding could not import winreg.
These are not counted as passes and no Windows production changes were made
to make those checks run on Linux. The prior-client archive reader accepts the
explicit root entry; signed ZIP size/hash continue to cover the complete archive.

Actual application download/install after the permission correction remains for
the user to retry. No full live update is claimed. Debian 12 remains unverified;
Windows actual-machine retest remains pending. Windows pinned dependencies and
the permission policy remain unchanged.

## Requested Linux package

The owner subsequently requested a new local Linux package. APP_VERSION was
advanced once to 1.3.6_alpha. The pinned .venv builder completed with its shared
build lock and delivered dist/LuXiaoGuan_v1.3.6_alpha_linux-x64_20261213_035705.zip.
No hosted binary publication or channel switching was requested or performed.

The archive is 86,722,684 bytes, SHA256
4c9eeafd9cc4f0f799abed8e5f993a69f1d80ea92ecd50bd8f4a998b0e531362.
All 130 native updater regression tests passed. Frozen SSH dependency and
six-page/settings offscreen smoke checks passed; 818 frozen project modules
and the main entrypoint were verified against the build input sources.
The separate four permission diagnostic tests passed. Independent verify_archive,
full ZIP CRC and delivered-byte SHA256 checks passed for all 975 members.
The explicit root directory is 0755; the native x86-64 executable and terminal
library retain their verified executable modes. Previous successful Linux staging
was removed only after the new complete ZIP had passed the builder checks.

This remains a Debian 13.8 build; Debian 12 runtime and Windows actual-machine
acceptance are pending. The new error messages are now included in this package.
