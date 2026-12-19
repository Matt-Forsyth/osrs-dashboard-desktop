'use strict';

// Run with node native/test/ge-prices-renderer.cjs.
const assert = require('node:assert/strict');
const {mkdtempSync, mkdirSync, readFileSync, rmSync} = require('node:fs');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');

if (!process.versions.electron) {
  const root = mkdtempSync(path.join(process.env.TMPDIR || require('node:os').tmpdir(), 'osrs-ge-renderer-'));
  try {
    require('node:child_process').execFileSync(require('electron'), [__filename, root],
      {stdio:'inherit', timeout:45_000});
  } finally {
    // Chromium still holds profile files during will-quit on Windows.
    rmSync(root, {recursive:true, force:true, maxRetries:8, retryDelay:250});
  }
  return;
}

const {app, BrowserWindow, protocol} = require('electron');
const {HOME, dashboardHandler} = require('../protocol.cjs');

const root = process.argv[2];
assert.ok(path.isAbsolute(root), 'Pass an isolated test profile through the launcher');
const profile = path.join(root, 'profile');
mkdirSync(profile);
app.setPath('userData', profile);
app.setPath('sessionData', profile);

protocol.registerSchemesAsPrivileged([{
  scheme:'osrs', privileges:{standard:true, secure:true, supportFetchAPI:true, corsEnabled:true},
}]);

const checkedAt = '2026-03-01T04:05:06Z';
const requests = [];
let market = {state:'idle', checkedAt:null, retryAfterSeconds:0};
let localFailure = false;
const reply = (status, type, body) => ({status, headers:{'content-type':type}, body});
const handle = dashboardHandler({request: async (method, route, body) => {
  if (route === '/') return reply(200, 'text/html', '<!doctype html><button id="settings-open">Settings</button><script src="/assets/settings.js" defer></script>');
  if (route === '/assets/settings.js') return reply(200, 'text/javascript', readFileSync(path.join(__dirname, '../../payload/osrs-dashboard/settings.js')));
  if (route === '/api/settings') return reply(200, 'application/json', JSON.stringify({version:'1.0', shareSupport:false}));
  if (route !== '/api/ge-prices') return reply(404, 'text/plain', 'Missing route');
  requests.push([method, route, body]);
  if (method === 'POST' && localFailure) return reply(503, 'text/plain', 'Temporary fixture error');
  if (method === 'POST') market = {state:'checking', checkedAt:market.checkedAt, retryAfterSeconds:0};
  return reply(200, 'application/json', JSON.stringify(market));
}});

async function run() {
  await app.whenReady();
  protocol.handle('osrs', handle);
  const win = new BrowserWindow({show:false, webPreferences:{sandbox:true, contextIsolation:true, backgroundThrottling:false}});
  await win.loadURL(HOME + '/');
  const evaluate = fn => win.webContents.executeJavaScript(`(${fn})()`);
  const read = () => evaluate(() => {
    const get = id => document.getElementById('osrs-settings-' + id);
    const button = get('ge-check');
    const status = get('ge-status');
    if (!button || !status) return null;
    const section = button.closest('section');
    return {text:section.innerText, status:status.textContent, disabled:button.disabled,
      checkedAt:get('ge-checked-at').dateTime, home:section.querySelector('a').href};
  });
  const wait = async pattern => {
    const deadline = Date.now() + 8_000;
    do {
      const result = await read();
      assert.ok(result, 'Missing Settings > GE prices controls');
      if (pattern.test(result.status)) return result;
      await delay(50);
    } while (Date.now() < deadline);
    assert.fail(`Status did not match ${pattern}: ${JSON.stringify(await read())}`);
  };
  const clickCheck = () => evaluate(() => document.getElementById('osrs-settings-ge-check').click());
  await evaluate(() => document.getElementById('settings-open').click());
  const initial = await wait(/not been checked/i);
  assert.equal(initial.disabled, false);
  assert.equal(initial.home, 'https://grandexchange.com/');
  assert.match(initial.text, /GrandExchange\.com/);
  assert.match(initial.text, /every five minutes while the dashboard is open/i);
  assert.match(initial.text, /account data stays on this device/i);
  assert.match(initial.text, /last successful check:.*not yet/i);
  await clickCheck();
  const checking = await wait(/checking market prices/i);
  assert.equal(checking.disabled, true);
  await clickCheck();
  market = {state:'ready', checkedAt, retryAfterSeconds:300};
  const ready = await wait(/market prices are ready/i);
  assert.equal(ready.disabled, false);
  assert.match(ready.text, /last successful check:/i);
  assert.equal(ready.checkedAt, checkedAt);
  assert.doesNotMatch(ready.text, /not yet/i);
  assert.deepEqual(requests.filter(([method]) => method === 'POST'), [['POST', '/api/ge-prices', '{}']]);

  await clickCheck();
  await wait(/checking market prices/i);
  market = {state:'failed', checkedAt, retryAfterSeconds:60};
  const failed = await wait(/could not check market prices/i);
  assert.match(failed.text, /cached prices/i);
  assert.match(failed.text, /try again in about 1 minute/i);
  assert.equal(failed.checkedAt, checkedAt);
  assert.equal(failed.disabled, false);
  localFailure = true;
  await clickCheck();
  assert.equal((await wait(/could not reach the local price service/i)).disabled, false);
  await evaluate(() => {
    document.getElementById('osrs-settings-close').click();
    document.getElementById('settings-open').click();
  });
  await wait(/could not check market prices/i);
  const count = requests.length;
  await evaluate(() => document.getElementById('osrs-settings-close').click());
  await delay(5_200);
  assert.equal(requests.length, count, 'closing Settings stops its status polling');
  console.log('PASS: Electron Settings shows GE status, check time, failure fallback and source; sends only POST {}; stops polling on close');
  app.exit(0);
}

run().catch(error => { console.error(error); app.exit(1); });
