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
from time import monotonic
from urllib.parse import urlsplit

import agent_context
import history_prices
import local_wiki
import profile_avatar
from presence_client import PresenceClient, api_deployed as presence_api_deployed
from support_client import SupportClient, SupportError, ConsentRequired, InvalidPreview, UploadFailed
from profile_feed import Profile, write_json
import server as dashboard


ROOT = Path(__file__).resolve().parents[1]
MAX_BODY = 1024 * 1024
MAX_FRAME = 8 * MAX_BODY
STARTED = monotonic()
DIAGNOSTICS = {'dashboardErrors':0,'invalidFrames':0}
GE_PRICES_PATH = '/api/ge-prices'


def diagnostics():
    return {'sessionUptimeSeconds':int(monotonic()-STARTED), **DIAGNOSTICS}


def support_preferences(profile):
    return profile.pin.parent/'support-preferences.json'


def support_preference_enabled(profile):
    try:
        with support_preferences(profile).open('rb') as handle:
            data = json.loads(handle.read(4097))
        return type(data) is dict and data.keys() == {'shareSupport'} and data['shareSupport'] is True
    except (OSError,ValueError,RecursionError):
        return False


def presence_preferences(profile):
    return profile.pin.parent/'presence-preferences.json'


def presence_preference_enabled(profile):
    try:
        with presence_preferences(profile).open('rb') as handle:
            raw = handle.read(4097)
        if len(raw) > 4096:
            return False
        # Preserve member pairs so duplicated keys never count as consent.
        pairs = json.loads(raw, object_pairs_hook=tuple)
        return (type(pairs) is tuple and len(pairs) == 1 and pairs[0][0] == 'shareOnlinePresence'
                and pairs[0][1] is True)
    except (OSError, ValueError, RecursionError):
        return False


class PipeRequest(dashboard.H):
    """Adapt the existing registered dashboard handlers without a TCP socket."""

    def __init__(self, path, method, body, profile, support, version, presence_enabled):
        self.path, self.command = path, method
        self.profile = profile
        self.support = support
        self.version = version
        self.presence_enabled = presence_enabled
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

    def handle_ge_prices(self):
        invalid = '{"error":"Expected a GE price request without parameters."}'
        if self.path != GE_PRICES_PATH:
            return self.send(400, invalid)
        if self.command == 'POST':
            try:
                if json.load(self.rfile) != {}:
                    return self.send(400, invalid)
            except (ValueError, RecursionError):
                return self.send(400, invalid)
            history_prices.start_price_refresh(force=True)
        elif self.headers['Content-Length'] != '0':
            return self.send(400, invalid)
        return self.send(200, json.dumps(history_prices.refresh_status()))

    def do_GET(self):
        if self.path.partition('?')[0] == GE_PRICES_PATH:
            return self.handle_ge_prices()
        if self.path == '/internal/agent-context' and self.headers['Content-Length'] == '0':
            # Trusted stdio caller only. Do not register this in dashboard.H or the renderer protocol.
            snapshot = self.profile.read()
            goals, state = None, None
            if self.profile.name:
                try:
                    goals, error = dashboard.load_goals()
                    if error:
                        goals = None
                except RecursionError:
                    pass
                try:
                    saved = dashboard.load_state()
                    if isinstance(saved, dict) and isinstance(saved.get('manual', {}), dict):
                        state = saved
                except (OSError, ValueError, RecursionError):
                    pass
            return self.send(200, agent_context.build_context(snapshot, dashboard.GILDED.get(),
                             linked_name=self.profile.name, goals=goals, state=state))
        if self.path == '/api/settings':
            result = {'version': self.version, 'shareSupport': self.support.enabled}
            if self.presence_enabled:
                result['shareOnlinePresence'] = presence_preference_enabled(self.profile)
            return self.send(200, json.dumps(result))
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
        if self.path.partition('?')[0] == GE_PRICES_PATH:
            return self.handle_ge_prices()
        if self.path in ('/api/settings','/api/support/preview','/api/support/submit','/api/support/discard'):
            return self.handle_support()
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

    def save_presence(self, enabled):
        if not self.presence_enabled:
            return self.send(403, '{"error":"Online presence is unavailable in this build."}')
        try:
            write_json(presence_preferences(self.profile), {'shareOnlinePresence':enabled})
        except OSError:
            return self.send(503, '{"error":"Could not save your online presence preference."}')
        return self.send(200, json.dumps({'shareOnlinePresence':enabled}))

    def handle_support(self):
        try:
            # For settings, a single, literal boolean member is required.
            payload = json.load(self.rfile, object_pairs_hook=tuple) if self.path == '/api/settings' else json.load(self.rfile)
            if self.path == '/api/settings':
                if type(payload) is not tuple or len(payload) != 1 or type(payload[0][1]) is not bool:
                    raise ValueError('Invalid setting')
                key, enabled = payload[0]
                if key == 'shareOnlinePresence':
                    return self.save_presence(enabled)
                if key != 'shareSupport':
                    raise ValueError('Invalid setting')
                preference = support_preferences(self.profile)
                if enabled:
                    write_json(preference,{'shareSupport':True})
                    self.support.set_enabled(True)
                else:
                    self.support.set_enabled(False)
                    preference.unlink(missing_ok=True)
                result = {'shareSupport':self.support.enabled}
            elif self.path == '/api/support/preview':
                if payload != {}:
                    raise ValueError('Unexpected preview input')
                preview = self.support.preview()
                result = {'id':preview.id,'report':preview.text}
            elif self.path == '/api/support/discard':
                if type(payload) is not dict or set(payload) != {'id'}:
                    raise ValueError('Unexpected discard input')
                self.support.discard(payload['id'])
                result = {}
            else:
                if type(payload) is not dict or set(payload) != {'id'}:
                    raise ValueError('Unexpected confirmation input')
                receipt = self.support.submit(payload['id'], confirmed=True)
                result = {'receipt':receipt}
        except ConsentRequired as error:
            return self.send(403,json.dumps({'error':str(error)}))
        except InvalidPreview as error:
            return self.send(409,json.dumps({'error':str(error)}))
        except UploadFailed as error:
            return self.send(502,json.dumps({'error':str(error)}))
        except SupportError as error:
            return self.send(422,json.dumps({'error':str(error)}))
        except OSError:
            return self.send(503,'{"error":"Could not save your support preferences."}')
        except (ValueError,TypeError,RecursionError):
            return self.send(400,'{"error":"Invalid support settings request."}')
        return self.send(200,json.dumps(result))

    def do_DELETE(self):
        if self.path.partition('?')[0] == '/api/goals' and not self.profile.name:
            return self.send(409, '{"error":"Link a RuneLite character first."}')
        return super().do_DELETE()


