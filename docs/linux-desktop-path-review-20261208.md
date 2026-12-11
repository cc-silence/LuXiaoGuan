# Linux desktop download path follow-up

Scope: review of commit `19266c3` and the local desktop download/directory-button
contract. No router command, package, capture behavior or UI styling changes.
No OpenWrt command compatibility review is needed for these local checks.

New regression module: `tests/test_linux_desktop_download_paths.py`.

- Qt's configured desktop location is respected without creating directories.
- Empty or relative desktop lookup falls back to the current user's Desktop.
- Empty configuration and the built-in token resolve to the desktop; a custom
  directory survives save/reopen without adding product or software directories.
- Both separator forms of the former default migrate to the desktop token;
  a user-selected directory with the same product basename remains unchanged.
- The create-directories button uses one shared Linux download root for multiple
  enabled software items and creates no per-software subdirectories.

Windows host validation with the project `.venv` interpreter:

```text
python -m unittest tests.test_application_paths tests.test_linux_runtime tests.test_exit_activity -q
29 tests passed

python -m unittest tests.test_linux_desktop_download_paths -v
5 tests passed
```

The new test module passed `py_compile`. Tests use temporary configuration files
and directories; no router operations or publication were performed. These are
Windows execution and simulated Linux branch checks, not native Debian desktop
acceptance. Real XDG desktop configuration, native file dialogs, actual button
interaction and Debian runtime startup/exit remain to be verified on Debian 12.

During review, the local thread-lifecycle implementation changed concurrently.
An exploratory test for its earlier analysis-thread binding was withdrawn after
the new implementation removed that binding. Its failure is not recorded as a
current production defect or a completed repair. Follow-up here is limited to
the independent path regression module; concurrent lifecycle changes are retained.
