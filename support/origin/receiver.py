#!/usr/bin/env python3
"""Loopback-only dashboard support and opt-in presence receiver (Python 3.9+)."""

import argparse
from collections import deque
from datetime import datetime
import fcntl
from hashlib import blake2b, sha256
from hmac import compare_digest
from http.client import LineTooLong
from http.server import BaseHTTPRequestHandler
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import socketserver
import stat
import sys
import threading
import time
import uuid

# Isolated Python omits the script directory; the service installs both modules
# in the same root-owned directory. Do not source modules from the working dir.
if sys.flags.isolated:
    sys.path.append(str(Path(__file__).resolve().parent))
from presence_receiver import BODY_CAP as PRESENCE_CAP, PresenceReceiver

POST = '/v1/osrs-dashboard/support'
HEALTH = '/healthz'
PRESENCE = '/v1/osrs-dashboard/presence'
COUNT = '/internal/osrs-dashboard/presence/count'
WRITE_HEADER = 'X-OSRS-Presence-Write-Secret'
COUNT_HEADER = 'X-OSRS-Presence-Count-Secret'
BODY_CAP = 256 << 10
HEADER_CAP = 16 << 10
JSON_TYPE = re.compile(r'application/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8"))?', re.I | re.ASCII)
SPOOL_NAME = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.(json|part)')
SCHEMA = {'schema': int, 'version': str, 'platform': str, 'generatedAt': str,
          'profile': dict, 'diagnostics': dict}
MAX_STACK = 2**31-1
QUESTS = {'completed','inProgress','notStarted'}
SKILLS = set('Agility Attack Construction Cooking Crafting Defence Farming Firemaking Fishing Fletching Herblore Hitpoints Hunter Magic Mining Prayer Ranged Runecraft Sailing Slayer Smithing Strength Thieving Woodcutting'.split())
EQUIPMENT = set('HEAD CAPE AMULET WEAPON BODY SHIELD LEGS GLOVES BOOTS RING AMMO'.split())
COUNTERS = {'sessionUptimeSeconds','dashboardErrors','invalidFrames'}


def fields(value, allowed):
    return type(value) is dict and value.keys() <= allowed


def integer(value, low=0, high=MAX_STACK):
    return type(value) is int and low <= value <= high


def stacked(value, slotted=False):
    names = {'id','quantity','slot'} if slotted else {'id','quantity'}
    return (type(value) is dict and value.keys() == names and integer(value['id'],1)
            and integer(value['quantity'],1) and (not slotted or integer(value['slot'],0,27)))


def validate_fields(profile, diag):
    if not fields(profile, {'player','skills','quests','bank','inventory','equipment'}):
        raise ValueError('invalid profile')
    for key, value in profile.items():
        if key == 'player':
            valid = (fields(value, {'combatLevel','members'})
                     and ('combatLevel' not in value or integer(value['combatLevel'],1,126))
                     and ('members' not in value or type(value['members']) is bool))
        elif key == 'skills':
            valid = fields(value, SKILLS) and all(type(v) is dict and v.keys() == {'level','xp'}
                and integer(v['level'],1,126) and integer(v['xp']) for v in value.values())
        elif key == 'quests':
            valid = fields(value, QUESTS|{'questPoints'}) and all(integer(v,0,4096 if k=='questPoints' else 512)
                for k,v in value.items())
        elif key in ('bank','inventory'):
            valid = type(value) is list and len(value) <= (2048 if key=='bank' else 28) and all(
                stacked(row,key=='inventory') for row in value)
        else:
            valid = fields(value,EQUIPMENT) and all(stacked(row) for row in value.values())
        if not valid:
            raise ValueError('invalid profile field')
    if not fields(diag, COUNTERS|{'captureStatus','captureSource','truncated'}):
        raise ValueError('invalid diagnostics')
    for key,value in diag.items():
        if key == 'captureStatus':
            valid = value in ('live','stale','unavailable')
        elif key == 'captureSource':
            valid = value in ('Character Snapshot','Gilded Spade Sync')
        elif key == 'truncated':
            valid = type(value) is list and len(value)<=5 and all(
                row in ('bank','inventory','quests.completed','quests.inProgress','quests.notStarted') for row in value)
        else:
            valid = integer(value)
        if not valid:
            raise ValueError('invalid diagnostics field')


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate key')
    return result


