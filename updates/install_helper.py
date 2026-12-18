"""Apply an already authenticated release archive after the desktop app exits."""
from argparse import ArgumentParser
from hashlib import sha256
from hmac import compare_digest
import json
from os.path import lexists
from pathlib import Path
import re
from secrets import token_urlsafe
import stat
import sys
from tempfile import NamedTemporaryFile, TemporaryFile
from time import monotonic, sleep


class InstallFailure(Exception):
    """Fixed local-facing error, with no user paths or archive data."""


def parser():
    cli = ArgumentParser(description=__doc__)
    for flag in ('archive','target','status'):
        cli.add_argument('--'+flag,type=Path,required=True)
    for flag in ('current','version','sha256'):
        cli.add_argument('--'+flag,required=True)
    for flag in ('size','parent'):
        cli.add_argument('--'+flag,type=int,required=True)
    cli.add_argument('--restart',action='store_true')
    return cli


def version(text):
    if not re.fullmatch(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}',text):
        raise InstallFailure('Invalid update version.')
    return tuple(map(int,text.split('.')))


def verify_archive(args, snapshot):
    if (version(args.version)<=version(args.current) or not re.fullmatch('[a-f0-9]{64}',args.sha256)
            or not 1<=args.size<=1024**3 or args.parent<1 or args.archive.suffix.lower()!='.zip'
            or not all(p.is_absolute() for p in (args.archive,args.target,args.status))
            or args.status.parent != args.archive.parent or not stat.S_ISREG(args.archive.lstat().st_mode)):
        raise InstallFailure('Invalid desktop update input.')
    digest = sha256()
    size = 0
    with args.archive.open('rb') as binary:
        while chunk := binary.read(1024*1024):
            size += len(chunk)
            if size > args.size:
                raise InstallFailure('The staged update no longer matches the signed release.')
            digest.update(chunk)
            snapshot.write(chunk)
    if size != args.size or not compare_digest(digest.hexdigest(),args.sha256):
        raise InstallFailure('The staged update no longer matches the signed release.')
    snapshot.seek(0)


def write_status(path, step, message='', **metadata):
    with NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump({'stage':step,'message':message,**metadata},handle)
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def await_health(path, nonce, timeout=30):
    stop=monotonic()+timeout
    while monotonic()<stop:
        try:
            with path.open('rb') as handle:
                reply=json.loads(handle.read(1024))
            if isinstance(reply,dict) and isinstance(reply.get('nonce'),str) and compare_digest(reply['nonce'],nonce):
                return True
        except (OSError,ValueError,RecursionError):
            pass
        sleep(0.25)
    return False


def restore_previous(transaction, backend):
    """Restore only this transaction, then start the validated original if possible."""
    try:
        transaction.rollback()
        if type(transaction) is getattr(backend,'PreparedUpdate',None):
            # Windows rollback may be a no-op if commit failed before publishing
            # the journal. Never run generic recovery on a different job's journal,
            # or launch based on the install marker alone.
            with backend._transaction_lock(transaction.target):
                backend._check_ancestors(transaction.target.parent)
                backend._check_identity(transaction.target.parent,transaction._parent_id)
                if lexists(transaction._journal):
                    transaction._check_journal()
                backend._check_install(transaction.target,transaction._current,transaction._old_id)
                backend._launch_exe(transaction.target/backend.EXE)
        elif type(transaction) is getattr(backend,'_Transaction',None) and transaction._state=='prepared':
            # macOS never swaps on a pre-commit failure. Validate both the bundle
            # identity and its signature before opening the original at that path.
            target=transaction._target
            if backend._check_target(target)!=(transaction._original,transaction._parent):
                return False
            backend._verify(target,transaction._current)
            backend._run('/usr/bin/open','-n','-g',target)
        else:
            transaction.relaunch()
        return True
    except Exception:
        return False  # Leave a protected backup and any unknown paths untouched.


def perform(args, backend):
    transaction = None
    try:
        with TemporaryFile(mode='w+b',dir=args.status.parent) as verified_snapshot:
            verify_archive(args,verified_snapshot)
            transaction = backend.prepare(args.archive,args.target,args.current,args.version,archive_handle=verified_snapshot)
        write_status(args.status,'ready')
        backend.wait_for_parent(args.parent,120)
        try:
            transaction.commit()
            nonce=token_urlsafe(24)
            write_status(args.status,'awaiting-health',version=args.version,target=str(args.target),nonce=nonce,restart=args.restart)
        except Exception:
            if restore_previous(transaction,backend):
                raise InstallFailure('The update could not be installed. The previous version was reopened.') from None
            raise InstallFailure('The update could not be installed or the previous version reopened.') from None
        if args.restart:
            try:
                transaction.relaunch()
                if not await_health(args.status.with_name('healthy.json'),nonce):
                    raise InstallFailure('The new app did not report a healthy startup.')
            except Exception:
                if restore_previous(transaction,backend):
                    raise InstallFailure('The updated app did not start successfully. The previous version was reopened.') from None
                if type(transaction) is getattr(backend,'PreparedUpdate',None):
                    raise InstallFailure('The update could not be confirmed. Close OSRS Dashboard, then use Repair and Launch from the Start Menu.') from None
                raise InstallFailure('The updated app did not start successfully and the previous version could not be reopened.') from None
            try:
                transaction.finish()
            except Exception:
                # The replacement is running. Leave both copies alone, but don't
                # advertise success until the recovery journal has been retired.
                raise InstallFailure('The update launched but could not be finalized.') from None
            write_status(args.status,'installed')

    except InstallFailure:
        raise
    except Exception:
        raise InstallFailure('The update could not be installed. The app can check again after relaunch.') from None
    finally:
        if transaction is not None:
            try:
                transaction.discard()
            except Exception:
                pass


def main():
    # Isolated Python omits the script directory; only add our private helper folder.
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    if len(sys.argv)==3 and sys.argv[1]=='--recover-start' and sys.platform=='win32':
        try:
            import install_win
            target=Path(sys.argv[2])
            install_win.recover(target)
            install_win.launch_installed(target)
            return 0
        except Exception:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,'Could not recover or launch OSRS Dashboard. Your previous app files were not discarded.',
                                             'OSRS Dashboard repair',0x10)
            return 1
    args = parser().parse_args()
    try:
        if sys.platform == 'win32':
            import install_win as backend
        elif sys.platform == 'darwin':
            import install_mac as backend
        else:
            raise InstallFailure('Unsupported update platform.')
        perform(args,backend)
        return 0
    except Exception as error:
        try:
            write_status(args.status,'failed',str(error) if isinstance(error,InstallFailure) else 'The installer could not start.')
        except OSError:
            pass
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
