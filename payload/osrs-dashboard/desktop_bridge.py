"""Serve the dashboard inside the desktop process boundary, over standard I/O only."""
from argparse import ArgumentParser
from base64 import b64encode
from email.message import Message
from io import BytesIO
import json
from os import environ
from pathlib import Path
import sys
from threading import Event, Thread
from urllib.parse import urlsplit

import history_prices
import local_wiki
import profile_avatar
from profile_feed import Profile, write_json
import server as dashboard


ROOT = Path(__file__).resolve().parents[1]
MAX_BODY = 1024 * 1024
MAX_FRAME = 8 * MAX_BODY


class PipeRequest(dashboard.H):
    """Adapt the existing registered dashboard handlers without a TCP socket."""

    def __init__(self, path, method, body, profile):
        self.path, self.command = path, method
        self.profile = profile
        self.headers = Message()
        self.headers['Content-Type'] = 'application/json'
        self.headers['Content-Length'] = str(len(body))
        self.output = BytesIO()
        self.rfile, self.wfile = BytesIO(body), self.output
        self.status = 500
        self.output_headers = {'referrer-policy': 'no-referrer', 'x-content-type-options': 'nosniff'}

    def send_response(self, code, message=None):
        self.status = code

    def send_header(self, keyword, value):
        self.output_headers[keyword.lower()] = value

    def end_headers(self):
        pass

    def goal_origin_ok(self):
        # Only the trusted main process can send frames on this dedicated pipe.
        return True

    def do_GET(self):
        if self.path.partition('?')[0] == '/api/avatar':
            if self.profile.name:
                try:
                    with (self.profile.pin.parent/'avatar.png').open('rb') as image:
                        payload = image.read(profile_avatar.MAX_PNG+1)
                    if len(payload) <= profile_avatar.MAX_PNG and payload.startswith(profile_avatar.PNG):
                        return self.send(200, payload, 'image/png')
                except OSError:
                    pass
            return self.send(404, '{"error":"No profile picture."}')
        if self.path.partition('?')[0] == '/map':
            self.path = '/map/' + self.path[4:]
        super().do_GET()

    def do_POST(self):
        if self.path in ('/api/state', '/api/goals', '/api/avatar') and not self.profile.name:
            return self.send(409, '{"error":"Link a RuneLite character first."}')
        if self.path == '/api/avatar':
            try:
                data = profile_avatar.sanitize(json.load(self.rfile)['png'])
                revision = profile_avatar.save(self.profile.pin.parent/'avatar.png', data)
            except (ValueError, KeyError, TypeError, RecursionError):
                return self.send(400, '{"error":"Choose a valid PNG, JPEG, or WebP profile picture."}')
            except OSError:
                return self.send(503, '{"error":"Could not save your profile picture."}')
            return self.send(200, json.dumps({'revision':revision}))
        if self.path != '/api/state':
            return super().do_POST()
        try:
            body = json.load(self.rfile)
            manual = body['manual']
            if not isinstance(manual, dict) or any(type(value) is not bool for value in manual.values()):
                raise ValueError('Invalid checklist')
            write_json(Path(dashboard.STATE), {'manual': manual})
        except (ValueError, KeyError, TypeError, RecursionError):
            return self.send(400, '{"error":"Invalid checklist progress."}')
        except OSError:
            return self.send(503, '{"error":"Could not save your checklist progress."}')
        return self.send(200, '{}')

    def do_DELETE(self):
        if self.path.partition('?')[0] == '/api/goals' and not self.profile.name:
            return self.send(409, '{"error":"Link a RuneLite character first."}')
        return super().do_DELETE()


def response(request_id, status, body, headers=None):
    return {'id': request_id, 'status': status, 'headers': headers or {'content-type': 'text/plain; charset=utf-8'},
            'body': b64encode(body).decode('ascii')}


