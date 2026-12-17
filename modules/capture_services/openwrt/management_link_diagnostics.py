"""Extra read-only bridge diagnostics, collected only after path resolution fails."""

from .command_runner import require_command_completion
from .management_link_evidence import detail_link_probe


MANAGEMENT_LINK_FAILURE_COMMAND = r"""
set -f
set -- ${SSH_CONNECTION:-}
[ "$#" -eq 4 ] || exit 81
peer="$1"; local_ip="$3"
case "$peer$local_ip" in *[!0-9A-Fa-f:.%]*) exit 82;; esac
set +f
case "$peer" in *:*) family=-6;; *) family=-4;; esac
route=$(ip "$family" route get "$peer" from "$local_ip" 2>&1); route_status=$?
dev=$(printf '%s\n' "$route" | awk 'NR==1 {for(i=1;i<NF;i++) if($i=="dev"){print $(i+1);exit}}')
next=$(printf '%s\n' "$route" | awk 'NR==1 {for(i=1;i<NF;i++) if($i=="via"){print $(i+1);exit}}')
[ -n "$next" ] || next="$peer"
case "$dev" in ''|*[!A-Za-z0-9_.:@-]*) dev=;; esac
printf '__MGLINK_ROUTE__\n%s\nroute_exit=%s\n' "$route" "$route_status"
printf '__MGLINK_NEIGH__\n'
if [ -n "$dev" ]; then ip "$family" neigh show to "$next" dev "$dev" 2>&1; printf 'neighbor_exit=%s\n' "$?"; fi
printf '__MGLINK_FDB__\n'
if [ -n "$dev" ]; then bridge fdb show br "$dev" 2>&1; printf 'bridge_fdb_exit=%s\n' "$?"; fi
printf '__MGLINK_BRCTL__\n'
if [ -n "$dev" ]; then brctl showmacs "$dev" 2>&1; printf 'brctl_showmacs_exit=%s\n' "$?"; fi
printf '__MGLINK_TOOLS__\n'
for tool in ip bridge brctl; do
    if command -v "$tool" >/dev/null 2>&1; then printf '%s=1\n' "$tool"; else printf '%s=0\n' "$tool"; fi
done
printf '__MGLINK_HELP__\n'
brctl --help 2>&1
printf 'brctl_help_exit=%s\n' "$?"
printf '__MGLINK_INTERFACES__\n'
for path in /sys/class/net/*; do
    [ -e "$path" ] || continue
    name=${path##*/}
    phy=$(cat "$path/phy80211/name" 2>/dev/null)
    type=$(cat "$path/type" 2>/dev/null)
    port=$(cat "$path/brport/port_no" 2>/dev/null)
    kind=link; [ ! -d "$path/bridge" ] || kind=bridge
    lowers=
    for lower in "$path"/lower_*; do
        [ -e "$lower" ] || continue
        lower=${lower##*/lower_}
        lowers="$lowers $lower"
    done
    printf '%s|%s|%s|%s|%s|%s\n' "$name" "$phy" "$type" "$kind" "$port" "$lowers"
done
printf '__MGLINK_END__\n'
"""


def collect_link_failure(runner, original_result, epoch, cancel_event=None, reason="unverified"):
    """Preserve initial evidence, then run one bounded diagnostic-only probe."""
    journal = getattr(runner, "operation_diagnostics", None)
    if journal is None:
        return
    recorder = getattr(journal, "management_link_detail", None)
    if not callable(recorder):
        return
    recorder(detail_link_probe(getattr(original_result, "stdout", ""), phase="initial", reason=reason), expected_epoch=epoch)
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Management path diagnostics cancelled")
    if epoch is not None and journal.epoch != epoch:
        return
    try:
        result = runner.run("management_link_failure_probe", MANAGEMENT_LINK_FAILURE_COMMAND,
                           8, cancel_event, output_limit=256 * 1024)
        detail = detail_link_probe(result.stdout, phase="followup", reason=reason)
        recorder(detail, expected_epoch=epoch)
        require_command_completion(result)
        journal.record("management_link", expected_epoch=epoch,
                       operation="ssh_return_path_diagnostic", source="router_route_fdb",
                       status="completed" if result.exit_code == 0 else "failed",
                       reason="diagnostic_probe", exit_code=result.exit_code)
    except InterruptedError:
        raise
    except TimeoutError:
        journal.record("management_link", expected_epoch=epoch,
                       operation="ssh_return_path_diagnostic", source="router_route_fdb",
                       status="timeout", reason="diagnostic_probe_error")
    except Exception as exc:
        journal.record("management_link", expected_epoch=epoch,
                       operation="ssh_return_path_diagnostic", source="router_route_fdb",
                       status="failed", reason="diagnostic_probe_error",
                       exception_type=type(exc).__name__)
