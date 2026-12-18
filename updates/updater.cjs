'use strict';

const { execFile } = require('node:child_process');
const { createHash, createPublicKey, verify } = require('node:crypto');
const { createReadStream, createWriteStream } = require('node:fs');
const { lstat, mkdir, mkdtemp, rename, rm, writeFile } = require('node:fs/promises');
const { isIPv4 } = require('node:net');
const { join } = require('node:path');
const { pipeline } = require('node:stream/promises');
const { promisify } = require('node:util');

const REPO = 'Matt-Forsyth/osrs-dashboard-desktop';
const LATEST = `https://api.github.com/repos/${REPO}/releases/latest`;
const ASSET_BASE = `https://github.com/${REPO}/releases/download`;
const MAX_ARTIFACT = 1024 * 1024 * 1024;
const CDN_HOSTS = new Set(['release-assets.githubusercontent.com', 'objects.githubusercontent.com']);
const REDIRECT_STATUS = new Set([301, 302, 303, 307, 308]);
const SUPPORTED_ARCHES = new Set(['x64', 'arm64']);

class UpdateError extends Error {}
function reject(reason) { throw new UpdateError(reason); }

function importKey(config) {
  const pin = config?.publicKeySpkiBase64;
  if (typeof pin !== 'string' || pin.length !== 60) reject('invalid signing key');
  const der = Buffer.from(pin, 'base64');
  if (der.length !== 44 || der.toString('base64') !== pin) reject('invalid signing key');
  const key = createPublicKey({ key: der, format: 'der', type: 'spki' });
  if (key.asymmetricKeyType !== 'ed25519' || !key.export({ format: 'der', type: 'spki' }).equals(der)) {
    reject('invalid signing key');
  }
  return key;
}

function mirrorBase(config) {
  if (config.source === 'github') {
    if (config.mirrorBase != null) reject('GitHub source cannot configure a mirror');
    return null;
  }
  if (config.source !== 'tailscale' || typeof config.mirrorBase !== 'string' || config.mirrorBase.length > 512) {
    reject('invalid update source');
  }
  const base = new URL(config.mirrorBase);
  const [first, second] = base.hostname.split('.').map(Number);
  if ((base.protocol !== 'http:' && base.protocol !== 'https:') || base.port === '0' ||
      !isIPv4(base.hostname) || first !== 100 || second < 64 || second > 127 ||
      !/^\/(?:[a-z0-9][a-z0-9._-]*\/)*$/i.test(base.pathname) ||
      config.mirrorBase !== `${base.origin}${base.pathname}`) reject('invalid Tailnet mirror base');
  return config.mirrorBase;
}

function parseVersion(value) {
  if (typeof value !== 'string') reject('invalid stable version');
  const match = /^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$/.exec(value);
  if (!match || match[0] !== value) reject('invalid stable version');
  return match.slice(1).map(Number);
}

function isNewer(next, current) {
  const index = next.findIndex((part, i) => part !== current[i]);
  return index !== -1 && next[index] > current[index];
}

function parseJson(bytes) {
  return JSON.parse(new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes));
}

function hasFields(value, fields) {
  return value !== null && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).length === fields.length && fields.every(field => Object.hasOwn(value, field));
}

function validateManifest(manifest, tag) {
  if (!hasFields(manifest, ['schema', 'repo', 'version', 'assets']) || manifest.schema !== 1 ||
      manifest.repo !== REPO || typeof manifest.version !== 'string' || `v${manifest.version}` !== tag ||
      !Array.isArray(manifest.assets) || manifest.assets.length < 1 || manifest.assets.length > 5) {
    reject('invalid signed manifest');
  }
  const seen = new Set();
  const names = new Set();
  for (const asset of manifest.assets) {
    if (!hasFields(asset, ['platform', 'arch', 'name', 'url', 'size', 'sha256'])) reject('invalid signed asset');
    const { platform, arch, name, url, size, sha256 } = asset;
    if ((platform !== 'darwin' && platform !== 'win32') ||
        (!SUPPORTED_ARCHES.has(arch) && !(platform === 'darwin' && arch === 'universal')) ||
        typeof name !== 'string' || name.length < 5 || name.length > 160 || !/^[a-z0-9]/i.test(name) ||
        /[^a-z0-9._ -]/i.test(name) || /^(con|prn|aux|nul|com[0-9]|lpt[0-9]) *(\.|$)/i.test(name) ||
        !(platform === 'win32' ? /\.(exe|msi|zip)$/i : /\.(dmg|zip)$/i).test(name) ||
        url !== `${ASSET_BASE}/${tag}/${encodeURIComponent(name)}` ||
        !Number.isSafeInteger(size) || size < 1 || size > MAX_ARTIFACT ||
        typeof sha256 !== 'string' || sha256.length !== 64 || /[^0-9a-f]/.test(sha256)) {
      reject('invalid signed asset');
    }
    const target = `${platform}-${arch}`;
    if (seen.has(target) || names.has(name.toLowerCase())) reject('duplicate signed asset');
    seen.add(target);
    names.add(name.toLowerCase());
  }
  return manifest.assets;
}

