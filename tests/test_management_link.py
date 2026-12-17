"""Offline management-path policy and router report regressions."""
import unittest
from unittest.mock import Mock
from modules.capture_services.openwrt.management_link import (
    parse_management_link, require_management_link, read_management_link, MANAGEMENT_LINK_COMMAND)
from modules.capture_services.openwrt.command_runner import RemoteCommandResult
from modules.capture_services.openwrt.operation_diagnostics import OperationDiagnostics

MAC = "02:11:22:33:44:55"
LINKS = [
    "br-lan||1|bridge|| eth0.1 phy0-ap0 phy1-ap0",
    "eth0.1||1|link|0x1| eth0",
    "eth0||1|link||",
    "phy0-ap0|phy0|1|link|0x2|",
    "phy1-ap0|phy1|1|link|0x3|",
    "br-other||1|bridge|| other-port",
    "other-port||1|link|0x1|",
]


def report(dev="br-lan", port="eth0.1", route="", neigh="", fdb=None, brctl=""):
    return ("__MGLINK_ROUTE__\n" + (route or "192.168.1.2 from 192.168.1.1 dev "+dev) +
            "\n__MGLINK_NEIGH__\n" + (neigh or "192.168.1.2 dev br-lan lladdr "+MAC+" REACHABLE") +
            "\n__MGLINK_FDB__\n" + (MAC+" dev "+port+" master br-lan" if fdb is None else fdb) +
            "\n__MGLINK_BRCTL__\n"+brctl+
            "\n__MGLINK_INTERFACES__\n"+"\n".join(LINKS)+"\n__MGLINK_END__\n")


def runner(text, code=0, **kwargs):
    value = Mock()
    value.run.return_value = RemoteCommandResult("management_link_probe", code, text, **kwargs)
    original=value.run.return_value
    value.run.side_effect=lambda name,*args,**values: (
        RemoteCommandResult(name,0,"__RADIO_BUSINESS_BEGIN__\n__RADIO_BUSINESS_END__\n")
        if name=="radio_business_probe" else original)

    value.operation_diagnostics = OperationDiagnostics()
    return value


