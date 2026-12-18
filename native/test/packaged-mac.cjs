'use strict';

const assert = require('node:assert/strict');
const {execFileSync, spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');

const dist = path.resolve(__dirname, '../dist');
const bundle = path.resolve(process.argv[2] || path.join(dist, 'OSRS Dashboard-darwin-arm64', 'OSRS Dashboard.app'));
const executable = path.join(bundle, 'Contents', 'MacOS', 'OSRS Dashboard');
const python = path.join(bundle, 'Contents', 'Resources', 'payload', 'runtime', 'bin', 'python3');
const profile = fs.mkdtempSync(path.join(dist, 'packaged-mac-smoke-'));

const exec = (command, args) => execFileSync(command, args, {encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe']}).trim();
const listWindows = `function run(argv) {
  ObjC.import('CoreGraphics');
  const windows = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(1, 0)));
  return JSON.stringify(windows.filter(w => w.kCGWindowOwnerPID === Number(argv[0]) && w.kCGWindowLayer === 0));
}`;

(async () => {
  exec('/usr/bin/codesign', ['--verify', '--deep', '--strict', bundle]);
  assert.match(exec(python, ['--version']), /^Python 3\./);
  const proc = spawn(executable, [`--isolated-profile=${profile}`], {stdio: ['ignore', 'inherit', 'inherit']});
  const exited = new Promise((resolve, reject) => { proc.on('error', reject); proc.on('exit', resolve); });
  try {
    const deadline = Date.now() + 15000;
    let windows;
    let children;
    for (;;) {
      assert.equal(proc.exitCode, null, 'packaged app must remain alive');
      windows = JSON.parse(exec('/usr/bin/osascript', ['-l', 'JavaScript', '-e', listWindows, String(proc.pid)]));
      children = exec('/bin/ps', ['-axo', 'pid,ppid,command']).split('\n')
        .map(row => row.match(/^\s*(\d+)\s+(\d+)\s+(.+)$/)?.slice(1))
        .filter(row => row && Number(row[1]) === proc.pid);
      if (windows.length && children.some(row => row[2].includes('/Resources/payload/runtime/bin/python3'))) break;
      if (Date.now() >= deadline) assert.fail('No visible packaged window with a bundled Python child');
      await delay(250);
    }
    assert.equal(windows.length, 1);
    assert.ok(windows[0].kCGWindowBounds.Width >= 760);
    for (const pid of [String(proc.pid), ...children.map(row => row[0])]) {
      try { assert.equal(exec('/usr/sbin/lsof', ['-Pan', '-p', pid, '-iTCP', '-sTCP:LISTEN']), ''); }
      catch (error) { if (error.status !== 1 || error.stdout) throw error; }
    }
    console.log(`PASS: ad-hoc signature, archived app launches a ${windows[0].kCGWindowBounds.Width}×${windows[0].kCGWindowBounds.Height} native window with bundled Python and no TCP listeners`);
  } finally {
    proc.kill();
    await exited;
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
