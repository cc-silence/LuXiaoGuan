"""Fail-closed residual recovery for regular capture selection only.

Keep automatic capture's legacy sweep unchanged. Identity evidence follows
monitor_residuals (including unmarked legacy hcxmon), radio_usage and
capture_placeholders; deletion uses the existing monitor ownership guard.
"""
from dataclasses import dataclass
import re
import weakref

from .command_builder import quote_argument as q
from .command_runner import require_command_completion
from .monitor_ownership import remove_command
from .auto_capture_cleanup import CAPTURE_PROCESS_NAMES


INVENTORY = r'''LC_ALL=C
export LC_ALL
test -d /sys/class/net && test -r /sys/class/net && test -x /sys/class/net || exit 71
for tool in iw cat head tr awk grep; do command -v "$tool" >/dev/null 2>&1 || exit 71; done
count=0
for path in /sys/class/net/wbmon* /sys/class/net/hcxmon* /sys/class/net/hcxstub*; do
 [ -e "$path" ] || continue
 iface=${path##*/}
 case " $PROTECTED " in *" $iface "*) continue;; esac
 case "$iface" in
  wbmon*) suffix=${iface#wbmon}; case "$suffix" in ''|*[!a-zA-Z0-9]*) continue;; esac;
   [ "${#suffix}" -le 8 ] || continue;;
  hcxmon*) suffix=${iface#hcxmon}; case "$suffix" in ''|*[!0-9]*) continue;; esac;;
  hcxstub*) suffix=${iface#hcxstub}; case "$suffix" in ''|*[!0-9]*) continue;; esac;;
 esac
 count=$((count+1)); [ "$count" -le 64 ] || exit 72
 owner=$(cat "$path/ifalias") || exit 73
 phy=$(cat "$path/phy80211/name") || exit 73
 number=${phy#phy}; [ "$number" != "$phy" ] || exit 73
 case "$number" in ''|*[!0-9]*) exit 73;; esac
 index=$(cat "$path/ifindex") || exit 73
 case "$index" in ''|*[!0-9]*) exit 73;; esac
 info=$(iw dev "$iface" info) || exit 73
 wiphy=$(printf '%s\n' "$info" | awk '$1=="wiphy" {print $2}')
 [ "phy$wiphy" = "$phy" ] || exit 73
 kind=$(printf '%s\n' "$info" | awk '$1=="type" {print $2}')
 [ -n "$kind" ] || exit 73
 [ "$kind" = monitor ] && [ ! -e "$path/master" ] || continue
 case "$iface:$owner" in
  hcxstub*:routermanager:autocapture-stub|hcxmon*:) :;;
  wbmon*:routermanager:*|hcxmon*:routermanager:*)
   token=${owner#routermanager:}
   case "$token" in ''|*[!a-f0-9]*) continue;; esac
   [ "${#token}" = 32 ] || continue;;
  *) continue;;
 esac
 printf 'row|%s|%s|%s|%s\n' "$iface" "$phy" "$index" "$owner"
done
printf 'done\n'
'''