async function get(fetch, url, kind, signal) {
  for (let redirects = 0; ; redirects++) {
    const response = await fetch(url, {
      redirect: 'manual', credentials: 'omit', signal,
      headers: { 'User-Agent': 'osrs-dashboard-desktop-updater',
        Accept: kind === 'api' ? 'application/vnd.github+json' : 'application/octet-stream' }
    });
    if (response.status === 200 && response.body) return response.body;
    await response.body?.cancel();
    if (kind !== 'github-asset' || redirects >= 3 || !REDIRECT_STATUS.has(response.status)) {
      reject(`release download unavailable (HTTP ${response.status})`);
    }
    const target = new URL(response.headers.get('location') ?? '');
    if (target.protocol !== 'https:' || !CDN_HOSTS.has(target.hostname) || target.username ||
        target.password || target.port || target.hash) reject('untrusted release redirect');
    url = target.href;
  }
}

async function readSmall(fetch, url, kind, limit) {
  const signal = AbortSignal.timeout(30_000);
  const chunks = [];
  let length = 0;
  for await (const chunk of await get(fetch, url, kind, signal)) {
    length += chunk.length;
    if (length > limit) reject('release metadata too large');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, length);
}

async function download(fetch, asset, url, kind, file) {
  const signal = AbortSignal.timeout(10 * 60_000);
  const source = await get(fetch, url, kind, signal);
  const hash = createHash('sha256');
  let length = 0;
  await pipeline(source, async function* (chunks) {
    for await (const chunk of chunks) {
      length += chunk.length;
      if (length > asset.size) reject('installer exceeds signed size');
      hash.update(chunk);
      yield chunk;
    }
  }, createWriteStream(file, { flags: 'wx', mode: 0o600 }), { signal });
  if (length !== asset.size || hash.digest('hex') !== asset.sha256) reject('installer integrity check failed');
}

async function markForOS(platform, file, sourceUrl) {
  if (platform === 'win32') {
    await writeFile(`${file}:Zone.Identifier`, `[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=${sourceUrl}\r\n`);
  } else {
    const time = Math.floor(Date.now() / 1000).toString(16);
    await promisify(execFile)('/usr/bin/xattr', ['-w', 'com.apple.quarantine', `0081;${time};OSRS Dashboard;`, file],
      { timeout: 5000 });
  }
}

async function checkStagedFile(file, asset) {
  const stat = await lstat(file);
  if (!stat.isFile() || stat.size !== asset.size) reject('staged update changed before opening');
  const hash = createHash('sha256');
  let length = 0;
  for await (const chunk of createReadStream(file, { signal: AbortSignal.timeout(60_000) })) {
    length += chunk.length;
    if (length > asset.size) reject('staged update changed before opening');
    hash.update(chunk);
  }
  if (length !== asset.size || hash.digest('hex') !== asset.sha256) reject('staged update changed before opening');
}

