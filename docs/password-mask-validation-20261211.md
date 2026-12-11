# Linux password-mask spacing

Date: 2026-12-11. Environment: Debian 13.8 x86-64, Python 3.13.5,
PySide6 6.8.2.1 / Qt 6.8.2. Desktop X11/xcb and Qt offscreen checked.

## Evidence and scope

The actual application font path requests Microsoft YaHei and currently
resolves to Noto Sans, 11pt. On this desktop the native U+2022 bullet advances
5.625 pixels, so the user's reported sparse rendering was not reproduced under
the current default font. With Noto Sans CJK SC, the same bullet advances 15
pixels while its visible ink occupies 5 pixels. This reproduces sparse dots,
but does not establish which font rendered the user's screenshot.

The shared PasswordLineEdit preserves the native mask unless Linux font
measurements show sparse ink with excessive side bearings. It selects U+2219
only if the font supports it, its advance is smaller and its visible dot remains
comparable. No font size, spacing, plaintext, password value, layout or global
theme is changed. Windows creates no local proxy style. The Linux proxy has
the input as its owner and is released with it. Font changes synchronously
refresh Qt's cached mask through its native StyleChange handler; no timer or
text/echo toggling is used.

The offscreen Fusion style uses U+25CF, whose visible disk occupies its advance;
it is preserved. Initial tests incorrectly assumed every style uses U+2022.
The final tests use the actual native character and check both corrected sparse
masks and unchanged compact masks. This is not a promise to compact every
possible desktop/font combination. The user's exact reported display still
needs confirmation after restarting the application.

## Official references read

- https://doc.qt.io/qt-6/qstyle.html#StyleHint-enum
  SHA256: `5dc906f7d049141d8f1b51323a7111388ab6ec5de4b0ac2a7feec5110302687a`.
- https://doc.qt.io/qt-6/qproxystyle.html
  SHA256: `19633ea27b98af4b3c428528e4b10c5a3a0bab09ef8bb410f5fffbe251a2aa1c`.
- https://github.com/qt/qtbase/blob/v6.8.2/src/widgets/widgets/qlineedit_p.cpp
  SHA256 of source read: `ae8cc3798b46c1c04b4411c4e9f72c33555560464f286ba930c70edbea540967`.
- https://github.com/qt/qtbase/blob/v6.8.2/src/widgets/widgets/qlineedit.cpp
  FontChange updates the layout font; StyleChange refreshes the cached password
  character. These local presentation changes do not affect router commands.

## Validation

`python -m unittest tests.test_password_mask_spacing -q`: 5 passed with xcb
and 5 passed with offscreen, no skips on this machine. Both themes and all
100/125/150/175 percent scales checked, including dynamic theme changes,
show/hide-password switching, original plaintext and callback preservation,
style cleanup and simulated Windows rendering matching an ordinary QLineEdit.
Font-specific cases explicitly require the relevant installed font.

Actual xcb screenshots inspected at dark 100%, light 150% and dark 175%.
The reproduced CJK case has visibly tighter dots. These temporary screenshots
live under `/tmp/password-mask-*` and are not persistent release artifacts.
Python compilation, UTF-8 and CRLF-aware whitespace checks passed.

A combined invocation after credential UI tests ran 39 cases and failed once
on the pre-existing deleted BounceScrollArea callback described in
`initial-login-validation-20261211.md`. It is not counted as a passing suite.
The separate rendering invocations above pass; the existing scroll callback
lifecycle issue has not been changed as part of password-mask rendering.

Windows native runtime, Debian 12 desktop and Wayland remain unverified.
Windows rendering simulation does not count as native Windows acceptance.
