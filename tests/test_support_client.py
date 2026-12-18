import json
from io import BytesIO
from pathlib import Path
import ssl
import sys
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'payload/osrs-dashboard'))
import support_client as support


class SupportClientTest(unittest.TestCase):
    def setUp(self):
        self.character = {'character_name': 'River Knight'}
        self.source = Mock(return_value=self.character)
        self.client = support.SupportClient('0.1.2', self.source)
        upload_patch = patch('support_client._post', create=True)
        self.upload = upload_patch.start()
        self.upload.return_value = None
        self.addCleanup(upload_patch.stop)

    def test_default_off_blocks_reads_and_uploads(self):
        for attempt in (self.client.preview, lambda: self.client.submit('preview', confirmed=True)):
            with self.assertRaises(support.ConsentRequired):
                attempt()
        self.source.assert_not_called()
        self.upload.assert_not_called()
        self.assertFalse(self.client.enabled)

    def test_consent_is_literal_and_revocation_invalidates_preview(self):
        with self.assertRaises(TypeError):
            self.client.set_enabled('true')
        self.client.set_enabled(True)
        self.assertTrue(self.client.enabled)
        preview = self.client.preview()
        self.client.set_enabled(False)
        with self.assertRaises(support.ConsentRequired):
            self.client.submit(preview.id, confirmed=True)
        self.client.set_enabled(True)
        with self.assertRaises(support.InvalidPreview):
            self.client.submit(preview.id, confirmed=True)
        self.upload.assert_not_called()

    def test_preview_projects_linked_dashboard_fields_without_free_text(self):
        coin = {'itemId': 995, 'name': 'SECRET-item-name', 'quantity': 20, 'token': 'SECRET-token'}
        self.character.update({
            'skills': {'Attack': {'level': 53, 'xp': 140000, 'extra': 'SECRET-skill'},
                       'SECRET': {'level': 1, 'xp': 0}, 'Mining': {'level': True, 'xp': 0}},
            'quests': {'completed': ['SECRET-quest-name'], 'inProgress': [], 'questPoints': 1},
            'bank': [{'id': 995, 'quantity': 30, 'name': 'SECRET-bank-name'}],
            'bank_file': '/home/SECRET/.runelite/settings.properties',
            'diagnostics': {'logs': 'SECRET-log'},
            'snapshot': {'source': 'Gilded Spade Sync', 'status': 'live', 'sections': {
                'player': {'username': 'SECRET-rsn', 'combatLevel': 40, 'members': True, 'world': 333},
                'inventory': [dict(coin, slot=3)],
                'equipment': {'AMMO': coin, 'SECRET-slot': coin},
                'location': {'x': 123, 'y': 555}, 'accountHash': 'SECRET-hash',
            }},
            'history': 'SECRET-history', 'avatar_revision': 'SECRET-avatar', 'goals': 'SECRET-goals',
        })
        self.client.set_enabled(True)
        preview = self.client.preview()
        report = json.loads(preview.text)
        self.assertEqual(set(report), {'schema', 'version', 'platform', 'generatedAt', 'profile', 'diagnostics'})
        self.assertEqual(report['schema'], 1)
        self.assertEqual(report['version'], '0.1.2')
        self.assertRegex(report['generatedAt'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.assertNotIn('SECRET', preview.text)
        self.assertNotIn('River Knight', preview.text)
        self.assertEqual(report['profile'], {
            'player': {'combatLevel': 40, 'members': True},
            'skills': {'Attack': {'level': 53, 'xp': 140000}},
            'quests': {'completed': 1, 'inProgress': 0, 'questPoints': 1},
            'bank': [{'id': 995, 'quantity': 30}],
            'inventory': [{'id': 995, 'quantity': 20, 'slot': 3}],
            'equipment': {'AMMO': {'id': 995, 'quantity': 20}},
        })
        self.assertEqual(report['diagnostics'], {'captureStatus': 'live', 'captureSource': 'Gilded Spade Sync'})
        self.upload.assert_not_called()

    def test_capture_is_bounded_even_for_large_local_collections(self):
        self.character.update(bank=[{'id': 1, 'quantity': 1}] * 10000,
                              quests={'completed': ['quest'] * 10000},
                              snapshot={'status': 'SECRET-status', 'source': 'SECRET-source'})
        self.client.set_enabled(True)
        preview = self.client.preview()
        report = json.loads(preview.text)
        self.assertEqual(len(report['profile']['bank']), 2048)
        self.assertEqual(report['profile']['quests']['completed'], 512)
        self.assertEqual(report['diagnostics'], {'captureStatus': 'unavailable', 'truncated': ['bank', 'quests.completed']})
        self.assertLess(len(preview.text.encode()), 256 * 1024)

    def test_no_linked_character_fails_closed(self):
        self.character.clear()
        self.client.set_enabled(True)
        with self.assertRaisesRegex(support.ReportUnavailable, 'Link a RuneLite character'):
            self.client.preview()
        self.upload.assert_not_called()

    def test_invalid_version_is_not_echoed_into_a_report(self):
        with self.assertRaisesRegex(ValueError, 'Invalid dashboard version'):
            support.SupportClient('0.1.2 /private/SECRET', self.source)

    def test_submit_uses_exact_preview_bytes_once_without_rereading_data(self):
        self.client.set_enabled(True)
        preview = self.client.preview()
        self.character['bank'] = [{'id': 42, 'quantity': 1}]
        for token, confirmation in ((preview.id, 1), ('bad-id', True), (preview.id, False)):
            with self.assertRaises(support.InvalidPreview):
                self.client.submit(token, confirmed=confirmation)
        self.upload.assert_not_called()
        self.client.submit(preview.id, confirmed=True)
        self.upload.assert_called_once_with(preview.text.encode('utf-8'))
        self.source.assert_called_once_with()
        with self.assertRaises(support.InvalidPreview):
            self.client.submit(preview.id, confirmed=True)

    def test_new_preview_replaces_old_and_expires_at_deadline(self):
        self.client.set_enabled(True)
        with patch('support_client.monotonic', return_value=100) as clock:
            old = self.client.preview()
            new = self.client.preview()
            self.assertRegex(new.id, r'^[A-Za-z0-9_-]{43}$')
            self.assertNotEqual(old.id, new.id)
            with self.assertRaises(support.InvalidPreview):
                self.client.submit(old.id, confirmed=True)
            clock.return_value += support.PREVIEW_TTL_SECONDS
            with self.assertRaises(support.InvalidPreview):
                self.client.submit(new.id, confirmed=True)
        self.upload.assert_not_called()

    def test_concurrent_confirmation_cannot_replay_pending_upload(self):
        self.client.set_enabled(True)
        preview = self.client.preview()
        started, finish = Event(), Event()
        outcome = []

        def upload(_):
            started.set()
            if not finish.wait(3):
                raise TimeoutError('Test upload did not finish')

        def submit():
            try:
                outcome.append(self.client.submit(preview.id, confirmed=True))
            except Exception as error:
                outcome.append(error)

        self.upload.side_effect = upload
        worker = Thread(target=submit)
        worker.start()
        try:
            self.assertTrue(started.wait(3))
            with self.assertRaises(support.InvalidPreview):
                self.client.submit(preview.id, confirmed=True)
        finally:
            finish.set()
            worker.join(3)
        self.assertEqual(outcome, [None])
        self.upload.assert_called_once()


class HTTPSTest(unittest.TestCase):
    def setUp(self):
        self.client = support.SupportClient('0.1.2', lambda: {'character_name': 'River Knight'})
        self.client.set_enabled(True)
        self.preview = self.client.preview()
        self.socket = Mock(spec=['sendall', 'makefile', 'close'])
        self.connections = []
        self.connect_error = None

        def connect(conn):
            self.connections.append(conn)
            if self.connect_error:
                raise self.connect_error
            conn.sock = self.socket

        connect_patch = patch('http.client.HTTPSConnection.connect', connect)
        connect_patch.start()
        self.addCleanup(connect_patch.stop)
        # If the production code ever tries another transport, fail rather than opening a socket.
        socket_patch = patch('socket.socket', side_effect=AssertionError('Unexpected real network use'))
        socket_patch.start()
        self.addCleanup(socket_patch.stop)

    def respond(self, header):
        self.socket.makefile.return_value = BytesIO(header)

    def submit(self):
        return self.client.submit(self.preview.id, confirmed=True)

    def test_one_verified_https_post_sends_preview_bytes_to_fixed_url(self):
        receipt = '00000000-0000-4000-8000-000000000001'
        ack = json.dumps({'receipt':receipt}).encode('ascii')
        self.respond(b'HTTP/1.1 201 Created\r\nContent-Length: '+str(len(ack)).encode()+b'\r\n\r\n'+ack)
        self.assertEqual(self.submit(), receipt)
        self.assertEqual(len(self.connections), 1)
        connection = self.connections[0]
        self.assertEqual(connection.host, 'api.forsythdevelopment.com')
        self.assertEqual(connection.port, 443)
        self.assertGreater(connection.timeout, 0)
        self.assertLessEqual(connection.timeout, 15)
        self.assertTrue(connection._context.check_hostname)
        self.assertEqual(connection._context.verify_mode, ssl.CERT_REQUIRED)
        wire = b''.join(call.args[0] for call in self.socket.sendall.call_args_list)
        head, body = wire.split(b'\r\n\r\n', 1)
        self.assertEqual(head.split(b'\r\n')[0], b'POST /v1/osrs-dashboard/support HTTP/1.1')
        self.assertIn(b'Host: api.forsythdevelopment.com', head)
        self.assertIn(b'Content-Type: application/json', head)
        self.assertNotIn(b'Authorization:', head)
        self.assertNotIn(b'Cookie:', head)
        self.assertEqual(body, self.preview.text.encode('utf-8'))

    def test_redirect_is_visible_failure_and_single_use(self):
        self.respond(b'HTTP/1.1 307 Temporary Redirect\r\nLocation: https://other.example/SECRET\r\n\r\n')
        with self.assertRaisesRegex(support.UploadFailed, r'HTTP 307') as caught:
            self.submit()
        self.assertNotIn('SECRET', str(caught.exception))
        with self.assertRaises(support.InvalidPreview):
            self.submit()
        self.assertEqual(len(self.connections), 1)

    def test_server_rejection_does_not_expose_remote_text(self):
        self.respond(b'HTTP/1.1 429 SECRET\r\nContent-Length: 6\r\n\r\nSECRET')
        with self.assertRaisesRegex(support.UploadFailed, r'HTTP 429') as caught:
            self.submit()
        self.assertNotIn('SECRET', str(caught.exception))
        self.assertEqual(len(self.connections), 1)

    def test_tls_failure_is_visible_without_retries_or_replay(self):
        self.connect_error = ssl.SSLCertVerificationError('SECRET')
        with self.assertRaisesRegex(support.UploadFailed, 'Upload failed') as caught:
            self.submit()
        self.assertNotIn('SECRET', str(caught.exception))
        with self.assertRaises(support.InvalidPreview):
            self.submit()
        self.assertEqual(len(self.connections), 1)
