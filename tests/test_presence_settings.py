import base64
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = ROOT / 'payload/osrs-dashboard'
sys.path.insert(0, str(PAYLOAD))
import desktop_bridge as bridge


class PresenceSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.profile = bridge.Profile(self.data / 'snapshots', self.data)
        self.support = bridge.SupportClient('1.2.3', lambda: self.fail('unexpected profile read'),
                                            allow_transmit=False)
        for name in ('getaddrinfo', 'create_connection'):
            guard = patch('socket.' + name, side_effect=AssertionError('unexpected network access'))
            guard.start()
            self.addCleanup(guard.stop)

    def request(self, method='GET', payload=None, *, enabled=True, path='/api/settings'):
        return self.request_raw(method, json.dumps(payload) if payload is not None else None, enabled=enabled, path=path)

    def request_raw(self, method, body, *, enabled=True, path='/api/settings'):
        frame = {'id': 42, 'path': path, 'method': method, 'body': body}
        reply = bridge.dispatch(frame, self.profile, self.support, '1.2.3', presence_enabled=enabled)
        body = base64.b64decode(reply['body']).decode()
        return reply['status'], json.loads(body)

    def test_choice_survives_reload_and_is_independent_of_support(self):
        self.assertEqual(self.request(), (200, {'version': '1.2.3', 'shareSupport': False,
                                                'shareOnlinePresence': False}))
        self.assertEqual(self.request('POST', {'shareSupport': True}), (200, {'shareSupport': True}))
        self.assertFalse(self.request()[1]['shareOnlinePresence'])
        self.assertEqual(self.request('POST', {'shareOnlinePresence': True}), (200, {'shareOnlinePresence': True}))
        self.profile = bridge.Profile(self.profile.snapshots, self.data)
        self.assertEqual(self.request()[1], {'version': '1.2.3', 'shareSupport': True, 'shareOnlinePresence': True})
        self.assertEqual(self.request('POST', {'shareOnlinePresence': False}), (200, {'shareOnlinePresence': False}))
        self.profile = bridge.Profile(self.profile.snapshots, self.data)
        self.assertFalse(self.request()[1]['shareOnlinePresence'])
        self.assertTrue(self.request()[1]['shareSupport'])

    def test_invalid_requests_and_saved_values_fail_closed(self):
        for raw in ('{"shareOnlinePresence":1}', '{"shareOnlinePresence":"true"}',
                    '{"shareOnlinePresence":false,"shareOnlinePresence":true}',
                    '{"shareOnlinePresence":true,"shareSupport":true}', '["shareOnlinePresence",true]'):
            with self.subTest(raw=raw):
                self.assertEqual(self.request_raw('POST', raw)[0], 400)
                self.assertFalse((self.data/'presence-preferences.json').exists())
                (self.data/'presence-preferences.json').write_text(raw, encoding='utf-8')
                self.assertFalse(self.request()[1]['shareOnlinePresence'])
                self.assertFalse(self.request()[1]['shareSupport'])
                (self.data/'presence-preferences.json').unlink()

    def test_presence_changes_do_not_consume_a_support_preview(self):
        self.support = bridge.SupportClient('1.2.3', lambda: {'character_name': 'Fixture'}, allow_transmit=False)
        self.assertEqual(self.request('POST', {'shareSupport': True})[0], 200)
        status, preview = self.request('POST', {}, path='/api/support/preview')
        self.assertEqual(status, 200)
        for choice in (True, False):
            self.assertEqual(self.request('POST', {'shareOnlinePresence': choice})[0], 200)
        self.assertEqual(self.request('POST', {'id': preview['id']}, path='/api/support/submit')[0], 502)
        self.assertEqual(self.request('POST', {'id': preview['id']}, path='/api/support/submit')[0], 409)

    def test_worker_observes_consent_changes_and_stops_without_a_final_send(self):
        sent = []
        now = 0
        ticks = 0

        class Stop:
            def is_set(_stop):
                return ticks == 4

            def wait(_stop, seconds):
                nonlocal ticks, now
                self.assertEqual(seconds, 1)
                ticks += 1
                now += 45
                if ticks == 1:
                    self.assertEqual(sent, [])
                    self.assertEqual(self.request('POST', {'shareOnlinePresence': True})[0], 200)
                    self.assertEqual(sent, [])
                if ticks == 2:
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(self.request('POST', {'shareOnlinePresence': False})[0], 200)
                if ticks == 3:
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(self.request('POST', {'shareOnlinePresence': True})[0], 200)

        real_client = bridge.PresenceClient
        with patch.object(bridge, 'PresenceClient',
                          side_effect=lambda consent: real_client(consent, clock=lambda: now, send=sent.append)):
            bridge.run_presence(self.profile, Stop())
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0], sent[1])
        self.assertRegex(sent[0], rb'^\{"session_id":"[0-9a-f]{32}"\}$')
        self.assertEqual(json.loads((self.data / 'presence-preferences.json').read_text()),
                         {'shareOnlinePresence': True})

    @unittest.skipUnless(sys.version_info >= (3, 11), 'staging requires Python 3.11+')
    def test_staged_bridge_gate_controls_worker_and_keeps_settings_compatible(self):
        from scripts import stage_payload

        runtime = self.data / 'runtime'
        (runtime / 'bin').mkdir(parents=True)
        (runtime / 'bin/python3').touch()
        wiki = self.data / 'wiki.db'
        with sqlite3.connect(wiki) as db:
            db.execute('CREATE TABLE public_fixture (id INTEGER)')
        db.close()
        prefs = self.data / 'presence-preferences.json'
        prefs.write_text('{"shareOnlinePresence": true}', encoding='utf-8')

        def launch(payload, *args):
            # Run the staged backend, record which workers would start, and
            # hard-fail at the socket boundary without any real connection.
            runner = '''
import socket, sys
def deny(*args, **kwargs):
    raise AssertionError('unexpected network access')
socket.getaddrinfo = socket.create_connection = deny
sys.path.insert(0, sys.argv.pop(1))
import desktop_bridge as bridge
class RecordingThread:
    def __init__(self, *, target, **kwargs):
        self.target = target
    def start(self):
        print(self.target.__name__, file=sys.stderr)
bridge.Thread = RecordingThread
bridge.main()
'''
            frames = [{'id': 42, 'path': '/api/settings', 'method': 'GET'},
                      {'id': 43, 'path': '/api/settings', 'method': 'POST', 'body': '{"shareOnlinePresence":true}'}]
            result = subprocess.run([sys.executable, '-B', '-c', runner, str(payload/'osrs-dashboard'),
                                     '--snapshot-dir', str(self.profile.snapshots), '--data-dir', str(self.data),
                                     '--no-gilded', *args], input=''.join(json.dumps(f) + '\n' for f in frames),
                                    capture_output=True, text=True, timeout=10, check=True)
            get, post = map(json.loads, result.stdout.splitlines())
            self.assertEqual(get['status'], 200)
            return json.loads(base64.b64decode(get['body'])), post['status'], result.stderr.splitlines()

        with patch.object(stage_payload, 'PRESENCE_API_DEPLOYED', False):
            default = stage_payload.stage('darwin', runtime, wiki, self.data/'default')
        self.assertEqual(launch(default), ({'version': '0.0.0', 'shareSupport': False}, 403, ['activity_recorder']))
        with patch.object(stage_payload, 'PRESENCE_API_DEPLOYED', True):
            deployed = stage_payload.stage('darwin', runtime, wiki, self.data/'deployed')
        enabled_settings = {'version': '0.0.0', 'shareSupport': False, 'shareOnlinePresence': True}
        self.assertEqual(launch(deployed), (enabled_settings, 200, ['activity_recorder', 'run_presence']))
        self.assertEqual(launch(deployed, '--offline-support'), (enabled_settings, 200, ['activity_recorder']))
