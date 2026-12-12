"""Connection and download evidence survives the actual scoped feedback ZIP."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

from modules.capture_services.dependency_logging import export_context, LOGIN_CATEGORY, DEPENDENCY_CATEGORY
from modules.capture_services.openwrt.login_diagnostics import LoginDiagnostics
from modules.capture_services.openwrt.operation_diagnostics import OperationDiagnostics
from modules.display_privacy import masker_for
from modules.log_services import export_logs


class ConnectionDownloadExportTests(unittest.TestCase):
    def test_scoped_feedback_keeps_lifecycle_and_download_evidence(self):
        login = LoginDiagnostics()
        login.connection_diagnostics.record('transport_ended', reason='transport_ended',
                                            error=ConnectionResetError(104, 'private-password'))
        evidence = OperationDiagnostics(login).snapshot()
        evidence['bundle_downloads'] = [dict(kind='common', resource='manifest',
            route='direct', stage='connect_headers', status='failed',
            exception_type='ConnectTimeout', downloaded_bytes=0,
            target='https://example.com/notice?token=private-token')]
        evidence['router_health'] = dict(schema=1, samples=[], incidents=[])
        for category in (LOGIN_CATEGORY, DEPENDENCY_CATEGORY):
            with self.subTest(category=category), TemporaryDirectory() as folder:
                context = export_context(json.dumps(dict(schema_version=1, operations=evidence)), category)
                archive_path = Path(folder) / 'feedback.zip'
                export_logs(archive_path, category, [], router_context=context)
                with zipfile.ZipFile(archive_path) as archive:
                    self.assertIsNone(archive.testzip())
                    raw = archive.read('operation-diagnostics.json').decode('utf-8')
                exported = json.loads(raw)
                self.assertEqual(exported['ssh_connections'][-1]['exception_type'], 'ConnectionResetError')
                self.assertEqual(exported['ssh_connections'][-1]['errno'], 104)
                self.assertIn('router_health', exported)
                if category == DEPENDENCY_CATEGORY:
                    self.assertEqual(exported['bundle_downloads'][-1]['route'], 'direct')
                self.assertNotIn('private-password', raw)
                self.assertNotIn('private-token', raw)

    def test_old_evidence_is_still_exportable(self):
        from modules.capture_services.openwrt.operation_diagnostics import sanitized_operation_evidence
        result = sanitized_operation_evidence(dict(schema_version=1), masker_for([]))
        self.assertEqual(result['ssh_connections'], [])
        self.assertEqual(result['bundle_downloads'], [])
