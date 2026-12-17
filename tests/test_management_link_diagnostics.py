"""Failure-only SSH return-path evidence, safety and export privacy contracts."""

import copy
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from modules.capture_services.openwrt.command_runner import RemoteCommandResult
from modules.capture_services.openwrt.diagnostic_context import router_context_json
from modules.capture_services.openwrt.management_link import (
    parse_management_link, read_management_link, require_management_link,
)
from modules.capture_services.openwrt.management_link_diagnostics import collect_link_failure
from modules.capture_services.openwrt.management_link_evidence import (
    REASONS as LINK_REASONS, detail_link_probe, sanitize_link_probe_detail,
)
from modules.capture_services.openwrt.models import OpenWrtSessionSnapshot
from modules.capture_services.openwrt.operation_diagnostics import (
    OperationDiagnostics, sanitized_operation_evidence,
)
from modules.display_privacy import masker_for
from modules.log_services import export_logs
from tests.test_management_link import MAC, report, runner


SECTIONS = {'route', 'neigh', 'fdb', 'brctl', 'tools', 'interfaces'}
SECRETS = (
    '\u72ec\u7279\u79c1\u5bc6\u7f51\u7edc-SSID-7291',
    'password=UniqueCredential7291', '/tmp/private-path-7291',
    'custom-interface-7291', 'UnknownDriverFailure7291',
    MAC, '192.168.1.2', '192.168.1.1',
)


def complete_report(**kwargs):
    return report(**kwargs).replace(
        '__MGLINK_INTERFACES__',
        '__MGLINK_TOOLS__\nip=1\nbridge=1\nbrctl=1\n__MGLINK_INTERFACES__',
    )


def results_backend(initial, followup):
    backend = runner(initial)
    backend.run.side_effect = [
        RemoteCommandResult('management_link_probe', 0, initial), followup,
    ]
    return backend


