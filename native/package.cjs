'use strict';

const { execFile } = require('node:child_process');
const { constants, createWriteStream } = require('node:fs');
const fs = require('node:fs/promises');
const path = require('node:path');
const { pipeline } = require('node:stream/promises');
const { promisify } = require('node:util');
const { name, productName, description, version, devDependencies } = require('./package.json');

const ROOT = __dirname;
const FILES = ['bridge.cjs', 'main.cjs', 'protocol.cjs'];
const APP_ID = 'com.forsythdevelopment.osrsdashboard';
const run = promisify(execFile);

function buildConfig([platform, arch, input, ...unexpected]) {
  if (unexpected.length || !['darwin', 'win32'].includes(platform)) {
    throw new Error('Usage: node package.cjs <darwin|win32> [arm64|x64] [staged-payload-directory]');
  }
  if (platform === 'win32' && arch !== 'x64') throw new Error('Windows must target x64.');
  arch ||= process.arch;
  if (platform === 'darwin' && !['arm64', 'x64'].includes(arch)) throw new Error('macOS must target arm64 or x64.');
  const payload = path.resolve(input || process.env.OSRS_DESKTOP_PAYLOAD || path.join(ROOT, '../resources/payload'));
  return {platform, arch, payload, out: path.join(ROOT, 'dist')};
}

function checkPayload({platform, payload}) {
  const {statSync, existsSync, accessSync} = require('node:fs');
  const bridge = path.join(payload, 'osrs-dashboard', 'desktop_bridge.py');
  if (!existsSync(bridge) || !statSync(bridge).isFile()) throw new Error(`Missing bridge entrypoint: ${bridge}`);
  const runtime = platform === 'win32' ? path.join(payload, 'runtime', 'python.exe') : path.join(payload, 'runtime', 'bin', 'python3');
  if (platform === 'win32' && (!existsSync(runtime) || !statSync(runtime).isFile())) {
    throw new Error(`Windows requires an embedded x64 Python runtime at ${runtime}`);
  }
  if (platform === 'darwin' && existsSync(runtime)) accessSync(runtime, constants.X_OK);
}

async function stageProgram(work) {
  const staged = path.join(work, 'app');
  const native = path.join(staged, 'native');
  await fs.mkdir(native, {recursive: true});
  await Promise.all(FILES.map(file => fs.copyFile(path.join(ROOT, file), path.join(native, file))));
  await fs.writeFile(path.join(staged, 'package.json'), JSON.stringify({
    name, productName, description, version, main: 'native/main.cjs', private: true,
  }));
  for (const file of ['updater.cjs', 'update-config.json']) {
    const source = file === 'update-config.json' && process.env.OSRS_UPDATE_CONFIG
      ? path.resolve(process.env.OSRS_UPDATE_CONFIG) : path.join(ROOT, '../updates', file);
    const updates = path.join(staged, 'updates');
    try {
      await fs.mkdir(updates, {recursive: true});
      await fs.copyFile(source, path.join(updates, file));
    } catch (error) { if (error.code !== 'ENOENT' || process.env.OSRS_UPDATE_CONFIG) throw error; }
  }
  return staged;
}

async function windowsZip(directory, destination) {
  const {ZipFile} = require('yazl');
  const zip = new ZipFile();
  const include = async (dir, relative) => {
    const entries = await fs.readdir(dir, {withFileTypes: true});
    for (const entry of entries.sort((a, b) => a.name.localeCompare(b.name, 'en'))) {
      const absolute = path.join(dir, entry.name);
      const member = `${relative}/${entry.name}`;
      if (entry.isDirectory()) {
        zip.addEmptyDirectory(member);
        await include(absolute, member);
      } else if (entry.isFile()) zip.addFile(absolute, member);
      else throw new Error(`Unsupported Windows archive member: ${member}`);
    }
  };
  await include(directory, productName);
  const written = pipeline(zip.outputStream, createWriteStream(destination, {flags: 'wx'}));
  zip.end();
  await written;
}

async function build(config) {
  checkPayload(config);
  const {platform, arch, payload, out} = config;
  if (platform === 'darwin' && process.platform !== 'darwin') throw new Error('macOS packages must be built and ad-hoc signed on macOS.');
  const {packager} = await import('@electron/packager');
  const {flipFuses, FuseVersion, FuseV1Options: fuses} = await import('@electron/fuses');
  await fs.mkdir(out, {recursive: true});
  const work = await fs.mkdtemp(path.join(out, '.pack-'));
  try {
    const [built] = await packager({
      dir: await stageProgram(work), out: work, tmpdir: work, platform, arch,
      name: productName, appVersion: version, appBundleId: APP_ID,
      electronVersion: devDependencies.electron, asar: true, prune: false,
      ...(platform === 'win32' ? {win32metadata: {CompanyName: 'OSRS Dashboard contributors'}} : {}),
    });
    const app = platform === 'darwin' ? path.join(built, `${productName}.app`) : path.join(built, `${productName}.exe`);
    const resources = platform === 'darwin' ? path.join(app, 'Contents', 'Resources') : path.join(built, 'resources');
    // Packager's default extraResource copy absolutizes relative symlinks. Bundled
    // Python and Electron must keep their internal symlinks valid after relocation.
    await fs.cp(payload, path.join(resources, 'payload'), {recursive: true, verbatimSymlinks: true});
    await flipFuses(app, {
      version: FuseVersion.V1, strictlyRequireAllFuses: true,
      [fuses.RunAsNode]: false,
      [fuses.EnableCookieEncryption]: true,
      [fuses.EnableNodeOptionsEnvironmentVariable]: false,
      [fuses.EnableNodeCliInspectArguments]: false,
      [fuses.EnableEmbeddedAsarIntegrityValidation]: true,
      [fuses.OnlyLoadAppFromAsar]: true,
      [fuses.LoadBrowserProcessSpecificV8Snapshot]: false,
      [fuses.GrantFileProtocolExtraPrivileges]: false,
      [fuses.WasmTrapHandlers]: true,
    });
    const zip = path.join(work, `OSRS-Dashboard-${version}-${platform}-${arch}.zip`);
    if (platform === 'darwin') {
      await run('/usr/bin/codesign', ['--force', '--deep', '--sign', '-', app]);
      await run('/usr/bin/codesign', ['--verify', '--deep', '--strict', app]);
      await run('/usr/bin/ditto', ['-c', '-k', '--sequesterRsrc', '--keepParent', app, zip]);
    } else await windowsZip(built, zip);
    const destination = path.join(out, path.basename(built));
    await fs.rm(destination, {recursive: true, force: true});
    await fs.rename(built, destination);
    const finalZip = path.join(out, path.basename(zip));
    await fs.rename(zip, finalZip);
    console.log(path.join(destination, path.basename(app)));
    console.log(finalZip);
    return {app: path.join(destination, path.basename(app)), archive: finalZip};
  } finally { await fs.rm(work, {recursive: true, force: true}); }
}

if (require.main === module) Promise.resolve().then(() => build(buildConfig(process.argv.slice(2))))
  .catch(error => { console.error(error.message); process.exitCode = 1; });

module.exports = { buildConfig, checkPayload, stageProgram, build };
