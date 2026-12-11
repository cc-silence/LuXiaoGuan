# Review follow-up for the eight recent commits

Reviewed range: `543e5c5..cdc4e45`, 2026-12-11. Three independent reviews
covered page/log lifetime, login/logout/backup, and Qt styling/enum behavior.
Work used an isolated checkout to protect another task's uncommitted changes.

## Confirmed corrections

- The Linux password input's local proxy bypassed shared widget policies and
  retained a native style when the application style changed. Mask selection
  now belongs to the existing application proxy and only affects marked Linux
  password inputs. The actual style chain, including same-name custom styles,
  is retained. Tests cover filter registration, native style switching,
  custom password glyphs, plaintext and Windows policy preservation.
- The first capture view missed its export-finished notification subscription.
  It is now connected on every creation, so a hidden idle view can be released
  when export finishes, including the first use.
- Cancellation notifications during logout can run a modal event loop and
  start another queued read before disconnect takes ownership. A bounded
  synchronous handoff guard prevents queue reentry. Management reads also wait
  for connection establishment/teardown to finish. Replacement-login identity
  checks remain strict; no router protocol or apply transaction changed.
- Empty secure-storage results when first enabling remembering no longer
  silently uncheck the preference. Empty-password authentication remains
  available and storage failures remain errors. Missing result notes no longer
  interrupt logout result publication.
- Linux lifecycle tests now explicitly construct the Linux policy on Windows.
  Imported standalone tests are no longer rediscovered as part of that module.
  Settings tests use the current public argument and distinguish Linux rebuild
  from Windows reuse. Windows permits exactly the two Linux font-render skips.
- The source checker now decodes Python UTF-8 BOMs as Python itself does.
  The BOM in `test_configured_package_feed.py` exists in both baseline and
  reviewed revisions. Invalid syntax/encoding and secret checks remain active.

## Validation and limitations

Environment: Debian 13.8 x86-64, Python 3.13.5, PySide6 6.8.2.1, offscreen.
Common settings: 16 isolated modules, 133 tests passed without skips.
Final affected-feature checks: nine isolated modules, 76 tests passed, plus
the corrected lifecycle class's nine tests passed separately. No skips.
Python compilation, UTF-8 and CRLF-aware diff checks passed. The full tracked
source check passes after the BOM correction. The source-check unit tests
also verify invalid syntax and invalid UTF-8 still fail, and excess skips fail.

The first final invocation rediscovered imported standalone cases and failed
on an obsolete retained-page assumption. This is recorded as a failed run;
the lifecycle module now uses a module-qualified fixture, not an imported test
class. A settings module combination also timed out at an older geometry test;
it is not counted as passing. Repeated settings destruction with scroll
animation and snapshots did not reproduce the previously observed deleted
scroll callback. That earlier cross-module callback error remains unresolved.

Actual Windows CI for `cdc4e45` ran 572 modules / 4855 counted tests: ten modules
failed or timed out. Login credentials, initial logout, LAN logout, backups,
dialog enum compatibility and password-mask module passed; Linux lifecycle
tests failed because they selected the real Windows retention policy. The
source job failed on the pre-existing BOM. The newly corrected revision has
not yet completed Windows CI. Other CI failures remain open, including stale
fixtures, geometry assertions, an offline relay timeout and a modal-input
timeout. No complete Windows acceptance is claimed.

Native Windows desktop, Debian 12 and router acceptance remain pending.
Exact default-font reproduction of the user's sparse-dot screenshot remains
unconfirmed; the measured CJK font case is verified. No real router was changed.

## Additional review completed 2026-12-12

Remote main was confirmed at ce8911a. Independent bounded style and login
reviews found no further confirmed production defect. Local lifecycle/source
tests passed (13), password style tests passed (8), and login checks passed
(40, with two process-destruction warnings; cleanup is not fully certified).

Windows CI run 48794812260 passed source checks and the affected credentials,
backup, settings dialog, initial logout, LAN handoff and lifecycle modules.
Password-mask tests passed with the two expected Linux-render skips.
The full Windows suite still failed in ten modules. Two failures introduced
by the queue guard were incomplete mocks in router-password and upload tests:
they lacked the real controller busy/snapshot contract. Fixtures now declare
an idle controller or an active capture respectively; production guards stay
intact. The five affected queue tests passed locally with Windows credential
policy simulated; this is not Windows native acceptance. Python compilation,
UTF-8 and whitespace checks passed. The full router-password module also
exposes older Linux-incompatible credential fixtures; it is not counted as
passing on Linux. Other full-suite failures remain open. Windows desktop,
Debian 12 and physical router acceptance remain pending.

