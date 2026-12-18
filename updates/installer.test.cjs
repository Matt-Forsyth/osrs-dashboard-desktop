'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs/promises');
const {tmpdir}=require('node:os');
const {EventEmitter}=require('node:events');
const vm=require('node:vm');
const {targetFor,helperArgs,reportHealthy,pruneInstallerJobs}=require('./installer.cjs');

test('installer can target only the running dashboard bundle',()=>{
  assert.equal(targetFor('/Applications/OSRS Dashboard.app/Contents/MacOS/OSRS Dashboard','darwin'),'/Applications/OSRS Dashboard.app');
  assert.equal(targetFor('C:\\Users\\Andy\\Downloads\\OSRS Dashboard\\OSRS Dashboard.exe','win32'),
    'C:\\Users\\Andy\\Downloads\\OSRS Dashboard');
  assert.throws(()=>targetFor('/tmp/Contents/MacOS/Other','darwin'));
  assert.throws(()=>targetFor('C:\\OSRS Dashboard.exe','win32'));
});
test('helper arguments use the authenticated archive and never whitelist shell input',()=>{
  const args=helperArgs({file:'/scratch/update.zip',asset:{sha256:'f'.repeat(64),size:5},version:'0.1.6',
    helper:'/scratch/installer/install_helper.py',status:'/scratch/status.json',target:'/Applications/OSRS Dashboard.app',current:'0.1.5',pid:42},true);
  assert.deepEqual(args,['-I','-B','/scratch/installer/install_helper.py','--archive','/scratch/update.zip',
    '--target','/Applications/OSRS Dashboard.app','--current','0.1.5','--version','0.1.6','--sha256','f'.repeat(64),
    '--size','5','--parent','42','--status','/scratch/status.json','--restart']);
});

test('only the correctly installed release acknowledges the installation handoff',async t=>{
  const root=await fs.mkdtemp(path.join(tmpdir(),'osrs-health-'));
  t.after(()=>fs.rm(root,{recursive:true,force:true}));
  const dir=path.join(root,'updates','verified-a1B2c3');
  await fs.mkdir(dir,{recursive:true});
  const target='/Applications/OSRS Dashboard.app';
  await fs.writeFile(path.join(dir,'status.json'),JSON.stringify({stage:'awaiting-health',version:'0.1.6',
    target,nonce:'n'.repeat(32),restart:false}));
  const health=(version, app=target)=>reportHealthy({userData:root,version,
    exe:`${app}/Contents/MacOS/OSRS Dashboard`,platform:'darwin'});
  await health('0.1.5');
  await health('0.1.6','/tmp/OSRS Dashboard.app');
  await assert.rejects(fs.access(path.join(dir,'healthy.json')));
  await health('0.1.6');
  assert.equal(JSON.parse(await fs.readFile(path.join(dir,'healthy.json'),'utf8')).nonce,'n'.repeat(32));
  assert.equal(JSON.parse(await fs.readFile(path.join(dir,'status.json'),'utf8')).stage,'installed');
});

test('Windows health confirmation does not declare installation before the helper finishes',async t=>{
  const root=await fs.mkdtemp(path.join(tmpdir(),'osrs-health-win-'));
  t.after(()=>fs.rm(root,{recursive:true,force:true}));
  const dir=path.join(root,'updates','verified-a1B2c3');
  const target='C:\\Apps\\OSRS Dashboard';
  await fs.mkdir(dir,{recursive:true});
  const status=path.join(dir,'status.json');
  const nonce='n'.repeat(32);
  await fs.writeFile(status,JSON.stringify({stage:'awaiting-health',version:'0.1.6',target,nonce,restart:false}));
  await reportHealthy({userData:root,version:'0.1.6',exe:`${target}\\OSRS Dashboard.exe`,platform:'win32'});
  assert.equal(JSON.parse(await fs.readFile(path.join(dir,'healthy.json'),'utf8')).nonce,nonce);
  assert.equal(JSON.parse(await fs.readFile(status,'utf8')).stage,'awaiting-health');
});

