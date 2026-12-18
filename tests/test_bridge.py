import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / 'payload/osrs-dashboard/desktop_bridge.py'


@contextmanager
def rpc(*args):
    with subprocess.Popen([sys.executable, '-B', str(ENTRY), *map(str, args)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding='utf-8') as app:
        assert app.stdin is not None and app.stdout is not None and app.stderr is not None
        stdin, stdout, stderr = app.stdin, app.stdout, app.stderr
        try:
            def send(path, method='GET', body=None):
                stdin.write(json.dumps({'id': 42, 'path': path, 'method': method, 'body': body}) + '\n')
                stdin.flush()
                line = stdout.readline()
                if not line:
                    raise RuntimeError(stderr.read())
                frame = json.loads(line)
                if frame['id'] != 42:
                    raise AssertionError(frame)
                return frame, base64.b64decode(frame['body'], validate=True)
            yield send
        finally:
            stdin.close()
            app.wait(timeout=10)


class BridgeTests(unittest.TestCase):
    def test_stdio_serves_dashboard_name_inventory_map_and_writes_scoped_state(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            snapshots = root / 'RuneLite profiles'
            snapshots.mkdir()
            state = root / 'app data'
            with rpc('--snapshot-dir', snapshots, '--data-dir', state) as send:
                page, body = send('/')
                self.assertEqual(page['status'], 200)
                self.assertIn(b'Waiting for RuneLite', body)
                self.assertEqual(send('/api/state', 'POST', '{"manual":{}}')[0]['status'], 409)
                stamp = datetime.now(timezone.utc).isoformat()
                coin = {'itemId': 995, 'name': 'Coins', 'quantity': 20, 'slot': 0}
                account = {'player': {'username': 'River Knight'}, 'lastUpdated': stamp,
                           'bank': {'items': [coin]}, 'inventory': [coin], 'sectionUpdated': {'bank': stamp},
                           'skills': {'ATTACK': {'level': 53, 'xp': 140000}},
                           'location': {'x': 3212, 'y': 3218, 'plane': 0, 'instanced': False}}
                (snapshots / 'river_knight.json').write_text(json.dumps(account), encoding='utf-8')
                data = json.loads(send('/api/data')[1])
                self.assertEqual(data['character_name'], 'River Knight')
                self.assertEqual(data['skills']['Attack']['level'], 53)
                self.assertEqual(data['bank'][0]['quantity'], 20)
                self.assertEqual(json.loads(send('/map/api/location')[1])['point'], [3212, 3218, 0])
                result = send('/api/state', 'POST', '{"manual":{"test:0":true}}')[0]
                self.assertEqual(result['status'], 200)
                self.assertEqual(json.loads((state/'state.json').read_text())['manual'], {'test:0': True})

    def test_commands_cannot_request_remote_urls_or_arbitrary_files(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            with rpc('--snapshot-dir', root/'empty', '--data-dir', root/'data') as send:
                for path in ('https://example.test/', '//example.test/', '/path\r\n', '/../../.git/config', '/osrs-dashboard/server.py'):
                    self.assertIn(send(path)[0]['status'], (400, 404))
                self.assertEqual(send('/api/data', 'PUT', '{}')[0]['status'], 405)
                self.assertEqual(send('/api/agent-chat', 'POST', '{}')[0]['status'], 404)

    def test_goal_deletion_requires_linked_character(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            state = root/'data'
            state.mkdir()
            goal = {'id': 'custom-'+'0'*32}
            (state/'custom-goals.json').write_text(json.dumps([goal]), encoding='utf-8')
            with rpc('--snapshot-dir', root/'empty', '--data-dir', state) as send:
                result, _ = send('/api/goals?id='+goal['id'], 'DELETE')
                self.assertEqual(result['status'], 409)
            self.assertEqual(json.loads((state/'custom-goals.json').read_text(encoding='utf-8')), [goal])

    def test_invalid_framing_is_rejected_without_reply(self):
        bad_inputs = (('eof', b'{"id":9,"method":"GET","path":"/"}', b'newline'),
                      ('limit', b'x'*(8*1024*1024+1), b'too large'))
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for label, raw, expected in bad_inputs:
                with self.subTest(label):
                    result = subprocess.run([sys.executable, '-B', str(ENTRY), '--snapshot-dir', str(root/'empty'),
                                             '--data-dir', str(root/'data')], input=raw, capture_output=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, b'')
                    self.assertIn(expected, result.stderr)


if __name__ == '__main__':
    unittest.main()
