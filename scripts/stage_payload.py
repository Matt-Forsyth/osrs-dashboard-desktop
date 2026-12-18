"""Prepare a platform-specific payload for the native desktop packager."""
from argparse import ArgumentParser
from hashlib import file_digest
from pathlib import Path
from shutil import copy2, copytree, ignore_patterns
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[1]
WINDOWS_PYTHON_HASH = '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'
# Enable in release source only after the fixed HTTPS endpoint is deployed and verified.
PRESENCE_API_DEPLOYED = True
PRESENCE_MARKER = 'presence-api-deployed'


def stage(target, runtime, wiki, output):
    if not wiki.is_file():
        raise ValueError('Provide the public OSRS Wiki SQLite mirror.')
    with wiki.open('rb') as binary:
        if binary.read(16) != b'SQLite format 3\x00':
            raise ValueError('The Wiki input is not a SQLite database.')
    if target == 'win32':
        with runtime.open('rb') as file:
            if file_digest(file, 'sha256').hexdigest() != WINDOWS_PYTHON_HASH:
                raise ValueError('Use the pinned official Python 3.14.11 Windows x64 embeddable distribution.')
    elif not (runtime / 'bin/python3').is_file():
        raise ValueError('Pass a relocatable macOS Python runtime root with bin/python3.')
    output.mkdir(parents=True, exist_ok=False)
    for name in ('osrs-dashboard', 'osrs-route-map'):
        copytree(PROJECT/'payload'/name, output/name,
                 ignore=ignore_patterns('__pycache__', '*.pyc', '.DS_Store', PRESENCE_MARKER))
    if PRESENCE_API_DEPLOYED is True:
        (output/'osrs-dashboard'/PRESENCE_MARKER).write_bytes(b'1\n')
    (output/'osrs-wiki').mkdir()
    copy2(wiki, output/'osrs-wiki/wiki.db')
    if (credits := PROJECT / 'NOTICE.txt').is_file():
        copy2(credits, output/'NOTICE.txt')
    if target == 'win32':
        with ZipFile(runtime) as archive:
            archive.extractall(output/'runtime')
        (output/'runtime/python314._pth').write_bytes(b'python314.zip\r\n.\r\n../osrs-dashboard\r\n')
    else:
        copytree(runtime, output/'runtime', symlinks=True, ignore=ignore_patterns('site-packages', 'idlelib', 'tkinter', 'test', '__pycache__'))
    return output


if __name__ == '__main__':
    cli = ArgumentParser(description=__doc__)
    cli.add_argument('--target', required=True, choices=('win32', 'darwin'))
    cli.add_argument('--runtime', required=True, type=Path)
    cli.add_argument('--wiki', required=True, type=Path)
    cli.add_argument('--output', required=True, type=Path)
    args = cli.parse_args()
    print(stage(args.target, args.runtime.resolve(), args.wiki.resolve(), args.output.resolve()))
