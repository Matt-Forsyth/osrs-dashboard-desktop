import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from updates import install_helper as helper
from updates import install_mac
from updates import install_win


class TransactionTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.target=self.root/'target'
        self.target.mkdir()
        self.archive=self.root/'update.zip'
        self.archive.write_bytes(b'validated fixture archive')
        self.status=self.root/'status.json'
        self.args=helper.parser().parse_args(['--archive',str(self.archive),'--target',str(self.target),
            '--current','0.1.5','--version','0.1.6','--sha256',hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            '--size',str(self.archive.stat().st_size),'--status',str(self.status),'--parent','123','--restart'])
        self.backend=Mock()
        self.transaction=self.backend.prepare.return_value

    def test_bad_hash_never_prepares_or_touches_installation(self):
        self.args.sha256='f'*64
        with self.assertRaises(helper.InstallFailure):
            helper.perform(self.args,self.backend)
        self.backend.prepare.assert_not_called()

    def test_prepares_before_ready_wait_and_swaps_only_after_exit(self):
        def wait(*_):
            self.assertIn('ready',self.status.read_text())
            self.transaction.commit.assert_not_called()
        self.backend.wait_for_parent.side_effect=wait
        with patch.object(helper,'await_health',return_value=True):
            helper.perform(self.args,self.backend)
        self.transaction.commit.assert_called_once()
        self.transaction.relaunch.assert_called_once()
        self.transaction.finish.assert_called_once()
        self.transaction.discard.assert_called_once()
        self.assertIn('installed',self.status.read_text())

    def test_finish_failure_does_not_report_installed_or_rollback_running_app(self):
        self.transaction.finish.side_effect=OSError('journal retirement failed')
        with patch.object(helper,'await_health',return_value=True):
            with self.assertRaises(helper.InstallFailure):
                helper.perform(self.args,self.backend)
        self.assertNotIn('installed',self.status.read_text())
        self.transaction.rollback.assert_not_called()

    def test_no_restart_applies_without_opening_the_app(self):
        self.args.restart=False
        helper.perform(self.args,self.backend)
        self.transaction.commit.assert_called_once()
        self.transaction.relaunch.assert_not_called()
        self.transaction.finish.assert_not_called()
        self.assertIn('awaiting-health',self.status.read_text())

    def test_restart_failure_rolls_back(self):
        self.transaction.relaunch.side_effect=[OSError('fixture'),None]
        with self.assertRaises(helper.InstallFailure):
            helper.perform(self.args,self.backend)
        self.transaction.rollback.assert_called_once()
        self.assertEqual(self.transaction.relaunch.call_count,2)
        self.transaction.finish.assert_not_called()

    def test_timeout_does_not_replace_running_installation(self):
        self.backend.wait_for_parent.side_effect=TimeoutError()
        with self.assertRaises(helper.InstallFailure):
            helper.perform(self.args,self.backend)
        self.transaction.commit.assert_not_called()
        self.transaction.discard.assert_called_once()
        self.transaction.relaunch.assert_not_called()

    def windows_archive(self):
        def files(version, contents):
            return {install_win.EXE: contents, install_win.ASAR: contents,
                    install_win.MARKER: json.dumps({'id':install_win.APP_ID,'version':version}).encode()}

        (self.target/'resources').mkdir()
        for name, contents in files(self.args.current,b'previous').items():
            (self.target/name).write_bytes(contents)
        with ZipFile(self.archive,'w') as archive:
            for name, contents in files(self.args.version,b'replacement').items():
                archive.writestr(f'{install_win.APP}/{name}',contents)
        self.args.sha256=hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.args.size=self.archive.stat().st_size

    def check_windows_failure(self, expected, after_exit=lambda:None):
        launched=[]
        def launch(exe):
            launched.append(exe.read_bytes())
        with (patch.object(install_win,'wait_for_parent',side_effect=lambda *_:after_exit()),
              patch.object(install_win,'_launch_exe',side_effect=launch),
              self.assertRaises(helper.InstallFailure)):
            helper.perform(self.args,install_win)
        self.assertEqual(launched,expected)

    def test_windows_commit_failure_before_journal_relaunches_original(self):
        self.windows_archive()
        with patch.object(install_win.PreparedUpdate,'_publish_journal',side_effect=PermissionError):
            self.check_windows_failure([b'previous'])

    def test_windows_commit_failure_after_old_move_recovers_and_relaunches(self):
        self.windows_archive()
        move=install_win._move
        restore_attempts=[]
        def fail_moves(source,destination):
            if source.name=='new' and destination==self.target:
                raise PermissionError('replacement rename denied')
            if source.name=='previous' and destination==self.target:
                restore_attempts.append(source)
                if len(restore_attempts)==1:
                    raise PermissionError('first restore blocked')
            return move(source,destination)
        with patch.object(install_win,'_move',side_effect=fail_moves):
            self.check_windows_failure([b'previous'])
        self.assertEqual((self.target/install_win.EXE).read_bytes(),b'previous')
        self.assertFalse(install_win._journal_path(self.target).exists())

    def test_windows_commit_failure_leaves_unknown_target_and_backup_alone(self):
        self.windows_archive()
        move=install_win._move
        def block_replacement(source,destination):
            if source.name=='new' and destination==self.target:
                destination.mkdir()
                (destination/'unrelated.txt').write_bytes(b'keep')
                raise PermissionError('destination replaced by unrelated directory')
            return move(source,destination)
        with patch.object(install_win,'_move',side_effect=block_replacement):
            self.check_windows_failure([])
        self.assertEqual((self.target/'unrelated.txt').read_bytes(),b'keep')
        work, _=install_win._journal_data(self.target,install_win._journal_path(self.target))
        self.assertEqual((work/'previous'/install_win.EXE).read_bytes(),b'previous')

    def test_windows_commit_failure_never_launches_substituted_install(self):
        self.windows_archive()
        def replace_target():
            original=self.root/'moved-original'
            self.target.rename(original)
            (self.target/'resources').mkdir(parents=True)
            for name in (install_win.MARKER,install_win.ASAR):
                (self.target/name).write_bytes((original/name).read_bytes())
            (self.target/install_win.EXE).write_bytes(b'substitute')
        self.check_windows_failure([],replace_target)
        self.assertEqual((self.target/install_win.EXE).read_bytes(),b'substitute')

    def test_windows_commit_failure_does_not_recover_another_jobs_journal(self):
        self.windows_archive()
        def commit_other_job():
            other=install_win.prepare(self.archive,self.target,self.args.current,self.args.version)
            other.commit()
            other.discard()  # Release the lock, retaining the pending journal and backup.
        self.check_windows_failure([],commit_other_job)
        self.assertEqual((self.target/install_win.EXE).read_bytes(),b'replacement')
        self.assertTrue(install_win._journal_path(self.target).is_file())

    def test_windows_failed_health_handoff_rolls_back_before_launch(self):
        self.windows_archive()
        write=helper.write_status
        def fail_handoff(status,stage,**data):
            if stage=='awaiting-health':
                raise PermissionError('status write denied')
            return write(status,stage,**data)
        with patch.object(helper,'write_status',side_effect=fail_handoff):
            self.check_windows_failure([b'previous'])
        self.assertEqual((self.target/install_win.EXE).read_bytes(),b'previous')

    def test_windows_finish_error_reports_failed_with_recovery_journal_retained(self):
        self.windows_archive()
        move=install_win._move_journal
        def fail_retirement(source,destination):
            if destination.name=='retained.json':
                raise PermissionError('journal retirement denied')
            return move(source,destination)
        with (patch.dict(sys.modules,{'install_win':install_win}),
              patch.object(sys,'platform','win32'), patch.object(sys,'path',[*sys.path]),
              patch.object(sys,'argv',['install_helper.py']),
              patch.object(helper,'parser') as parser,
              patch.object(helper,'await_health',return_value=True),
              patch.object(install_win,'wait_for_parent'), patch.object(install_win,'_launch_exe') as launch,
              patch.object(install_win,'_move_journal',side_effect=fail_retirement)):
            parser.return_value.parse_args.return_value=self.args
            self.assertEqual(helper.main(),1)
        launch.assert_called_once_with(self.target/install_win.EXE, keep_handle=True)
        launch.return_value.close.assert_called_once()
        self.assertEqual(json.loads(self.status.read_text())['stage'],'failed')
        self.assertEqual((self.target/install_win.EXE).read_bytes(),b'replacement')
        work, _=install_win._journal_data(self.target,install_win._journal_path(self.target))
        self.assertEqual((work/'previous'/install_win.EXE).read_bytes(),b'previous')

    def test_macos_precommit_failure_reopens_original_only_after_validation(self):
        stage=self.root/'stage'
        candidate=stage/'candidate.app'
        candidate.mkdir(parents=True)
        original,parent=install_mac._identity(self.target),install_mac._identity(self.root)
        transaction=install_mac._Transaction(self.target,stage,candidate,self.args.current,self.args.version,original,parent)
        with (patch.object(install_mac,'prepare',return_value=transaction),
              patch.object(install_mac,'wait_for_parent'),
              patch.object(install_mac,'_check_target',return_value=(original,parent)),
              patch.object(transaction,'commit',side_effect=OSError),
              patch.object(install_mac,'_verify') as verify,
              patch.object(install_mac,'_run') as run,
              self.assertRaises(helper.InstallFailure)):
            helper.perform(self.args,install_mac)
        verify.assert_called_once_with(self.target,self.args.current)
        run.assert_called_once_with('/usr/bin/open','-n','-g',self.target)

    def test_extracts_the_verified_snapshot_not_any_replacement_on_disk(self):
        original = self.archive.read_bytes()
        def prepare(*_,archive_handle):
            self.archive.write_bytes(b'different bytes at the original path')
            self.assertEqual(archive_handle.read(),original)
            return self.transaction
        self.backend.prepare.side_effect=prepare
        self.args.restart=False
        helper.perform(self.args,self.backend)

    def test_restart_without_a_healthy_signal_preserves_previous_app(self):
        with patch.object(helper,'await_health',return_value=False):
            with self.assertRaises(helper.InstallFailure):
                helper.perform(self.args,self.backend)
        self.transaction.rollback.assert_called_once()
        self.transaction.finish.assert_not_called()
