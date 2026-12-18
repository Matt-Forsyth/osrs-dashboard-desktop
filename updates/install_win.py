"""Install a verified portable Windows update from outside the running app directory."""

from contextlib import contextmanager
import ctypes
from functools import lru_cache
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import time
import unicodedata
from uuid import uuid4
import zipfile


APP = 'OSRS Dashboard'
EXE = f'{APP}.exe'
ASAR = 'resources/app.asar'
MARKER = 'osrs-install.json'
APP_ID = 'com.forsythdevelopment.osrsdashboard'

MAX_ARCHIVE_BYTES = 1024**3
MAX_UNPACKED_BYTES = 4 * 1024**3
MAX_FILE_BYTES = 2 * 1024**3
MAX_ZIP_READ = 8 * 1024**2  # Bounds zipfile's eager read of the central directory.
MAX_MARKER_BYTES = 4096
MAX_JOURNAL_BYTES = 64 * 1024
MAX_ZONE_BYTES = 65536
MAX_ENTRIES = 20_000
MAX_DEPTH = 24
CHUNK_BYTES = 1024**2

_ROOT_FILES = frozenset({
    EXE, MARKER, 'LICENSE', 'LICENSES.chromium.html', 'version',
    'chrome_100_percent.pak', 'chrome_200_percent.pak', 'd3dcompiler_47.dll',
    'dxcompiler.dll', 'dxil.dll', 'electron_wer.dll', 'ffmpeg.dll', 'icudtl.dat', 'libEGL.dll', 'libGLESv2.dll',
    'resources.pak', 'snapshot_blob.bin', 'v8_context_snapshot.bin', 'vk_swiftshader.dll',
    'vk_swiftshader_icd.json', 'vulkan-1.dll',
})
_RESOURCE_DIRS = frozenset({'payload', 'installer', 'node_modules'})
_NATIVE_NODE_PACKAGES = {'@microsoft': 'copilot-sdk-win32-x64', '@koromix': 'koffi-win32-x64'}
_INSTALLER_FILES = frozenset({'install_helper.py', 'install_win.py'})
_PAYLOAD_DIRS = frozenset({'osrs-dashboard', 'osrs-route-map', 'osrs-wiki', 'runtime'})
_RESERVED = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])\Z', re.I)
_VERSION = re.compile(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}\Z')
_REPARSE_POINT = 0x400
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_WORK_NAME = re.compile(r'\.osrs-update-[a-f0-9]{32}\Z')


def _valid_component(name):
    return (bool(name) and len(name.encode('utf-16-le')) <= 510
            and name[-1] not in ' .'
            and not any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)
            and not _RESERVED.fullmatch(name.partition('.')[0].rstrip(' ')))


def _case_key(parts):
    return tuple(unicodedata.normalize('NFC', part.upper()) for part in parts)


def _check_layout(parts, is_dir):
    # The marker owns a portable app directory, not arbitrary files accidentally
    # saved beside the executable or app.asar.
    if not parts:
        return
    root = parts[0]
    if len(parts) == 1:
        allowed = root in {'locales', 'resources'} if is_dir else root in _ROOT_FILES
    elif root == 'locales':
        allowed = len(parts) == 2 and not is_dir and parts[1].endswith('.pak')
    elif root == 'resources':
        if len(parts) == 2:
            allowed = parts[1] in _RESOURCE_DIRS if is_dir else parts[1] == 'app.asar'
        elif parts[1] == 'payload':
            allowed = parts[2] in _PAYLOAD_DIRS if is_dir or len(parts) > 3 else parts[2] == 'NOTICE.txt'
        elif parts[1] == 'node_modules':
            allowed = parts[2] in _NATIVE_NODE_PACKAGES and (
                is_dir if len(parts) == 3 else parts[3] == _NATIVE_NODE_PACKAGES[parts[2]] and (len(parts) > 4 or is_dir))
        else:
            allowed = parts[1] == 'installer' and len(parts) == 3 and not is_dir and parts[2] in _INSTALLER_FILES
    else:
        allowed = False
    if not allowed:
        raise ValueError(f'File or directory outside the portable app layout: {"/".join(parts)}')


