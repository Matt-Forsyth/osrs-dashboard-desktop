"""Install a manifest-verified macOS ZIP without modifying a running bundle.

The caller authenticates the archive and waits for the app to exit before commit.
Only the real, user-owned installation directly under /Applications or the user's
Applications folder is eligible. No elevation or Gatekeeper overrides are used.
"""

from collections import deque
from contextlib import nullcontext
import ctypes
import errno
import json
import math
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile

APP_ID = 'com.forsythdevelopment.osrsdashboard'
APP_NAME = 'OSRS Dashboard.app'
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}')
RENAME_SWAP = 0x00000002  # <stdio.h> on Darwin
QUARANTINE = b'com.apple.quarantine'
MAX_EXPANDED_BYTES = 4 * 1024 ** 3
MAX_ENTRIES = 50_000


class InstallError(RuntimeError):
    """The app cannot be safely updated."""


def _version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise InstallError('Expected a stable MAJOR.MINOR.PATCH version')
    return tuple(map(int, value.split('.')))


def _identity(path):
    info = path.lstat()
    return info.st_dev, info.st_ino


def _check_target(target):
    if (not target.is_absolute() or target.suffix != '.app'
            or target.parent not in (Path('/Applications'), Path.home().resolve() / 'Applications')
            or target.resolve(strict=True) != target):
        raise InstallError('Not an installed application in an allowed Applications folder')
    bundle, parent = target.lstat(), target.parent.lstat()
    uid = os.geteuid()
    if (not stat.S_ISDIR(bundle.st_mode) or bundle.st_uid != uid
            or not stat.S_ISDIR(parent.st_mode) or parent.st_uid not in (0, uid)
            or bundle.st_mode & stat.S_IWOTH or parent.st_mode & stat.S_IWOTH
            or bundle.st_dev != parent.st_dev or not os.access(target.parent, os.W_OK | os.X_OK)):
        raise InstallError('Installed application is not owned by this user on a writable Applications volume')
    return (bundle.st_dev, bundle.st_ino), (parent.st_dev, parent.st_ino)


def _metadata(app, relative):
    path = app / relative
    if path.resolve(strict=True) != path:
        raise InstallError(f'Linked application metadata: {relative}')
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024:
        raise InstallError(f'Invalid application metadata: {relative}')
    return path.read_bytes()


def _check_metadata(app, version):
    try:
        plist = plistlib.loads(_metadata(app, 'Contents/Info.plist'))
        marker = json.loads(_metadata(app, 'Contents/Resources/osrs-install.json'))
    except (OSError, ValueError, plistlib.InvalidFileException) as exc:
        raise InstallError(f'Missing or invalid application metadata in {app}') from exc
    if (not isinstance(plist, dict) or plist.get('CFBundleIdentifier') != APP_ID
            or plist.get('CFBundleShortVersionString') != version
            or plist.get('CFBundleVersion') != version
            or marker != {'id': APP_ID, 'version': version}):
        raise InstallError(f'Application bundle ID, version, or install marker mismatch in {app}')


def _run(*args):
    try:
        subprocess.run(args, check=True, capture_output=True, timeout=120)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode(errors='replace').strip()
        raise InstallError(f'{Path(args[0]).name} failed: {detail}') from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallError(f'Could not run {Path(args[0]).name}: {exc}') from exc


def _verify(app, version):
    _check_metadata(app, version)
    _run('/usr/bin/codesign', '--verify', '--deep', '--strict', app)


def _path_parts(name):
    pieces = tuple(name.removesuffix('/').split('/'))
    if (len(os.fsencode(name)) > 1024 or any(part in ('', '.', '..') for part in pieces)
            or '\x00' in name or '\\' in name):
        raise InstallError(f'Unsafe archive name: {name!r}')
    return pieces