async function runUpdateCheck({ app, dialog, shell, platform, arch, config, fetch, warn,
  install, markDownloaded = (file, url) => markForOS(platform, file, url) }) {
  if (config?.enabled !== true || (platform !== 'win32' && platform !== 'darwin') || !SUPPORTED_ARCHES.has(arch)) {
    return 'disabled';
  }
  let staging;
  let verified = false;
  try {
    const publicKey = importKey(config);
    const mirror = mirrorBase(config);
    const current = parseVersion(app.getVersion());
    let tag;
    if (!mirror) {
      const release = parseJson(await readSmall(fetch, LATEST, 'api', 2 * 1024 * 1024));
      tag = release?.tag_name;
      if (release?.draft !== false || release.prerelease !== false || typeof tag !== 'string' || tag[0] !== 'v') {
        reject('invalid GitHub release');
      }
      if (!isNewer(parseVersion(tag.slice(1)), current)) return 'current';
    }
    const base = mirror ?? `${ASSET_BASE}/${tag}/`;
    const kind = mirror ? 'mirror' : 'github-asset';
    const raw = await readSmall(fetch, `${base}update-manifest.json`, kind, 32 * 1024);
    const signature = await readSmall(fetch, `${base}update-manifest.sig`, kind, 64);
    if (signature.length !== 64 || !verify(null, raw, publicKey, signature)) reject('invalid manifest signature');
    const manifest = parseJson(raw);
    if (mirror) tag = `v${manifest?.version}`;
    const assets = validateManifest(manifest, tag);
    if (mirror && !isNewer(parseVersion(manifest.version), current)) return 'current';
    const compatible = assets.filter(item => item.platform === platform && (!install || /\.zip$/i.test(item.name)));
    const asset = compatible.find(item => item.arch === arch) ?? compatible.find(item => item.arch === 'universal');
    if (!asset) return 'no-asset';

    const url = mirror ? `${mirror}${tag}/${encodeURIComponent(asset.name)}` : asset.url;
    if (install) {
      const updates = join(app.getPath('userData'), 'updates');
      await mkdir(updates, {recursive:true, mode:0o700});
      staging = await mkdtemp(join(updates, 'verified-'));
      const partial = join(staging, 'payload.part');
      const file = join(staging, asset.name);
      await download(fetch, asset, url, kind, partial);
      await rename(partial,file);
      if(platform==='win32') await markDownloaded(file,url);
      await install({asset,file,version:tag.slice(1),directory:staging});
      verified = true;
      return 'install-ready';
    }

    const title = 'OSRS Dashboard Update';
    const available = await dialog.showMessageBox({ title, type: 'info',
      message: `OSRS Dashboard ${tag.slice(1)} is available.`,
      detail: 'Download the verified installer or application archive? Nothing will be installed automatically.',
      buttons: ['Download', 'Not Now'], defaultId: 1, cancelId: 1, noLink: true });
    if (available.response !== 0) return 'declined';

    staging = await mkdtemp(join(app.getPath('downloads'), 'OSRS-Dashboard-Update-'));
    const file = join(staging, asset.name);
    const partial = join(staging, 'payload.part');
    await download(fetch, asset, url, kind, partial);
    await markDownloaded(partial, url);
    await rename(partial, file);
    verified = true;
    const ready = await dialog.showMessageBox({ title, type: 'info', message: 'Verified update downloaded.',
      detail: `The update is saved in Downloads (${file}). Open it now to start the installer or open the archive. Follow your operating system’s prompts to finish installing.`,
      buttons: ['Open Update', 'Close'], defaultId: 1, cancelId: 1, noLink: true });
    if (ready.response !== 0) return 'staged';
    verified = false;
    await checkStagedFile(file, asset);
    verified = true;
    if (await shell.openPath(file) !== '') {
      await dialog.showMessageBox({ title, type: 'warning', message: 'Could not open the verified update.',
        detail: `You can find it in Downloads (${file}).`, buttons: ['OK'], noLink: true });
      return 'staged';
    }
    return 'opened';
  } catch (error) {
    warn(`OSRS Dashboard update check: ${error instanceof UpdateError ? error.message : 'check or download failed'}`);
    return 'unavailable';
  } finally {
    if (staging && !verified) {
      try { await rm(staging, { recursive: true, force: true }); }
      catch { warn('OSRS Dashboard update check: could not remove incomplete download'); }
    }
  }
}

function createUpdateController(check) {
  let first, pending;
  return ({manual=false, ...options}={}) => {
    if (pending) return pending;
    if (!manual && first) return first;
    pending = Promise.resolve().then(() => check(options)).finally(() => { pending = undefined; });
    first ??= pending;
    return pending;
  };
}

const startUpdates = createUpdateController(async ({app, dialog, install}) => {
  if (!app.isPackaged || (process.platform !== 'win32' && process.platform !== 'darwin')) return 'disabled';
  try {
    const config = require('./update-config.json');
    if (config?.enabled !== true) return 'disabled';
    await app.whenReady();
    return await runUpdateCheck({ app, dialog, shell: require('electron').shell, config, install,
      platform: process.platform, arch: process.arch, fetch: globalThis.fetch, warn: console.warn });
  } catch {
    console.warn('OSRS Dashboard update check: configuration unavailable');
    return 'unavailable';
  }
});

module.exports = { startUpdates, runUpdateCheck, validateManifest, createUpdateController };
