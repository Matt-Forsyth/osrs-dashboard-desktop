'use strict';

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { createHash, generateKeyPairSync, sign } = require('node:crypto');
const { mkdtemp, readFile, readdir, rm, writeFile } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { test } = require('node:test');

const repo = 'Matt-Forsyth/osrs-dashboard-desktop';
const latest = `https://api.github.com/repos/${repo}/releases/latest`;
const base = `https://github.com/${repo}/releases/download/v1.10.0`;
const { privateKey, publicKey } = generateKeyPairSync('ed25519'); // Ephemeral test key only.
const config = { enabled: true, source: 'github', publicKeySpkiBase64: publicKey.export({ type: 'spki', format: 'der' }).toString('base64') };
const bytes = Buffer.from('fake installer; no executable code');

async function fixture(t, options = {}) {
  const dir = await mkdtemp(join(tmpdir(), 'dashboard-updates-test-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const name = options.name ?? 'Dashboard Setup.exe';
  const url = `${base}/${encodeURIComponent(name)}`;
  const asset = { platform: options.os ?? 'win32', arch: options.assetArch ?? 'x64', name, url, size: bytes.length,
    sha256: createHash('sha256').update(bytes).digest('hex') };
  const manifest = { schema: 1, repo, version: '1.10.0', assets: [asset] };
  const calls = [], prompts = [], opened = [], warnings = [];
  const args = {
    app: { getVersion: () => '1.9.9', getPath: key => { assert.equal(key, 'downloads'); return dir; } },
    dialog: { showMessageBox: async opts => { prompts.push(opts); return { response: 0 }; } },
    shell: { openPath: async file => { opened.push({ file, bytes: await readFile(file) }); return ''; } },
    platform: options.os ?? 'win32', arch: 'x64', config, warn: msg => warnings.push(msg),
    markDownloaded: async (file, source) => {
      assert.equal(source, url);
      assert.equal(file.endsWith('.part'), true);
      assert.deepEqual(await readFile(file), bytes);
    },
    fetch: async (target, req) => {
      calls.push(target);
      assert.equal(req.redirect, 'manual');
      assert.equal(Object.keys(req.headers).some(key => /authorization|cookie/i.test(key)), false);
      if (target === latest) return Response.json({ tag_name: 'v1.10.0', draft: false, prerelease: false });
      const raw = Buffer.from(JSON.stringify(manifest));
      if (target === `${base}/update-manifest.json`) return new Response(raw);
      if (target === `${base}/update-manifest.sig`) return new Response(sign(null, raw, privateKey));
      if (target === url) return new Response(bytes);
      throw new Error('unexpected network request');
    }
  };
  return { args, dir, calls, prompts, opened, warnings, manifest, asset, url };
}

test('verifies a signed GitHub release and opens only the staged bytes after consent', async t => {
  const f = await fixture(t);
  const { runUpdateCheck } = require('./updater.cjs');
  assert.equal(await runUpdateCheck(f.args), 'opened');
  assert.deepEqual(f.calls, [latest, `${base}/update-manifest.json`, `${base}/update-manifest.sig`, f.url]);
  assert.equal(f.prompts.length, 2);
  assert.deepEqual(f.opened[0].bytes, bytes);
  assert.equal(f.opened[0].file.startsWith(`${f.dir}${require('node:path').sep}`), true);
  assert.deepEqual(f.warnings, []);
});

const run = args => require('./updater.cjs').runUpdateCheck(args);

test('supports a signed Windows portable ZIP with consent before opening it', async t => {
  const f = await fixture(t, {name: 'OSRS-Dashboard-win32-x64.zip'});
  assert.equal(await run(f.args), 'opened');
  assert.equal(f.prompts.length, 2);
  assert.ok(f.opened[0].file.endsWith('.zip'));
});

test('Electron entry point does not check for updates in development', async () => {
  const { startUpdates } = require('./updater.cjs');
  const whenReady = () => assert.fail('inactive build must not wait or require Electron');
  assert.equal(await startUpdates({ app: { isPackaged: false, whenReady } }), 'disabled');
});

test('manual update checks retry and share any in-progress startup check', async () => {
  const {createUpdateController} = require('./updater.cjs');
  let calls = 0;
  const finishes = [];
  const run = createUpdateController(() => new Promise(resolve => {calls++; finishes.push(resolve);}));
  const first = run();
  const same = run({manual:true});
  await Promise.resolve();
  assert.equal(calls,1);
  finishes.shift()('current');
  assert.equal(await first,'current');
  assert.equal(await same,'current');
  assert.equal(await run(),'current');
  assert.equal(calls,1);
  const second = run({manual:true});
  await Promise.resolve();
  assert.equal(calls,2);
  finishes.shift()('unavailable');
  assert.equal(await second,'unavailable');
});

test('automatic path stages a verified ZIP for full installation without shell opening it', async t => {
  const f = await fixture(t,{name:'OSRS-Dashboard-win32-x64.zip'});
  f.args.app.getPath = key => { assert.equal(key,'userData'); return f.dir; };
  let staged;
  f.args.install = async details => { staged = details; };
  let marked;
  f.args.markDownloaded = async (file,url) => {marked = file; assert.equal(url,f.url);};
  assert.equal(await run(f.args),'install-ready');
  assert.equal(staged.version,'1.10.0');
  assert.equal(marked,staged.file);
  assert.equal(staged.asset.sha256,f.asset.sha256);
  assert.deepEqual(await readFile(staged.file),bytes);
  assert.equal(f.opened.length,0);
  assert.equal(f.prompts.length,0);
});

test('automatic path never hands a wrong digest or non-portable installer to the helper', async t => {
  const wrong = await fixture(t,{name:'OSRS-Dashboard-win32-x64.zip'});
  wrong.args.app.getPath=()=>wrong.dir;
  wrong.manifest.assets[0].sha256 = '0'.repeat(64);
  wrong.args.install=()=>assert.fail('wrong digest cannot reach installer');
  assert.equal(await run(wrong.args),'unavailable');
  const executable=await fixture(t);
  executable.args.install=()=>assert.fail('only a portable ZIP can reach installer');
  assert.equal(await run(executable.args),'no-asset');
});

test('the shipped update channel is public GitHub with no mirror', () => {
  const config = require('./update-config.json');
  assert.equal(config.source, 'github');
  assert.equal(config.enabled, true);
  assert.equal(config.mirrorBase, null);
  assert.equal(Buffer.from(config.publicKeySpkiBase64, 'base64').length, 44);
});

test('macOS uses a signed universal DMG served via the GitHub CDN', async t => {
  const f = await fixture(t, { os: 'darwin', assetArch: 'universal', name: 'Dashboard.dmg' });
  const original = f.args.fetch;
  const cdn = 'https://release-assets.githubusercontent.com/github-production-release-asset/a?signature=placeholder';
  f.args.fetch = (url, opts) => url === f.url ? Response.redirect(cdn) : url === cdn ? new Response(bytes) : original(url, opts);
  assert.equal(await run(f.args), 'opened');
  assert.deepEqual(f.opened[0].bytes, bytes);
});

test('ignores a release that is not newer', async t => {
  const f = await fixture(t);
  f.args.app.getVersion = () => '1.10.1';
  assert.equal(await run(f.args), 'current');
  assert.deepEqual(f.calls, [latest]);
  assert.deepEqual(f.prompts, []);
});

test('does not request metadata when the pin is missing', async t => {
  const f = await fixture(t);
  f.args.config = { enabled: true };
  assert.equal(await run(f.args), 'unavailable');
  assert.deepEqual(f.calls, []);
});

test('rejects manifest signed by an unpinned key before showing anything', async t => {
  const f = await fixture(t);
  const foreign = generateKeyPairSync('ed25519').publicKey.export({ type: 'spki', format: 'der' });
  f.args.config = { ...config, publicKeySpkiBase64: foreign.toString('base64') };
  assert.equal(await run(f.args), 'unavailable');
  assert.deepEqual(f.prompts, []);
  assert.deepEqual(await readdir(f.dir), []);
});

test('rejects signed manifests with different versions', async t => {
  const f = await fixture(t);
  f.manifest.version = '1.11.0';
  assert.equal(await run(f.args), 'unavailable');
  assert.deepEqual(f.prompts, []);
});

test('rejects even a signed artifact URL outside the exact repository and tag', async t => {
  const f = await fixture(t);
  f.asset.url = `${f.url}?different=1`;
  assert.equal(await run(f.args), 'unavailable');
  assert.deepEqual(f.prompts, []);
});

test('rejects Windows device filenames', async t => {
  const f = await fixture(t, { name: 'NUL.exe' });
  assert.equal(await run(f.args), 'unavailable');
  assert.deepEqual(f.prompts, []);
});

test('rejects CDN lookalikes without sending a request to them', async t => {
  const f = await fixture(t);
  const original = f.args.fetch;
  f.args.fetch = (url, opts) => url === f.url
    ? Response.redirect('https://release-assets.githubusercontent.com.example.org/download') : original(url, opts);
  assert.equal(await run(f.args), 'unavailable');
  assert.match(f.warnings[0], /untrusted release redirect/);
  assert.deepEqual(await readdir(f.dir), []);
});

test('rejects digest mismatch and removes the staged installer', async t => {
  const f = await fixture(t);
  f.asset.sha256 = 'a'.repeat(64);
  assert.equal(await run(f.args), 'unavailable');
  assert.equal(f.prompts.length, 1);
  assert.deepEqual(f.opened, []);
  assert.deepEqual(await readdir(f.dir), []);
});

test('rejects response bodies larger than the signed length', async t => {
  const f = await fixture(t);
  f.asset.size--;
  assert.equal(await run(f.args), 'unavailable');
  assert.match(f.warnings[0], /exceeds signed size/);
  assert.deepEqual(await readdir(f.dir), []);
});

test('leaves verified bytes staged without opening when the second prompt is declined', async t => {
  const f = await fixture(t);
  const show = f.args.dialog.showMessageBox;
  f.args.dialog.showMessageBox = async options => { await show(options); return { response: f.prompts.length - 1 }; };
  assert.equal(await run(f.args), 'staged');
  const [folder] = await readdir(f.dir);
  assert.deepEqual(await readFile(join(f.dir, folder, f.asset.name)), bytes);
  assert.deepEqual(f.opened, []);
});

test('discards the file if the OS download provenance cannot be set', async t => {
  const f = await fixture(t);
  f.args.markDownloaded = async () => { throw new Error('provenance unavailable'); };
  assert.equal(await run(f.args), 'unavailable');
  assert.equal(f.prompts.length, 1);
  assert.deepEqual(await readdir(f.dir), []);
});

test('does not open a staged file mutated while the consent dialog is visible', async t => {
  const f = await fixture(t);
  const show = f.args.dialog.showMessageBox;
  f.args.dialog.showMessageBox = async options => {
    await show(options);
    if (f.prompts.length === 2) {
      const [folder] = await readdir(f.dir);
      await writeFile(join(f.dir, folder, f.asset.name), Buffer.alloc(bytes.length));
    }
    return { response: 0 };
  };
  assert.equal(await run(f.args), 'unavailable');
  assert.deepEqual(f.opened, []);
  assert.deepEqual(await readdir(f.dir), []);
});

const mirror = 'http://100.64.10.20:8080/osrs-dashboard-desktop/';

test('a configured private mirror serves the same signed release without contacting GitHub', async t => {
  const f = await fixture(t);
  f.args.config = { ...config, source: 'tailscale', mirrorBase: mirror };
  const original = f.args.fetch;
  const mirrorCalls = [];
  const localAsset = `${mirror}v1.10.0/${encodeURIComponent(f.asset.name)}`;
  f.args.fetch = async (target, req) => {
    mirrorCalls.push(target);
    assert.ok(target.startsWith(mirror));
    if (target === localAsset) return original(f.url, req);
    return original(target.replace(mirror, `${base}/`), req);
  };
  f.args.markDownloaded = async (_, url) => assert.equal(url, localAsset);
  assert.equal(await run(f.args), 'opened');
  assert.deepEqual(mirrorCalls, [`${mirror}update-manifest.json`, `${mirror}update-manifest.sig`, localAsset]);
});

test('private mirror rejects noncanonical or non-Tailscale-IP bases before a network request', async t => {
  const f = await fixture(t);
  for (const mirrorBase of ['http://example.org/', 'http://127.0.0.1/', 'http://100.128.0.1/',
    'http://100.63.255.255/', 'http://100.64.010.20/', 'http://100.64.10.20/../',
    'http://100.64.10.20/?query=1', 'http://anyuser@100.64.10.20/', 'http://100.64.10.20:0/']) {
    f.args.config = { ...config, source: 'tailscale', mirrorBase };
    assert.equal(await run(f.args), 'unavailable', mirrorBase);
  }
  assert.deepEqual(f.calls, []);
});

test('a private mirror never follows redirects (including to GitHub CDN)', async t => {
  const f = await fixture(t);
  f.args.config = { ...config, source: 'tailscale', mirrorBase: mirror };
  f.args.fetch = async url => {
    f.calls.push(url);
    return Response.redirect('https://release-assets.githubusercontent.com/download');
  };
  assert.equal(await run(f.args), 'unavailable');
  assert.deepEqual(f.calls, [`${mirror}update-manifest.json`]);
});

test('a stale but valid mirror release cannot be installed over a newer version', async t => {
  const f = await fixture(t);
  f.args.config = { ...config, source: 'tailscale', mirrorBase: mirror };
  const original = f.args.fetch;
  f.args.app.getVersion = () => '1.11.0';
  f.args.fetch = (url, opts) => original(url.replace(mirror, `${base}/`), opts);
  assert.equal(await run(f.args), 'current');
  assert.equal(f.calls.length, 2);
  assert.deepEqual(f.prompts, []);
});

test('sets macOS quarantine on the staged file before offering it to the shell',
  { skip: process.platform !== 'darwin' }, async t => {
    const f = await fixture(t, { os: 'darwin', name: 'Dashboard.dmg' });
    delete f.args.markDownloaded;
    assert.equal(await run(f.args), 'opened');
    const attr = execFileSync('/usr/bin/xattr', ['-p', 'com.apple.quarantine', f.opened[0].file], { encoding: 'utf8' });
    assert.match(attr, /^0081;[a-f0-9]+;OSRS Dashboard;/);
  });

test('sets Windows Internet Zone on the staged file before offering it to the shell',
  { skip: process.platform !== 'win32' }, async t => {
    const f = await fixture(t);
    delete f.args.markDownloaded;
    assert.equal(await run(f.args), 'opened');
    const mark = await readFile(`${f.opened[0].file}:Zone.Identifier`, 'utf8');
    assert.match(mark, /\r\nZoneId=3\r\n/);
    assert.ok(mark.includes(`\r\nHostUrl=${f.url}\r\n`));
  });