## Second bounded review, 2026-12-12

Confirmed and fixed the previously unresolved deleted-scroll callback. With
the original code, queueing login snapshots, deleting the page while retaining
its Python wrapper, then processing events raises RuntimeError for a deleted
BounceScrollArea. Both login and dependency pages used a Python timer callback
whose lifetime outlasted its receiver. They now queue an explicit Qt receiver
slot; destruction cancels its posted events. The event-loop ordering and visual
scroll behavior are preserved, with no additional timer or platform branch.
Scope is local widget lifetime only: no router command or transaction changes.

Official Qt v6.3.2 QObject source was read on 2026-12-12:
https://raw.githubusercontent.com/qt/qtbase/v6.3.2/src/corelib/kernel/qobject.cpp
SHA256: 6372155952775088e1441ec327dc4f5d5251755d029fc46ced9e603eb49720db.
Its destructor contract explicitly removes pending posted events for the object.
The queued receiver API is also already used by existing project components.

Debian 13.8 / Python 3.13.5 / PySide6 6.8.2.1 / offscreen:
new lifetime tests (2), credential tests (21), and Linux page lifecycle tests
(9) passed, including credential/lifetime and lifecycle/lifetime combinations.
The new tests check both page types, destruction before callback delivery,
and preservation of the latest snapshot scroll position while alive.
Independent backup/enum/style checks passed (13); the login reviewer reported
52 passing checks and four extra handoff cases, but nine local socket cases
were sandbox-blocked and three skipped, so that group is not a complete pass.
Existing tests produced five local build screenshots, retained as test evidence.

Source compilation, UTF-8 and whitespace checks passed. Windows run 48898267097
for a8ed203 passed source checks but was still running its offline suite during
this review. This new fix has not completed Windows CI. Windows native desktop,
Debian 12 and router acceptance remain pending; no full-platform pass is claimed.

## Third bounded review, 2026-12-12

Two additional instances of the same receiver-lifetime defect were reproduced:
the base ProjectedLogEdit used on Windows can refresh after deletion, and the
InfoPanel floating toolbar can position itself after its panel has been deleted.
Both original paths raised RuntimeError while Python retained the deleted Qt
wrapper. They now queue explicit receiver slots, using the same Qt 6.3.2
destruction contract documented above. Rendering remains deferred until after
paint, refresh requests remain coalesced, and overlay geometry is unchanged.
Linux retains its existing hidden-document policy. No router command changes.

New tests cover deletion with a pending refresh, deletion before initial overlay
positioning, deferred/coalesced rendering, read-before-delivery, clear-before-
delivery, and live overlay geometry. Debian 13.8 / Python 3.13.5 / PySide6 6.8.2.1
offscreen checks passed: log lifetime/Linux memory/incremental rendering (16),
and snapshot/page/log lifetime together (17), representing 27 unique tests.
The Windows base widget was directly instantiated on Linux; this does not count
as native Windows execution. Compilation, UTF-8, whitespace and source checks
passed. The source checker emits an existing unrelated escape SyntaxWarning.

GitHub run 48900429498 for b01199f passed source checks; its Windows offline job
was still running. The preceding a8ed203 run was cancelled after the newer push,
not a completed pass. This follow-up has not completed Windows CI. Windows
desktop and Debian 12 native acceptance remain pending.

### Login initialization follow-up

The credential reviewer confirmed a separate constructor failure: when the
bounded credential queue rejects a read immediately, LoginCredentials reports
the error before RouterLoginPage has assigned info_panel. The Windows synchronous
read-failure handler has the same dependency. A direct synthetic queue rejection
reproduced AttributeError before the fix. Initial credential loading now starts
after the page and its feedback controls are fully constructed, preserving the
existing memory-password-first policy. Storage failure remains visible and does
not prevent opening the page. Router authentication and storage policy are unchanged.

Three new tests check immediate Linux submission rejection, immediate Windows
read failure, and existing in-memory passwords under both policies. Together
with credentials and snapshot lifetime checks, 26 tests passed on the same
Linux environment. Across all three primary invocations this round, 51 unique
tests passed (16 + 17 + 26 counted, with repeated lifetime cases excluded).
The independent snapshot reviewer also passed four additional layout/disposal
scenarios and read the official PySide6 v6.3.2 binding definitions. No native
Windows or Debian 12 acceptance is inferred from these checks.
