import base64
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


PAYLOAD = Path(__file__).resolve().parents[1] / 'payload/osrs-dashboard'
# Stub the catalog boundary in the child so the real pipe routing can be verified without a network.
CHILD = '''
import sys
sys.path.insert(0, sys.argv.pop(1))
import desktop_bridge as bridge
prices = bridge.history_prices
state = 'idle'
def start(*, force=False):
    global state
    if force is True:
        state = 'checking'
def status():
    assert prices.CACHE_PATH.name == 'ge-grandexchange.json'
    return {'state': state, 'checkedAt': None, 'retryAfterSeconds': 0}
prices.start_price_refresh = start
prices.refresh_status = status
bridge.main()
'''


class GePricesBridgeTests(unittest.TestCase):
    def test_check_is_a_private_empty_request_and_does_not_require_a_profile(self):
        path = '/api/ge-prices'
        requests = [('GET', path, None), ('GET', path + '?account=fixture', None),
                    ('GET', path, '{}'), ('POST', path, '{"account":"fixture"}'),
                    ('POST', path, '[]'), ('POST', path + '?account=fixture', '{}'),
                    ('GET', path, None), ('POST', path, '{}'), ('GET', path, None),
                    ('GET', '/api/desktop-health', None)]
        frames = ''.join(json.dumps({'id': i, 'method': method, 'path': route, 'body': body}) + '\n'
                         for i, (method, route, body) in enumerate(requests))
        with TemporaryDirectory() as temp:
            root = Path(temp)
            result = subprocess.run([sys.executable, '-B', '-c', CHILD, str(PAYLOAD),
                                     '--snapshot-dir', str(root/'snapshots'), '--data-dir', str(root/'data'),
                                     '--no-gilded', '--offline-support'], input=frames, text=True,
                                    capture_output=True, timeout=10, check=True)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([frame['id'] for frame in replies], list(range(len(requests))))
        self.assertEqual([frame['status'] for frame in replies], [200, 400, 400, 400, 400, 400, 200, 200, 200, 200])
        for index, state in ((0, 'idle'), (6, 'idle'), (7, 'checking'), (8, 'checking')):
            self.assertEqual(json.loads(base64.b64decode(replies[index]['body'], validate=True)),
                             {'state': state, 'checkedAt': None, 'retryAfterSeconds': 0})


if __name__ == '__main__':
    unittest.main()
