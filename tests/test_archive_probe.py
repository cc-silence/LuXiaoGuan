import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.publishing import archive_probe as probe, github_release as gh


class ArchiveProbeTests(unittest.TestCase):
    def test_only_four_bytes_even_when_range_ignored(self):
        def chunks(chunk_size):
            self.assertEqual(chunk_size, 4)
            yield b'PK\x03\x04'
            self.fail('Read beyond the ZIP signature')

        for status, headers in [(206, {'Content-Range':'bytes 0-3/100'}), (200, {'Content-Length':'100'})]:
            with patch.object(probe,'configured_proxy_channels',return_value=[]), patch.object(probe,'release_response') as get:
                response=get.return_value.__enter__.return_value
                response.status_code, response.headers, response.iter_content=status, headers, chunks
                probe.probe_archive('https://example.invalid/archive',100)
                self.assertTrue(get.call_args.kwargs['stream'])
                self.assertEqual(get.call_args.kwargs['headers']['Range'],'bytes=0-3')

    def test_invalid_responses(self):
        for status, headers in [(404,{}),(206,{'Content-Range':'bytes 0-3/90'}),(200,{'Content-Length':'90'}),(200,{'Content-Length':'100'})]:
            response=MagicMock(status_code=status,headers=headers)
            response.iter_content.return_value=iter([b'html'])
            with self.assertRaises(ValueError):
                probe._check_response(response,100)

    def test_github_upload_uses_server_digest_and_probe(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(gh,'release',return_value={'id':1,'assets':[]}), patch.object(gh,'command'), patch.object(gh,'api') as api, patch.object(gh,'probe_archive') as check, patch.object(gh,'_verify_public') as full:
            path=Path(folder)/'app.zip'
            path.write_bytes(b'abc')
            asset=dict(name=path.name,size=3,digest='sha256:'+hashlib.sha256(b'abc').hexdigest())
            api.return_value=[asset]
            url=gh.upload_immutable('app-win-x64-1.0.0',path)
            check.assert_called_once_with(url,3)
            asset['digest']='sha256:'+'0'*64
            with self.assertRaises(ValueError):
                gh.upload_immutable('app-win-x64-1.0.0',path)
            full.assert_not_called()