def _zip_members(source):
    entries = source.infolist()
    if len(entries) > MAX_ENTRIES or sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES:
        raise InstallError('Application ZIP exceeds extraction limits')
    known = {}
    for entry in entries:
        parts = _path_parts(entry.orig_filename)
        mode = entry.external_attr >> 16
        kind = stat.S_IFMT(mode) or (stat.S_IFDIR if entry.is_dir() else stat.S_IFREG)
        if (kind not in (stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK)
                or (entry.is_dir() and kind != stat.S_IFDIR)
                or (kind == stat.S_IFDIR and entry.file_size)
                or entry.flag_bits & 1):
            raise InstallError(f'Unsupported archive entry: {entry.filename!r}')
        if parts[0] not in (APP_NAME, '__MACOSX') or (len(parts) == 1 and kind != stat.S_IFDIR):
            raise InstallError('ZIP must contain only the expected application bundle')
        if parts[0] == '__MACOSX' and kind == stat.S_IFLNK:
            raise InstallError('Unexpected symlink in ZIP metadata')
        for depth in range(1, len(parts) + 1):
            prefix = parts[:depth]
            key = tuple(unicodedata.normalize('NFD', part.casefold()) for part in prefix)
            node_kind = kind if prefix == parts else stat.S_IFDIR
            explicit = prefix == parts
            if key in known:
                name, old_kind, listed = known[key]
                if (name != prefix or old_kind != node_kind or (listed and explicit)):
                    raise InstallError(f'Conflicting archive path: {entry.filename!r}')
                explicit |= listed
            known[key] = (prefix, node_kind, explicit)
        if parts[0] == APP_NAME:
            yield parts, kind, mode, entry


def _extract(archive_file, stage):
    # Interpret names, file types and permissions ourselves. Never restore
    # AppleDouble metadata, ACLs, ownership, or privileged mode bits from ZIP.
    links = []
    with zipfile.ZipFile(archive_file) as source:
        for parts, kind, mode, entry in list(_zip_members(source)):
            path = stage.joinpath(*parts)
            if kind == stat.S_IFDIR:
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            if kind == stat.S_IFLNK:
                if not 0 < entry.file_size <= 4096:
                    raise InstallError(f'Invalid symlink length: {entry.filename!r}')
                links.append((path, os.fsdecode(source.read(entry))))
            else:
                with source.open(entry) as src, path.open('xb') as dst:
                    shutil.copyfileobj(src, dst)
                path.chmod(0o644 | (mode & 0o111))
    app = stage / APP_NAME
    for path, link in links:
        if not link or link.startswith('/') or '\\' in link or '\x00' in link:
            raise InstallError(f'Unsafe application symlink: {path}')
        path.symlink_to(link)
    for path, _ in links:
        _check_link(app, path)
    return app


def _check_link(app, path):
    # Resolve each component, not just the final realpath: a link must never
    # traverse above the bundle, even if a later component would re-enter it.
    pending = deque(path.relative_to(app).parts)
    parent = app
    followed = 0
    while pending:
        component = pending.popleft()
        if component in ('', '.'):
            continue
        if component == '..':
            if parent == app:
                raise InstallError(f'Symlink escapes application bundle: {path}')
            parent = parent.parent
            continue
        node = parent / component
        try:
            mode = node.lstat().st_mode
        except OSError as exc:
            raise InstallError(f'Invalid application symlink: {path}') from exc
        if stat.S_ISLNK(mode):
            followed += 1
            if followed > 32:
                raise InstallError(f'Application symlink chain is too deep: {path}')
            pending.extendleft(reversed(os.readlink(node).split('/')))
        elif pending and not stat.S_ISDIR(mode):
            raise InstallError(f'Invalid application symlink: {path}')
        else:
            parent = node


def _swap(left, right):
    # On a filesystem without RENAME_SWAP, fail with both bundles untouched.
    rename = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(os.fsencode(left), os.fsencode(right), RENAME_SWAP) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(left), None, str(right))


def _apply_quarantine(archive_fd, app):
    # Read the already-open archive, not a second lookup of its pathname.
    lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    get = lib.fgetxattr
    get.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                    ctypes.c_uint32, ctypes.c_int]
    get.restype = ctypes.c_ssize_t
    buffer = ctypes.create_string_buffer(4096)
    size = get(archive_fd, QUARANTINE, buffer, len(buffer), 0, 0)
    if size < 0:
        code = ctypes.get_errno()
        if code != errno.ENOATTR:
            raise OSError(code, os.strerror(code))
        # A private updater download may not be marked by the browser or OS.
        value = f'0081;{int(time.time()):x};OSRS Dashboard;'.encode('ascii')
        buffer = ctypes.create_string_buffer(value)
        size = len(value)
    set_attribute = lib.setxattr
    set_attribute.argtypes = [ctypes.c_char_p, *get.argtypes[1:]]
    set_attribute.restype = ctypes.c_int
    if set_attribute(os.fsencode(app), QUARANTINE, buffer, size, 0, 1) != 0:  # XATTR_NOFOLLOW
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


