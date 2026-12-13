# Linux 1.3.5_alpha preparation (2026-12-13)

Scope: push source and deliver one local Linux ZIP. No hosted binary publication
or update-channel changes requested. Patch version advanced once from 1.3.4_alpha.

Changes: use the shared green settings button role for check/download actions in
both update pages, and resolve small navigation vector icons from the executable
folder in frozen packages. Existing disabled states and page execution remain.
These are local desktop appearance changes; router commands, parameters and
execution paths do not change, so OpenWrt compatibility research is exempt.

Environment: Debian 13.8 x86-64, pinned project .venv, Python 3.13.5,
PySide6 6.8.2.1 / Qt 6.8.2. Windows requirements remain unchanged.

Validation: 10 targeted tests passed (six chrome icon resolution, three cracker
update page, one theme scope). Changed Python compiled; replacement-character
and scoped whitespace checks passed. Repository source checks passed with the
pre-existing temporary_package_sources.py escape warning. Prior-turn rendered
previews checked both themes for the four green actions and packaged/source
navigation icon comparison. No actual Windows desktop acceptance is claimed.

Windows complete offline CI will be read after push. Windows actual-machine
revalidation, Debian 12 and actual desktop acceptance remain pending. Native
build results, source identity, complete ZIP and permissions are recorded in
build/release-metadata. Generated terminal binary/provenance remain local.
