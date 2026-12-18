'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { app, BrowserWindow, dialog, Menu, protocol, session, shell } = require('electron');
const { startBridge } = require('./bridge.cjs');
const { HOME, dashboardDocument, wikiLink, allowResource, dashboardHandler } = require('./protocol.cjs');

protocol.registerSchemesAsPrivileged([{
  scheme: 'osrs', privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true },
}]);
app.setName('OSRS Dashboard');
const isolated = isolatedProfile(process.argv);
const primary = app.requestSingleInstanceLock();
const devPayload = !app.isPackaged && process.env.OSRS_DESKTOP_PAYLOAD;
let dashboardSession;
let bridge;
let window;
let quitting = false;

function isolatedProfile(args) {
  const flag = '--isolated-profile=';
  const requested = args.find(arg => arg === flag.slice(0, -1) || arg.startsWith(flag));
  if (!requested) return null;
  const root = requested.slice(flag.length);
  if (!path.isAbsolute(root)) throw new Error('--isolated-profile requires an absolute directory.');
  const electronData = path.join(root, 'electron');
  const sessionData = path.join(root, 'session');
  const home = path.join(root, 'home');
  const data = path.join(root, 'dashboard');
  const snapshot = path.join(home, '.runelite', 'osrs-companion');
  for (const dir of [electronData, sessionData, data, snapshot]) fs.mkdirSync(dir, {recursive: true});
  app.setPath('userData', electronData);
  app.setPath('sessionData', sessionData);
  app.setAppLogsPath(path.join(root, 'logs'));
  return {data, snapshot, home};
}

function openWiki(url) {
  if (wikiLink(url)) void shell.openExternal(url).catch(() => {
    console.warn('OSRS Dashboard could not open the Wiki link.');
  });
}

function createWindow() {
  const win = new BrowserWindow({
    title: 'OSRS Dashboard', width: 1280, height: 900, minWidth: 760, minHeight: 580,
    autoHideMenuBar: true, backgroundColor: '#17140f', show: false,
    webPreferences: {
      session: dashboardSession, sandbox: true, contextIsolation: true,
      nodeIntegration: false, nodeIntegrationInWorker: false, nodeIntegrationInSubFrames: false,
      webSecurity: true, allowRunningInsecureContent: false, webviewTag: false, devTools: false,
      navigateOnDragDrop: false, spellcheck: false, safeDialogs: true,
    },
  });
  window = win;
  win.on('closed', () => { if (window === win) window = undefined; });
  const wc = win.webContents;
  wc.on('will-attach-webview', event => event.preventDefault());
  wc.on('will-frame-navigate', event => {
    if (dashboardDocument(event.url)) return;
    event.preventDefault();
    if (event.isMainFrame) openWiki(event.url);
  });
  wc.on('will-redirect', event => { if (!dashboardDocument(event.url)) event.preventDefault(); });
  wc.setWindowOpenHandler(({url}) => {
    openWiki(url);
    return {action: 'deny'};
  });
  return win.loadURL(`${HOME}/`).then(() => {
    if (!win.isDestroyed()) {
      if (isolated) win.showInactive();
      else win.show();
    }
    return win;
  });
}

function showWindow() {
  if (quitting || !dashboardSession) return;
  if (!window) {
    void createWindow().catch(startupFailure);
    return;
  }
  if (window.isMinimized()) window.restore();
  window.show();
  window.focus();
}

function startupFailure() {
  if (quitting) return;
  dialog.showErrorBox('OSRS Dashboard', 'The dashboard window could not open. Check that the app and its resources are installed together.');
  app.quit();
}

async function checkUpdates(manual=false) {
  if (!app.isPackaged || isolated) return 'disabled';
  const file = path.join(__dirname, '../updates/updater.cjs');
  if (!fs.existsSync(file)) return 'disabled';
  try {
    // The updater is a trusted packaged module; it has no renderer interface.
    const { startUpdates } = require(file);
    if (typeof startUpdates === 'function') return await startUpdates({app, dialog, manual});
  } catch { updateWarning(); }
  return 'unavailable';
}

function updateWarning() { console.warn('OSRS Dashboard could not start update checks.'); }

const ready = primary ? app.whenReady().then(async () => {
  if (process.platform === 'win32') app.setAppUserModelId('com.forsythdevelopment.osrsdashboard');
  Menu.setApplicationMenu(process.platform === 'darwin' ? Menu.buildFromTemplate([
    {role: 'appMenu'}, {role: 'editMenu'}, {role: 'windowMenu'},
  ]) : null);
  const payload = devPayload ? path.resolve(devPayload) : (app.isPackaged ? path.join(process.resourcesPath, 'payload') :
    path.resolve(__dirname, '../payload'));
  dashboardSession = session.fromPartition('persist:osrs-dashboard');
  dashboardSession.setPermissionCheckHandler(() => false);
  dashboardSession.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  dashboardSession.setDevicePermissionHandler(() => false);
  dashboardSession.setDisplayMediaRequestHandler((_request, callback) => callback({}));
  dashboardSession.on('will-download', event => event.preventDefault());
  dashboardSession.webRequest.onBeforeRequest((details, callback) => callback({cancel: !allowResource(details)}));
  const version = app.isPackaged ? app.getVersion() : require('./package.json').version;
  bridge = startBridge(payload, {isolated,version});
  dashboardSession.protocol.handle('osrs', dashboardHandler(bridge,{checkUpdate:()=>checkUpdates(true)}));
  const win = await createWindow();
  void checkUpdates();
  return win;
}) : Promise.resolve(null);

if (primary) {
  ready.catch(startupFailure);
  app.on('second-instance', showWindow);
  app.on('activate', showWindow);
  app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit(); });
  app.on('before-quit', () => { quitting = true; bridge?.close(); });
} else app.quit();

module.exports = { primary, ready };
