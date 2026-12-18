import json
from pathlib import Path
import struct
import tempfile
import unittest
from zipfile import ZipFile

from scripts.check_release_archive import check_public_archive


class PublicReleaseArchiveTests(unittest.TestCase):
    def archive(self, root, entries):
        output = root / 'OSRS-Dashboard-0.1.6-win32-x64.zip'
        with ZipFile(output, 'w') as archive:
            for name, value in entries:
                archive.writestr(name, value)
        return output

    def asar(self, trial=False):
        native = {'main.cjs': {'size': 0, 'offset': '0'}}
        if trial:
            native['internal-agent-trial'] = {'size': 20, 'offset': '0'}
        text = json.dumps({'files': {'native': {'files': native}}}).encode()
        padding = b'\x00' * (-len(text) % 4)
        return struct.pack('<IIII', 4, len(text)+len(padding)+8, len(text)+len(padding)+4, len(text)) + text + padding

    def test_public_bundle_can_be_signed(self):
        with tempfile.TemporaryDirectory() as root:
            archive = self.archive(Path(root), [('OSRS Dashboard/resources/app.asar',self.asar())])
            check_public_archive(archive, 'win32')

    def test_renamed_internal_bundle_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            archive = self.archive(Path(root), [('OSRS Dashboard.app/Contents/Resources/app.asar',self.asar(trial=True))])
            with self.assertRaisesRegex(ValueError, 'internal test'):
                check_public_archive(archive, 'darwin')

    def test_broken_bundle_fails_closed(self):
        with tempfile.TemporaryDirectory() as root:
            archive = self.archive(Path(root), [('OSRS Dashboard/resources/app.asar',b'not an ASAR')])
            with self.assertRaises(ValueError):
                check_public_archive(archive, 'win32')