def dispatch(frame, profile):
    if not isinstance(frame, dict):
        return response(None, 400, b'Invalid request.')
    rid, method, path, body = (frame.get(k) for k in ('id', 'method', 'path', 'body'))
    if type(rid) not in (int, str):
        return response(None, 400, b'Invalid request identifier.')
    if method not in ('GET', 'POST', 'DELETE'):
        return response(rid, 405, b'Unsupported method.')
    if (not isinstance(path, str) or not path.startswith('/') or path.startswith('//') or len(path) > 16000
            or any(ord(char) < 32 or ord(char) == 127 for char in path) or '\\' in path):
        return response(rid, 400, b'Invalid relative resource path.')
    parts = urlsplit(path)
    if parts.scheme or parts.netloc or '..' in parts.path.split('/'):
        return response(rid, 400, b'Invalid relative resource path.')
    if body is not None and not isinstance(body, str):
        return response(rid, 400, b'Invalid request body.')
    try:
        payload = (body or '').encode('utf-8')
    except UnicodeError:
        return response(rid, 400, b'Invalid request encoding.')
    if len(payload) > MAX_BODY:
        return response(rid, 413, b'Request too large.')
    request = PipeRequest(path, method, payload, profile)
    try:
        {'GET': request.do_GET, 'POST': request.do_POST, 'DELETE': request.do_DELETE}[method]()
    except Exception as error:
        print(f'Dashboard request failed: {type(error).__name__}', file=sys.stderr)
        return response(rid, 500, b'Local dashboard request failed.')
    return response(rid, request.status, request.output.getvalue(), request.output_headers)


def default_data_dir():
    home = Path.home()
    if sys.platform == 'win32':
        return Path(environ.get('LOCALAPPDATA') or home/'AppData/Local') / 'OSRS Dashboard'
    if sys.platform == 'darwin':
        return home / 'Library/Application Support/OSRS Dashboard'
    return Path(environ.get('XDG_DATA_HOME') or home/'.local/share') / 'osrs-dashboard'


def start_gilded(profile, stop):
    while not stop.is_set():
        profile.read()
        if name := profile.name:
            dashboard.gilded.ACCOUNT = name.casefold()
            dashboard.GILDED.run(stop)
            return
        stop.wait(2)


def configure(snapshot_dir, data_dir):
    root = data_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    profile = Profile(snapshot_dir.resolve(), root)
    if profile.bad_pin:
        raise ValueError('The linked RuneLite profile could not be read; restore it or back up the app data folder.')
    module = dashboard.load_map_module(dashboard.MAP_ROOT)
    module.read_snapshot = profile.read
    module.character_name = lambda: profile.name
    dashboard.STATE = root / 'state.json'
    dashboard.CUSTOM_GOALS = root / 'custom-goals.json'
    dashboard.HISTORY = dashboard.Store(root / 'activity.sqlite3')
    history_prices.CACHE_PATH = root / 'ge-latest.json'
    history_prices._cache = history_prices._PriceCache(history_prices.CACHE_PATH)
    local_wiki.DB_PATH = ROOT / 'osrs-wiki/wiki.db'
    return profile


def main():
    args = ArgumentParser(description=__doc__)
    args.add_argument('--snapshot-dir', type=Path, default=Path.home()/'.runelite/osrs-companion')
    args.add_argument('--data-dir', type=Path, default=default_data_dir())
    args.add_argument('--no-gilded', action='store_true', help='read Character Snapshot only')
    options = args.parse_args()
    profile = configure(options.snapshot_dir, options.data_dir)
    stop = Event()
    output, sys.stdout = sys.stdout, sys.stderr
    Thread(target=dashboard.activity_recorder, args=(stop,), daemon=True).start()
    if not options.no_gilded:
        Thread(target=start_gilded, args=(profile, stop), daemon=True).start()
    try:
        while line := sys.stdin.buffer.readline(MAX_FRAME + 1):
            if len(line) > MAX_FRAME:
                raise SystemExit('Dashboard request frame too large.')
            if not line.endswith(b'\n'):
                raise SystemExit('Dashboard request frame is missing its terminating newline.')
            try:
                frame = json.loads(line.decode('utf-8'))
            except (ValueError, RecursionError):
                reply = response(None, 400, b'Invalid JSON frame.')
            else:
                reply = dispatch(frame, profile)
            print(json.dumps(reply, separators=(',', ':')), file=output, flush=True)
    finally:
        stop.set()


if __name__ == '__main__':
    main()
