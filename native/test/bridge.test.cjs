const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const payload = path.join(__dirname, 'fixtures', 'payload');

function start(t, options) {
  const { startBridge } = require('../bridge.cjs');
  const bridge = startBridge(payload, options);
  t.after(() => bridge.close());
  return bridge;
}

test('real stdio child preserves query and UTF-8 POST data while matching response ids', async (t) => {
  const bridge = start(t);
  const [a, b] = await Promise.all([
    bridge.request('GET', '/api/wiki?title=Caf%C3%A9', null),
    bridge.request('POST', '/api/state', '{"name":"Café 🗺"}'),
  ]);
  assert.deepEqual(JSON.parse(a.body.toString()), {method: 'GET', path: '/api/wiki?title=Caf%C3%A9', body: null});
  assert.deepEqual(JSON.parse(b.body.toString()), {method: 'POST', path: '/api/state', body: '{"name":"Café 🗺"}'});
  assert.equal(a.status, 200);
  assert.equal(b.headers['Content-Type'], 'application/json');
});

test('a child exit rejects pending requests and future writes', async (t) => {
  const bridge = start(t);
  await assert.rejects(bridge.request('GET', '/crash', null), /bridge exited/i);
  await assert.rejects(bridge.request('GET', '/', null), /bridge exited/i);
});

test('a slow request times out without breaking subsequent requests', async (t) => {
  const bridge = start(t, {timeoutMs: 1000});
  await assert.rejects(bridge.request('GET', '/wait', null), /timed out/i);
  assert.equal((await bridge.request('GET', '/', null)).status, 200);
});

test('isolated smoke tests pass explicit locations to the child', async (t) => {
  const data = '/temporary/isolated/data';
  const snapshot = '/temporary/isolated/snapshot';
  const bridge = start(t, {isolated: {data, snapshot}});
  const reply = await bridge.request('GET', '/api/desktop-health', null);
  assert.deepEqual(JSON.parse(reply.body.toString()), ['--data-dir', data, '--snapshot-dir', snapshot]);
});

test('Windows uses only bundled Python; macOS prefers bundled then system Python', () => {
  const { pythonPath } = require('../bridge.cjs');
  assert.equal(pythonPath(payload, 'win32', () => false), path.join(payload, 'runtime', 'python.exe'));
  assert.equal(pythonPath(payload, 'darwin', () => false), '/usr/bin/python3');
  assert.equal(pythonPath(payload, 'darwin', () => true), path.join(payload, 'runtime', 'bin', 'python3'));
});
