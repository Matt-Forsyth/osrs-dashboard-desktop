const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const dist = path.resolve(__dirname, '../dist');
fs.mkdirSync(dist, {recursive:true});
const work = fs.mkdtempSync(path.join(dist, 'gui-smoke-'));
const cli = require.resolve('electron/cli.js');
const payload = process.argv[2] ? path.resolve(process.argv[2]) : path.join(__dirname, 'fixtures', 'payload');
const child = spawn(process.execPath, [cli, path.join(__dirname, 'electron-smoke.cjs'), `--isolated-profile=${work}`], {
  stdio: 'inherit', env: {...process.env,
    OSRS_DESKTOP_PAYLOAD: payload, OSRS_SMOKE_REAL: process.argv[2] ? '1' : '0'},
});
const timeout = setTimeout(() => { console.error('Electron GUI smoke test timed out.'); child.kill(); }, 45_000);
child.on('close', (code) => { clearTimeout(timeout); process.exitCode = code ?? 1; });
