"""Run regular cleanup scripts against temporary kernel/process fixtures only."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from modules.capture_services.openwrt.command_runner import RemoteCommandResult
from modules.capture_services.openwrt.regular_capture_cleanup import recover_regular_capture_interfaces


SHELL = str(Path("C:/Program Files/Git/bin/bash.exe")) if os.name == "nt" else shutil.which("sh")
OWNER = "routermanager:" + "a" * 32
INTERFACE = "wbmon12345678"
ROW = f"row|{INTERFACE}|phy7|26|{OWNER}\ndone\n"


class Router:
    """No SSH, real sysfs/procfs, or real process signalling is permitted."""

    def __init__(self, root):
        self.root = root
        (root / "net").mkdir()
        (root / "proc/net").mkdir(parents=True)
        (root / "proc/net/packet").write_text(
            "sk RefCnt Type Proto Iface R Rmem User Inode\n", encoding="utf-8")
        self.names = []
        self.requests = []
        self.before = None
        self.delete_noop = False
        self.change_during_stop = False
        self.signal_noop = False
        self.grep_failure = False

    def interface(self, name=INTERFACE, owner=OWNER, kind="monitor", phy="phy7", index="26"):
        path = self.root / "net" / name
        (path / "phy80211").mkdir(parents=True)
        for key, value in (("ifalias", owner), ("ifindex", index),
                           ("phy80211/name", phy), ("kind", kind)):
            (path / key).write_text(value, encoding="utf-8")
        return path

    def process(self, pid=456, comm="hcxdumptool", args=None, state="S"):
        path = self.root / "proc" / str(pid)
        path.mkdir()
        (path / "comm").write_text(comm + "\n", encoding="utf-8")
        (path / "status").write_text(f"State:\t{state} (fixture)\nVmSize:\t64 kB\n", encoding="utf-8")
        if args is None:
            args = [comm, "-i", INTERFACE]
        (path / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in args) + b"\0")
        return path

    def actions(self):
        path = self.root / "actions"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def run(self, name, script, **kwargs):
        self.names.append(name)
        self.requests.append(kwargs)
        if self.before:
            self.before(name)
        if kwargs.get("cancel_event") is not None and kwargs["cancel_event"].is_set():
            return RemoteCommandResult(name, -1, cancelled=True)
        root = self.root.as_posix()
        if os.name == "nt":
            root = "/" + root[0].lower() + root[2:]
        setup = ("ROOT=" + shlex.quote(root) + "\nPHASE=" + shlex.quote(name)
                 + "\nNOOP=" + str(int(self.delete_noop))
                 + "\nCHANGE=" + str(int(self.change_during_stop))
                 + "\nSIGNAL_NOOP=" + str(int(self.signal_noop))
                 + "\nGREP_FAILURE=" + str(int(self.grep_failure)) + "\n")
        setup += r'''
iw() {
 [ "$1" = dev ] || return 1
 d="$ROOT/net/$2"
 if [ "$3" = info ]; then
  printf 'info %s %s\n' "$PHASE" "$2" >>"$ROOT/actions"
  [ -f "$d/kind" ] && [ -f "$d/phy80211/name" ] || return 1
  printf 'type %s\n' "$(cat "$d/kind")"
  phy=$(cat "$d/phy80211/name")
  printf 'wiphy %s\n' "${phy#phy}"
  if [ "$CHANGE" = 1 ] && [ "$PHASE" = regular_capture_stop ]; then
   printf foreign >"$d/ifalias"
  fi
  return 0
 fi
 [ "$3" = del ] || return 1
 printf 'delete %s\n' "$2" >>"$ROOT/actions"
 [ "$NOOP" = 0 ] || return 0
 rm "$d/ifalias" "$d/ifindex" "$d/kind" "$d/phy80211/name" && rmdir "$d/phy80211" "$d"
}
kill() {
 # Deliberately shadow the shell builtin: never signal a host process.
 case "$2" in ''|*[!0-9]*) return 1;; esac
 p="$ROOT/proc/$2"
 [ -d "$p" ] || return 1
  printf 'signal %s %s\n' "$1" "$2" >>"$ROOT/actions"
  [ "$SIGNAL_NOOP" = 0 ] || return 0
  rm "$p/comm" "$p/status" "$p/cmdline" && rmdir "$p"
}
grep() { [ "$GREP_FAILURE" = 0 ] || return 2; command grep "$@"; }
usleep() { return 0; }
sleep() { return 0; }
'''
        script = script.replace("/sys/class/net", root + "/net").replace("/proc", root + "/proc")
        result = subprocess.run([SHELL], input=setup + script, text=True, encoding="utf-8",
                                capture_output=True, timeout=8)
        return RemoteCommandResult(name, result.returncode, result.stdout, result.stderr)


class NoDialogsTests(unittest.TestCase):
    def setUp(self):
        # A service regression must fail tests rather than opening a modal box.
        for method in ("critical", "warning", "information", "question"):
            mock = patch("PySide6.QtWidgets.QMessageBox." + method,
                         side_effect=AssertionError("Unexpected message box"))
            mock.start()
            self.addCleanup(mock.stop)


@unittest.skipUnless(SHELL and Path(SHELL).is_file(), "POSIX shell unavailable")
class RegularCleanupShellTests(NoDialogsTests):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory(prefix="regular_capture_")
        self.addCleanup(temp.cleanup)
        self.router = Router(Path(temp.name))

    def assert_blocked(self):
        with self.assertRaises(RuntimeError):
            recover_regular_capture_interfaces(self.router)
        self.assertFalse(any(action.startswith("delete ") for action in self.router.actions()))

    def test_hcxmon_hcxstub_and_wbmon_are_deleted(self):
        paths = [self.router.interface("hcxmon0", ""),
                 self.router.interface("hcxstub1", "routermanager:autocapture-stub"),
                 self.router.interface()]
        self.assertEqual(recover_regular_capture_interfaces(self.router), 3)
        self.assertTrue(all(not path.exists() for path in paths))
        self.assertEqual(recover_regular_capture_interfaces(self.router), 0)
        for request in self.router.requests:
            self.assertEqual(request["timeout"], 20)
            self.assertEqual(request["output_limit"], 16384)

    def test_interface_number_does_not_determine_actual_phy(self):
        path = self.router.interface("hcxmon0", "", phy="phy19")
        self.assertEqual(recover_regular_capture_interfaces(self.router), 1)
        self.assertFalse(path.exists())

    def test_unknown_alias_kind_and_master_are_preserved(self):
        paths = [self.router.interface("hcxmon0", "foreign"),
                 self.router.interface("hcxstub1", ""),
                 self.router.interface("wbmon1", OWNER, "AP"),
                 self.router.interface("wbmon2")]
        (paths[-1] / "master").mkdir()
        self.assertEqual(recover_regular_capture_interfaces(self.router), 0)
        self.assertTrue(all(path.exists() for path in paths))
        self.assertFalse(any(action.startswith("delete ") for action in self.router.actions()))

    def test_interface_read_failure_blocks_recovery(self):
        path = self.router.interface()
        (path / "ifalias").unlink()
        self.assert_blocked()
        self.assertEqual(self.router.names, ["regular_capture_inventory"])

    def test_iw_info_failure_blocks_recovery(self):
        path = self.router.interface()
        (path / "kind").unlink()
        self.assert_blocked()

    def test_process_comm_status_and_cmdline_read_failures_block(self):
        self.router.interface()
        for missing in ("comm", "status", "cmdline"):
            with self.subTest(missing=missing):
                process = self.router.process()
                (process / missing).unlink()
                self.assert_blocked()
                self.assertFalse(any(a.startswith("signal ") for a in self.router.actions()))
                for child in process.iterdir():
                    child.unlink()
                process.rmdir()

    def test_delete_success_without_disappearance_is_failure(self):
        path = self.router.interface()
        self.router.delete_noop = True
        with self.assertRaises(RuntimeError):
            recover_regular_capture_interfaces(self.router)
        self.assertTrue(path.exists())
        self.assertIn("regular_capture_remove", self.router.names)
        self.assertIn("delete " + INTERFACE, self.router.actions())

    def test_identity_change_before_stop_blocks_signals(self):
        path = self.router.interface()
        process = self.router.process()
        for field, value in (("ifalias", "foreign"), ("ifindex", "99"),
                             ("phy80211/name", "phy20"), ("kind", "AP")):
            original = (path / field).read_text(encoding="utf-8")
            def change(name, field=field, value=value):
                if name == "regular_capture_stop":
                    (path / field).write_text(value, encoding="utf-8")
            self.router.before = change
            with self.subTest(field=field):
                self.assert_blocked()
                self.assertTrue(process.exists())
                self.assertFalse(any(a.startswith("signal ") for a in self.router.actions()))
            (path / field).write_text(original, encoding="utf-8")

    def test_ownership_is_rechecked_before_signal_not_only_inventory(self):
        self.router.interface()
        process = self.router.process()
        self.router.change_during_stop = True
        self.assert_blocked()
        self.assertTrue(process.exists())
        self.assertFalse(any(a.startswith("signal ") for a in self.router.actions()))

    def test_identity_change_after_stop_blocks_delete(self):
        path = self.router.interface()
        process = self.router.process()
        def change(name):
            if name == "regular_capture_remove":
                (path / "ifindex").write_text("99", encoding="utf-8")
        self.router.before = change
        self.assert_blocked()
        self.assertFalse(process.exists())
        self.assertTrue(path.exists())

    def test_bound_process_stops_after_guard_and_before_delete(self):
        path = self.router.interface()
        process = self.router.process()
        self.assertEqual(recover_regular_capture_interfaces(self.router), 1)
        actions = self.router.actions()
        signal = actions.index("signal -TERM 456")
        guards = [i for i, a in enumerate(actions) if a == f"info regular_capture_stop {INTERFACE}"]
        self.assertGreaterEqual(len(guards), 2)
        self.assertLess(guards[-1], signal)
        self.assertLess(signal, actions.index("delete " + INTERFACE))
        self.assertFalse(process.exists())
        self.assertFalse(path.exists())

    def test_unknown_process_using_interface_is_not_signalled(self):
        self.router.interface()
        process = self.router.process(comm="foreign-daemon")
        self.assert_blocked()
        self.assertTrue(process.exists())
        self.assertFalse(any(a.startswith("signal ") for a in self.router.actions()))

    def test_scanner_positional_interface_stops_but_output_filename_does_not(self):
        for name, args in (
            ("airodump-ng", ["airodump-ng", "--background", "1", "--beacons", "--write", "scan", INTERFACE]),
            ("tcpdump", ["tcpdump", "-i", INTERFACE, "-w", "scan"]),
        ):
            with self.subTest(program=name):
                path = self.router.interface()
                process = self.router.process(comm=name, args=args)
                self.assertEqual(recover_regular_capture_interfaces(self.router), 1)
                self.assertFalse(process.exists())
                self.assertFalse(path.exists())
        for name, args in (
            ("tcpdump", ["tcpdump", "-i", "eth0", "-w", INTERFACE]),
            ("airodump-ng", ["airodump-ng", "--write", INTERFACE, "eth0"]),
        ):
            with self.subTest(program=name):
                self.router.interface()
                process = self.router.process(comm=name, args=args)
                self.assertEqual(recover_regular_capture_interfaces(self.router), 1)
                self.assertTrue(process.exists())
                for child in process.iterdir():
                    child.unlink()
                process.rmdir()

    def test_process_surviving_term_and_kill_blocks_deletion(self):
        self.router.interface()
        self.router.process()
        self.router.signal_noop = True
        self.assert_blocked()
        self.assertIn("signal -TERM 456", self.router.actions())
        self.assertIn("signal -KILL 456", self.router.actions())

    def test_kernel_thread_check_failure_is_not_absence(self):
        self.router.interface()
        process = self.router.process(args=[])
        (process / "status").write_text("State:\tS (fixture)\n", encoding="utf-8")
        self.router.grep_failure = True
        self.assert_blocked()

    def test_oversized_process_arguments_block_cleanup(self):
        self.router.interface()
        process = self.router.process(args=["hcxdumptool", "x" * 8193])
        self.assert_blocked()
        self.assertTrue(process.exists())
        self.assertFalse(any(a.startswith("signal ") for a in self.router.actions()))

    def test_unrelated_process_with_similar_interface_argument_is_preserved(self):
        self.router.interface()
        process = self.router.process(args=["hcxdumptool", "-i", INTERFACE + "x"])
        self.assertEqual(recover_regular_capture_interfaces(self.router), 1)
        self.assertTrue(process.exists())

    def test_protected_interface_is_not_read_stopped_or_deleted(self):
        path = self.router.interface()
        process = self.router.process()
        (path / "ifalias").unlink()
        self.assertEqual(recover_regular_capture_interfaces(self.router, protected=(INTERFACE,)), 0)
        self.assertTrue(path.exists())
        self.assertTrue(process.exists())
        self.assertEqual(self.router.actions(), [])

    def test_packet_socket_or_malformed_packet_table_blocks_delete(self):
        self.router.interface()
        for table in ("", "wrong header\n",
                      "sk RefCnt Type Proto Iface R Rmem User Inode\n0 3 3 0003 26 1 0 0 123\n",
                      "sk RefCnt Type Proto Iface R Rmem User Inode\n0 3 3 0003 0 1 0 0 123\n"):
            with self.subTest(table=table):
                (self.router.root / "proc/net/packet").write_text(table, encoding="utf-8")
                self.assert_blocked()


class RegularCleanupBoundaryTests(NoDialogsTests):
    def test_cancel_timeout_and_truncated_results_stop_every_stage(self):
        good = [ROW, "STOPPED", "REMOVED", "ABSENT"]
        for stage in range(4):
            for flag, error in (("cancelled", InterruptedError), ("timed_out", TimeoutError),
                                ("truncated", RuntimeError)):
                with self.subTest(stage=stage, flag=flag):
                    replies = [RemoteCommandResult("x", 0, text) for text in good[:stage]]
                    text = good[stage][:-2] if flag == "truncated" else good[stage]
                    options = {} if flag == "truncated" else {flag: True}
                    replies.append(RemoteCommandResult("x", 0, text, **options))
                    runner = Mock()
                    runner.run.side_effect = replies
                    with self.assertRaises(error):
                        recover_regular_capture_interfaces(runner)
                    self.assertEqual(runner.run.call_count, stage + 1)

    def test_cancel_event_after_inventory_blocks_stop(self):
        event = Event()
        runner = Mock()
        def inventory(*args, **kwargs):
            event.set()
            return RemoteCommandResult("x", 0, ROW)
        runner.run.side_effect = inventory
        with self.assertRaises(InterruptedError):
            recover_regular_capture_interfaces(runner, event)
        self.assertEqual(runner.run.call_count, 1)

    def test_invalid_protected_name_never_reaches_runner(self):
        for name in ("x;exit", "", "x" * 16, None):
            runner = Mock()
            with self.subTest(name=name), self.assertRaises(ValueError):
                recover_regular_capture_interfaces(runner, protected=(name,))
            runner.run.assert_not_called()

    def test_duplicate_or_untrusted_inventory_is_rejected(self):
        for text in (ROW.replace("done", ROW), ROW.replace(OWNER, "foreign"),
                     ROW.replace("phy7", "radio7"), ROW.replace("|26|", "|0|"),
                     ROW.replace(INTERFACE, "wlan0")):
            runner = Mock()
            runner.run.return_value = RemoteCommandResult("x", 0, text)
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                recover_regular_capture_interfaces(runner)
            self.assertEqual(runner.run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
