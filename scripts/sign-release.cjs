'use strict';

const crypto = require('node:crypto');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const {execFile} = require('node:child_process');
const run = require('node:util').promisify(execFile);
const {validateManifest} = require('../updates/updater.cjs');
const repo = 'Matt-Forsyth/osrs-dashboard-desktop';

async function main([keyFile, sourceDir, output, version]) {
  if (!keyFile || !sourceDir || !output || !/^(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}$/.test(version ?? '')) {
    throw new Error('Usage: node scripts/sign-release.cjs <private-key.pem> <artifact-dir> <new-release-dir> <version>');
  }
  const key = crypto.createPrivateKey(await fsp.readFile(keyFile));
  if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected Ed25519 signing key');
  const tag = `v${version}`;
  const assets = [];
  const staging = path.join(output, tag);
  await fsp.mkdir(output, {recursive: false, mode: 0o700});
  await fsp.mkdir(staging, {mode: 0o700});
  for (const [platform, arch] of [['win32', 'x64'], ['darwin', 'arm64']]) {
    const name = `OSRS-Dashboard-${version}-${platform}-${arch}.zip`;
    await fsp.copyFile(path.join(sourceDir, name), path.join(staging, name), fs.constants.COPYFILE_EXCL);
    const file = path.join(staging, name);
    await run(process.env.PYTHON || 'python3',[path.join(__dirname,'check_release_archive.py'),file,platform],{timeout:30_000});
    const sha = crypto.createHash('sha256');
    let size = 0;
    for await (const chunk of fs.createReadStream(file)) { sha.update(chunk); size += chunk.length; }
    assets.push({platform, arch, name, url: `https://github.com/${repo}/releases/download/${tag}/${name}`,
      size, sha256: sha.digest('hex')});
  }
  const manifest = {schema: 1, repo, version, assets};
  validateManifest(manifest, tag);
  const raw = Buffer.from(JSON.stringify(manifest) + '\n');
  await fsp.writeFile(path.join(output, 'update-manifest.json'), raw, {flag: 'wx'});
  await fsp.writeFile(path.join(output, 'update-manifest.sig'), crypto.sign(null, raw, key), {flag: 'wx'});
  console.log(`Signed ${tag}`);
}

main(process.argv.slice(2)).catch(error => { console.error(error.message); process.exitCode = 1; });
