from contextlib import closing
import http.client
import threading
import time
from types import SimpleNamespace
import unittest

from presence_receiver import MAX_SESSIONS, TTL_SECONDS, PresenceReceiver
from receiver import PRESENCE, WRITE_HEADER, Receiver

WRITE = 'w' * 43
COUNT = 'c' * 43


def heartbeat(index):
    return f'{{"session_id":"{index:032x}"}}'.encode('ascii')


class PresenceReceiverTests(unittest.TestCase):
    def test_capacity_allows_refreshes_but_refuses_new_sessions(self):
        now = 0
        state = PresenceReceiver(WRITE, COUNT, clock=lambda: now)
        for i in range(MAX_SESSIONS):
            self.assertEqual(state.heartbeat(heartbeat(i), WRITE), 204)
        self.assertEqual(state.count(COUNT), (200, 4096))
        now = 1
        self.assertEqual(state.heartbeat(heartbeat(0), WRITE), 204)
        self.assertEqual(state.heartbeat(heartbeat(MAX_SESSIONS), WRITE), 503)
        now = TTL_SECONDS
        self.assertEqual(state.count(COUNT), (200, 1))
        self.assertEqual(state.heartbeat(heartbeat(MAX_SESSIONS), WRITE), 204)
        now = TTL_SECONDS + 1
        self.assertEqual(state.count(COUNT), (200, 1))
        self.assertEqual(state.count(WRITE), (403, None))
        self.assertEqual(state.heartbeat(heartbeat(0), COUNT), 403)

    def test_origin_idle_poll_physically_reclaims_expired_sessions_without_a_count(self):
        now = 0
        state = PresenceReceiver(WRITE, COUNT, clock=lambda: now)
        args = SimpleNamespace(port=0, workers=1, idle_timeout=1, connection_deadline=2)
        with Receiver(args, None, None, state) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                port = server.server_address[1]
                with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=1)) as connection:
                    connection.request('POST', PRESENCE, heartbeat(0),
                                       {WRITE_HEADER: WRITE, 'Content-Type': 'application/json'})
                    with connection.getresponse() as response:
                        self.assertEqual(response.status, 204)
                # Inspect storage directly so a read cannot prune on behalf of the idle poll.
                with state._lock:
                    self.assertEqual(len(state._sessions), 1)
                now = TTL_SECONDS
                deadline = time.monotonic() + 3
                while True:
                    with state._lock:
                        if not state._sessions:
                            break
                    self.assertLess(time.monotonic(), deadline, 'idle poll did not reclaim session')
                    time.sleep(0.02)
            finally:
                server.shutdown()
                thread.join()