@lru_cache(maxsize=1)
def _get_file_attributes():
    from ctypes import wintypes

    get_attributes = ctypes.WinDLL('kernel32', use_last_error=True).GetFileAttributesW
    get_attributes.argtypes = [wintypes.LPCWSTR]
    get_attributes.restype = wintypes.DWORD
    return get_attributes


def _plain_stat(path):
    info = path.lstat()
    attrs = getattr(info, 'st_file_attributes', 0)
    if os.name == 'nt':
        # os.lstat can follow some non-name-surrogate reparse points on Windows.
        attrs = _get_file_attributes()(str(path))
        if attrs == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error(), f'Cannot inspect {path}')
    if attrs & _REPARSE_POINT or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ValueError(f'Link, reparse point, or special file is not allowed: {path}')
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        raise ValueError(f'Hard-linked file is not allowed: {path}')
    return info


def _directory_identity(path):
    info = _plain_stat(path)
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise ValueError(f'Cannot identify a regular directory: {path}')
    return info.st_dev, info.st_ino


def _check_identity(path, expected):
    if _directory_identity(path) != expected:
        raise ValueError(f'Directory changed during the Windows update: {path}')


def _check_ancestors(path):
    for directory in (*reversed(path.parents), path):
        _directory_identity(directory)


def _safe_target(target, *, allow_missing=False):
    if not target.is_absolute() or target == target.parent:
        raise ValueError('Update target must be an absolute, non-root app directory')
    if os.name == 'nt' and not re.fullmatch(r'[A-Za-z]:', target.drive):
        raise ValueError('Portable updates require a drive-letter installation path')
    if any(not _valid_component(part) for part in target.parts[1:]):
        raise ValueError('Update target has an unsafe path component')
    _check_ancestors(target.parent)
    # Expand short Windows names for existing directories, while allowing recovery
    # to use the canonical name recorded before the app directory went missing.
    if not allow_missing or os.path.lexists(target):
        _directory_identity(target)
        target = target.resolve(strict=True)
    else:
        target = target.parent.resolve(strict=True) / target.name
    if os.name == 'nt' and not re.fullmatch(r'[A-Za-z]:', target.drive):
        raise ValueError('Portable updates require a local Windows drive')
    home = Path.home().resolve()
    if target in (home, *(home / name for name in ('Desktop', 'Documents', 'Downloads'))):
        raise ValueError('Update target is a user folder, not a dedicated app directory')
    if os.name == 'nt':
        system = Path(os.environ.get('SystemDrive') or 'C:')
        # Include defaults even when variables are absent in the helper environment.
        roots = [Path(f'{system.drive}\\{name}') for name in
                 ('Windows', 'Program Files', 'Program Files (x86)', 'ProgramData', 'Users')]
        if target == roots.pop():
            raise ValueError('Update target is the Windows user-profile root')
        roots.extend(Path(os.environ[key]) for key in
                     ('SystemRoot', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432', 'ProgramData')
                     if os.environ.get(key))
        if any(root.resolve() in (target, *target.parents) for root in roots):
            raise ValueError('Update target is in a protected Windows system directory')
    if (not target.name or (os.path.lexists(target)
            and _directory_identity(target)[0] != _directory_identity(target.parent)[0])):
        raise ValueError('Update target may not be a filesystem root or mount point')
    return target


def _scan_tree(directory, device):
    entries = {}
    pending = [(directory, ())]
    while pending:
        parent, parts = pending.pop()
        names = set()
        for path in parent.iterdir():
            name = path.name
            key = _case_key((name,))
            if len(entries) >= MAX_ENTRIES * 2 or len(parts) >= MAX_DEPTH or not _valid_component(name) or key in names:
                raise ValueError(f'Unsafe or excessive installed tree entries: {path}')
            names.add(key)
            info = _plain_stat(path)
            if info.st_dev != device:
                raise ValueError(f'Filesystem boundary inside the app directory: {path}')
            is_dir = stat.S_ISDIR(info.st_mode)
            child = (*parts, name)
            _check_layout(child, is_dir)
            entries[child] = _entry_fingerprint(info)
            if is_dir:
                pending.append((path, child))
    return entries


def _entry_fingerprint(info):
    identity = info.st_dev, info.st_ino
    if stat.S_ISDIR(info.st_mode):
        return identity
    return (*identity, info.st_mtime_ns, info.st_size)


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate key in OSRS Dashboard install marker')
    return result


def _check_install(directory, version, identity, *, scan=True):
    _check_identity(directory, identity)
    if scan:
        _scan_tree(directory, identity[0])
    if _directory_identity(directory / 'resources')[0] != identity[0]:
        raise ValueError(f'Filesystem boundary inside the app directory: {directory}')
    for required in (MARKER, EXE, ASAR):
        info = _plain_stat(directory / required)
        if not stat.S_ISREG(info.st_mode) or info.st_dev != identity[0] or not info.st_size:
            raise ValueError(f'Incomplete OSRS Dashboard installation in {directory}')
    with (directory / MARKER).open('rb') as file:
        raw = file.read(MAX_MARKER_BYTES + 1)
    if len(raw) > MAX_MARKER_BYTES:
        raise ValueError(f'OSRS Dashboard install marker is too large: {directory}')
    marker = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_keys)
    if (not isinstance(marker, dict) or marker.keys() != {'id', 'version'} or marker['id'] != APP_ID
            or not isinstance(marker['version'], str) or not _VERSION.fullmatch(marker['version'])
            or (version is not None and marker['version'] != version)):
        raise ValueError(f'Unexpected OSRS Dashboard install marker in {directory}')


