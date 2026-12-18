import json
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from updates import install_mac


APP_ID = 'com.forsythdevelopment.osrsdashboard'
APP_NAME = 'OSRS Dashboard.app'
CURRENT = '1.2.3'
VERSION = '1.2.4'


def bundle(path, version, *, signed=True):
    contents = path / 'Contents'
    executable = contents / 'MacOS/Dashboard'
    executable.parent.mkdir(parents=True)
    shutil.copyfile('/usr/bin/true', executable)
    executable.chmod(0o755)
    (contents / 'Info.plist').write_bytes(plistlib.dumps({
        'CFBundleIdentifier': APP_ID,
        'CFBundleShortVersionString': version,
        'CFBundleVersion': version,
        'CFBundleExecutable': executable.name,
        'CFBundlePackageType': 'APPL',
    }))
    resources = contents / 'Resources'
    resources.mkdir()
    (resources / 'osrs-install.json').write_text(json.dumps({'id': APP_ID, 'version': version}))
    if signed:
        subprocess.run(['/usr/bin/codesign', '--force', '--deep', '--sign', '-', path],
                       check=True, capture_output=True)
    return path


def zip_bundle(path, archive):
    subprocess.run(['/usr/bin/ditto', '-c', '-k', '--sequesterRsrc', '--keepParent', path, archive],
                   check=True, capture_output=True)
    return archive


def installed_version(path):
    return plistlib.loads((path / 'Contents/Info.plist').read_bytes())['CFBundleShortVersionString']