# Same /proc comm + exact argv matching as auto_capture_cleanup; unlike the
# legacy sweep, any incomplete read is fatal. Never trust a stale PID file.
PROCESSES = r'''
test -d /proc && test -r /proc && test -x /proc || exit 81
matching() {
 [ -d "$pdir" ] || return 1
 comm=$(cat "$pdir/comm") || { [ ! -d "$pdir" ] && return 1; exit 82; }
 state=$(awk '$1=="State:" {print $2;exit}' "$pdir/status") || exit 82
 [ -n "$state" ] || exit 82
 case "$state" in Z|z) return 1;; esac
 args=$({ head -c 8193 "$pdir/cmdline" || printf '\nREAD_FAILED\n'; } | tr '\000' '\n')
 case "$args" in *READ_FAILED*) exit 82;; esac
 [ -n "$args" ] && [ "${#args}" -le 8192 ] || {
  [ ! -d "$pdir" ] && return 1
  grep '^VmSize:' "$pdir/status" >/dev/null
  kernel=$?; [ "$kernel" = 1 ] && return 1
  exit 82
 }
 printf '%s\n' "$args" | awk -v iface="$IFACE" -v program="$comm" '
  NR==1 {next}
  previous=="-i" && $0==iface {found=1}
  $0=="--interface=" iface {found=1}
  program=="airodump-ng" || program=="aireplay-ng" {
   previous=$0
   if (value) {value=0; next}
   if ($0 ~ /^-/) {
    if ($0 !~ /=/ && $0 !~ /^(--beacons|--wps|--ignore-negative-one|--help)$/) value=1
    next
   }
   if ($0==iface) found=1
   next
  }
  $0=="-i" iface {found=1}
  program !~ /^(__ENGINES__|tcpdump)$/ && $0==iface {found=1}
  {previous=$0}
  END {exit !found}'
 match=$?; [ "$match" -le 1 ] || exit 82
 [ "$match" = 0 ] || return 1
 # A foreign process using the owned interface is not ours to stop.
 case "$comm" in __ENGINES__|airodump-ng|tcpdump|aireplay-ng) :;; *) exit 83;; esac
 return 0
}
count=0
for pdir in /proc/[0-9]*; do
 [ -d "$pdir" ] || continue
 pid=${pdir##*/}; [ "$pid" -gt 1 ] 2>/dev/null || continue
 [ "$pid" != "$$" ] || continue
 count=$((count+1)); [ "$count" -le 1024 ] || exit 82
 if matching; then
  [ "$MODE" = stop ] || exit 84
  # Ownership guard runs before signalling, and matching is repeated for PID reuse.
  guard || exit 85
  if matching; then kill -TERM "$pid" || exit 86; fi
  for budget in 1 2 3; do
   matching || break
   usleep 100000 2>/dev/null || sleep 1
  done
  if matching; then
   guard || exit 85
   if matching; then kill -KILL "$pid" || exit 86; fi
   for budget in 1 2 3; do
    matching || break
    usleep 100000 2>/dev/null || sleep 1
   done
  fi
  matching && exit 87
 fi
done
'''.replace("__ENGINES__", "|".join(CAPTURE_PROCESS_NAMES))


@dataclass(frozen=True)
class Residual:
    interface: str
    radio: str
    index: str
    ownership_token: str
    creation_pending: bool = False


def _checked(runner, name, script, cancel_event, expected):
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Capture interface recovery cancelled")
    result = runner.run(name, script, timeout=20, cancel_event=cancel_event, output_limit=16384)
    require_command_completion(result)
    if result.exit_code != 0 or result.stdout.strip() != expected:
        raise RuntimeError("\u5e38\u89c4\u6293\u5305\u6b8b\u7559\u63a5\u53e3\u6e05\u7406\u672a\u786e\u8ba4\uff0c\u5df2\u505c\u6b62\u672c\u6b21\u542f\u52a8\uff1a"
                           + name + " (exit=" + str(result.exit_code) + ")")


def _guard(row):
    path = q("/sys/class/net/" + row.interface)
    # Recheck all kernel identity fields, including type and actual wiphy, before
    # every signal and deletion; never derive the PHY from the interface suffix.
    return ('guard() { '
            + 'owner=$(cat ' + path + '/ifalias) || return 1; '
            + 'phy=$(cat ' + path + '/phy80211/name) || return 1; '
            + 'index=$(cat ' + path + '/ifindex) || return 1; '
            + '[ "$owner" = ' + q(row.ownership_token) + ' ] && '
            + '[ "$phy" = ' + q(row.radio) + ' ] && '
            + '[ "$index" = ' + q(row.index) + ' ] && '
            + '[ ! -e ' + path + '/master ] || return 1; '
            + 'info=$(iw dev ' + q(row.interface) + ' info) || return 1; '
            + 'test "$(printf \'%s\\n\' "$info" | awk \'$1=="type" {print $2}\')" = monitor && '
            + 'test "phy$(printf \'%s\\n\' "$info" | awk \'$1=="wiphy" {print $2}\')" = '
            + q(row.radio) + '; }; guard || exit 85;\n')