class _ZipReader:
    def __init__(self, source):
        self._source = source
        self.seek = source.seek
        self.tell = source.tell
        self.seekable = source.seekable

    def read(self, size=-1):
        if size > MAX_ZIP_READ:
            raise ValueError('Windows update ZIP metadata exceeds the size limit')
        result = self._source.read(MAX_ZIP_READ + 1 if size < 0 else size)
        if len(result) > MAX_ZIP_READ:
            raise ValueError('Windows update ZIP metadata exceeds the size limit')
        return result


def _zip_plan(package):
    members = package.infolist()
    if len(members) > MAX_ENTRIES:
        raise ValueError('Windows update ZIP has too many members')
    nodes = {}  # Case-insensitive path -> (original path, is directory).
    seen = set()
    files = {}
    total = 0
    for info in members:
        name = info.orig_filename  # filename can hide a NUL or translate backslashes on Windows.
        is_dir = name.endswith('/')
        parts = tuple((name[:-1] if is_dir else name).split('/'))
        if (parts[0] != APP or len(parts) > MAX_DEPTH + 1 or len(name) > 1024
                or any(not _valid_component(part) for part in parts) or (len(parts) == 1 and not is_dir)):
            raise ValueError(f'Unsafe Windows update ZIP member: {name!r}')
        mode = stat.S_IFMT(info.external_attr >> 16)
        dos = info.external_attr & 0xFFFF
        if (mode not in (0, stat.S_IFDIR if is_dir else stat.S_IFREG)
                or dos & (_REPARSE_POINT | 0x48) or (dos & 0x10 and not is_dir)
                or info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or (is_dir and info.file_size != 0)):
            raise ValueError(f'Unsupported Windows update ZIP member: {name!r}')
        relative = parts[1:]
        key = _case_key(relative)
        if key in seen:
            raise ValueError(f'Duplicate Windows update ZIP member: {name!r}')
        seen.add(key)
        for depth in range(1, len(relative) + 1):
            node = (relative[:depth], is_dir or depth < len(relative))
            if nodes.setdefault(key[:depth], node) != node:
                raise ValueError(f'Conflicting Windows update ZIP paths: {name!r}')
            if len(nodes) > MAX_ENTRIES * 2:
                raise ValueError('Windows update ZIP has too many paths')
            _check_layout(*node)
        if not is_dir:
            total += info.file_size
            limit = MAX_MARKER_BYTES if relative == (MARKER,) else MAX_FILE_BYTES
            if info.file_size > limit or total > MAX_UNPACKED_BYTES:
                raise ValueError('Windows update ZIP exceeds the size limit')
            files[relative] = info
    for required in ((EXE,), tuple(ASAR.split('/')), (MARKER,)):
        if required not in files or files[required].file_size <= 0:
            raise ValueError('Missing required app files in Windows update ZIP')
    dirs = sorted((parts for parts, is_dir in nodes.values() if is_dir), key=len)
    return dirs, files, total