def response(request_id, status, body, headers=None):
    return {'id': request_id, 'status': status, 'headers': headers or {'content-type': 'text/plain; charset=utf-8'},
            'body': b64encode(body).decode('ascii')}


def dispatch(frame, profile, support, version, *, presence_enabled=False):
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
    request = PipeRequest(path, method, payload, profile, support, version, presence_enabled)
    try:
        {'GET': request.do_GET, 'POST': request.do_POST, 'DELETE': request.do_DELETE}[method]()
    except Exception as error:
        DIAGNOSTICS['dashboardErrors'] += 1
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


def run_presence(profile, stop):
    client = PresenceClient(lambda: presence_preference_enabled(profile))
    while not stop.is_set():
        client.tick()
        stop.wait(1)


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
    history_prices.CACHE_PATH = root / 'ge-grandexchange.json'
    history_prices._cache = history_prices._PriceCache(history_prices.CACHE_PATH)
    local_wiki.DB_PATH = ROOT / 'osrs-wiki/wiki.db'
    return profile


def main():
    args = ArgumentParser(description=__doc__)
    args.add_argument('--snapshot-dir', type=Path, default=Path.home()/'.runelite/osrs-companion')
    args.add_argument('--data-dir', type=Path, default=default_data_dir())
    args.add_argument('--no-gilded', action='store_true', help='read Character Snapshot only')
    args.add_argument('--app-version', default='0.0.0')
    args.add_argument('--offline-support', action='store_true')
    options = args.parse_args()
    profile = configure(options.snapshot_dir, options.data_dir)
    support = SupportClient(options.app_version, lambda:dashboard.load_character()[0],
                            allow_transmit=not options.offline_support, diagnostics=diagnostics)
    support.set_enabled(support_preference_enabled(profile))
    presence_enabled = presence_api_deployed()
    stop = Event()
    output, sys.stdout = sys.stdout, sys.stderr
    Thread(target=dashboard.activity_recorder, args=(stop,), daemon=True).start()
    if not options.no_gilded:
        Thread(target=start_gilded, args=(profile, stop), daemon=True).start()
    # The existing isolated/offline switch suppresses both outbound app features.
    if presence_enabled and not options.offline_support:
        Thread(target=run_presence, args=(profile, stop), daemon=True).start()
    try:
        while line := sys.stdin.buffer.readline(MAX_FRAME + 1):
            if len(line) > MAX_FRAME:
                raise SystemExit('Dashboard request frame too large.')
            if not line.endswith(b'\n'):
                raise SystemExit('Dashboard request frame is missing its terminating newline.')
            try:
                frame = json.loads(line.decode('utf-8'))
            except (ValueError, RecursionError):
                DIAGNOSTICS['invalidFrames'] += 1
                reply = response(None, 400, b'Invalid JSON frame.')
            else:
                reply = dispatch(frame, profile, support, options.app_version, presence_enabled=presence_enabled)
            print(json.dumps(reply, separators=(',', ':')), file=output, flush=True)
    finally:
        stop.set()


if __name__ == '__main__':
    main()