def recover_regular_capture_interfaces(runner, cancel_event=None, *, protected=()):
    """Verify ownership first, stop only bound engines, then delete and confirm."""
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Capture interface recovery cancelled")
    if any(not isinstance(n, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", n) for n in protected):
        raise ValueError("Invalid protected capture interface")
    result = runner.run("regular_capture_inventory", 'PROTECTED=' + q(" ".join(protected)) + '\n' + INVENTORY,
                        timeout=20, cancel_event=cancel_event, output_limit=16384)
    require_command_completion(result)
    lines = result.stdout.splitlines()
    if result.exit_code != 0 or not lines or lines[-1] != "done" or len(lines) > 65:
        raise RuntimeError("\u5e38\u89c4\u6293\u5305\u6b8b\u7559\u63a5\u53e3\u68c0\u67e5\u5931\u8d25\uff0c\u5df2\u505c\u6b62\u672c\u6b21\u542f\u52a8\u3002")
    rows = []
    seen = set()
    for line in lines[:-1]:
        parts = line.split("|")
        if (len(parts) != 5 or parts[0] != "row"
                or not re.fullmatch(r"(?:wbmon[A-Za-z0-9]{1,8}|hcxmon[0-9]+|hcxstub[0-9]+)", parts[1])
                or len(parts[1]) > 15 or parts[1] in seen or parts[1] in protected
                or not re.fullmatch(r"phy[0-9]+", parts[2]) or not re.fullmatch(r"[1-9][0-9]*", parts[3])):
            raise RuntimeError("Invalid regular capture interface evidence")
        _, name, phy, index, owner = parts
        valid = (owner == "routermanager:autocapture-stub" if name.startswith("hcxstub") else
                 bool(re.fullmatch(r"routermanager:[a-f0-9]{32}", owner)) or
                 (name.startswith("hcxmon") and owner == ""))
        if not valid:
            raise RuntimeError("Unconfirmed regular capture interface owner")
        seen.add(name)
        rows.append(Residual(name, phy, index, owner))
    for row in rows:
        prefix = 'IFACE=' + q(row.interface) + '; ' + _guard(row)
        _checked(runner, "regular_capture_stop", prefix + 'MODE=stop\n' + PROCESSES + '\nprintf STOPPED',
                 cancel_event, "STOPPED")
        # A second full scan plus packet sockets catches unknown holders, not
        # just engines whose argv names the interface. Reuse monitor_residuals'
        # existing packet-table contract before touching the interface.
        packet_check = ('index=' + q(row.index) + '; '
                        + "awk -v i=\"$index\" 'NR==1 {if ($5!=\"Iface\") exit 2;next} "
                        + 'NF<9 || $5!~/^[0-9]+$/ || NR>4096 {exit 2} '
                        + '$5==i || $5==0 {found=1} END {if(NR==0) exit 2; if(found) exit 1}'
                        + "' /proc/net/packet || exit 88;\n")
        _checked(runner, "regular_capture_remove", prefix + 'MODE=verify\n' + PROCESSES + packet_check
                 + 'guard || exit 85;\n' + remove_command(row) + ' || exit 89;\nprintf REMOVED', cancel_event, "REMOVED")
        _checked(runner, "regular_capture_verify",
                 'test -d /sys/class/net && test -r /sys/class/net && test -x /sys/class/net || exit 71;\n'
                 + 'IFACE=' + q(row.interface) + '; MODE=verify\n'
                 + PROCESSES + '\ntest ! -e ' + q('/sys/class/net/' + row.interface)
                 + ' || exit 89; printf ABSENT', cancel_event, "ABSENT")
    return len(rows)


def prepare_regular_capture_selection(backend, cancel_event=None):
    """Regular task admission, never called by refresh or automatic capture."""
    owner_ref = getattr(backend, "_regular_capture_owner", None)
    if owner_ref is not None:
        owner = owner_ref()
        if owner is None or owner.task_controller.busy is not True:
            raise RuntimeError("Regular capture task admission was not retained")
        # The regular worker already owns the shared task slot. Automatic start
        # entry points reject that slot until allocation and final cleanup finish.
        # Check existing sessions AND lifecycle threads (including starting/stopping
        # deployment) while this reservation prevents new automatic starts.
        automatic = owner.auto_capture
        boot = automatic.boot_status
        if (automatic.is_any_capture_running() or automatic.lifecycle.active
                or boot is not None and boot.autostart_enabled):
            raise RuntimeError("\u81ea\u52a8\u6293\u5305\u4ecd\u5728\u8fd0\u884c\u6216\u6536\u5c3e\uff0c\u5df2\u4fdd\u7559\u5176\u63a5\u53e3\uff0c\u8bf7\u5148\u505c\u6b62\u540e\u518d\u542f\u52a8\u5e38\u89c4\u6293\u5305\u3002")
    record = backend.radio_session.record
    protected = (record.interface,) if record is not None else ()
    return recover_regular_capture_interfaces(backend.command_runner, cancel_event, protected=protected)


def bind_regular_capture_admission(backend, owner):
    """Wire service admission without importing service/UI code from the backend."""
    backend._regular_capture_owner = weakref.ref(owner)