def _read_zone(path):
    try:
        with Path(f'{path}:Zone.Identifier').open('rb') as stream:
            zone = stream.read(MAX_ZONE_BYTES + 1)
    except FileNotFoundError:
        return b''
    if len(zone) > MAX_ZONE_BYTES:
        raise ValueError(f'Excessive Mark of the Web metadata: {path}')
    return zone


def _zone_rank(zone):
    in_transfer = False
    for line in zone.decode('utf-8-sig', errors='replace').splitlines():
        line = line.strip().lower()
        if line.startswith('['):
            in_transfer = line == '[zonetransfer]'
        if in_transfer and (match := re.fullmatch(r'zoneid[ \t]*=[ \t]*([0-4])', line)):
            return int(match[1])
    return -1 if zone else -2


def _extract(source, directory, zone, owned):
    source.seek(0)
    info = os.fstat(source.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size > MAX_ARCHIVE_BYTES:
        raise ValueError('Windows update ZIP is not a regular file of an acceptable size')
    with zipfile.ZipFile(_ZipReader(source)) as package:
        dirs, files, total = _zip_plan(package)
        if shutil.disk_usage(directory).free < total:
            raise OSError('Not enough disk space to stage the Windows update')
        for parts in dirs:
            path = directory.joinpath(*parts)
            path.mkdir()
            owned[parts] = _directory_identity(path)
        for parts, member in files.items():
            output = directory.joinpath(*parts)
            sink = output.open('xb')
            try:
                with sink, package.open(member) as content:
                    written = 0
                    while chunk := content.read(CHUNK_BYTES):
                        written += len(chunk)
                        if written > member.file_size:
                            raise ValueError('Windows update ZIP expanded beyond its declared size')
                        sink.write(chunk)
                    if written != member.file_size:
                        raise ValueError('Windows update ZIP member was truncated')
                    sink.flush()
                    os.fsync(sink.fileno())
                if zone:
                    # Preserve the selected Mark of the Web on each file.
                    with Path(f'{output}:Zone.Identifier').open('wb') as stream:
                        stream.write(zone)
                        stream.flush()
                        os.fsync(stream.fileno())
            finally:
                owned[parts] = _entry_fingerprint(_plain_stat(output))


@lru_cache(maxsize=1)
def _transaction_api():
    from ctypes import wintypes

    api = _process_api()
    api.MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    api.MoveFileExW.restype = wintypes.BOOL
    api.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    api.CreateMutexW.restype = wintypes.HANDLE
    api.ReleaseMutex.argtypes = [wintypes.HANDLE]
    api.ReleaseMutex.restype = wintypes.BOOL
    return api


def _move(source, destination):
    if os.name == 'nt':
        # MOVEFILE_WRITE_THROUGH; never replace the destination or copy across volumes.
        if not _transaction_api().MoveFileExW(str(source), str(destination), 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        source.rename(destination)
        for directory in {source.parent, destination.parent}:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


def _rename(source, destination, identity):
    # Electron's other processes and scanners may hold a handle briefly after
    # the main process exits. Retry sharing errors without changing permissions.
    for attempt in range(11):
        _check_ancestors(source.parent)
        _check_ancestors(destination.parent)
        _check_identity(source, identity)
        if os.path.lexists(destination):
            raise FileExistsError(f'Update rename destination already exists: {destination}')
        try:
            _move(source, destination)
            return
        except OSError as error:
            if attempt == 10 or getattr(error, 'winerror', None) not in (5, 32, 33):
                raise
            time.sleep(.15)


def _journal_path(target):
    key = sha256(os.path.normcase(str(target)).encode('utf-8')).hexdigest()
    return target.parent / f'.osrs-update-journal-{key}.json'


@contextmanager
def _transaction_lock(target):
    if os.name == 'nt':
        api = _transaction_api()
        handle = api.CreateMutexW(None, False, 'Local\\' + _journal_path(target).stem)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            status = api.WaitForSingleObject(handle, 0)
            if status == _WAIT_TIMEOUT:
                raise BlockingIOError('Another Windows update is in progress')
            if status not in (_WAIT_OBJECT_0, 0x80):  # WAIT_ABANDONED after helper termination.
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield
            finally:
                api.ReleaseMutex(handle)
        finally:
            api.CloseHandle(handle)
    else:
        import fcntl

        fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)


def _journal_data(target, journal):
    info = _plain_stat(journal)
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JOURNAL_BYTES:
        raise ValueError('Invalid Windows update journal file')
    with journal.open('rb') as file:
        raw = file.read(MAX_JOURNAL_BYTES + 1)
    if len(raw) > MAX_JOURNAL_BYTES:
        raise ValueError('Windows update journal is too large')
    record = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_keys)
    if (not isinstance(record, dict)
            or record.keys() != {'target', 'work', 'current', 'version', 'parent', 'stage', 'old', 'new'}
            or not isinstance(record['target'], str)
            or os.path.normcase(record['target']) != os.path.normcase(str(target))
            or not isinstance(record['work'], str) or not _WORK_NAME.fullmatch(record['work'])
            or not all(isinstance(record[k], str) and _VERSION.fullmatch(record[k])
                       for k in ('current', 'version'))
            or _version_key(record['current']) >= _version_key(record['version'])):
        raise ValueError('Invalid Windows update journal record')
    parent = _directory_identity(target.parent)
    for key in ('parent', 'stage', 'old', 'new'):
        identity = record[key]
        if (not isinstance(identity, list) or len(identity) != 2
                or any(type(value) is not int for value in identity)
                or identity[0] != parent[0] or identity[1] <= 0):
            raise ValueError('Invalid Windows update journal identity')
        record[key] = tuple(identity)
    if (record['parent'] != parent
            or info.st_dev != parent[0]
            or len({record[k] for k in ('parent', 'stage', 'old', 'new')}) != 4):
        raise ValueError('Windows update journal identities do not match the installation')
    work = target.parent / record['work']
    _check_identity(work, record['stage'])
    return work, record


