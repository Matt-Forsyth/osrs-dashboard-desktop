import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'distribution'))
from mirror import links, routes


class MirrorTests(unittest.TestCase):
    def test_only_exact_manifest_assets_and_download_aliases_are_served(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root/'v0.1.0').mkdir()
            (root/'update-manifest.sig').write_bytes(b'test signature')
            (root/'v0.1.0/osrs-win.zip').write_bytes(b'zip')
            (root/'v0.1.0/osrs-mac.zip').write_bytes(b'zip')
            (root/'update-manifest.json').write_text(json.dumps({'version':'0.1.0','assets':[
                {'platform':'win32','arch':'x64','name':'osrs-win.zip'},
                {'platform':'darwin','arch':'arm64','name':'osrs-mac.zip'}]}), encoding='utf-8')
            endpoints = routes(root)
            self.assertEqual(len(endpoints), 6)
            self.assertEqual(endpoints['/download'], root/'v0.1.0/osrs-win.zip')
            self.assertEqual(endpoints['/download-mac'], root/'v0.1.0/osrs-mac.zip')
            self.assertIn('/osrs-dashboard-desktop/v0.1.0/osrs-win.zip', endpoints)
            self.assertNotIn('/v0.1.0/sensitive.txt', endpoints)
            self.assertIn(b'OSRS Dashboard.exe', links())

    def test_traversal_in_manifest_is_not_accepted(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'update-manifest.json').write_text(json.dumps({'version':'0.1.0','assets':[
                {'platform':'win32','arch':'x64','name':'../../secret.zip'}]}), encoding='utf-8')
            with self.assertRaises(ValueError):
                routes(root)