@unittest.skipUnless(sys.platform == 'darwin', 'macOS transaction and code signing')
class MacInstallTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        patcher = patch.object(Path, 'home', return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = bundle(self.home / 'Applications' / APP_NAME, CURRENT)
        self.candidate = bundle(self.root / APP_NAME, VERSION)
        self.archive = zip_bundle(self.candidate, self.root / 'update.zip')

    def prepare(self):
        return install_mac.prepare(self.archive, self.target, CURRENT, VERSION)

    def test_prepares_from_verified_handle_without_reopening_removed_source(self):
        with tempfile.TemporaryFile(dir=self.root) as verified:
            with self.archive.open('rb') as source:
                shutil.copyfileobj(source, verified)
            verified.seek(0)
            self.archive.unlink()

            transaction = install_mac.prepare(
                self.archive, self.target, CURRENT, VERSION, archive_handle=verified,
            )
            self.addCleanup(transaction.discard)
            self.assertFalse(verified.closed)

        self.assertEqual(installed_version(self.target), CURRENT)
        candidate, = self.target.parent.glob('.osrs-update-*/' + APP_NAME)
        self.assertEqual(installed_version(candidate), VERSION)
        result = subprocess.check_output(['/usr/bin/xattr', '-p', 'com.apple.quarantine',
                                          candidate], text=True)
        self.assertRegex(result, '^0081;[0-9a-f]+;OSRS Dashboard;')

    def test_atomically_installs_codesigned_bundle_then_cleans_backup(self):
        old_inode = self.target.stat().st_ino
        transaction = self.prepare()
        self.addCleanup(transaction.discard)
        self.assertEqual(installed_version(self.target), CURRENT)
        transaction.commit()
        self.assertNotEqual(self.target.stat().st_ino, old_inode)
        self.assertEqual(installed_version(self.target), VERSION)
        transaction.finish()
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_rolls_back_if_installed_path_fails_verification_after_swap(self):
        old_inode = self.target.stat().st_ino
        transaction = self.prepare()
        self.addCleanup(transaction.discard)
        with patch.object(install_mac, '_verify', side_effect=install_mac.InstallError('fixture')):
            with self.assertRaisesRegex(install_mac.InstallError, 'fixture'):
                transaction.commit()
        self.assertEqual(self.target.stat().st_ino, old_inode)
        self.assertEqual(installed_version(self.target), CURRENT)

    def test_relaunches_only_verified_installed_app_and_restored_app(self):
        transaction = self.prepare()
        self.addCleanup(transaction.discard)
        self.addCleanup(transaction.rollback)
        real_run = install_mac._run
        with patch.object(install_mac, '_run') as run:
            run.side_effect = lambda *args: real_run(*args) if args[0] != '/usr/bin/open' else None
            with self.assertRaises(install_mac.InstallError):
                transaction.relaunch()
            transaction.commit()
            transaction.relaunch()
            run.assert_called_with('/usr/bin/open', '-n', '-g', self.target)
            transaction.rollback()
            transaction.relaunch()
            run.assert_called_with('/usr/bin/open', '-n', '-g', self.target)
            (self.target / 'Contents/MacOS/Dashboard').write_bytes(b'tampered')
            with self.assertRaisesRegex(install_mac.InstallError, 'codesign'):
                transaction.relaunch()
            self.assertEqual(sum(call.args[0] == '/usr/bin/open' for call in run.call_args_list), 2)

    def test_preserves_quarantine_from_zip(self):
        value = '0081;66d2239a;fixture;'
        subprocess.run(['/usr/bin/xattr', '-w', 'com.apple.quarantine', value, self.archive], check=True)
        transaction = self.prepare()
        self.addCleanup(transaction.discard)
        self.addCleanup(transaction.rollback)
        transaction.commit()
        self.assertEqual(subprocess.check_output(['/usr/bin/xattr', '-p', 'com.apple.quarantine',
                                                  self.target], text=True).strip(), value)

    def test_parent_wait_times_out_without_killing_process(self):
        with subprocess.Popen(['/bin/sleep', '30']) as parent:
            try:
                with self.assertRaises(TimeoutError):
                    install_mac.wait_for_parent(parent.pid, 0.02)
                self.assertIsNone(parent.poll())
            finally:
                parent.terminate()
            parent.wait()
            install_mac.wait_for_parent(parent.pid, 0.1)

    def test_marks_unmarked_download_for_gatekeeper(self):
        transaction = self.prepare()
        self.addCleanup(transaction.discard)
        self.addCleanup(transaction.rollback)
        transaction.commit()
        result = subprocess.check_output(['/usr/bin/xattr', '-p', 'com.apple.quarantine',
                                          self.target], text=True)
        self.assertRegex(result, '^0081;[0-9a-f]+;OSRS Dashboard;')

    def test_rejects_symlink_that_exits_then_reenters_bundle(self):
        (self.candidate / 'Contents/indirect').symlink_to('../../OSRS Dashboard.app/Contents')
        self.archive = zip_bundle(self.candidate, self.root / 'reenter.zip')
        with self.assertRaisesRegex(install_mac.InstallError, 'Symlink escapes application bundle'):
            self.prepare()

    def test_rejects_chained_symlink_that_exits_then_reenters_bundle(self):
        (self.candidate / 'Contents/one').symlink_to('Resources')
        (self.candidate / 'Contents/Resources/two').symlink_to('..')
        (self.candidate / 'Contents/indirect').symlink_to('one/two/../../OSRS Dashboard.app/Contents')
        self.archive = zip_bundle(self.candidate, self.root / 'chained.zip')
        with self.assertRaisesRegex(install_mac.InstallError, 'Symlink escapes application bundle'):
            self.prepare()

    def test_applies_archive_with_relative_links_and_appledouble_entries(self):
        resources = self.candidate / 'Contents/Resources'
        (resources / 'Versions/A').mkdir(parents=True)
        (resources / 'Versions/A/resource.txt').write_text('resource')
        (resources / 'Versions/Current').symlink_to('A')
        (resources / 'resource.txt').symlink_to('Versions/Current/resource.txt')
        subprocess.run(['/usr/bin/codesign', '--force', '--deep', '--sign', '-', self.candidate],
                       check=True, capture_output=True)
        subprocess.run(['/usr/bin/xattr', '-w', 'org.example.fixture', 'metadata',
                        resources / 'Versions/A/resource.txt'], check=True)
        self.archive = zip_bundle(self.candidate, self.root / 'symlinks.zip')
        with zipfile.ZipFile(self.archive) as source:
            self.assertTrue(any(name.startswith('__MACOSX/') for name in source.namelist()))
        transaction = self.prepare()
        self.addCleanup(transaction.discard)
        self.addCleanup(transaction.rollback)
        transaction.commit()
        installed = self.target / 'Contents/Resources/resource.txt'
        self.assertEqual(installed.readlink(), Path('Versions/Current/resource.txt'))
        self.assertEqual(installed.read_text(), 'resource')

    def test_refuses_to_delete_backup_if_installed_path_disappears(self):
        transaction = self.prepare()
        self.addCleanup(transaction.discard)
        transaction.commit()
        moved = self.root / 'moved.app'
        self.target.rename(moved)
        try:
            with self.assertRaisesRegex(install_mac.InstallError, 'backup retained'):
                transaction.finish()
            copies = list(self.target.parent.glob('.osrs-update-*/' + APP_NAME))
            self.assertEqual([installed_version(path) for path in copies], [CURRENT])
        finally:
            moved.rename(self.target)
            transaction.rollback()

    def test_rejects_installed_metadata_changed_after_prepare(self):
        transaction = self.prepare()
        self.addCleanup(transaction.discard)
        self.addCleanup(transaction.rollback)
        marker = self.target / 'Contents/Resources/osrs-install.json'
        marker.write_text(json.dumps({'id': APP_ID, 'version': VERSION}))
        with self.assertRaisesRegex(install_mac.InstallError, 'mismatch'):
            transaction.commit()

    def test_refuses_target_outside_install_roots_or_target_symlink(self):
        link = self.target.with_name('Linked.app')
        link.symlink_to(self.target)
        for target in (self.candidate, link):
            with self.subTest(target=target):
                with self.assertRaisesRegex(install_mac.InstallError, 'allowed Applications'):
                    install_mac.prepare(self.archive, target, CURRENT, VERSION)

    def test_rejects_archive_traversal_and_conflicting_paths(self):
        for member in (f'{APP_NAME}/../escaped', '/absolute', f'{APP_NAME}/contents/file',
                       f'{APP_NAME}/Contents/Info.plist/subdir'):
            with self.subTest(member=member):
                archive = self.root / 'malformed.zip'
                shutil.copyfile(self.archive, archive)
                with zipfile.ZipFile(archive, 'a') as source:
                    source.writestr(member, 'unexpected')
                with self.assertRaises(install_mac.InstallError):
                    install_mac.prepare(archive, self.target, CURRENT, VERSION)
                self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_rejects_archive_member_under_symlink(self):
        with zipfile.ZipFile(self.archive, 'a') as source:
            link = zipfile.ZipInfo(f'{APP_NAME}/Contents/Alias')
            link.create_system = 3  # Unix file type and permissions.
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            source.writestr(link, 'Resources')
            source.writestr(f'{APP_NAME}/Contents/Alias/file', 'unexpected')
        with self.assertRaisesRegex(install_mac.InstallError, 'Conflicting archive path'):
            self.prepare()

    def test_rejects_unsigned_and_wrong_version_candidates(self):
        for release, signed, error in ((VERSION, False, 'codesign'), (CURRENT, True, 'mismatch')):
            with self.subTest(release=release, signed=signed):
                shutil.rmtree(self.candidate)
                bundle(self.candidate, release, signed=signed)
                self.archive.unlink()
                zip_bundle(self.candidate, self.archive)
                with self.assertRaisesRegex(install_mac.InstallError, error):
                    self.prepare()
                self.assertEqual(list(self.target.parent.iterdir()), [self.target])
