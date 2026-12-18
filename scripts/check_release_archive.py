"""Reject private desktop builds before signing a public release manifest."""
from argparse import ArgumentParser
import json
from pathlib import Path
import struct
from zipfile import BadZipFile, ZipFile


MEMBER = {
    'darwin': 'OSRS Dashboard.app/Contents/Resources/app.asar',
    'win32': 'OSRS Dashboard/resources/app.asar',
}
MAX_HEADER = 16 * 1024 * 1024


def check_public_archive(path, platform):
    try:
        with ZipFile(path) as archive:
            entries = [file for file in archive.infolist() if file.filename == MEMBER[platform]]
            if len(entries) != 1 or entries[0].is_dir():
                raise ValueError('Expected exactly one packaged app.asar')
            with archive.open(entries[0]) as asar:
                # ASAR uses two Chromium Pickle headers; size fields include padding.
                first, header, payload, length = struct.unpack('<IIII', asar.read(16))
                if (first != 4 or header != payload + 4 or not 1 <= length <= MAX_HEADER
                        or payload != ((length + 7) & ~3) or 8 + header > entries[0].file_size):
                    raise ValueError('Invalid ASAR header')
                raw = asar.read(length)
                if len(raw) != length:
                    raise ValueError('Incomplete ASAR header')
                files = json.loads(raw)['files']['native']['files']
                if not isinstance(files,dict) or 'main.cjs' not in files:
                    raise ValueError('Missing native entrypoint in ASAR')
                if 'internal-agent-trial' in files:
                    raise ValueError('An internal test archive cannot be signed for public release')
    except (BadZipFile,struct.error,UnicodeError,TypeError,KeyError,RecursionError) as error:
        raise ValueError('Invalid public desktop archive') from error


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('platform', choices=MEMBER)
    args = parser.parse_args()
    try:
        check_public_archive(args.archive,args.platform)
    except (OSError,ValueError) as error:
        parser.exit(1,f'{error}\n')


if __name__ == '__main__':
    main()
