import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import struct
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
import zlib
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / 'payload/osrs-dashboard/desktop_bridge.py'


@contextmanager
def rpc(*args, gilded_ports=()):
    entry = [str(ENTRY), '--no-gilded'] if not gilded_ports else [
        '-c', 'import sys; sys.path.insert(0,sys.argv.pop(1)); import desktop_bridge as d; '
              'd.dashboard.gilded.PORTS=tuple(map(int,sys.argv.pop(1).split(","))); d.main()', str(ENTRY.parent), ','.join(map(str,gilded_ports))]
    with subprocess.Popen([sys.executable, '-B', *entry, *map(str, args)],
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
    def test_support_settings_are_off_until_opted_in_and_previews_revoke(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            captures = root/'snapshots'
            captures.mkdir()
            stamp = datetime.now(timezone.utc).isoformat()
            (captures/'river_knight.json').write_text(json.dumps({'lastUpdated':stamp,
                'player':{'username':'River Knight'},'skills':{'ATTACK':{'level':53,'xp':140000}}}),encoding='utf-8')
            with rpc('--snapshot-dir',captures,'--data-dir',root/'data','--app-version','7.8.9') as send:
                self.assertEqual(json.loads(send('/api/settings')[1]), {'version':'7.8.9','shareSupport':False})
                self.assertEqual(send('/api/support/preview','POST','{}')[0]['status'], 403)
                self.assertEqual(send('/api/settings','POST','{"shareSupport":true}')[0]['status'], 200)
                meta, data = send('/api/support/preview','POST','{}')
                self.assertEqual(meta['status'],200)
                preview = json.loads(data)
                self.assertEqual(json.loads(preview['report'])['profile']['skills']['Attack']['level'],53)
                self.assertEqual(send('/api/support/discard','POST',json.dumps({'id':preview['id']}))[0]['status'],200)
                self.assertEqual(send('/api/support/submit','POST',json.dumps({'id':preview['id']}))[0]['status'],409)
                self.assertEqual(send('/api/settings','POST','{"shareSupport":false}')[0]['status'],200)
                self.assertEqual(send('/api/support/submit','POST',json.dumps({'id':preview['id']}))[0]['status'],403)

    def test_support_opt_in_survives_restart_but_preview_does_not(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            snap, state = root/'snapshots', root/'data'
            snap.mkdir()
            stamp = datetime.now(timezone.utc).isoformat()
            (snap/'river_knight.json').write_text(json.dumps({'lastUpdated':stamp,
                'player':{'username':'River Knight'}}),encoding='utf-8')
            args = ('--snapshot-dir',snap,'--data-dir',state)
            with rpc(*args) as send:
                self.assertFalse(json.loads(send('/api/settings')[1])['shareSupport'])
                self.assertEqual(send('/api/settings','POST','{"shareSupport":true}')[0]['status'],200)
                prior = json.loads(send('/api/support/preview','POST','{}')[1])
            with rpc(*args) as send:
                self.assertTrue(json.loads(send('/api/settings')[1])['shareSupport'])
                self.assertEqual(send('/api/support/submit','POST',json.dumps({'id':prior['id']}))[0]['status'],409)
                self.assertEqual(send('/api/settings','POST','{"shareSupport":false}')[0]['status'],200)
            with rpc(*args) as send:
                self.assertFalse(json.loads(send('/api/settings')[1])['shareSupport'])
            (state/'support-preferences.json').write_text('{"shareSupport":"true"}',encoding='utf-8')
            with rpc(*args) as send:
                self.assertFalse(json.loads(send('/api/settings')[1])['shareSupport'])

    def test_profile_picture_is_local_validated_and_persists(self):
        def chunk(name, body):
            return struct.pack('>I', len(body)) + name + body + struct.pack('>I', zlib.crc32(name+body))
        header = struct.pack('>IIBBBBB', 192,192,8,6,0,0,0)
        scanlines = (b'\0' + b'\xf0\xf0\x00\xff'*192)*192
        picture = b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',header)+chunk(b'IDAT',zlib.compress(scanlines))+chunk(b'IEND',b'')
        payload = json.dumps({'png':base64.b64encode(picture).decode('ascii')})
        with TemporaryDirectory() as temp:
            root = Path(temp)
            captures = root/'snapshots'
            captures.mkdir()
            state = root/'data'
            with rpc('--snapshot-dir',captures,'--data-dir',state) as send:
                self.assertEqual(send('/api/avatar','POST',payload)[0]['status'], 409)
                stamp = datetime.now(timezone.utc).isoformat()
                (captures/'river_knight.json').write_text(json.dumps({'lastUpdated':stamp,
                    'player':{'username':'River Knight'}}),encoding='utf-8')
                self.assertEqual(json.loads(send('/api/data')[1])['character_name'], 'River Knight')
                self.assertEqual(send('/api/avatar','POST','{"png":"invalid"}')[0]['status'], 400)
                result, body = send('/api/avatar','POST',payload)
                self.assertEqual(result['status'], 200)
                revision = json.loads(body)['revision']
                self.assertEqual(json.loads(send('/api/data')[1])['avatar_revision'], revision)
                self.assertEqual(send('/api/avatar','POST','{"png":"invalid"}')[0]['status'], 400)
                head, png = send('/api/avatar?revision='+revision)
                self.assertEqual(head['headers']['content-type'], 'image/png')
                self.assertEqual(png, picture)
            with rpc('--snapshot-dir',captures,'--data-dir',state) as send:
                self.assertEqual(send('/api/avatar')[1], picture)

    def test_native_defaults_use_gilded_and_keep_snapshot_location(self):
        sys.path.insert(0, str(ENTRY.parent/'vendor'))
        from websockets.sync.server import serve
        from websockets.typing import Origin

        def responder(connection, incomplete=False):
            name = 'River Knight'
            for raw in connection:
                req = json.loads(raw)
                kind = req['type']
                data = {
                    'GET_QUESTS': ('QUEST_DATA', {'username':name, 'quests':[{'name':"Cook's Assistant", 'state':'FINISHED'}], 'questPoints':1}),
                    'GET_STATS': ('STATS_DATA', {} if incomplete else {'skills': {'Attack': {'level': 58, 'xp': 200000}}}),
                    'GET_INVENTORY': ('INVENTORY_DATA', [{'id':995, 'name':'Coins', 'quantity':10, 'slot':0}]),
                    'GET_EQUIPMENT': ('EQUIPMENT_DATA', []),
                    'GET_WORLD_LOCATION': ('WORLD_LOCATION_DATA', {'x':3200,'y':3200,'plane':0}),
                    'GET_BANK_LAYOUT': ('BANK_LAYOUT_DATA', {'bankOpen':True,'items':[{'id':995,'name':'Coins','quantity':200,'slot':0}]}),
                    'GET_ALL_DATA': ('ALL_DATA', {'username':name,'combatLevel':29 if incomplete else 40}),
                }[kind]
                connection.send(json.dumps({'type':data[0],'data':data[1],'sequenceId':req['sequenceId']}))

        origins = [Origin('http://localhost:3000')]
        with (TemporaryDirectory() as temp,
              serve(lambda conn:responder(conn, incomplete=True), '127.0.0.1', 0, origins=origins) as first,
              serve(responder, '127.0.0.1', 0, origins=origins) as second):
            workers = [Thread(target=server.serve_forever, daemon=True) for server in (first,second)]
            for worker in workers:
                worker.start()
            try:
                root = Path(temp)
                snap = root/'snapshots'
                snap.mkdir()
                stamp = datetime.now(timezone.utc).isoformat()
                (snap/'river_knight.json').write_text(json.dumps({'lastUpdated':stamp,
                    'player':{'username':'River Knight'}, 'skills':{'ATTACK':{'level':53,'xp':140000}},
                    'location':{'x':3212,'y':3218,'plane':0,'instanced':False}}), encoding='utf-8')
                ports = tuple(server.socket.getsockname()[1] for server in (first,second))
                with rpc('--snapshot-dir', snap, '--data-dir', root/'data', gilded_ports=ports) as send:
                    end = monotonic()+8
                    while monotonic()<end:
                        data = json.loads(send('/api/data')[1])
                        if data['snapshot'].get('source') == 'Gilded Spade Sync':
                            break
                        sleep(0.1)
                    self.assertEqual(data['snapshot'].get('source'), 'Gilded Spade Sync')
                    self.assertEqual(data['skills']['Attack']['level'], 58)
                    self.assertEqual(data['bank'][0]['quantity'], 200)
                    self.assertEqual(data['snapshot']['sections']['inventory'][0]['quantity'], 10)
                    self.assertEqual(data['snapshot']['sections']['player']['combatLevel'], 40)
                    self.assertEqual(json.loads(send('/map/api/location')[1])['point'], [3212,3218,0])
            finally:
                for server,worker in zip((first,second),workers):
                    server.shutdown()
                    worker.join(timeout=3)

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
                self.assertNotIn(b'onclick="load()"', body)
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

    def test_map_omits_requested_intro_and_coverage_without_removing_controls(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            with rpc('--snapshot-dir', root/'empty', '--data-dir', root/'data') as send:
                status, markup = send('/map/')
                self.assertEqual(status['status'],200)
                for removed in ('Data coverage','The RSMap terrain snapshot omits map icons','Routes use the backend',
                                'Where are you going?','The route starts from your character'):
                    self.assertNotIn(removed, markup.decode('utf-8'))
                for control in (b'id="route-form"',b'id="route-status"',b'id="end-x"',b'id="find-route"',b'id="search"'):
                    self.assertIn(control,markup)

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
