'use strict';
// Launch the exact extracted Windows release with a disposable profile. The
// packaged app only acknowledges the nonce after its bundled bridge answers.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {randomBytes} = require('node:crypto');
const {once} = require('node:events');
const fs = require('node:fs/promises');
const {tmpdir} = require('node:os');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');

(async () => {
  const [targetArg, version] = process.argv.slice(2);
  assert.ok(process.platform === 'win32' && targetArg && /^\d+\.\d+\.\d+$/.test(version),
    'Usage: node native/test/windows-release-smoke.cjs <extracted app> <version>');
  const target = await fs.realpath(targetArg);
  const marker = JSON.parse(await fs.readFile(path.join(target, 'osrs-install.json'), 'utf8'));
  assert.deepEqual(marker, {id:'com.forsythdevelopment.osrsdashboard', version});
  const scratch = await fs.realpath(await fs.mkdtemp(path.join(tmpdir(), 'osrs-release-smoke-')));
  let child;
  try {
    const handoff = path.join(scratch, 'electron', 'updates', 'verified-c1eAn1');
    await fs.mkdir(handoff, {recursive:true});
    const nonce = randomBytes(24).toString('base64url');
    await fs.writeFile(path.join(handoff, 'status.json'), JSON.stringify({
      stage:'awaiting-health', target, version, nonce, restart:false,
    }));
    const exe = path.join(target, 'OSRS Dashboard.exe');
    child = spawn(exe, [`--isolated-profile=${scratch}`], {windowsHide:true,stdio:['ignore','inherit','inherit']});
    await once(child, 'spawn');
    const until = Date.now()+30_000;
    for (;;) {
      assert.equal(child.exitCode, null, 'the Windows release exited before the bridge could report ready');
      try {
        const healthy = JSON.parse(await fs.readFile(path.join(handoff, 'healthy.json'), 'utf8'));
        assert.equal(healthy.nonce, nonce);
        console.log(`PASS: Windows x64 release ${version} launched and its bundled bridge reported healthy`);
        break;
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
      assert.ok(Date.now()<until, 'the Windows release did not report a healthy bridge');
      await delay(250);
    }
  } finally {
    if (child?.pid && child.exitCode === null && child.signalCode === null) {
      const stopped = once(child, 'exit');
      child.kill();
      await stopped;
    }
    await fs.rm(scratch, {recursive:true,force:true,maxRetries:12,retryDelay:250});
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