class _Transaction:
    def __init__(self, target, stage, candidate, current, version, original, parent):
        self._target = target
        self._stage = stage
        self._slot = candidate
        self._current = current
        self._version = version
        self._original = original
        self._parent = parent
        self._candidate = _identity(candidate)
        self._lock = None
        self._state = 'prepared'

    def _unlock(self):
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    def commit(self):
        import fcntl

        if self._state != 'prepared':
            raise InstallError('Update is not prepared')
        self._lock = os.open(self._target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_stat = os.fstat(self._lock)
            if ((lock_stat.st_dev, lock_stat.st_ino) != self._parent
                    or _check_target(self._target) != (self._original, self._parent)
                    or _identity(self._slot) != self._candidate):
                raise InstallError('Application changed while preparing the update')
            _check_metadata(self._target, self._current)
            _swap(self._target, self._slot)
        except BaseException:
            self._unlock()
            raise
        self._state = 'committed'
        try:
            _verify(self._target, self._version)
        except BaseException:
            self.rollback()
            raise

    def _check_committed_paths(self):
        message = f'Application paths changed; backup retained at {self._slot}'
        try:
            if (_identity(self._target) != self._candidate or _identity(self._slot) != self._original
                    or _identity(self._target.parent) != self._parent):
                raise InstallError(message)
        except OSError as exc:
            raise InstallError(message) from exc

    def rollback(self):
        if self._state == 'committed':
            self._check_committed_paths()
            try:
                _swap(self._target, self._slot)
            except OSError as exc:
                raise InstallError(f'Could not restore the application; backup retained at {self._slot}') from exc
            self._state = 'rolled-back'
            self._unlock()

    def relaunch(self):
        if self._state in ('committed', 'finished'):
            identity, version = self._candidate, self._version
        elif self._state == 'rolled-back':
            identity, version = self._original, self._current
        else:
            raise InstallError('Only a committed or restored application can be relaunched')
        if _check_target(self._target) != (identity, self._parent):
            raise InstallError('Installed application changed before relaunch')
        _verify(self._target, version)
        _run('/usr/bin/open', '-n', '-g', self._target)

    def finish(self):
        if self._state != 'committed':
            raise InstallError('No committed update to finish')
        self._check_committed_paths()
        # Cleanup is irreversible: after any deletion, rollback is no longer safe.
        self._state = 'finished'
        try:
            shutil.rmtree(self._stage)
        finally:
            self._unlock()

    def discard(self):
        if self._state in ('prepared', 'rolled-back'):
            shutil.rmtree(self._stage)
            self._state = 'discarded'


def prepare(archive: Path, target: Path, current: str, version: str, *, archive_handle=None):
    """Stage and verify a release; the installed bundle remains untouched.

    If supplied, archive_handle is the caller-owned, rewound private file whose
    contents the caller already verified. In that case archive is not used.
    """
    if sys.platform != 'darwin':
        raise InstallError('macOS installation requires macOS')
    if _version(version) <= _version(current):
        raise InstallError('Update must be newer than the installed release')
    original, parent = _check_target(target)
    _check_metadata(target, current)
    stage = Path(tempfile.mkdtemp(prefix='.osrs-update-', dir=target.parent))
    try:
        if archive_handle is None:
            fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            source = os.fdopen(fd, 'rb')
        else:
            source = nullcontext(archive_handle)
        with source as archived:
            fd = archived.fileno()
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise InstallError('Update archive must be a regular file')
            candidate = _extract(archived, stage)
            _apply_quarantine(fd, candidate)
        _verify(candidate, version)
        return _Transaction(target, stage, candidate, current, version, original, parent)
    except BaseException:
        shutil.rmtree(stage)
        raise


def wait_for_parent(pid, timeout):
    """Wait at most timeout seconds for the parent to exit; never signal it."""
    if type(pid) is not int or not 1 < pid <= 2**31 - 1:
        raise ValueError('Invalid parent PID')
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError('Invalid parent wait timeout')
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.kill(pid, 0)  # Existence/permission check only; no signal delivered.
        except ProcessLookupError:
            return
        except PermissionError:
            pass
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError('Timed out waiting for the running application to exit')
        time.sleep(min(0.1, left))
