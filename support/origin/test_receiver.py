from configparser import ConfigParser
import contextlib
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import select
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parent
POST = '/v1/osrs-dashboard/support'
REPORT = {'schema': 1, 'version': '1.2.3', 'platform': 'linux',
          'generatedAt': '2026-01-01T12:00:00Z', 'profile': {'player': {'combatLevel':40,'members':True}},
          'diagnostics': {}}
TEST_SECRET = 'fixture_only_' + 's' * 32
PRESENCE = '/v1/osrs-dashboard/presence'
COUNT = '/internal/osrs-dashboard/presence/count'
WRITE_HEADER = 'X-OSRS-Presence-Write-Secret'
COUNT_HEADER = 'X-OSRS-Presence-Count-Secret'
WRITE_SECRET = 'w' * 43
COUNT_SECRET = 'c' * 43
HEARTBEAT = b'{"session_id":"' + b'a' * 32 + b'"}'


class ReceiverTests(unittest.TestCase):
    @contextlib.contextmanager
    def run_receiver(self, *args, spool=None, secret=None, credential_dir=None):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            spool = Path(temp) / 'spool' if spool is None else spool
            cmd = [sys.executable, '-IB', str(ROOT / 'receiver.py'), '--port', '0',
                   '--spool', str(spool), *args]
            env = os.environ.copy()
            for name in ('OSRS_INGEST_SECRET', 'CREDENTIALS_DIRECTORY',
                         'OSRS_PRESENCE_WRITE_SECRET', 'OSRS_PRESENCE_COUNT_SECRET'):
                env.pop(name, None)
            if secret is not None:
                env['OSRS_INGEST_SECRET'] = secret
            elif credential_dir is not None:
                env['CREDENTIALS_DIRECTORY'] = str(credential_dir)
            else:
                cmd.append('--allow-unauthenticated-loopback')
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, env=env) as proc:
                try:
                    line = proc.stdout.readline()
                    if not line.startswith('ready '):
                        self.fail(f'Receiver did not start: {line!r} {proc.stderr.read()}')
                    yield int(line.split()[-1]), spool, proc
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait(5)

    def request(self, port, method='POST', path=POST, body=None, headers=None):
        if method == 'POST' and body is None:
            body = json.dumps(REPORT).encode()
        if method == 'POST' and headers is None:
            headers = {'Content-Type': 'application/json'}
        with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as conn:
            conn.request(method, path, body, headers or {})
            response = conn.getresponse()
            payload = response.read()
            return response.status, json.loads(payload) if payload else None, response.headers

    def test_write_only_receipt_and_private_file(self):
        with self.run_receiver() as (port, spool, proc):
            code, response, headers = self.request(port)
            self.assertEqual(code, 201)
            receipt = uuid.UUID(response['receipt'])
            self.assertEqual(receipt.version, 4)
            report = spool / f'{receipt}.json'
            self.assertEqual(json.loads(report.read_bytes()), REPORT)
            self.assertEqual(stat.S_IMODE(report.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(spool.stat().st_mode), 0o700)
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertEqual(self.request(port, 'GET', '/healthz')[:2], (200, {'status': 'ok'}))
            self.assertEqual(self.request(port, 'GET', POST)[0], 405)
            self.assertEqual(self.request(port, 'GET', f'{POST}/{receipt}')[0], 404)
            self.assertEqual(self.request(port, 'OPTIONS', POST)[0], 405)
            self.assertEqual(self.request(port, 'POST', f'{POST}?id=TEST_PLAYER')[0], 404)
            proc.terminate()
            stdout, stderr = proc.communicate(timeout=5)
            self.assertEqual(stdout + stderr, '')

    def test_strict_envelope_and_utf8_json(self):
        samples = [
            b'[]', b'\xff', b'{} trailing',
            json.dumps(dict(REPORT, schema=True)).encode(),
            json.dumps(dict(REPORT, schema=1.0)).encode(),
            json.dumps(dict(REPORT, schema=2)).encode(),
            json.dumps(dict(REPORT, profile=[])).encode(),
            json.dumps(dict(REPORT, diagnostics=None)).encode(),
            json.dumps(dict(REPORT, generatedAt=1)).encode(),
            json.dumps(dict(REPORT, version=None)).encode(),
            json.dumps(dict(REPORT, platform=1)).encode(),
            json.dumps(dict(REPORT, extra=1)).encode(),
            json.dumps({k: v for k, v in REPORT.items() if k != 'version'}).encode(),
            json.dumps(dict(REPORT, diagnostics={'metric': float('nan')})).encode(),
            json.dumps(dict(REPORT, profile={'player': '\ud800'})).encode(),
            json.dumps(dict(REPORT, profile={'player': {'email':'sensitive'}})).encode(),
            json.dumps(dict(REPORT, profile={'bank': [{'id':995,'quantity':2,'name':'sensitive'}]})).encode(),
            json.dumps(dict(REPORT, profile={'inventory': [{'id':995,'quantity':2,'slot':30}]})).encode(),
            json.dumps(dict(REPORT, diagnostics={'captureSource':'arbitrary text'})).encode(),
            json.dumps(dict(REPORT, generatedAt='2026-02-31T12:00:00Z')).encode(),
            json.dumps(REPORT).encode().replace(b'1.2.3', b'1.2.3", "version": "4'),
            json.dumps(REPORT).encode().replace(b'{}', b'{"a":1,"a":2}'),
            json.dumps(REPORT).encode().replace(b'{}', b'{"x":1e9999}'),
            json.dumps(REPORT).encode().replace(b'{}', b'{"x":' + b'9' * 200 + b'}'),
            json.dumps(REPORT).encode().replace(b'{}', b'{"x":' + b'[' * 64 + b'0' + b']' * 64 + b'}'),
        ]
        with self.run_receiver('--rate-limit', '60') as (port, spool, _):
            for i, body in enumerate(samples):
                with self.subTest(case=i):
                    self.assertEqual(self.request(port, body=body)[:2],
                                     (400, {'error': 'invalid_report'}))
            self.assertEqual(list(spool.glob('*.json')), [])

    def test_content_type_framing_and_body_boundaries(self):
        with self.run_receiver() as (port, spool, _):
            self.assertEqual(self.request(port, headers={})[0], 415)
            self.assertEqual(self.request(port, headers={'Content-Type': 'text/plain'})[0], 415)
            self.assertEqual(self.request(port, headers={'Content-Type': 'application/json; charset=latin-1'})[0], 415)
            self.assertEqual(self.request(port, headers={'Content-Type': 'application/json', 'Content-Encoding': 'gzip'})[0], 415)
            self.assertEqual(self.request(port, headers={'Content-Type': 'application/json', 'Transfer-Encoding': 'chunked'})[0], 400)
            self.assertEqual(self.request(port, headers={'Content-Type': 'application/json', 'Expect': '100-continue'})[0], 417)
            with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as conn:
                conn.putrequest('POST', POST)
                conn.putheader('Content-Type', 'application/json')
                conn.putheader('Content-Length', '10')
                conn.putheader('Content-Length', '10')
                conn.endheaders()
                self.assertEqual(conn.getresponse().status, 400)
            self.assertEqual(self.request(port, headers={'Content-Type': 'application/json', 'Content-Length': '262145'})[0], 413)
            valid = json.dumps(REPORT).encode().ljust(262144, b' ')
            self.assertEqual(self.request(port, body=valid, headers={'Content-Type': 'application/json; charset=UTF-8'})[0], 201)
            self.assertEqual([f.stat().st_size for f in spool.glob('*.json')], [262144])

    def test_rate_limit_is_global_and_refills(self):
        with self.run_receiver('--rate-limit', '2', '--rate-window', '1') as (port, spool, _):
            self.assertEqual(self.request(port, body=b'bad json')[0], 400)
            self.assertEqual(self.request(port)[0], 201)
            status, body, headers = self.request(port, headers={
                'Content-Type': 'application/json', 'CF-Connecting-IP': '192.0.2.1'})
            self.assertEqual((status, body), (429, {'error': 'rate_limited'}))
            self.assertEqual(headers['Retry-After'], '1')
            self.assertEqual(self.request(port, 'GET', '/healthz')[0], 200)
            self.assertEqual(len(list(spool.glob('*.json'))), 1)
            time.sleep(1.05)
            self.assertEqual(self.request(port)[0], 201)

    def test_concurrent_file_cap_persists_across_restart(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            spool = Path(temp) / 'spool'
            flags = ('--max-reports', '2', '--rate-limit', '30')
            with self.run_receiver(*flags, spool=spool) as (port, _, _):
                with ThreadPoolExecutor(max_workers=6) as pool:
                    codes = list(pool.map(lambda _: self.request(port)[0], range(6)))
                self.assertEqual(sorted(codes), [201, 201, 503, 503, 503, 503])
                self.assertEqual(len(list(spool.iterdir())), 2)
            with self.run_receiver(*flags, spool=spool) as (port, _, _):
                self.assertEqual(self.request(port)[:2], (503, {'error': 'storage_full'}))

    def test_byte_cap_and_idle_retention(self):
        with self.run_receiver('--max-bytes', '300', '--retention', '2',
                               '--sweep-interval', '0.1') as (port, spool, _):
            body = json.dumps(REPORT).encode().ljust(200, b' ')
            _, response, _ = self.request(port, body=body)
            report = spool / (response['receipt'] + '.json')
            self.assertEqual(self.request(port, body=body)[:2], (503, {'error': 'storage_full'}))
            deadline = time.monotonic() + 4
            while report.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(report.exists(), 'expired report should be removed without traffic')
            self.assertEqual(self.request(port, body=body)[0], 201)

    def test_reclaims_abandoned_partial_on_start_and_rejects_second_writer(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            spool = Path(temp) / 'spool'
            spool.mkdir(mode=0o700)
            partial = spool / (str(uuid.uuid4()) + '.part')
            partial.touch(mode=0o600)
            with self.run_receiver(spool=spool) as (_, _, _):
                self.assertFalse(partial.exists())
                self.assert_startup_rejected(spool)

    def assert_startup_rejected(self, spool, *, allow_local=True, secret=None):
        env = os.environ.copy()
        env.pop('OSRS_INGEST_SECRET', None)
        env.pop('CREDENTIALS_DIRECTORY', None)
        if secret is not None:
            env['OSRS_INGEST_SECRET'] = secret
        cmd = [sys.executable, '-IB', str(ROOT / 'receiver.py'), '--port', '0', '--spool', str(spool)]
        if allow_local:
            cmd.append('--allow-unauthenticated-loopback')
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=5, env=env)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertEqual(result.stderr, 'receiver startup or service failure\n')

    def test_rejects_world_readable_spool_symlink_and_unknown_file(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            spool = Path(temp) / 'spool'
            spool.mkdir(mode=0o755)
            spool.chmod(0o755)
            self.assert_startup_rejected(spool)
            spool.chmod(0o700)
            link = Path(temp) / 'other'
            link.symlink_to(spool, target_is_directory=True)
            self.assert_startup_rejected(link)
            (spool / 'unrelated').touch()
            self.assert_startup_rejected(spool)
            self.assertTrue((spool / 'unrelated').exists())

    def test_saturated_worker_limit_and_absolute_connection_deadline(self):
        with self.run_receiver('--workers', '1', '--idle-timeout', '0.75',
                               '--connection-deadline', '1.25') as (port, spool, _):
            with socket.create_connection(('127.0.0.1', port), timeout=3) as sock:
                sock.sendall(b'POST ' + POST.encode() + b' HTTP/1.1\r\nX-Slow: ')
                time.sleep(0.1)
                self.assertEqual(self.request(port, 'GET', '/healthz')[0], 503)
                # Keep the socket active through the absolute deadline, so an
                # idle timeout alone cannot satisfy this assertion.
                cutoff = time.monotonic() + 2.5
                while True:
                    readable, _, _ = select.select([sock], [], [], 0.15)
                    if readable:
                        self.assertEqual(sock.recv(1), b'')
                        break
                    self.assertLess(time.monotonic(), cutoff, 'absolute deadline did not close socket')
                    try:
                        sock.sendall(b'x')
                    except BrokenPipeError:
                        break  # Deadline fell between select and send.
            deadline = time.monotonic() + 1
            while self.request(port, 'GET', '/healthz')[0] != 200:
                self.assertLess(time.monotonic(), deadline, 'worker slot was not released')
                time.sleep(0.02)
            self.assertEqual(list(spool.glob('*.json')), [])

    def test_header_budget_and_truncated_body(self):
        with self.run_receiver() as (port, spool, _):
            self.assertEqual(self.request(port, 'GET', '/healthz', headers={'X-Test': 'x' * 17000})[0], 431)
            with socket.create_connection(('127.0.0.1', port), timeout=3) as sock:
                body = json.dumps(REPORT).encode()
                sock.sendall(b'POST ' + POST.encode() + b' HTTP/1.1\r\nContent-Type: application/json\r\n'
                             b'Content-Length: ' + str(len(body) + 1).encode() + b'\r\n\r\n' + body)
                sock.shutdown(socket.SHUT_WR)
                with http.client.HTTPResponse(sock) as response:
                    response.begin()
                    self.assertEqual(response.status, 400)
            self.assertEqual(list(spool.glob('*.json')), [])


    def test_systemd_credential_support(self):
        unit = ConfigParser(interpolation=None)
        unit.read(ROOT / 'osrs-support-ingest.service')
        service = unit['Service']
        command = shlex.split(service['ExecStart'])
        self.assertEqual(command[:7], ['/usr/bin/python3', '-IB', '/opt/osrs-support-ingest/receiver.py',
                                      '--spool', '/var/lib/osrs-support-ingest/reports', '--port', '8791'])
        self.assertNotIn('--allow-unauthenticated-loopback', command)
        self.assertEqual(service['DynamicUser'], 'yes')
        self.assertEqual(service['StateDirectoryMode'], '0700')
        self.assertEqual(service['LoadCredential'], 'ingest-secret:/etc/osrs-support-ingest/ingest-secret')
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            credential = Path(temp) / 'ingest-secret'
            credential.write_text(TEST_SECRET + '\n', encoding='ascii')
            with self.run_receiver(*command[7:], credential_dir=temp) as (port, _, _):
                headers = {'Content-Type': 'application/json', 'X-OSRS-Client-IP': '192.0.2.50'}
                self.assertEqual(self.request(port, headers=headers)[0], 403)
                headers['X-OSRS-Ingest-Secret'] = TEST_SECRET
                self.assertEqual(self.request(port, headers=headers)[0], 201)

    def test_presence_credentials_fail_closed_without_disabling_support(self):
        configs = ((None, None), (WRITE_SECRET, None), (None, COUNT_SECRET),
                   (WRITE_SECRET, 'invalid'), (WRITE_SECRET, WRITE_SECRET),
                   (TEST_SECRET, COUNT_SECRET), (WRITE_SECRET, TEST_SECRET))
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / 'ingest-secret').write_text(TEST_SECRET + '\n', encoding='ascii')
            for write, count in configs:
                with self.subTest(configuration=(write, count)):
                    for name, value in (('presence-write-secret', write), ('presence-count-secret', count)):
                        path = directory / name
                        if value is None:
                            path.unlink(missing_ok=True)
                        else:
                            path.write_text(value + '\n', encoding='ascii')
                    with self.run_receiver('--presence-count-port', '0', credential_dir=directory) as (port, _, proc):
                        self.assertEqual(self.request(port, path=PRESENCE, body=HEARTBEAT)[0], 404)
                        self.assertEqual(self.request(port, 'GET', '/healthz')[0], 200)
                        proc.terminate()
                        self.assertEqual(proc.communicate(timeout=5), ('', ''))

    def test_presence_origin_rejects_bad_schema_and_ambiguous_headers(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            for name, value in (('ingest-secret', TEST_SECRET), ('presence-write-secret', WRITE_SECRET),
                                ('presence-count-secret', COUNT_SECRET)):
                (directory / name).write_text(value + '\n', encoding='ascii')
            with self.run_receiver('--presence-count-port', '0', credential_dir=directory) as (port, spool, proc):
                count_port = int(proc.stdout.readline().removeprefix('presence count ready '))
                headers = {'Content-Type': 'application/json', WRITE_HEADER: WRITE_SECRET}
                for body, expected in ((HEARTBEAT.upper(), 400), (HEARTBEAT[:-1] + b',"ip":0}', 400),
                                       (HEARTBEAT.ljust(65, b' '), 413)):
                    self.assertEqual(self.request(port, path=PRESENCE, body=body, headers=headers)[0], expected)
                self.assertEqual(self.request(port, path=PRESENCE+'?', body=HEARTBEAT, headers=headers)[0], 404)
                self.assertEqual(self.request(port, path=PRESENCE, body=HEARTBEAT,
                                              headers={**headers, 'Content-Encoding': 'gzip'})[0], 415)
                for name, value, status in ((WRITE_HEADER, WRITE_SECRET, 403),
                                            ('Content-Length', str(len(HEARTBEAT)), 400)):
                    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=1)) as conn:
                        conn.putrequest('POST', PRESENCE)
                        for key, current in {**headers, 'Content-Length': str(len(HEARTBEAT))}.items():
                            conn.putheader(key, current)
                        conn.putheader(name, value)
                        conn.endheaders()  # No body: authentication and framing must reject immediately.
                        self.assertEqual(conn.getresponse().status, status)
                result = self.request(port, path=PRESENCE, body=HEARTBEAT.ljust(64, b' '), headers=headers)
                self.assertEqual(result[:2], (204, None))
                self.assertEqual(result[2]['Cache-Control'], 'no-store')
                self.assertIsNone(result[2]['Content-Length'])
                self.assertEqual(self.request(count_port, 'GET', COUNT, headers={COUNT_HEADER: COUNT_SECRET})[:2],
                                 (200, {'active_sessions': 1}))
                with contextlib.closing(http.client.HTTPConnection('127.0.0.1', count_port, timeout=1)) as conn:
                    conn.putrequest('GET', COUNT)
                    conn.putheader(COUNT_HEADER, COUNT_SECRET)
                    conn.putheader(COUNT_HEADER, COUNT_SECRET)
                    conn.endheaders()
                    self.assertEqual(conn.getresponse().status, 403)
                self.assertEqual(list(spool.iterdir()), [])

    def test_auth_is_required_by_default_with_no_secret_disclosure(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            spool = Path(temp) / 'spool'
            self.assert_startup_rejected(spool, allow_local=False)
            self.assert_startup_rejected(spool, allow_local=False, secret='invalid_secret')
            self.assertFalse(spool.exists())
        with self.run_receiver('--rate-limit', '1', secret=TEST_SECRET) as (port, spool, proc):
            self.assertEqual(self.request(port, 'GET', '/healthz')[:2], (200, {'status': 'ok'}))
            headers = {'Content-Type': 'application/json', 'X-OSRS-Client-IP': '192.0.2.50'}
            denied = (403, {'error': 'forbidden'})
            self.assertEqual(self.request(port, headers=headers)[:2], denied)
            for wrong in ('wrong_test_secret', TEST_SECRET + '1', 'café'):
                headers['X-OSRS-Ingest-Secret'] = wrong
                self.assertEqual(self.request(port, headers=headers)[:2], denied)
            with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as conn:
                conn.putrequest('POST', POST)
                conn.putheader('X-OSRS-Ingest-Secret', TEST_SECRET)
                conn.putheader('X-OSRS-Ingest-Secret', TEST_SECRET)
                conn.endheaders()
                self.assertEqual(conn.getresponse().status, 403)
            self.assertFalse(list(spool.glob('*.json')))
            headers['X-OSRS-Ingest-Secret'] = TEST_SECRET
            self.assertEqual(self.request(port, headers=headers)[0], 201)
            self.assertEqual(json.loads(next(spool.glob('*.json')).read_bytes()), REPORT)
            proc.terminate()
            stdout, stderr = proc.communicate(timeout=5)
            self.assertEqual(stdout + stderr, '')

    def test_authenticated_worker_ip_is_required_and_individually_rate_limited(self):
        with self.run_receiver('--client-rate-limit', '1', '--rate-limit', '2',
                               secret=TEST_SECRET) as (port, spool, _):
            headers = {'Content-Type': 'application/json', 'X-OSRS-Ingest-Secret': TEST_SECRET,
                       'CF-Connecting-IP': '192.0.2.2'}
            self.assertEqual(self.request(port, headers=headers)[:2],
                             (400, {'error': 'invalid_forwarded_client'}))
            for invalid in ('192.0.2.1, 192.0.2.2', '2001:db8::1%scope', 'bogus'):
                headers['X-OSRS-Client-IP'] = invalid
                self.assertEqual(self.request(port, headers=headers)[0], 400)
            headers['X-OSRS-Client-IP'] = '2001:db8::1'
            self.assertEqual(self.request(port, headers=headers)[0], 201)
            headers['X-OSRS-Client-IP'] = '2001:db8:0:0:0:0:0:1'
            status, body, response_headers = self.request(port, headers=headers)
            self.assertEqual((status, body), (429, {'error': 'rate_limited'}))
            self.assertGreater(int(response_headers['Retry-After']), 0)
            headers['X-OSRS-Client-IP'] = '192.0.2.50'
            self.assertEqual(self.request(port, headers=headers)[0], 201)
            headers['X-OSRS-Client-IP'] = '192.0.2.51'
            self.assertEqual(self.request(port, headers=headers)[0], 429)
            self.assertEqual(len(list(spool.glob('*.json'))), 2)


if __name__ == '__main__':
    unittest.main()
