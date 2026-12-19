'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { app, BrowserWindow, dialog, Menu, protocol, safeStorage, session, shell } = require('electron');
const { startBridge } = require('./bridge.cjs');
const { HOME, dashboardDocument, externalLink, allowResource, dashboardHandler } = require('./protocol.cjs');
const {createAgent, AgentError} = require('./agent.cjs');
const {copilot} = require('./agent-copilot.cjs');
const {createWikiSearch} = require('./agent-wiki.cjs');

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
let pendingInstall;
let installing = false;
let restartForUpdate = false;
let promptingUpdate = false;
let installerJobPrune;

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

function openExternalLink(url) {
  if (externalLink(url)) void shell.openExternal(url).catch(() => {
    console.warn('OSRS Dashboard could not open the external link.');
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
    if (event.isMainFrame) openExternalLink(event.url);
  });
  wc.on('will-redirect', event => { if (!dashboardDocument(event.url)) event.preventDefault(); });
  wc.setWindowOpenHandler(({url}) => {
    openExternalLink(url);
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

function privateTrialEndpoint() {
  if (!app.isPackaged || isolated) return undefined;
  try { return fs.readFileSync(path.join(__dirname,'internal-agent-trial'),'utf8').trim(); }
  catch { return undefined; }
}

async function checkUpdates(manual=false) {
  if (!app.isPackaged || isolated || privateTrialEndpoint()) return 'disabled';
  if(pendingInstall){ if(manual) void offerInstall(); return 'install-ready'; }
  const file = path.join(__dirname, '../updates/updater.cjs');
  if (!fs.existsSync(file)) return 'disabled';
  try {
    // The updater is a trusted packaged module; it has no renderer interface.
    const { startUpdates } = require(file);
    if (typeof startUpdates === 'function') {
      const {prepareJob,pruneInstallerJobs,ensureWindowsRecoveryShortcut}=require('../updates/installer.cjs');
      // Finish the one startup sweep before any check can stage an active job.
      await (installerJobPrune ??= pruneInstallerJobs(app.getPath('userData')));
      // Ad-hoc macOS bundles cannot pass Gatekeeper after a quarantined update.
      const install = process.platform === 'win32' ? async details=>{
        if(!await ensureWindowsRecoveryShortcut({app,shell,version:app.getVersion(),resources:process.resourcesPath})){
          throw new Error('Windows recovery shortcut is unavailable.');
        }
        pendingInstall=await prepareJob(details,{resources:process.resourcesPath,current:app.getVersion()});
      } : undefined;
      const status = await startUpdates({app, dialog, manual, install});
      if(status==='install-ready' && !quitting) void offerInstall();
      return status;
    }
  } catch { updateWarning(); }
  return 'unavailable';
}

function updateWarning() { console.warn('OSRS Dashboard could not start update checks.'); }

async function offerInstall(){
  if(!pendingInstall || promptingUpdate || installing || quitting) return;
  promptingUpdate=true;
  try{
    const choice=await dialog.showMessageBox({type:'info',title:'OSRS Dashboard Update',
      message:`OSRS Dashboard ${pendingInstall.version} is ready to install.`,
      detail:'Restart to apply the verified update. Your character data and settings stay in place.',
      buttons:['Restart and install','Later'],defaultId:0,cancelId:1,noLink:true});
    if(choice.response===0 && pendingInstall && !installing){restartForUpdate=true;app.quit();}
  }catch{ updateWarning(); }
  finally{promptingUpdate=false;}
}

async function closeForUpdate(event){
  if(pendingInstall && restartForUpdate){
    event.preventDefault();
    if(installing) return;
    installing=true;
    const job=pendingInstall;
    let prepared=false;
    try{
      const {startInstaller}=require('../updates/installer.cjs');
      await startInstaller(job,true);
      prepared=true;
    }catch{
      dialog.showErrorBox('OSRS Dashboard Update','The update could not be prepared. Your app was not replaced. Check for updates again or download the release from GitHub.');
    }finally{
      pendingInstall=undefined;
      installing=false;
      restartForUpdate=false;
    }
    if(prepared) app.quit();
    return;
  }
  quitting=true;
  bridge?.close();
}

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
  const agent = createAgent({directory:app.getPath('userData'),safeStorage,copilot:isolated?undefined:copilot,
    internalTrialEndpoint:privateTrialEndpoint(),
    loadGameContext: async()=>{
      const reply=await bridge.request('GET','/internal/agent-context',null);
      if(reply.status!==200 || reply.body.length>128*1024) return undefined;
      return JSON.parse(reply.body.toString('utf8'));
    },
    searchWiki: createWikiSearch(),
  });
  dashboardSession.protocol.handle('osrs', dashboardHandler(bridge,{checkUpdate:()=>checkUpdates(true),agent,AgentError}));
  const win = await createWindow();
  if(app.isPackaged){
    void bridge.request('GET','/api/desktop-health',null).then(reply=>{
      if(reply.status===200 && JSON.parse(reply.body.toString('utf8')).service==='osrs-dashboard-windows'){
        const {reportHealthy}=require('../updates/installer.cjs');
        return reportHealthy({userData:app.getPath('userData'),version});
      }
    }).catch(()=>{});
  }
  void checkUpdates();
  return win;
}) : Promise.resolve(null);

if (primary) {
  ready.catch(startupFailure);
  app.on('second-instance', showWindow);
  app.on('activate', showWindow);
  app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit(); });
  app.on('before-quit', closeForUpdate);
} else app.quit();

module.exports = { primary, ready };