def _version_key(version):
    return tuple(map(int, version.split('.')))


def _restore(target, work, record):
    """Validate the complete on-disk state before moving either directory."""
    candidate, backup = work / 'new', work / 'previous'
    installed = _directory_identity(target) if os.path.lexists(target) else None
    old_id, new_id = record['old'], record['new']
    if installed == old_id:
        if os.path.lexists(backup):
            raise ValueError('Unexpected Windows update backup alongside original install')
        _check_install(target, record['current'], old_id, scan=False)
        _check_install(candidate, record['version'], new_id, scan=False)
        return
    _check_install(backup, record['current'], old_id, scan=False)
    if installed is None:
        _check_install(candidate, record['version'], new_id, scan=False)
    elif installed == new_id:
        if os.path.lexists(candidate):
            raise ValueError('Unexpected Windows update candidate alongside installed replacement')
        _check_install(target, record['version'], new_id, scan=False)
        _rename(target, candidate, new_id)
    else:
        raise ValueError('Windows update target is not a recorded installation')
    _rename(backup, target, old_id)


def _move_journal(journal, destination):
    _check_ancestors(journal.parent)
    _check_ancestors(destination.parent)
    if os.path.lexists(destination):
        raise FileExistsError(f'Update journal destination already exists: {destination}')
    _move(journal, destination)


def recover(target: Path) -> bool:
    """Restore an interrupted, unaccepted update from outside the application.

    Return True when a pending journal was resolved, or False when none exists.
    Invalid state or a transient error raises without discarding either tree;
    the launcher can retry. A successful recovery keeps the staged replacement.
    """
    target = _safe_target(target, allow_missing=True)
    journal = _journal_path(target)
    with _transaction_lock(target):
        if not os.path.lexists(journal):
            return False
        if _safe_target(target, allow_missing=True) != target:
            raise ValueError('Windows update target changed during recovery')
        work, record = _journal_data(target, journal)
        retired = work / 'recovered.json'
        if os.path.lexists(retired):
            raise FileExistsError(f'Update journal destination already exists: {retired}')
        _restore(target, work, record)
        _move_journal(journal, retired)
        return True


@lru_cache(maxsize=1)
def _process_api():
    from ctypes import wintypes

    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenProcess.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    api.GetExitCodeProcess.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


def _wait_handle(api, handle, milliseconds):
    status = api.WaitForSingleObject(handle, milliseconds)
    if status == _WAIT_OBJECT_0:
        return True
    if status == _WAIT_TIMEOUT:
        return False
    raise ctypes.WinError(ctypes.get_last_error())


