const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const native = path.resolve(__dirname, '..');
const fixture = path.join(__dirname, 'fixtures', 'payload');

test('packager targets Windows x64 and stages resources/payload explicitly', () => {
  const { buildConfig } = require('../package.cjs');
  const config = buildConfig(['win32', 'x64', fixture]);
  assert.deepEqual(config, {platform:'win32', arch:'x64', payload:fixture, out:path.join(native,'dist')});
  assert.throws(() => buildConfig(['win32', 'arm64', fixture]), /windows.*x64/i);
  assert.throws(() => buildConfig(['darwin', 'universal', fixture]), /arm64.*x64/i);
});

test('packager fails early rather than creating a Windows artifact without Python', (t) => {
  const { checkPayload } = require('../package.cjs');
  const stage = fs.mkdtempSync(path.join(os.tmpdir(), 'osrs-missing-runtime-'));
  t.after(() => fs.rmSync(stage, {recursive:true, force:true}));
  fs.mkdirSync(path.join(stage, 'osrs-dashboard'));
  fs.copyFileSync(path.join(fixture, 'osrs-dashboard', 'desktop_bridge.py'), path.join(stage, 'osrs-dashboard', 'desktop_bridge.py'));
  assert.throws(() => checkPayload({platform:'win32', payload:stage}), /runtime.*python\.exe/i);
  assert.doesNotThrow(() => checkPayload({platform:'darwin', payload:stage}));
  assert.throws(() => checkPayload({platform:'darwin', payload:native}), /desktop_bridge\.py/i);
});

test('packaging stages the updater next to, not inside, the native sources and leaves out tests', async (t) => {
  const { stageProgram } = require('../package.cjs');
  const dist = path.join(native,'dist');
  fs.mkdirSync(dist, {recursive:true});
  const stage = fs.mkdtempSync(path.join(dist, 'package-test-'));
  t.after(() => fs.rmSync(stage, {recursive:true, force:true}));
  const staged = await stageProgram(stage);
  assert.equal(staged, path.join(stage, 'app'));
  const manifest = JSON.parse(fs.readFileSync(path.join(staged,'package.json'), 'utf8'));
  assert.equal(manifest.main, 'native/main.cjs');
  assert.ok(fs.existsSync(path.join(staged, manifest.main)));
  assert.ok(!fs.existsSync(path.join(staged, 'native', 'test')));
  assert.ok(!fs.existsSync(path.join(staged, 'updates', 'updater.test.cjs')));
  if (fs.existsSync(path.join(native, '../updates/updater.cjs'))) assert.ok(fs.existsSync(path.join(staged, 'updates', 'updater.cjs')));
});
