const assert = require('node:assert/strict');
const { execFile, execFileSync } = require('node:child_process');
const { promisify } = require('node:util');
const fs = require('node:fs');
const path = require('node:path');
const { app, BrowserWindow, shell } = require('electron');
const { TERRAIN } = require('../protocol.cjs');

const isolated = process.argv.find(arg => arg.startsWith('--isolated-profile=')).slice('--isolated-profile='.length);
const real = process.env.OSRS_SMOKE_REAL === '1';
const external = [];
shell.openExternal = async (url) => { external.push(url); };
const { ready, primary } = require('../main.cjs');
if (process.argv.includes('--assert-secondary')) {
  assert.equal(primary, false);
  console.log('SECOND_INSTANCE_REJECTED');
} else (async () => {
  const win = await ready;
  assert.ok(win.isVisible() && !win.getNativeWindowHandle().equals(Buffer.alloc(win.getNativeWindowHandle().length)), 'real visible native window');
  assert.equal(app.getPath('userData'), path.join(isolated, 'electron'));
  const wc = win.webContents;
  if (real) {
    const wiki = await wc.executeJavaScript(`(async () => {
      const { found, title } = await (await fetch('/api/wiki?title=Varrock')).json();
      return { found, title };
    })()`);
    assert.deepEqual(wiki, {found: true, title: 'Varrock'});
    await wc.executeJavaScript(`new Promise(function(resolve, reject) {
      const iframe = document.querySelector('#map-frame');
      iframe.addEventListener('load', () => resolve(), {once: true});
      document.querySelector('[data-tab="map"]').click();
      setTimeout(() => reject(new Error('The map frame did not load.')), 8000);
    })`);
  }
  const observed = await wc.executeJavaScript(`(async () => ({
    url: location.href, origin: location.origin, secure: isSecureContext,
    title: document.title, heading: document.querySelector('h1').textContent,
    frame: document.querySelector('iframe').contentDocument.title,
    node: [typeof require, typeof process],
    write: await fetch('/api/state', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{"name":"Café"}'}).then(
      response => ${real} ? response.status : response.json()),
    denied: await Notification.requestPermission(),
    outside: await fetch('https://example.invalid/').then(() => false, () => true),
  }))()`);
  assert.deepEqual(observed, {
    url: 'osrs://dashboard/', origin: 'osrs://dashboard', secure: true,
    title: real ? 'OSRS Dashboard' : 'Fixture dashboard',
    heading: real ? 'Waiting for RuneLite' : 'OSRS Dashboard',
    frame: real ? 'Gielinor Atlas · OSRS Route Planner' : 'Fixture map',
    node: ['undefined', 'undefined'],
    write: real ? 409 : {method:'POST', path:'/api/state', body:'{"name":"Café"}'}, denied: 'denied', outside: true,
  });
  const dimensions = await wc.executeJavaScript(`(async () => {
    const img = new Image(); img.crossOrigin = 'anonymous';
    img.src = ${JSON.stringify(TERRAIN + '0/6/70/287.png')};
    await img.decode();
    const ctx = document.createElement('canvas').getContext('2d');
    ctx.drawImage(img, 0, 0); ctx.getImageData(0, 0, 1, 1);
    return [img.naturalWidth, img.naturalHeight];
  })()`);
  assert.deepEqual(dimensions, [256, 256]);
  await wc.executeJavaScript(`void window.open('https://oldschool.runescape.wiki/w/Varrock');
    void window.open('https://example.invalid/'); void window.open('osrs://dashboard/wiki');`);
  assert.deepEqual(external, ['https://oldschool.runescape.wiki/w/Varrock']);
  await wc.executeJavaScript(`void (location.href = 'https://example.invalid/')`);
  await new Promise(resolve => setTimeout(resolve, 120));
  assert.equal(wc.getURL(), 'osrs://dashboard/');
  assert.equal(BrowserWindow.getAllWindows().length, 1);
  const second = await promisify(execFile)(process.execPath, [__filename, `--isolated-profile=${isolated}`, '--assert-secondary'], {timeout: 8000, encoding: 'utf8'});
  assert.match(second.stdout, /SECOND_INSTANCE_REJECTED/);
  const pids = execFileSync('/usr/bin/pgrep', ['-P', String(process.pid)], {encoding:'utf8'}).trim().split(/\s+/);
  for (const pid of [String(process.pid), ...pids]) {
    try {
      const listening = execFileSync('/usr/sbin/lsof', ['-Pan', '-p', pid, '-iTCP', '-sTCP:LISTEN'], {encoding:'utf8'});
      assert.equal(listening.trim(), '');
    } catch (error) {
      if (error.status !== 1 || error.stdout) throw error;
    }
  }
  const screenshot = path.join(isolated, 'native-smoke.png');
  fs.writeFileSync(screenshot, (await wc.capturePage()).toPNG());
  console.log(`PASS: native window, secure origin + map iframe, ${real ? 'local Wiki + unlinked write rejection' : 'UTF-8 write'}, public tile canvas, permissions/popups/navigation policy, single instance, no TCP listeners`);
  console.log(screenshot);
  app.quit();
})().catch(error => { console.error(error); app.exit(1); });
