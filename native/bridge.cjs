'use strict';

const { spawn } = require('node:child_process');
const { existsSync } = require('node:fs');
const path = require('node:path');

const MAX_REPLY = 32 * 1024 * 1024;
const MAX_IN_FLIGHT = 128;

function pythonPath(payload, platform = process.platform, exists = existsSync) {
  if (platform === 'win32') return path.join(payload, 'runtime', 'python.exe');
  if (platform !== 'darwin') throw new Error(`Unsupported desktop platform: ${platform}`);
  const bundled = path.join(payload, 'runtime', 'bin', 'python3');
  return exists(bundled) ? bundled : '/usr/bin/python3';
}

function startBridge(payload, {timeoutMs = 180_000, env = process.env, isolated, version} = {}) {
  const cwd = path.join(payload, 'osrs-dashboard');
  const childEnv = Object.fromEntries(Object.entries(env).filter(([key]) => !/^PYTHON/i.test(key)));
  childEnv.PYTHONNOUSERSITE = '1';
  const args = ['-B', '-X', 'utf8', path.join(cwd, 'desktop_bridge.py')];
  if (version) {
    args.push('--app-version', version);
    if(isolated) args.push('--offline-support');
  }
  if (isolated) {
    args.push('--data-dir', isolated.data, '--snapshot-dir', isolated.snapshot);
    if (isolated.home) {
      childEnv.HOME = isolated.home;
      childEnv.USERPROFILE = isolated.home;
    }
  }
  const child = spawn(pythonPath(payload), args, {
    cwd, env: childEnv, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true,
  });
  child.stderr.resume(); // Diagnostics may include local data; never forward them to the renderer or logs.
  const pending = new Map();
  let failure;
  let nextId = 0;
  let incomplete = '';

  function finish(id, error, data) {
    const request = pending.get(id);
    if (!request) return;
    pending.delete(id);
    clearTimeout(request.timer);
    if (error) request.reject(error);
    else request.resolve(data);
  }

  function stop(error) {
    if (failure) return;
    failure = error;
    child.stdin.destroy();
    child.kill();
    for (const id of pending.keys()) finish(id, error);
  }

  child.on('error', () => stop(new Error('Could not start the Python desktop bridge.')));
  child.on('close', () => stop(new Error('The Python desktop bridge exited.')));
  child.stdin.on('error', () => stop(new Error('The Python desktop bridge input pipe failed.')));
  child.stdout.on('error', () => stop(new Error('The Python desktop bridge output pipe failed.')));
  child.stdout.setEncoding('utf8');
  child.stdout.on('data', (chunk) => {
    if (failure) return;
    incomplete += chunk;
    let newline;
    while ((newline = incomplete.indexOf('\n')) !== -1) {
      if (newline > MAX_REPLY) break;
      try {
        const reply = JSON.parse(incomplete.slice(0, newline));
        if (!Number.isSafeInteger(reply.id) || !Number.isInteger(reply.status) ||
            reply.status < 200 || reply.status > 599 || !reply.headers ||
            typeof reply.headers !== 'object' || typeof reply.body !== 'string') {
          throw new Error('Invalid reply shape');
        }
        if (pending.has(reply.id)) {
          const bytes = Buffer.from(reply.body, 'base64');
          if (bytes.toString('base64') !== reply.body) throw new Error('Invalid reply body');
          finish(reply.id, null, {status: reply.status, headers: reply.headers, body: bytes});
        }
      } catch {
        stop(new Error('The Python desktop bridge returned an invalid response.'));
        return;
      }
      incomplete = incomplete.slice(newline + 1);
    }
    if (incomplete.length > MAX_REPLY) stop(new Error('The Python desktop bridge response was too large.'));
  });

  return {
    request(method, target, body) {
      if (failure) return Promise.reject(failure);
      if (pending.size >= MAX_IN_FLIGHT) return Promise.reject(new Error('The desktop bridge is busy.'));
      const id = ++nextId;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => finish(id, new Error('The desktop bridge timed out.')), timeoutMs);
        pending.set(id, {resolve, reject, timer});
        child.stdin.write(`${JSON.stringify({id, method, path: target, body})}\n`);
      });
    },
    close() { stop(new Error('The desktop bridge is closed.')); },
  };
}

module.exports = { pythonPath, startBridge };