def finite_number(token, convert):
    if len(token) > 128:
        raise ValueError('number too long')
    result = convert(token)
    if not math.isfinite(result):
        raise ValueError('nonfinite number')
    return result


def validate_tree(value, depth=0):
    if depth > 32:
        raise ValueError('report nested too deeply')
    if isinstance(value, dict):
        for key, child in value.items():
            key.encode('utf-8')
            validate_tree(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            validate_tree(child, depth + 1)
    elif isinstance(value, str):
        value.encode('utf-8')


def validate_report(body):
    data = json.loads(body.decode('utf-8'), object_pairs_hook=unique_object,
                      parse_int=lambda s: finite_number(s, int),
                      parse_float=lambda s: finite_number(s, float),
                      parse_constant=lambda s: finite_number(s, float))
    if (not isinstance(data, dict) or data.keys() != SCHEMA.keys()
            or any(type(data[key]) is not kind for key, kind in SCHEMA.items())
            or data['schema'] != 1):
        raise ValueError('invalid envelope')
    validate_tree(data)
    if (len(data['version'])>32 or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',data['version'])
            or data['platform'] not in ('darwin','win32','linux','other')
            or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z',data['generatedAt'])):
        raise ValueError('invalid report metadata')
    datetime.strptime(data['generatedAt'],'%Y-%m-%dT%H:%M:%SZ')
    validate_fields(data['profile'],data['diagnostics'])


class StorageFull(Exception):
    pass


class Spool:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        args.spool.mkdir(mode=0o700, exist_ok=True)
        self.fd = os.open(args.spool, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(self.fd)
            if stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid():
                raise OSError('unsafe spool')
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.prune()
        except BaseException:
            os.close(self.fd)
            raise

    def prune(self):
        with self.lock:
            self.usage()

    def usage(self):
        # Called under the thread lock (and lifetime directory lock).
        count = size = 0
        cutoff = time.time() - self.args.retention
        changed = False
        for name in os.listdir(self.fd):
            match = SPOOL_NAME.fullmatch(name)
            if not match:
                raise OSError('unexpected spool entry')
            info = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.geteuid() or info.st_nlink != 1):
                raise OSError('unsafe spool entry')
            if match[1] == 'part' or info.st_mtime <= cutoff:
                os.unlink(name, dir_fd=self.fd)
                changed = True
            else:
                count += 1
                size += info.st_size
        if changed:
            os.fsync(self.fd)
        return count, size

    def write(self, body):
        with self.lock:
            count, size = self.usage()
            if count >= self.args.max_reports or size + len(body) > self.args.max_bytes:
                raise StorageFull
            receipt = str(uuid.uuid4())
            final = receipt + '.json'
            partial = receipt + '.part'
            # Only this process may write to the dedicated directory.
            if os.access(final, os.F_OK, dir_fd=self.fd, follow_symlinks=False):
                raise OSError('receipt collision')
            fd = os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=self.fd)
            cleanup = partial
            try:
                with os.fdopen(fd, 'wb') as out:
                    out.write(body)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(partial, final, src_dir_fd=self.fd, dst_dir_fd=self.fd)
                cleanup = final
                os.fsync(self.fd)
            except OSError:
                try:
                    os.unlink(cleanup, dir_fd=self.fd)
                    os.fsync(self.fd)
                except OSError:
                    pass  # The next successful sweep will remove abandoned partials.
                raise
        return receipt


class RateLimit:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.times = deque()
        self.clients = {}

    def expire(self, now):
        while self.times and self.times[0][0] + self.args.rate_window <= now:
            _, client = self.times.popleft()
            if client is not None:
                queue = self.clients[client]
                queue.popleft()
                if not queue:
                    del self.clients[client]

    def prune(self):
        with self.lock:
            self.expire(time.monotonic())

    def retry_after(self, client):
        with self.lock:
            now = time.monotonic()
            self.expire(now)
            window = self.args.rate_window
            queue = self.clients.get(client)
            if len(self.times) >= self.args.rate_limit:
                return max(1, math.ceil(self.times[0][0] + window - now))
            if queue and len(queue) >= self.args.client_rate_limit:
                return max(1, math.ceil(queue[0] + window - now))
            if client is not None:
                self.clients.setdefault(client, deque()).append(now)
            self.times.append((now, client))
            return 0


def load_credential(env_name, file_name):
    configured = os.environ.pop(env_name, None)
    credential_dir = os.environ.get('CREDENTIALS_DIRECTORY')
    if credential_dir is None:
        return configured
    if configured is not None:
        raise ValueError('multiple credential sources')
    with (Path(credential_dir) / file_name).open('rb') as credential:
        raw = credential.read(259)
    if len(raw) > 258:
        raise ValueError('credential too long')
    return raw.decode('ascii').removesuffix('\n').removesuffix('\r')


def load_presence(support_digest):
    try:
        write = load_credential('OSRS_PRESENCE_WRITE_SECRET', 'presence-write-secret')
        count = load_credential('OSRS_PRESENCE_COUNT_SECRET', 'presence-count-secret')
        presence = PresenceReceiver(write, count)
        if support_digest is not None and any(compare_digest(support_digest, sha256(token.encode('ascii')).digest())
                                              for token in (write, count)):
            return None
        return presence
    except (OSError, ValueError):
        return None  # Fail closed for presence without disabling support.
    finally:
        for name in ('OSRS_PRESENCE_WRITE_SECRET', 'OSRS_PRESENCE_COUNT_SECRET'):
            os.environ.pop(name, None)


class WorkerIdentity:
    def __init__(self, allow_local):
        configured = load_credential('OSRS_INGEST_SECRET', 'ingest-secret')
        if configured is None and allow_local:
            self.digest = None
        elif configured and re.fullmatch(r'[A-Za-z0-9_-]{32,256}', configured):
            self.digest = sha256(configured.encode('ascii')).digest()
        else:
            raise ValueError('missing or malformed ingest secret')
        self.rate_key = os.urandom(32)

    def client_key(self, headers):
        if self.digest is None:
            return None
        supplied = headers.get_all('X-OSRS-Ingest-Secret', [])
        if len(supplied) != 1 or not compare_digest(
                self.digest, sha256(supplied[0].strip(' \t').encode('latin-1')).digest()):
            raise PermissionError('forbidden')
        ips = headers.get_all('X-OSRS-Client-IP', [])
        if len(ips) != 1 or '%' in ips[0]:
            raise ValueError('invalid forwarded client')
        ip = ipaddress.ip_address(ips[0].strip(' \t'))
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        return blake2b(ip.packed, key=self.rate_key, digest_size=16).digest()


class HeaderReader:
    def __init__(self, stream):
        self.stream = stream
        self.remaining = HEADER_CAP

    def readline(self, limit):
        line = self.stream.readline(min(self.remaining + 1, limit))
        self.remaining -= len(line)
        if self.remaining < 0:
            raise LineTooLong('header section')
        return line


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {'error': 'invalid_request'})

    def reply(self, status, payload, headers=()):
        self.close_connection = True
        body = b'' if status == 204 else json.dumps(payload, separators=(',', ':')).encode('ascii')
        self.send_response_only(status)
        if status != 204:
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Connection', 'close')
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except OSError:
            self.close_connection = True

    def parse_request(self):
        stream = self.rfile
        self.rfile = HeaderReader(stream)
        try:
            if not super().parse_request():
                return False
        finally:
            self.rfile = stream
        target = self.requestline.split()[1]
        if self.server.count_only:
            if target == COUNT and self.command == 'GET':
                self.presence_count()
            elif target == COUNT:
                self.reply(405, {'error': 'method_not_allowed'}, (('Allow', 'GET'),))
            else:
                self.reply(404, {'error': 'not_found'})
        elif target == PRESENCE and self.server.presence is not None:
            if self.command == 'POST':
                self.presence_post()
            else:
                self.reply(405, {'error': 'method_not_allowed'}, (('Allow', 'POST'),))
        elif target == HEALTH and self.command in ('GET', 'HEAD'):
            self.reply(200, {'status': 'ok'})
        elif target == POST and self.command == 'POST':
            self.do_POST()
        elif target in (HEALTH, POST):
            allow = 'POST' if target == POST else 'GET, HEAD'
            self.reply(405, {'error': 'method_not_allowed'}, (('Allow', allow),))
        else:
            self.reply(404, {'error': 'not_found'})
        return False

    def single_header(self, name):
        values = self.headers.get_all(name, [])
        return values[0].strip(' \t') if len(values) == 1 else None

    def presence_count(self):
        lengths = self.headers.get_all('Content-Length', [])
        if (self.headers.defects or 'Transfer-Encoding' in self.headers or 'Expect' in self.headers
                or 'Content-Encoding' in self.headers
                or (lengths and self.single_header('Content-Length') != '0')
                or self.request_version == 'HTTP/0.9'):
            self.reply(403, {'error': 'forbidden'})
            return
        status, total = self.server.presence.count(self.single_header(COUNT_HEADER))
        self.reply(status, {'active_sessions': total} if status == 200 else {'error': 'forbidden'})

    def presence_post(self):
        presence = self.server.presence
        secret = self.single_header(WRITE_HEADER)
        if not presence.authorize_write(secret):
            self.reply(403, {'error': 'forbidden'})
            return
        body = self.read_json_body(PRESENCE_CAP, 'invalid_presence')
        if body is None:
            return
        status = presence.heartbeat(body, secret)
        errors = {400: 'invalid_presence', 403: 'forbidden', 413: 'body_too_large', 503: 'presence_full'}
        self.reply(status, {'error': errors[status]} if status != 204 else None)

    def do_POST(self):
        try:
            client = self.server.identity.client_key(self.headers)
        except PermissionError:
            self.reply(403, {'error': 'forbidden'})
            return
        except ValueError:
            self.reply(400, {'error': 'invalid_forwarded_client'})
            return
        retry = self.server.rate.retry_after(client)
        if retry:
            self.reply(429, {'error': 'rate_limited'}, (('Retry-After', str(retry)),))
            return
        body = self.read_json_body(BODY_CAP, 'invalid_report')
        if body is None:
            return
        try:
            validate_report(body)
        except (ValueError, RecursionError):
            self.reply(400, {'error': 'invalid_report'})
            return
        try:
            receipt = self.server.spool.write(body)
        except StorageFull:
            self.reply(503, {'error': 'storage_full'}, (('Retry-After', '60'),))
            return
        except OSError:
            self.reply(503, {'error': 'storage_unavailable'})
            return
        self.reply(201, {'receipt': receipt})

    def read_json_body(self, cap, truncated_error):
        if self.headers.defects or 'Transfer-Encoding' in self.headers:
            self.reply(400, {'error': 'invalid_request'})
            return
        if 'Expect' in self.headers:
            self.reply(417, {'error': 'unsupported_expectation'})
            return
        lengths = self.headers.get_all('Content-Length', [])
        if not lengths:
            self.reply(411, {'error': 'length_required'})
            return
        length = lengths[0].strip(' \t')
        if len(lengths) != 1 or re.fullmatch(r'[0-9]{1,7}', length) is None:
            self.reply(400, {'error': 'invalid_length'})
            return
        size = int(length)
        if size > cap:
            self.reply(413, {'error': 'body_too_large'})
            return
        content_types = self.headers.get_all('Content-Type', [])
        if ('Content-Encoding' in self.headers or len(content_types) != 1
                or not JSON_TYPE.fullmatch(content_types[0].strip(' \t'))):
            self.reply(415, {'error': 'unsupported_media_type'})
            return
        body = self.rfile.read(size)
        if len(body) != size:
            self.reply(400, {'error': truncated_error})
            return None
        return body