class ManagementLinkTests(unittest.TestCase):
    def test_unknown_path_retains_numeric_failure_evidence_without_addresses(self):
        import json
        text = report(fdb='',brctl='').replace('__MGLINK_INTERFACES__', '__MGLINK_TOOLS__\nip=1\nbridge=0\nbrctl=1\n__MGLINK_INTERFACES__')
        backend = runner(text)
        self.assertEqual(read_management_link(backend).status, 'unknown')
        from modules.capture_services.openwrt.operation_diagnostics import sanitized_operation_evidence
        from modules.log_history import HistoryMasker
        data = sanitized_operation_evidence(backend.operation_diagnostics.snapshot(), HistoryMasker())
        row = next(x for x in data['failures'] if x.get('operation')=='ssh_return_path')
        self.assertEqual(row['link_fdb_rows'], 0)
        self.assertEqual(row['link_neighbor_mac_count'], 1)
        self.assertEqual(row['link_fdb_peer_rows'], 0)
        self.assertEqual(row['link_brctl_peer_rows'], 0)
        self.assertEqual(row['link_bridge_available'], 0)
        self.assertEqual(row['link_brctl_available'], 1)
        self.assertEqual(row['link_neighbor_usable'], 1)
        self.assertGreater(row['link_interfaces_rows'], 0)
        detail = data['management_link_details'][-1]
        self.assertTrue(detail['valid'])
        self.assertIn('brctl', detail['sections'])
        self.assertNotIn(MAC, json.dumps(data))
        self.assertNotIn('192.168.1.2', json.dumps(data))

    def test_failure_detail_preserves_peer_bridge_row_shape_without_addresses(self):
        import json
        from modules.capture_services.openwrt.management_link_evidence import detail_link_probe
        text = report(fdb='', brctl='2 '+MAC+' no 0.00').replace(
            '__MGLINK_INTERFACES__',
            '__MGLINK_TOOLS__\nip=1\nbridge=0\nbrctl=1\n'
            '__MGLINK_INTERFACES__')
        detail = detail_link_probe(text)
        serialized = json.dumps(detail)
        self.assertTrue(detail['valid'])
        self.assertTrue(any(row.get('peer') and row.get('port_number') == 2
                            and row.get('mac_column') == 1 for row in detail['sections']['brctl']))
        self.assertNotIn(MAC, serialized)
        self.assertNotIn('192.168.1.2', serialized)

    def test_ethernet_over_bridge_and_vlan_is_safe_regardless_of_pc_wifi(self):
        backend = runner(report())
        link = read_management_link(backend)
        self.assertEqual((link.status, link.interface, link.phy), ("wired","eth0",""))
        self.assertEqual([call.args[0] for call in backend.run.call_args_list], ["management_link_probe"])
        require_management_link(runner(report()),"phy0")
        require_management_link(runner(report()),"phy1")

    def test_failed_resolution_adds_only_read_only_followup_and_keeps_blocked(self):
        backend = runner(report(fdb="", brctl=""))
        link = read_management_link(backend)
        self.assertEqual(link.status, "unknown")
        self.assertEqual([call.args[0] for call in backend.run.call_args_list],
                         ["management_link_probe", "management_link_failure_probe"])
        self.assertIn("bridge fdb show br", backend.run.call_args_list[1].args[1])
        self.assertIn("brctl --help", backend.run.call_args_list[1].args[1])

    def test_actual_wireless_phy_blocks_even_if_task_band_or_name_matches_another_radio(self):
        text = report(port="phy0-ap0")
        self.assertEqual(parse_management_link(text).phy,"phy0")
        with self.assertRaises(RuntimeError):
            require_management_link(runner(text),"phy0")
        require_management_link(runner(text),"phy1")

    def test_direct_wireless_route_and_ipv6(self):
        text = report(route="2001:db8::2 from 2001:db8::1 dev phy1-ap0 src 2001:db8::1")
        self.assertEqual(parse_management_link(text).phy,"phy1")
        with self.assertRaises(RuntimeError):
            require_management_link(runner(text),"phy1")

    def test_gateway_mac_is_used_for_routed_management_connections(self):
        text = report(route="10.0.0.2 via 192.168.1.2 dev br-lan src 192.168.1.1",port="phy1-ap0")
        self.assertEqual(parse_management_link(text).phy,"phy1")

    def test_old_firmware_brctl_fallback_stays_within_its_bridge(self):
        link = parse_management_link(report(fdb="",brctl="1 "+MAC+" no 0.00"))
        self.assertEqual((link.status,link.interface),("wired","eth0"))

    def test_missing_ambiguous_failed_and_unknown_data_do_not_claim_same_band(self):
        cases = [
            "", report().replace("__MGLINK_END__",""), report(dev="unknown"),
            report(fdb=""), report(neigh="192.168.1.2 dev br-lan FAILED"),
            report(fdb=MAC+" dev phy0-ap0 master br-lan\n"+MAC+" dev eth0.1 master br-lan"),
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_management_link(text).status,"unknown")
                with self.assertRaises(RuntimeError):
                    require_management_link(runner(text),"phy0")

    def test_probe_timeout_cancellation_and_nonzero_never_allow_a_mutation(self):
        for kwargs in ({"timed_out":True},{"cancelled":True}):
            with self.assertRaises((InterruptedError,TimeoutError)):
                read_management_link(runner(report(), **kwargs))
        self.assertEqual(read_management_link(runner("",code=83)).status,"unknown")

    def test_scan_always_rejects_management_radio_and_unknown_path(self):
        for text in (report(port="phy0-ap0"), ""):
            with self.assertRaises(RuntimeError):
                require_management_link(runner(text), "phy0")

    def test_diagnostics_do_not_export_ip_mac_or_ssid(self):
        backend = runner(report())
        require_management_link(backend,"phy0")
        text = str(backend.operation_diagnostics.snapshot())
        self.assertIn("router_route_fdb",text)
        self.assertNotIn(MAC,text)
        self.assertNotIn("192.168.1.",text)
        self.assertNotIn("windows_netsh",text)

    def test_report_is_bounded_and_incomplete_topology_is_rejected(self):
        self.assertEqual(parse_management_link("x"*270000).status,"unknown")
        text = report(dev="eth0").replace("eth0||1|link||","eth0||65534|link||")
        self.assertEqual(parse_management_link(text).status,"unknown")


if __name__ == "__main__":
    unittest.main()