test('a failed restart preparation leaves the old app and bridge running',async()=>{
  const app=new EventEmitter();
  let quitRequests=0,actualQuits=0,bridgeCloses=0,errors=0,attempts=0;
  Object.assign(app,{setName(){},requestSingleInstanceLock:()=>true,whenReady:()=>new Promise(()=>{}),quit(){
    quitRequests++;
    let prevented=false;
    app.emit('before-quit',{preventDefault(){prevented=true;}});
    if(!prevented) actualQuits++;
  }});
  const source=await fs.readFile(path.join(__dirname,'../native/main.cjs'),'utf8');
  const context=vm.createContext({process:{argv:[],env:{},platform:'win32'},module:{},
    require(id){
      switch(id){
        case 'electron': return {app,protocol:{registerSchemesAsPrivileged(){}},dialog:{showErrorBox(){errors++;}}};
        case 'node:fs': case 'node:path': return require(id);
        case '../updates/installer.cjs': return {async startInstaller(){if(++attempts===1) throw new Error('fixture');}};
        default: return {};
      }
    },closeBridge(){bridgeCloses++;}});
  vm.runInContext(source,context);
  const requestRestart=()=>vm.runInContext('bridge={close:closeBridge}; pendingInstall={}; restartForUpdate=true; app.quit()',context);
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  requestRestart();
  await settle();
  assert.deepEqual({quitRequests,actualQuits,bridgeCloses,errors},{quitRequests:1,actualQuits:0,bridgeCloses:0,errors:1});
  assert.equal(vm.runInContext('!installing && !restartForUpdate && !quitting && !pendingInstall',context),true);
  requestRestart();
  await settle();
  assert.deepEqual({attempts,quitRequests,actualQuits,bridgeCloses,errors},
    {attempts:2,quitRequests:3,actualQuits:1,bridgeCloses:1,errors:1});
});

test('pruning removes only stale abandoned or terminal jobs, not an active job',async t=>{
  const root=await fs.mkdtemp(path.join(tmpdir(),'osrs-prune-'));
  t.after(()=>fs.rm(root,{recursive:true,force:true}));
  const cache=path.join(root,'updates');
  const stale=new Date(Date.now()-48*60*60*1000);
  async function create(id,{stage,old=true}={}){
    const dir=path.join(cache,`verified-${id}`);
    await fs.mkdir(dir,{recursive:true});
    await fs.writeFile(path.join(dir,'update.zip'),'archive');
    if(stage){
      const status=path.join(dir,'status.json');
      await fs.writeFile(status,JSON.stringify({stage}));
      if(old) await fs.utimes(status,stale,stale);
    }
    if(old) await fs.utimes(dir,stale,stale);
    return dir;
  }
  const abandoned=await create('aban01');
  const installed=await create('done01',{stage:'installed'});
  const failed=await create('fail01',{stage:'failed'});
  const fresh=await create('fresh1',{old:false});
  const active=await create('active');
  const ready=await create('ready1',{stage:'ready'});
  const awaitingHealth=await create('health',{stage:'awaiting-health'});
  const unknown=await create('unknow',{stage:'unrecognized'});
  const linkedTarget=path.join(root,'elsewhere');
  await fs.mkdir(linkedTarget);
  await fs.writeFile(path.join(linkedTarget,'protected.txt'),'keep');
  await fs.utimes(linkedTarget,stale,stale);
  const linked=path.join(cache,'verified-linked');
  await fs.symlink(linkedTarget,linked,'junction');
  await pruneInstallerJobs(root,active);
  for(const removed of [abandoned,installed,failed]) await assert.rejects(fs.lstat(removed),{code:'ENOENT'});
  for(const kept of [fresh,active,ready,awaitingHealth,unknown,linked]) await fs.lstat(kept);
  assert.equal(await fs.readFile(path.join(linkedTarget,'protected.txt'),'utf8'),'keep');
});

test('pruning never traverses a linked cache or linked status',async t=>{
  const root=await fs.mkdtemp(path.join(tmpdir(),'osrs-prune-links-'));
  t.after(()=>fs.rm(root,{recursive:true,force:true}));
  const real=path.join(root,'real');
  const dir=path.join(real,'verified-a1B2c3');
  const stale=new Date(Date.now()-48*60*60*1000);
  await fs.mkdir(dir,{recursive:true});
  await fs.utimes(dir,stale,stale);
  const cache=path.join(root,'updates');
  await fs.symlink(real,cache,'junction');
  await pruneInstallerJobs(root);
  await fs.lstat(dir);
  await fs.unlink(cache);
  await fs.rename(real,cache);
  const externalStatus=path.join(root,'status.json');
  await fs.writeFile(externalStatus,'{"stage":"failed"}');
  await fs.utimes(externalStatus,stale,stale);
  const linkedStatus=path.join(cache,path.basename(dir),'status.json');
  try{
    await fs.symlink(externalStatus,linkedStatus,'file');
  }catch(error){
    if(process.platform==='win32' && ['EPERM','EACCES'].includes(error.code)) return;
    throw error;
  }
  await pruneInstallerJobs(root);
  assert.equal((await fs.lstat(linkedStatus)).isSymbolicLink(),true);
});