class Receiver(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, args, spool, identity, presence=None, *, count_only=False):
        self.spool = spool
        self.args = args
        self.identity = identity
        self.presence = presence
        self.count_only = count_only
        self.rate = None if count_only else RateLimit(args)
        self.slots = threading.BoundedSemaphore(2 if count_only else args.workers)
        super().__init__(('127.0.0.1', args.presence_count_port if count_only else args.port), Handler)

    def service_actions(self):
        if self.rate is not None:
            self.rate.prune()
            if self.presence is not None:
                self.presence.prune()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.setblocking(False)
                request.send(b'HTTP/1.0 503 Service Unavailable\r\nConnection: close\r\n'
                             b'Cache-Control: no-store\r\nContent-Type: application/json\r\n'
                             b'Retry-After: 1\r\nContent-Length: 16\r\n\r\n{"error":"busy"}')
            except OSError:
                pass  # Best effort only; don't block the accept loop on an overloaded socket.
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(self.args.idle_timeout)
            timer = threading.Timer(self.args.connection_deadline, self.interrupt, (request,))
            timer.daemon = True
            timer.start()
            try:
                super().process_request_thread(request, client_address)
            finally:
                timer.cancel()
                timer.join()
        except (OSError, RuntimeError):
            self.shutdown_request(request)
        finally:
            self.slots.release()

    @staticmethod
    def interrupt(request):
        try:
            request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def handle_error(self, request, client_address):
        # socketserver's default includes the client address and traceback.
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spool', type=Path, required=True)
    parser.add_argument('--port', type=int, default=8788)
    parser.add_argument('--presence-count-port', type=int, default=8792)
    parser.add_argument('--max-reports', type=int, default=100)
    parser.add_argument('--max-bytes', type=int, default=32 << 20)
    parser.add_argument('--retention', type=positive_seconds, default=86400)
    parser.add_argument('--sweep-interval', type=positive_seconds, default=60)
    parser.add_argument('--rate-limit', type=int, default=12)
    parser.add_argument('--client-rate-limit', type=int, default=4)
    parser.add_argument('--rate-window', type=positive_seconds, default=60)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--idle-timeout', type=positive_seconds, default=5)
    parser.add_argument('--connection-deadline', type=positive_seconds, default=15)
    parser.add_argument('--allow-unauthenticated-loopback', action='store_true',
                        help='local testing only; never use behind a tunnel')
    args = parser.parse_args()
    if not (0 <= args.port <= 65535 and 0 <= args.presence_count_port <= 65535 and 1 <= args.workers <= 32
            and 1 <= args.rate_limit <= 10000 and 1 <= args.client_rate_limit <= 10000
            and args.max_reports > 0 and args.max_bytes > 0
            and args.sweep_interval <= args.retention):
        parser.error('invalid receiver limits')
    try:
        os.umask(0o077)
        identity = WorkerIdentity(args.allow_unauthenticated_loopback)
        presence = load_presence(identity.digest)
        spool = Spool(args)
        with Receiver(args, spool, identity, presence) as server:
            threading.Thread(target=sweep_forever, args=(spool,), daemon=True).start()
            if presence is None:
                print(f'ready {server.server_address[1]}', flush=True)
                server.serve_forever()
            else:
                with Receiver(args, None, None, presence, count_only=True) as operator:
                    threading.Thread(target=operator.serve_forever, daemon=True).start()
                    try:
                        print(f'ready {server.server_address[1]}\npresence count ready {operator.server_address[1]}', flush=True)
                        server.serve_forever()
                    finally:
                        operator.shutdown()
    except (OSError, ValueError, OverflowError):
        parser.exit(1, 'receiver startup or service failure\n')


def positive_seconds(raw):
    value = float(raw)
    if not (0.05 <= value <= 31 * 86400):
        raise argparse.ArgumentTypeError('seconds outside supported range')
    return value


def sweep_forever(spool):
    while True:
        time.sleep(spool.args.sweep_interval)
        try:
            spool.prune()
        except OSError:
            print('receiver retention sweep failed', file=sys.stderr, flush=True)


if __name__ == '__main__':
    main()
