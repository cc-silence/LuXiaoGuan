# Linux desktop actions and button icons

Scope: local computer UI and file-manager launches only; router commands and
capture behavior are unchanged. This is exempt from OpenWrt command review.

Shared action buttons convert supported symbol prefixes into bundled vector
icons, including dynamic start/stop/wait states. Sweep buttons and common dialog
buttons use the same implementation. Capture-page plain buttons with symbol
prefixes use this shared button as well. Existing icon resources, themes and
scaling infrastructure remain the source of rendering.

Directory entry points use the shared platform helper. Frozen Linux launches
restore LD_LIBRARY_PATH_ORIG (or remove the bundled library path) and exclude
bundled Qt plugin directories from the child environment, while preserving the
desktop session. xdg-open/gio are launched without a shell. A bounded monitor
reports nonzero exit on the Qt application thread and releases its tracking.
Long-lived file managers are not killed when the 20-second monitor expires.
Request acceptance does not prove that a desktop window became visible.

Primary reference read on 2026-12-10:
https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html
section on launching external programs and LD_LIBRARY_PATH sanitization.
The documented packaging behavior is a relevant failure mechanism; the user's
Debian 13 error has not been reproduced locally, so its exact cause remains
unconfirmed.

Validation:

- Windows, CPython 3.10: 46 targeted tests passed across action buttons, desktop
  environment/launcher, folder actions, icon resolution, startup, report privacy,
  capture display privacy and takeover dialogs.
- Debian 12 WSL, CPython 3.10.22 / PySide6 6.3.2: the same 46 targeted checks
  passed in 30.572 seconds, including actual subprocess failure delivery and
  removal of bundled Qt plugin paths while preserving external plugin paths.
- Windows system-platform capture of representative buttons visually reviewed:
  light/dark icons and Chinese text render. Offscreen Windows has no fonts and
  was used only for icon pixels and behavior assertions.
- test_auto_capture_cap_toggle_and_pull_cleanup exits with code 1 during the
  ninth test in a combined run, without a unittest summary. Loading committed
  HEAD versions of the changed UI modules reproduces the same exit; the ninth
  test passes alone. This suite is not counted as passed.
- Debian 13 actual desktop, file-manager window visibility, frozen corrected
  application and X11/Wayland acceptance remain unverified. No corrected ZIP
  has been built in this round.
