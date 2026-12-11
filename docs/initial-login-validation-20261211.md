# Initial security logout and empty-password login

Date: 2026-12-11. Environment: Debian 13.8 x86-64, Python 3.13.5,
PySide6 6.8.2.1, Qt offscreen. These results do not certify native Windows
or Debian 12 operation.

## Initial security completion

Initial security configuration now uses the existing resident-service logout
handoff after verified application, or after the existing deferred Wi-Fi apply
has acknowledged submission and requires a user reconnect. Deferred submission
remains pending verification; it is not described as fully verified success.
The writer slot is released first. Queued old-session requests are cancelled,
and connection identity plus fingerprint are checked before disconnecting.
The existing asynchronous disconnect clears login state and the in-memory
password. A later initial verification does not log the user out again.
Other policy changes, failed/uncertain results and replacement logins do not
trigger this handoff. This shared policy applies to Windows and Linux.

No remote command, apply transaction, confirmation or rollback implementation
changed. The existing OpenWrt audit entry was consulted and the fixed rpcd
source was retrieved and read on this date:

https://raw.githubusercontent.com/openwrt/rpcd/8d26a1ba3a175016b342cc5e25d340c08ae20eed/uci.c

SHA256: `84e8e3ecc502476dda227df4671473a64c22a78f34849c1987b5e064cdedfe6f`.
Confirmation clears the rollback session and timer. Logout consumes the existing
verified result, or acknowledged deferred-reconnect result, rather than changing
router protocol semantics. This source is not proof of acceptance across all
supported firmware releases and hardware.

Focused command: `python -m unittest tests.test_initial_security_logout
tests.test_lan_login_handoff tests.test_initial_reconnect
tests.test_initial_policy_feedback tests.test_initial_lan_recovery_integration
tests.test_router_policy_worker tests.test_policy_apply_modes -q`.
Result: 71 passed, no skips.

## Empty-password login

The supplied login log shows local credential validation rejected the empty
input before connecting; later successful authentication records
`password_present: false`. The Linux asynchronous credential coordinator had
incorrectly required nonempty input whenever remembering was selected.
Empty input now reaches the existing authentication path without writing,
reading or deleting a stored password. The checkbox remains selected. Pending
credential operations still finish first, and delayed reads cannot overwrite
newer user input. Nonempty passwords retain verified secure-storage behavior.
The Windows login route already allows empty input and remains in place.

This is a local pre-login policy fix. The SSH authentication protocol, device
identity checks and remote router configuration were not changed.

Focused command: `python -m unittest tests.test_async_credentials
tests.test_ssh_empty_password -q`: 34 passed, no skips. Includes loopback SSH
servers accepting/rejecting empty passwords and private-key authentication.
`python -m unittest tests.test_factory_reset_credentials -q`: 11 passed.

One combined invocation of all three modules failed with a delayed scroll
callback on an already deleted BounceScrollArea during factory-reset tests.
The two invocations above each pass in fresh processes; the combined failure
is retained as a limitation, not counted as a passing check.
An independent reviewer reproduced the same failure after restoring the three
production modules and credential tests to HEAD inside a separate test process;
the scroll-callback lifecycle failure predates this change. No workspace files
were reverted for that comparison.

Independent review also confirmed only the station policy currently adopts a
replacement SSH client. Initial security retains the original-client identity
contract. The strict logout identity check therefore protects a newer login
without excluding the current initial-security success path.

## Acceptance still required

Windows native runtime, Debian 12 desktop runtime and real-router completion,
disconnect and relogin remain unverified. Test initial setup over wired and
Wi-Fi management, relogin to the same fingerprint, failed application and an
empty-password router with remembering selected. Offline transport simulations
do not establish firmware/model acceptance.
