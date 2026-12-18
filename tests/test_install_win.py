import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile


APP = 'OSRS Dashboard'
EXE = f'{APP}.exe'
ASAR = 'resources/app.asar'
MARKER = 'osrs-install.json'
APP_ID = 'com.forsythdevelopment.osrsdashboard'
OLD, NEW = '0.1.4', '0.1.5'


def marker(version):
    return json.dumps({'id': APP_ID, 'version': version}).encode()


class InstallWindowsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.target = self.base / APP
        (self.target / 'resources').mkdir(parents=True)
        (self.target / EXE).write_bytes(b'old exe')
        (self.target / ASAR).write_bytes(b'old asar')
        (self.target / MARKER).write_bytes(marker(OLD))
        (self.target / 'd3dcompiler_47.dll').write_bytes(b'obsolete runtime file')
        self.archive = self.base / 'bundle.zip'

    def write_zip(self, extras=(), *, new_marker=None):
        with zipfile.ZipFile(self.archive, 'w', compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr(f'{APP}/{EXE}', b'new exe')
            z.writestr(f'{APP}/{ASAR}', b'new asar')
            z.writestr(f'{APP}/{MARKER}', marker(NEW) if new_marker is None else new_marker)
            for name, value in extras:
                z.writestr(name, value)

    def test_prepare_leaves_running_install_untouched_then_commit_and_finish(self):
        from updates.install_win import prepare

        self.write_zip([(f'{APP}/resources/payload/runtime/', b''),
                        (f'{APP}/resources/payload/runtime/python.exe', b'runtime')])
        neighbor = self.base / 'unrelated.txt'
        neighbor.write_bytes(b'keep')
        update = prepare(self.archive, self.target, OLD, NEW)
        self.assertEqual((self.target / EXE).read_bytes(), b'old exe')
        self.assertEqual((self.target / ASAR).read_bytes(), b'old asar')
        self.assertEqual((self.target / MARKER).read_bytes(), marker(OLD))
        self.assertFalse((self.target / 'resources/payload').exists())

        update.commit()
        self.assertEqual((self.target / EXE).read_bytes(), b'new exe')
        self.assertEqual((self.target / ASAR).read_bytes(), b'new asar')
        self.assertEqual((self.target / MARKER).read_bytes(), marker(NEW))
        self.assertFalse((self.target / 'd3dcompiler_47.dll').exists())
        backup = update.finish()
        update.discard()
        self.assertEqual(neighbor.read_bytes(), b'keep')
        self.assertEqual((backup / EXE).read_bytes(), b'old exe')
        self.assertEqual(set(self.base.iterdir()), {self.target, self.archive, neighbor, backup.parent})

    def test_rollback_restores_previous_install_after_failed_launch(self):
        from updates.install_win import prepare

        self.write_zip()
        update = prepare(self.archive, self.target, OLD, NEW)
        update.commit()
        update.discard()  # Must not discard the only copy of the previous release.
        update.rollback()
        self.assertEqual((self.target / EXE).read_bytes(), b'old exe')
        self.assertTrue((self.target / 'd3dcompiler_47.dll').exists())
        update.discard()
        self.assertEqual(set(self.base.iterdir()), {self.target, self.archive})

    def test_failed_swap_restores_old_install_and_propagates_error(self):
        from updates import install_win

        self.write_zip()
        update = install_win.prepare(self.archive, self.target, OLD, NEW)
        move = install_win._move

        def fail_second_rename(path, destination):
            if path.name == 'new' and destination == self.target:
                raise PermissionError('replacement rename denied')
            return move(path, destination)

        with patch.object(install_win, '_move', fail_second_rename):
            with self.assertRaisesRegex(PermissionError, 'replacement rename denied'):
                update.commit()
        self.assertEqual((self.target / EXE).read_bytes(), b'old exe')
        update.discard()
        self.assertEqual(set(self.base.iterdir()), {self.target, self.archive})

    def test_failed_recovery_keeps_backup_for_retry(self):
        from updates import install_win

        self.write_zip()
        update = install_win.prepare(self.archive, self.target, OLD, NEW)
        move = install_win._move

        def temporarily_block_destination(path, destination):
            if destination == self.target:
                raise PermissionError('target blocked')
            return move(path, destination)

        with patch.object(install_win, '_move', temporarily_block_destination):
            with self.assertRaisesRegex(RuntimeError, 'previous'):
                update.commit()
        update.discard()
        self.assertFalse(self.target.exists())
        update.rollback()
        self.assertEqual((self.target / EXE).read_bytes(), b'old exe')
        update.discard()
        self.assertEqual(set(self.base.iterdir()), {self.target, self.archive})

    def test_independent_recovery_retries_interrupted_swap(self):
        from updates import install_win

        self.write_zip()
        repo = str(Path(install_win.__file__).resolve().parents[1])
        crash = '''
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from updates import install_win
rename = install_win._rename
def interrupted(source, destination, identity):
    if source.name == 'new':
        os._exit(42)
    rename(source, destination, identity)
install_win._rename = interrupted
install_win.prepare(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5]).commit()
'''
        result = subprocess.run([sys.executable, '-I', '-c', crash, repo, str(self.archive),
                                 str(self.target), OLD, NEW], cwd=self.base, capture_output=True)
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertFalse(self.target.exists())

        # Run the public interface from a fresh interpreter, without the transaction object.
        command = [sys.executable, '-I', '-c',
                   'import sys; sys.path.insert(0, sys.argv[1]); '
                   'from pathlib import Path; from updates.install_win import recover; '
                   'print(recover(Path(sys.argv[2])))',
                   repo, str(self.target)]
        with patch.object(install_win, '_rename', side_effect=PermissionError('temporary lock')):
            with self.assertRaises(PermissionError):
                install_win.recover(self.target)
        self.assertFalse(self.target.exists())
        for expected in ('True', 'False'):
            result = subprocess.run(command, cwd=self.base, check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), expected)
            self.assertEqual((self.target / EXE).read_bytes(), b'old exe')
            self.assertEqual((self.target / 'd3dcompiler_47.dll').read_bytes(), b'obsolete runtime file')

    def test_recovery_refuses_tampered_paths_identities_and_markers(self):
        from updates import install_win

        self.write_zip()
        update = install_win.prepare(self.archive, self.target, OLD, NEW)
        update.commit()
        update.discard()  # Release the installer lock without accepting or removing either tree.
        journal, = self.base.glob('.osrs-update-journal-*.json')
        original = journal.read_bytes()
        backup, = self.base.glob('.osrs-update-*/previous')
        unrelated = self.base / 'other directory'
        unrelated.mkdir()
        (unrelated / 'keep').write_bytes(b'untouched')

        for field, malicious in (('work', '../other directory'), ('target', str(unrelated)),
                                 ('old', json.loads(original)['new'])):
            with self.subTest(field=field):
                journal.write_text(json.dumps({**json.loads(original), field: malicious}), encoding='utf-8')
                with self.assertRaises(ValueError):
                    install_win.recover(self.target)
                self.assertEqual((backup / EXE).read_bytes(), b'old exe')
                self.assertEqual((self.target / EXE).read_bytes(), b'new exe')
        journal.write_bytes(original)
        (backup / MARKER).write_bytes(marker(NEW))
        with self.assertRaises(ValueError):
            install_win.recover(self.target)
        self.assertEqual((self.target / EXE).read_bytes(), b'new exe')
        self.assertEqual((unrelated / 'keep').read_bytes(), b'untouched')

        (backup / MARKER).write_bytes(marker(OLD))
        self.assertTrue(install_win.recover(self.target))
        self.assertEqual((self.target / EXE).read_bytes(), b'old exe')
        self.assertFalse(install_win.recover(self.target))

    def assert_refused(self):
        from updates.install_win import prepare

        before = set(self.base.iterdir())
        with self.assertRaises((ValueError, OSError, zipfile.BadZipFile)):
            prepare(self.archive, self.target, OLD, NEW)
        self.assertEqual(set(self.base.iterdir()), before)
        self.assertEqual((self.target / EXE).read_bytes(), b'old exe')

    def test_extracts_verified_handle_without_opening_archive_path(self):
        from updates.install_win import prepare

        self.write_zip()
        missing_path = self.base / 'no-longer-present.zip'
        with self.archive.open('rb') as verified:
            verified.seek(2)
            update = prepare(missing_path, self.target, OLD, NEW, archive_handle=verified)
            self.assertFalse(verified.closed)
        self.addCleanup(update.discard)
        update.commit()
        self.assertEqual((self.target / EXE).read_bytes(), b'new exe')
        update.finish()

    def test_selects_valid_internet_zone_over_malformed_provenance(self):
        from updates.install_win import _zone_rank

        internet = b'[ZoneTransfer]\r\nZoneId=3\r\n'
        malformed = b'ZoneId=4 without a ZoneTransfer section'
        self.assertEqual(max((malformed, internet), key=_zone_rank), internet)

    @unittest.skipUnless(os.name == 'nt', 'Windows Mark of the Web fixture')
    def test_verified_handle_marks_internet_zone_and_preserves_stronger_old_zone(self):
        from updates.install_win import prepare

        self.write_zip()
        standard = b'[ZoneTransfer]\r\nZoneId=3\r\n'
        stronger = b'[ZoneTransfer]\r\nZoneId=4\r\nHostUrl=https://example.invalid/\r\n'
        for old_zone, expected in ((None, standard), (b'invalid zone stream', standard),
                                   (b'[ZoneTransfer]\r\nZoneId=2\r\n', standard),
                                   (stronger, stronger)):
            with self.subTest(old_zone=old_zone):
                if old_zone is not None:
                    Path(f'{self.target / EXE}:Zone.Identifier').write_bytes(old_zone)
                with self.archive.open('rb') as verified:
                    update = prepare(self.archive, self.target, OLD, NEW, archive_handle=verified)
                try:
                    update.commit()
                    self.assertEqual(Path(f'{self.target / EXE}:Zone.Identifier').read_bytes(), expected)
                finally:
                    update.rollback()
                    update.discard()

    def test_refuses_missing_or_wrong_install_marker(self):
        self.write_zip()
        for value in (None, b'not JSON', marker(NEW), b'{"id":"other","version":"0.1.4"}',
                      b'{"id":"other","id":"com.forsythdevelopment.osrsdashboard","version":"0.1.4"}'):
            with self.subTest(value=value):
                file = self.target / MARKER
                if value is None:
                    file.unlink()
                else:
                    file.write_bytes(value)
                self.assert_refused()

    def test_refuses_wrong_archive_marker(self):
        for value in (b'not JSON', marker(OLD), b'{"id":"other","version":"0.1.5"}'):
            with self.subTest(value=value):
                self.write_zip(new_marker=value)
                self.assert_refused()

    def test_refuses_unrelated_files_in_target(self):
        self.write_zip()
        (self.target / 'resources/payload').mkdir()
        for name in ('taxes.pdf', 'resources/customer-data.json', 'resources/payload/local-backup.zip'):
            with self.subTest(name=name):
                extra = self.target / name
                extra.write_text('leave me alone', encoding='utf-8')
                self.assert_refused()
                extra.unlink()

    def test_discard_never_deletes_unowned_files_inside_staged_payload(self):
        from updates.install_win import prepare

        self.write_zip([(f'{APP}/resources/payload/runtime/python.exe', b'runtime')])
        update = prepare(self.archive, self.target, OLD, NEW)
        candidate, = self.base.glob('.osrs-update-*/new')
        private_file = candidate / 'resources/payload/runtime/customer-document.txt'
        private_file.write_bytes(b'keep')
        update.discard()
        self.assertEqual(private_file.read_bytes(), b'keep')

    def test_refuses_dangerous_members_before_swap(self):
        extras = [
            '../outside.txt', '/absolute.txt', 'outside.txt', f'{APP}/../outside.txt',
            f'{APP}/resources//extra', f'{APP}/resources\\extra', f'{APP}/resources/extra:stream',
            f'{APP}/locales/NUL.txt', f'{APP}/locales/COM¹.txt', f'{APP}/locales/CONOUT$',
            f'{APP}/locales/trailing.', f'{APP}/locales/trailing ', f'{APP}/locales/question?',
            f'{APP}/resources/App.asar', f'{APP}/RESOURCES/payload/item', f'{APP}/resources/app.asar/child',
            f'{APP}/a/' + 'a' * 256, f'{APP}/resources/payload/' + 'dir/' * 30 + 'file',
        ]
        for path in extras:
            with self.subTest(path=path):
                self.write_zip([(path, b'bad')])
                self.assert_refused()

    def test_refuses_archive_link_and_reparse_attributes(self):
        for mode, dos in ((stat.S_IFLNK, 0), (stat.S_IFIFO, 0), (stat.S_IFREG, 0x400)):
            with self.subTest(mode=mode, dos=dos):
                info = zipfile.ZipInfo(f'{APP}/resources/payload/runtime/link')
                info.create_system = 3
                info.external_attr = (mode | 0o777) << 16 | dos
                self.write_zip([(info, b'../outside')])
                self.assert_refused()

    def test_refuses_local_hard_link(self):
        self.write_zip()
        external = self.base / 'external.dll'
        external.write_bytes(b'keep')
        os.link(external, self.target / 'ffmpeg.dll')
        self.assert_refused()
        self.assertEqual(external.read_bytes(), b'keep')

    def test_refuses_local_symlink(self):
        self.write_zip()
        external = self.base / 'external.dll'
        external.write_bytes(b'keep')
        try:
            (self.target / 'ffmpeg.dll').symlink_to(external)
        except OSError as error:
            if os.name == 'nt' and getattr(error, 'winerror', None) == 1314:
                self.skipTest('Creating symlinks requires Windows Developer Mode or privilege')
            raise
        self.assert_refused()
        self.assertEqual(external.read_bytes(), b'keep')

    @unittest.skipUnless(os.name == 'nt', 'Windows junction fixture')
    def test_refuses_local_junction(self):
        self.write_zip()
        external = self.base / 'outside payload'
        external.mkdir()
        sentinel = external / 'keep.txt'
        sentinel.write_bytes(b'keep')
        junction = self.target / 'resources/payload'
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(junction), str(external)],
                       check=True, capture_output=True)
        self.addCleanup(junction.rmdir)
        self.assert_refused()
        self.assertEqual(sentinel.read_bytes(), b'keep')

    def test_refuses_bounded_expansion(self):
        from updates import install_win

        self.write_zip([(f'{APP}/resources/payload/runtime/data', b'x' * 1024)])
        with patch.object(install_win, 'MAX_UNPACKED_BYTES', 512):
            self.assert_refused()

    def test_commit_refuses_tree_replacement_since_prepare(self):
        from updates.install_win import prepare

        self.write_zip()
        update = prepare(self.archive, self.target, OLD, NEW)
        moved = self.base / 'moved old'
        self.target.rename(moved)
        shutil.copytree(moved, self.target)
        with self.assertRaises(ValueError):
            update.commit()
        update.discard()
        self.assertEqual((self.target / EXE).read_bytes(), b'old exe')
        self.assertEqual((moved / EXE).read_bytes(), b'old exe')

    def test_finish_leaves_backup_with_unrelated_contents(self):
        from updates.install_win import prepare, recover

        self.write_zip()
        update = prepare(self.archive, self.target, OLD, NEW)
        update.commit()
        backup, = self.base.glob('.osrs-update-*/previous')
        unrelated = backup / 'customer-document.txt'
        unrelated.write_bytes(b'do not delete')
        self.assertEqual(update.finish(), backup)
        update.discard()
        self.assertFalse(recover(self.target))
        self.assertEqual((self.target / EXE).read_bytes(), b'new exe')
        self.assertEqual(unrelated.read_bytes(), b'do not delete')
        self.assertEqual((backup / EXE).read_bytes(), b'old exe')

    def test_retries_a_transient_windows_directory_lock(self):
        from updates import install_win

        self.write_zip()
        update = install_win.prepare(self.archive, self.target, OLD, NEW)
        self.addCleanup(update.discard)
        move = install_win._move
        lock_reported = False

        def fail_first_rename(path, destination):
            nonlocal lock_reported
            if path == self.target and not lock_reported:
                lock_reported = True
                error = PermissionError('sharing violation')
                setattr(error, 'winerror', 32)
                raise error
            return move(path, destination)

        with patch.object(install_win, '_move', fail_first_rename):
            update.commit()
        self.assertTrue(lock_reported)
        self.assertEqual((self.target / EXE).read_bytes(), b'new exe')
        update.finish()

    def test_prepares_installer_layout_and_relaunches_replacement_or_restoration(self):
        from updates import install_win

        self.write_zip([(f'{APP}/electron_wer.dll', b'Windows Electron runtime'),
                        (f'{APP}/resources/installer/', b''),
                        (f'{APP}/resources/installer/install_helper.py', b'# launcher'),
                        (f'{APP}/resources/installer/install_win.py', b'# backend')])
        update = install_win.prepare(self.archive, self.target, OLD, NEW)
        self.addCleanup(update.discard)
        with patch.object(install_win, '_launch_exe') as launch:
            with self.assertRaises(RuntimeError):
                update.relaunch()
            update.commit()
            self.addCleanup(update.rollback)
            update.relaunch()
            launch.assert_called_once_with(self.target / EXE, keep_handle=True)
            launch.reset_mock()
            update.rollback()
            update.relaunch()
            launch.assert_called_once_with(self.target / EXE)

    def test_running_unconfirmed_replacement_keeps_recovery_journal(self):
        from updates import install_win

        self.write_zip()
        update = install_win.prepare(self.archive, self.target, OLD, NEW)
        self.addCleanup(update.discard)
        with patch.object(install_win, '_launch_exe') as launch:
            process = launch.return_value
            process.wait_for_exit.return_value = False
            update.commit()
            update.relaunch()
            with self.assertRaisesRegex(RuntimeError, 'still running'):
                update.rollback()
            self.assertEqual((self.target / EXE).read_bytes(), b'new exe')
            self.assertTrue(update._journal.is_file())
            self.assertTrue(update._backup.is_dir())
            process.wait_for_exit.return_value = True
            update.rollback()
            process.close.assert_called_once()
            self.assertEqual((self.target / EXE).read_bytes(), b'old exe')

    def test_wait_validates_pid_and_timeout(self):
        from updates.install_win import wait_for_parent

        for pid, timeout in [(0, 1), (-1, 1), (False, 1), (42, -1), (42, float('inf'))]:
            with self.subTest(pid=pid, timeout=timeout), self.assertRaises(ValueError):
                wait_for_parent(pid, timeout)

    def test_independent_launcher_refuses_unvalidated_app(self):
        from updates import install_win

        with patch.object(install_win, '_launch_exe') as launch:
            install_win.launch_installed(self.target)
            launch.assert_called_once_with(self.target / EXE)
            launch.reset_mock()
            (self.target / MARKER).write_bytes(b'{"id":"unrelated","version":"0.1.4"}')
            with self.assertRaises(ValueError):
                install_win.launch_installed(self.target)
            launch.assert_not_called()
            (self.target / MARKER).write_bytes(marker(OLD))
            (self.target / 'unrelated.txt').write_bytes(b'keep')
            with self.assertRaises(ValueError):
                install_win.launch_installed(self.target)
            launch.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows process HANDLE fixture')
    def test_wait_times_out_without_killing_then_observes_process_exit(self):
        from updates.install_win import wait_for_parent

        with subprocess.Popen([sys.executable, '-I', '-c', 'import sys; sys.stdin.buffer.read(1)'],
                              stdin=subprocess.PIPE) as parent:
            assert parent.stdin is not None
            try:
                with self.assertRaises(TimeoutError):
                    wait_for_parent(parent.pid, .02)
                self.assertIsNone(parent.poll())
            finally:
                parent.stdin.close()
            wait_for_parent(parent.pid, 5)
            self.assertEqual(parent.wait(5), 0)

    @unittest.skipUnless(os.name == 'nt', 'Windows native launch fixture')
    def test_relaunch_propagates_os_error_for_invalid_executable(self):
        from updates.install_win import prepare

        self.write_zip()
        update = prepare(self.archive, self.target, OLD, NEW)
        self.addCleanup(update.discard)
        update.commit()
        self.addCleanup(update.rollback)
        with self.assertRaises(OSError):
            update.relaunch()

    @unittest.skipUnless(os.name == 'nt', 'Windows native launch fixture')
    def test_relaunch_reports_early_exit_of_valid_windows_executable(self):
        from updates.install_win import prepare

        program = Path(os.environ['SystemRoot']) / 'System32' / 'whoami.exe'
        with zipfile.ZipFile(self.archive, 'w', compression=zipfile.ZIP_DEFLATED) as z:
            z.write(program, f'{APP}/{EXE}')
            z.writestr(f'{APP}/{ASAR}', b'new asar')
            z.writestr(f'{APP}/{MARKER}', marker(NEW))
        update = prepare(self.archive, self.target, OLD, NEW)
        self.addCleanup(update.discard)
        update.commit()
        self.addCleanup(update.rollback)
        with self.assertRaisesRegex(OSError, r'exited immediately \(exit code 0\)'):
            update.relaunch()

    @unittest.skipUnless(os.name == 'nt', 'Windows Mark of the Web fixture')
    def test_replacement_retains_mark_of_the_web(self):
        from updates.install_win import prepare

        self.write_zip()
        zone = b'[ZoneTransfer]\r\nZoneId=3\r\n'
        Path(f'{self.archive}:Zone.Identifier').write_bytes(zone)
        update = prepare(self.archive, self.target, OLD, NEW)
        self.addCleanup(update.discard)
        update.commit()
        self.addCleanup(update.rollback)
        self.assertEqual(Path(f'{self.target / EXE}:Zone.Identifier').read_bytes(), zone)
