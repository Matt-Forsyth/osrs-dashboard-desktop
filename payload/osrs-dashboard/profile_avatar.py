"""Validate and atomically store a device-local 192px profile PNG."""
from base64 import b64decode
from binascii import Error as Base64Error
from pathlib import Path
from struct import pack, unpack
from tempfile import NamedTemporaryFile
from zlib import crc32, decompressobj, error as ZlibError

PNG = b'\x89PNG\r\n\x1a\n'
SIZE = 192
MAX_PNG = 160 * 1024


def revision(path):
    try:
        return str(path.stat().st_mtime_ns)
    except OSError:
        return None


def sanitize(value):
    if not isinstance(value, str) or len(value) > (MAX_PNG+2)//3*4:
        raise ValueError('Invalid profile picture size')
    try:
        raw = b64decode(value, validate=True)
    except (ValueError, Base64Error) as err:
        raise ValueError('Invalid picture encoding') from err
    if not raw.startswith(PNG) or len(raw)>MAX_PNG:
        raise ValueError('Expected a bounded PNG')
    output = bytearray(PNG)
    offset = len(PNG)
    channels = 0
    data = []
    ended = False
    while offset+12 <= len(raw):
        start = offset
        length, kind = unpack('>I4s', raw[offset:offset+8])
        offset += length + 12
        if offset > len(raw):
            raise ValueError('Truncated PNG chunk')
        payload = raw[start+8:offset-4]
        if pack('>I', crc32(kind+payload)) != raw[offset-4:offset]:
            raise ValueError('Broken PNG checksum')
        if start == len(PNG):
            if kind != b'IHDR' or len(payload) != 13:
                raise ValueError('Missing PNG header')
            width,height,depth,color,compress,filtering,interlace = unpack('>IIBBBBB', payload)
            if (width,height,depth,compress,filtering,interlace) != (SIZE,SIZE,8,0,0,0) or color not in (2,6):
                raise ValueError('Expected a 192px RGB or RGBA PNG')
            channels = 4 if color == 6 else 3
        elif kind == b'IDAT':
            data.append(payload)
        elif kind == b'IEND' and not length:
            ended = offset == len(raw)
            output.extend(raw[start:offset])
            break
        elif not (kind[0] & 32):
            raise ValueError('Unexpected critical PNG chunk')
        else:
            continue  # Discard metadata and other ancillary chunks.
        output.extend(raw[start:offset])
    if not ended or not data:
        raise ValueError('Incomplete PNG')
    scanline = SIZE * channels + 1
    expected = SIZE * scanline
    try:
        inflater = decompressobj()
        pixels = inflater.decompress(b''.join(data), expected+1)
    except ZlibError as err:
        raise ValueError('Invalid PNG pixels') from err
    if len(pixels) != expected or not inflater.eof or inflater.unused_data or any(n>4 for n in pixels[::scanline]):
        raise ValueError('Invalid PNG scanlines')
    return bytes(output)


def save(path, data):
    with NamedTemporaryFile(mode='wb', dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    return revision(path)