class ManagementLinkDiagnosticTests(unittest.TestCase):
    def assert_private(self, value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        for secret in SECRETS:
            self.assertNotIn(secret, text)
            self.assertNotIn(json.dumps(secret)[1:-1], text)

    def assert_structured(self, detail):
        self.assertEqual(set(detail), {'schema', 'valid', 'phase', 'reason', 'sections'})
        self.assertEqual(detail['schema'], 1)
        self.assertIs(type(detail['valid']), bool)
        self.assertIn(detail['phase'], ('initial', 'followup'))
        self.assertIn(detail['reason'], LINK_REASONS)
        self.assertEqual(set(detail['sections']), SECTIONS)
        for rows in detail['sections'].values():
            self.assertIsInstance(rows, list)
            self.assertTrue(all(isinstance(row, dict) for row in rows))
        for row in detail['sections']['neigh']:
            self.assertLessEqual(set(row), {'peer', 'state', 'has_mac', 'if_ref',
                                           'rows', 'columns', 'exit_code', 'error'})
        for row in detail['sections']['interfaces']:
            self.assertLessEqual(set(row), {
                'if_ref', 'kind', 'phy_number', 'type_number', 'port_number', 'lower_refs',
                'rows', 'malformed_rows',
            })
            if 'if_ref' in row:
                self.assertRegex(row['if_ref'], r'^if[1-9][0-9]*$')
            for ref in row.get('lower_refs', []):
                self.assertRegex(ref, r'^if[1-9][0-9]*$')

    def test_success_runs_only_original_command(self):
        backend = runner(complete_report())
        self.assertEqual(read_management_link(backend).status, 'wired')
        self.assertEqual([call.args[0] for call in backend.run.call_args_list],
                         ['management_link_probe'])
        self.assertFalse(backend.operation_diagnostics.snapshot()['management_link_details'])

    def test_followup_recovery_cannot_allow_original_unknown_path(self):
        initial = complete_report(fdb='', brctl='')
        recovered = complete_report()
        self.assertEqual(parse_management_link(recovered).status, 'wired')
        backend = results_backend(initial, RemoteCommandResult(
            'management_link_failure_probe', 0, recovered))
        with self.assertRaises(RuntimeError):
            require_management_link(backend, 'phy0')
        self.assertEqual([call.args[0] for call in backend.run.call_args_list],
                         ['management_link_probe', 'management_link_failure_probe'])
        followup = backend.run.call_args_list[1]
        self.assertEqual(followup.args[2], 8)
        self.assertEqual(followup.kwargs['output_limit'], 256 * 1024)
        evidence = backend.operation_diagnostics.snapshot()
        details = evidence['management_link_details']
        self.assertEqual([row['phase'] for row in details], ['initial', 'followup'])
        self.assertEqual(details[0]['reason'], 'unresolved_bridge')
        gate = next(row for row in evidence['events'] if row['event'] == 'safety_gate')
        self.assertTrue(gate['blocked'])
        self.assertEqual(gate['transport'], 'unknown')
        for detail in details:
            self.assert_structured(detail)

    def test_snapshot_sanitizer_and_feedback_zip_drop_arbitrary_output(self):
        payload = ' '.join(SECRETS[:5])
        text = complete_report(fdb='', brctl='').replace('br-other', SECRETS[3])
        for section in SECTIONS:
            marker = '__MGLINK_' + section.upper() + '__'
            text = text.replace(marker, marker + '\n' + payload)
        backend = runner(text)
        self.assertEqual(read_management_link(backend).status, 'unknown')
        evidence = backend.operation_diagnostics.snapshot()
        self.assert_private(evidence)
        self.assertEqual(len(evidence['management_link_details']), 2)
        clean = sanitized_operation_evidence(evidence, masker_for([]))
        self.assert_private(clean)
        context = router_context_json(OpenWrtSessionSnapshot.initial(), masker_for([]),
                                      operation_evidence=evidence)
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'feedback.zip'
            export_logs(output, 'capture', [], router_context=context)
            with zipfile.ZipFile(output) as archive:
                self.assertIsNone(archive.testzip())
                exported = json.loads(archive.read('operation-diagnostics.json'))
                self.assertEqual(len(exported['management_link_details']), 2)
                for name in archive.namelist():
                    self.assert_private(archive.read(name).decode('utf-8', errors='replace'))
                index = json.loads(archive.read('diagnostic-index.json'))
                self.assertIn('operation-diagnostics.json',
                              [row['file'] for row in index['attachments']])

    def test_sanitize_revalidates_dictionary_fields_and_rejects_string_rows(self):
        original = detail_link_probe(complete_report())
        self.assertTrue(original['sections']['interfaces'])
        self.assertTrue(original['sections']['neigh'])
        dirty = copy.deepcopy(original)
        payload = ' '.join(SECRETS)
        for name in SECTIONS:
            for row in dirty['sections'][name]:
                row['stdout'] = payload
                row['password'] = payload
            dirty['sections'][name].extend([
                payload,
                dict(if_ref=payload, kind=payload, phy_number=payload,
                     type_number=payload, port_number=payload, lower_refs=[payload],
                     state=payload, peer=payload, has_mac=payload, error=payload),
            ])
        dirty['phase'] = payload
        dirty['reason'] = payload
        clean = sanitize_link_probe_detail(dirty)
        self.assert_private(clean)
        self.assertEqual(sanitize_link_probe_detail(clean), clean)
        journal = OperationDiagnostics()
        journal.management_link_detail(dirty, expected_epoch=journal.epoch)
        self.assert_private(journal.snapshot())
        exported = sanitized_operation_evidence(journal.snapshot(), masker_for([]))
        self.assert_private(exported)
        self.assertTrue(exported['management_link_details'][0]['sections']['interfaces'])
        self.assert_structured(clean)

    def test_only_ssh_next_hop_neighbor_can_select_forwarding_rows(self):
        other_mac = '02:aa:bb:cc:dd:ee'
        text = complete_report(
            neigh='192.168.1.99 dev br-lan lladdr ' + other_mac + ' REACHABLE\n'
                  '192.168.1.2 dev br-lan lladdr ' + MAC + ' REACHABLE',
            fdb=other_mac + ' dev phy1-ap0 master br-lan\n' + MAC + ' dev eth0.1 master br-lan',
            brctl='3 ' + other_mac + ' no 0.00\n1 ' + MAC + ' no 0.00',
        )
        detail = detail_link_probe(text)
        self.assertEqual(sum(row.get('peer') is True for row in detail['sections']['fdb']), 1)
        self.assertEqual(sum(row.get('peer') is True for row in detail['sections']['brctl']), 1)
        self.assertNotIn(other_mac, json.dumps(detail))
        self.assert_private(detail)

    def test_device_epoch_change_discards_inflight_old_evidence(self):
        backend = runner(complete_report(fdb=''))
        journal = backend.operation_diagnostics
        journal.bind_connection('device-a')
        old_epoch = journal.epoch

        def switch_device(*args, **kwargs):
            journal.bind_connection('device-b')
            return RemoteCommandResult('management_link_failure_probe', 0, complete_report())

        backend.run.side_effect = switch_device
        collect_link_failure(backend, RemoteCommandResult('management_link_probe', 0,
                             complete_report(fdb='')), old_epoch)
        self.assertFalse(journal.snapshot()['management_link_details'])
        self.assertFalse(journal.snapshot()['events'])

    def test_cancelled_collection_does_not_issue_followup(self):
        backend = runner(complete_report(fdb=''))
        cancel = threading.Event()
        cancel.set()
        try:
            collect_link_failure(backend, RemoteCommandResult('management_link_probe', 0,
                                 complete_report(fdb='')), backend.operation_diagnostics.epoch, cancel)
        except InterruptedError:
            pass
        backend.run.assert_not_called()

    def test_followup_cancellation_propagates_without_losing_initial(self):
        backend = results_backend(complete_report(fdb=''), InterruptedError('cancelled'))
        with self.assertRaises(InterruptedError):
            read_management_link(backend)
        self.assertEqual(backend.operation_diagnostics.snapshot()[
            'management_link_details'][0]['phase'], 'initial')

    def test_followup_timeout_and_exception_preserve_initial_blocker(self):
        outcomes = [
            RemoteCommandResult('management_link_failure_probe', -1, timed_out=True),
            TimeoutError(' '.join(SECRETS)),
            OSError(' '.join(SECRETS)),
        ]
        for outcome in outcomes:
            with self.subTest(outcome=type(outcome).__name__):
                backend = results_backend(complete_report(fdb=''), outcome)
                link = read_management_link(backend)
                self.assertEqual((link.status, link.reason), ('unknown', 'unresolved_bridge'))
                evidence = backend.operation_diagnostics.snapshot()
                initial = evidence['management_link_details'][0]
                self.assertEqual(initial['phase'], 'initial')
                self.assertEqual(initial['reason'], 'unresolved_bridge')
                events = [row for row in evidence['events']
                          if row.get('operation') == 'ssh_return_path_diagnostic']
                self.assertTrue(events)
                self.assertIn(events[-1]['status'], ('failed', 'timeout'))
                self.assertTrue(any(row.get('operation') == 'ssh_return_path'
                                    for row in evidence['failures']))
                self.assert_private(evidence)


if __name__ == '__main__':
    unittest.main()