def wait_for_parent(pid, timeout):
    """Return when the parent is gone; raise TimeoutError if it is still running."""
    if type(pid) is not int or not 1 < pid <= 0xFFFFFFFF:
        raise ValueError('Invalid parent PID')
    if not isinstance(timeout, (int, float)) or not 0 <= timeout <= 0xFFFFFFFE / 1000:
        raise ValueError('Invalid parent wait timeout')
    if os.name != 'nt':
        raise OSError('Waiting on a Windows process requires Windows')
    api = _process_api()
    handle = api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only.
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER: no such PID.
            return
        raise ctypes.WinError(error)
    try:
        if not _wait_handle(api, handle, math.ceil(timeout * 1000)):
            raise TimeoutError('Timed out waiting for the running application to exit')
    finally:
        api.CloseHandle(handle)


class _ReplacementProcess:
    def __init__(self, api, handle):
        self.api = api
        self.handle = handle

    def wait_for_exit(self, milliseconds):
        return _wait_handle(self.api, self.handle, milliseconds)

    def close(self):
        if self.handle is not None:
            self.api.CloseHandle(self.handle)
            self.handle = None


def _launch_exe(exe, *, keep_handle=False):
    """Open the explicit executable as Explorer would, without a command shell."""
    if os.name != 'nt':
        raise OSError('Launching the Windows app requires Windows')
    from ctypes import wintypes

    class _ShellExecuteInfo(ctypes.Structure):
        _fields_ = [
            ('cbSize', wintypes.DWORD), ('fMask', wintypes.ULONG), ('hwnd', wintypes.HWND),
            ('lpVerb', wintypes.LPCWSTR), ('lpFile', wintypes.LPCWSTR), ('lpParameters', wintypes.LPCWSTR),
            ('lpDirectory', wintypes.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', wintypes.HINSTANCE),
            ('lpIDList', ctypes.c_void_p), ('lpClass', wintypes.LPCWSTR), ('hkeyClass', wintypes.HKEY),
            ('dwHotKey', wintypes.DWORD), ('hIconOrMonitor', wintypes.HANDLE), ('hProcess', wintypes.HANDLE),
        ]

    execute = ctypes.WinDLL('shell32', use_last_error=True).ShellExecuteExW
    execute.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    execute.restype = wintypes.BOOL
    request = _ShellExecuteInfo()
    request.cbSize = ctypes.sizeof(request)
    # NOCLOSEPROCESS | NOASYNC | FLAG_NO_UI. The last suppresses error boxes,
    # not OS security prompts. Do not opt out of zone or reputation checks.
    request.fMask = 0x40 | 0x100 | 0x400
    request.lpVerb = 'open'
    request.lpFile = str(exe)
    request.lpDirectory = str(exe.parent)
    request.nShow = 1  # SW_SHOWNORMAL
    api = _process_api()
    ole = ctypes.WinDLL('ole32')
    ole.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole.CoInitializeEx.restype = wintypes.LONG
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    result = ole.CoInitializeEx(None, 0x2 | 0x4)  # STA | DISABLE_OLE1DDE
    if result < 0:
        raise OSError(f'Could not initialize the Windows launch API (HRESULT {result:#x})')
    try:
        if not execute(ctypes.byref(request)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        ole.CoUninitialize()
    if not request.hProcess:
        raise OSError('Windows did not return a handle to the relaunched app')
    owned = _ReplacementProcess(api, request.hProcess)
    try:
        if owned.wait_for_exit(1500):
            code = wintypes.DWORD()
            if not api.GetExitCodeProcess(request.hProcess, ctypes.byref(code)):
                raise ctypes.WinError(ctypes.get_last_error())
            raise OSError(f'OSRS Dashboard exited immediately (exit code {code.value})')
        if keep_handle:
            return owned
    except BaseException:
        owned.close()
        raise
    owned.close()


def launch_installed(target: Path) -> None:
    """Validate and launch an installed app from a separate recovery launcher."""
    target = _safe_target(target)
    with _transaction_lock(target):
        if os.path.lexists(_journal_path(target)):
            raise RuntimeError('Recover the pending Windows update before launching')
        if _safe_target(target) != target:
            raise ValueError('Windows app target changed before launch')
        _check_install(target, None, _directory_identity(target))
        _launch_exe(target / EXE)


class PreparedUpdate:
    def __init__(self, target, work, current, version, old_id):
        self.target = target
        self._work = work
        self._new = work / 'new'
        self._backup = work / 'previous'
        self._current = current
        self._version = version
        self._old_id = old_id
        self._parent_id = _directory_identity(target.parent)
        self._work_id = _directory_identity(work)
        self._journal = _journal_path(target)
        self._lock = None
        self._journal_active = False
        self._new_id = None
        self._owned = {}
        self._has_backup = False
        self._swapped = False
        self._replacement_process = None
        self._restored = False
        self._finished = False
        self._closed = False

    def _check_work(self):
        _check_ancestors(self._work.parent)
        _check_identity(self._work.parent, self._parent_id)
        _check_identity(self._work, self._work_id)

    def _lock_transaction(self):
        if self._lock is None:
            lock = _transaction_lock(self.target)
            lock.__enter__()
            self._lock = lock

    def _unlock_transaction(self):
        if self._lock is not None:
            lock, self._lock = self._lock, None
            lock.__exit__(None, None, None)

    def _record(self):
        return dict(target=str(self.target), work=self._work.name, current=self._current,
                    version=self._version, parent=self._parent_id, stage=self._work_id,
                    old=self._old_id, new=self._new_id)

    def _publish_journal(self):
        temp = self._work / 'pending.json'
        with temp.open('xb') as file:
            try:
                file.write(json.dumps(self._record()).encode('utf-8'))
                file.flush()
                os.fsync(file.fileno())
            except BaseException:
                file.close()
                temp.unlink()
                raise
        try:
            _move_journal(temp, self._journal)
        finally:
            temp.unlink(missing_ok=True)
        self._journal_active = True

    def _check_journal(self):
        work, record = _journal_data(self.target, self._journal)
        if work != self._work or record != self._record():
            raise ValueError('Windows update journal belongs to another transaction')
        return record

    def commit(self):
        """Move the old and new trees, restoring the old one if the swap fails."""
        if self._closed or self._journal_active or self._restored:
            raise RuntimeError('Update is not ready to commit')
        self._lock_transaction()
        try:
            self._check_work()
            _check_install(self.target, self._current, self._old_id)
            _check_install(self._new, self._version, self._new_id)
            self._publish_journal()
            _rename(self.target, self._backup, self._old_id)
            self._has_backup = True
            try:
                _rename(self._new, self.target, self._new_id)
            except (OSError, ValueError):
                self.rollback()
                raise
            self._swapped = True
        except BaseException:
            self._unlock_transaction()
            raise

    def rollback(self):
        """Restore the previous release, leaving the staged copy for discard."""
        if self._finished:
            raise RuntimeError('The replacement was already accepted; backup was retained')
        if not self._journal_active or self._restored:
            return
        if self._replacement_process is not None:
            # Wait on the exact ShellExecute handle, not a possibly reused PID.
            # A running app can still hold its files or the single-instance lock.
            if not self._replacement_process.wait_for_exit(5000):
                raise RuntimeError('The replacement is still running; close it before using Repair and Launch')
            self._close_replacement_handle()
        self._lock_transaction()
        try:
            self._check_work()
            _restore(self.target, self._work, self._check_journal())
        except (OSError, ValueError) as error:
            raise RuntimeError(f'Could not restore installation; backup: {self._backup}') from error
        finally:
            self._unlock_transaction()
        self._has_backup = False
        self._swapped = False
        self._restored = True

    def relaunch(self):
        """Start the committed (or restored) app; raise if Windows will not launch it."""
        if self._swapped:
            identity, version = self._new_id, self._version
        elif self._restored:
            identity, version = self._old_id, self._current
        else:
            raise RuntimeError('Only a committed or restored app can be relaunched')
        _check_ancestors(self.target.parent)
        _check_install(self.target, version, identity)
        if self._swapped:
            if self._replacement_process is not None:
                raise RuntimeError('The replacement was already launched')
            self._replacement_process = _launch_exe(self.target / EXE, keep_handle=True)
        else:
            _launch_exe(self.target / EXE)

    def _close_replacement_handle(self):
        if self._replacement_process is not None:
            self._replacement_process.close()
            self._replacement_process = None

    def finish(self) -> Path:
        """Accept the replacement; return the path to the complete retained rollback copy."""
        if self._finished:
            return self._backup
        if not self._swapped or not self._has_backup:
            raise RuntimeError('Update has not been installed')
        self._lock_transaction()
        try:
            self._check_work()
            self._check_journal()
            _check_install(self.target, self._version, self._new_id, scan=False)
            _check_install(self._backup, self._current, self._old_id, scan=False)
            if os.path.lexists(self._new):
                raise ValueError('Unexpected Windows update candidate alongside installed replacement')
            _move_journal(self._journal, self._work / 'retained.json')
            self._finished = self._closed = True
            self._journal_active = False
            self._close_replacement_handle()
            return self._backup
        finally:
            self._unlock_transaction()

    def discard(self):
        """Remove staging data without touching a backup still needed for recovery."""
        self._close_replacement_handle()
        if self._closed or self._has_backup:
            self._unlock_transaction()
            return
        try:
            self._check_work()
            if self._journal_active:
                self._lock_transaction()
                record = self._check_journal()
                if os.path.lexists(self._backup):
                    return
                _restore(self.target, self._work, record)
                retired = self._work / 'recovered.json'
                _move_journal(self._journal, retired)
                self._journal_active = False
                retired.unlink()
            if self._new_id is not None and os.path.lexists(self._new):
                _check_identity(self._new, self._new_id)
                try:
                    if _scan_tree(self._new, self._new_id[0]) != self._owned:
                        return  # Keep staging intact if another process added or changed entries.
                except ValueError:
                    return
                for parts, stamp in sorted(self._owned.items(), key=lambda item: -len(item[0])):
                    parent = parts[:-1]
                    _check_identity(self._new.joinpath(*parent), self._owned[parent] if parent else self._new_id)
                    path = self._new.joinpath(*parts)
                    if _entry_fingerprint(_plain_stat(path)) != stamp:
                        return
                    if len(stamp) == 2:
                        path.rmdir()
                    else:
                        path.unlink()
                self._new.rmdir()
            self._work.rmdir()
            self._closed = True
        finally:
            self._unlock_transaction()


def prepare(archive: Path, target: Path, current: str, version: str, archive_handle=None) -> PreparedUpdate:
    """Stage from an already verified open file, or from a ZIP path for legacy callers.

    The caller owns archive_handle; the path is not consulted when it is supplied.
    """
    if not _VERSION.fullmatch(current) or not _VERSION.fullmatch(version):
        raise ValueError('Expected X.Y.Z Windows update versions')
    if _version_key(version) <= _version_key(current):
        raise ValueError('Update must be newer than the installed release')
    target = _safe_target(target)
    if archive_handle is None and target in archive.resolve().parents:
        raise ValueError('Update ZIP must be outside the app directory')
    old_id = _directory_identity(target)
    _check_install(target, current, old_id)
    work = target.parent / f'.osrs-update-{uuid4().hex}'
    work.mkdir(mode=0o700)
    update = PreparedUpdate(target, work, current, version, old_id)
    try:
        update._new.mkdir()
        update._new_id = _directory_identity(update._new)
        if update._new_id[0] != old_id[0]:
            raise ValueError('Windows update staging must be on the app filesystem')
        old_zone = _read_zone(target / EXE) if os.name == 'nt' else b''
        if archive_handle is None:
            if not stat.S_ISREG(_plain_stat(archive).st_mode):
                raise ValueError('Windows update ZIP must be a regular file')
            archive_zone = _read_zone(archive) if os.name == 'nt' else b''
            with archive.open('rb') as source:
                _extract(source, update._new, max((old_zone, archive_zone), key=_zone_rank), update._owned)
        else:
            # Private verified downloads have no browser ADS. Do not look up the
            # original pathname: apply the Internet zone or the stricter old zone.
            default_zone = b'[ZoneTransfer]\r\nZoneId=3\r\n' if os.name == 'nt' else b''
            _extract(archive_handle, update._new, max((old_zone, default_zone), key=_zone_rank), update._owned)
        _check_install(update._new, version, update._new_id)
        return update
    except BaseException:
        update.discard()
        raise
