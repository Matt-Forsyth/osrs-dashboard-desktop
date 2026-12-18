'use strict';

const path = require('node:path');
const fs = require('node:fs/promises');
const {spawn} = require('node:child_process');
const {setTimeout: delay} = require('node:timers/promises');

function targetFor(exe, platform = process.platform) {
  const p = platform === 'win32' ? path.win32 : path.posix;
  if (!p.isAbsolute(exe)) throw new Error('Invalid installed app path.');
  const bin = p.dirname(exe);
  if (platform === 'win32' && p.basename(exe).toLowerCase() === 'osrs dashboard.exe' &&
      p.basename(bin).toLowerCase() === 'osrs dashboard') return bin;
  if (platform === 'darwin' && p.basename(exe) === 'OSRS Dashboard' && p.basename(bin) === 'MacOS') {
    const contents = p.dirname(bin), bundle = p.dirname(contents);
    if(p.basename(contents) === 'Contents' && p.basename(bundle) === 'OSRS Dashboard.app') return bundle;
  }
  throw new Error('Automatic updates require the extracted OSRS Dashboard app in its own folder.');
}

function helperArgs(job,restart) {
  const args=['-I','-B',job.helper,'--archive',job.file,'--target',job.target,'--current',job.current,
    '--version',job.version,'--sha256',job.asset.sha256,'--size',String(job.asset.size),
    '--parent',String(job.pid),'--status',job.status];
  if(restart) args.push('--restart');
  return args;
}

async function prepareJob(details,{resources,current,exe=process.execPath,platform=process.platform,pid=process.pid}) {
  if(!['darwin','win32'].includes(platform) || !details.asset || !path.isAbsolute(details.directory) ||
    path.dirname(details.file)!==details.directory || !details.file.toLowerCase().endsWith('.zip')) throw new Error('Invalid updater staging.');
  const target=targetFor(exe,platform);
  const helpers=path.join(resources,'installer');
  const original=path.join(resources,'payload','runtime');
  const runner=path.join(details.directory,'runner');
  const runtime=path.join(runner,'runtime');
  await fs.mkdir(runner,{mode:0o700});
  await fs.cp(original,runtime,{recursive:true,verbatimSymlinks:true,errorOnExist:true,force:false});
  for(const name of ['install_helper.py',platform==='darwin'?'install_mac.py':'install_win.py']) {
    await fs.copyFile(path.join(helpers,name),path.join(runner,name));
  }
  const interpreter=platform==='win32'?path.join(runtime,'python.exe'):path.join(runtime,'bin','python3');
  await fs.access(interpreter);
  return {...details,target,current,pid,interpreter,helper:path.join(runner,'install_helper.py'),status:path.join(details.directory,'status.json')};
}

async function startInstaller(job,restart,{timeoutMs=90000}={}) {
  const childEnv=Object.fromEntries(Object.entries(process.env).filter(([key])=>!/^PYTHON/i.test(key)));
  const child=spawn(job.interpreter,helperArgs(job,restart),{
    cwd:job.directory,windowsHide:true,detached:true,stdio:'ignore',env:childEnv,
  });
  let ended=false;
  child.on('error',()=>{ended=true;});
  child.on('exit',()=>{ended=true;});
  const until=Date.now()+timeoutMs;
  for (;;) {
    if (Date.now()>=until) {
      child.kill(); // Still waiting on preparation: the parent/install cannot have been swapped.
      throw new Error('Update preparation timed out.');
    }
    let state;
    try { state=JSON.parse(await fs.readFile(job.status,'utf8')); }
    catch(e){ if(e.code!=='ENOENT') {child.kill();throw new Error('Could not read the installer status.');} }
    if(state?.stage==='ready' && !ended){ child.unref(); return; }
    if(state?.stage==='failed' || ended) throw new Error(state?.message || 'The desktop update could not be prepared.');
    await delay(175);
  }
}

async function pruneInstallerJobs(userData,activeDirectory){
  const root=path.join(userData,'updates');
  const key=file=>process.platform==='win32'?path.resolve(file).toLowerCase():path.resolve(file);
  const active=activeDirectory && key(activeDirectory);
  const cutoff=Date.now()-24*60*60*1000;
  let items,rootInfo;
  try {
    rootInfo=await fs.lstat(root);
    if(!rootInfo.isDirectory()) return;
    items=await fs.readdir(root,{withFileTypes:true});
  }catch{return;}
  const sameDirectory=(a,b)=>a.isDirectory() && a.dev===b.dev && a.ino===b.ino;
  for(const entry of items){
    if(!entry.isDirectory() || entry.name.length!==15 || !/^verified-[A-Za-z0-9]{6}$/.test(entry.name)) continue;
    const dir=path.join(root,entry.name);
    if(key(dir)===active) continue;
    try{
      const jobInfo=await fs.lstat(dir);
      if(!jobInfo.isDirectory()) continue;
      const status=path.join(dir,'status.json');
      let info;
      try{ info=await fs.lstat(status); }
      catch(error){ if(error.code!=='ENOENT') continue; }
      if(info){
        if(!info.isFile() || info.mtimeMs>cutoff) continue;
        const state=JSON.parse(await fs.readFile(status,'utf8'));
        if(!['installed','failed'].includes(state?.stage)) continue;
      }else if(jobInfo.mtimeMs>cutoff) continue;

      // Recheck the directories and don't delete a job that published a status
      // or changed its contents while we were deciding whether it was stale.
      if(!sameDirectory(await fs.lstat(root),rootInfo)) return;
      const current=await fs.lstat(dir);
      if(!sameDirectory(current,jobInfo) || current.mtimeMs!==jobInfo.mtimeMs) continue;
      if(!info){
        try{ await fs.lstat(status); continue; }
        catch(error){ if(error.code!=='ENOENT') continue; }
      }
      await fs.rm(dir,{force:true,recursive:true});
    }catch{ /* A new or unrecognized job is never removed. */ }
  }
}

async function reportHealthy({userData,version,exe=process.execPath,platform=process.platform}){
  const root=path.join(userData,'updates');
  let target,entries;
  try{
    target=targetFor(exe,platform);
    if(!(await fs.lstat(root)).isDirectory()) return;
    entries=await fs.readdir(root,{withFileTypes:true});
  }catch{return;}
  for(const entry of entries){
    if (!entry.isDirectory() || !/^verified-[A-Za-z0-9]{6}$/.test(entry.name)) continue;
    const dir=path.join(root,entry.name);
    try{
      const state=JSON.parse(await fs.readFile(path.join(dir,'status.json'),'utf8'));
      const sameTarget=typeof state.target==='string' && (platform==='win32'
        ? path.win32.normalize(state.target).toLowerCase()===target.toLowerCase() : state.target===target);
      if(state.stage!=='awaiting-health' || state.version!==version || !sameTarget ||
        typeof state.nonce!=='string' || !/^[A-Za-z0-9_-]{32}$/.test(state.nonce)) continue;
      await fs.writeFile(path.join(dir,'healthy.json'),JSON.stringify({nonce:state.nonce}),{mode:0o600,flag:'wx'});
      // Only the Windows helper can retire the recovery journal and report success.
      if(platform!=='win32' && state.restart===false){
        const chosen=path.join(dir,'confirmed-status.json');
        await fs.writeFile(chosen,JSON.stringify({stage:'installed',message:''}),{mode:0o600,flag:'wx'});
        await fs.rename(chosen,path.join(dir,'status.json'));
      }
    }catch{ /* Unrecognized, expired, malformed or already-confirmed handoffs are ignored. */ }
  }
}

async function ensureWindowsRecoveryShortcut({app,shell,version,resources,exe=process.execPath,platform=process.platform}){
  if(platform!=='win32') return true;
  const target=targetFor(exe,platform);
  const marker=JSON.parse(await fs.readFile(path.join(target,'osrs-install.json'),'utf8'));
  if(marker.id!=='com.forsythdevelopment.osrsdashboard' || marker.version!==version) return false;
  const root=path.join(app.getPath('userData'),'recovery');
  const runner=path.join(root,version);
  const lnk=path.join(app.getPath('appData'),'Microsoft','Windows','Start Menu','Programs','OSRS Dashboard - Repair and Launch.lnk');
  const interpreter=path.join(runner,'runtime','pythonw.exe');
  const script=path.join(runner,'install_helper.py');
  let action='create';
  try{
    await fs.access(lnk);
    const saved=shell.readShortcutLink(lnk);
    if(!saved.target || !path.resolve(saved.target).toLowerCase().startsWith(path.resolve(root).toLowerCase()+path.sep)) return false;
    if(saved.target.toLowerCase()===interpreter.toLowerCase() && saved.args?.includes(`"${target}"`)){
      await fs.access(interpreter); await fs.access(script);
      return true;
    }
    action='replace';
  }catch(error){if(error.code!=='ENOENT') return false;}
  await fs.mkdir(root,{recursive:true,mode:0o700});
  try { await fs.access(interpreter); await fs.access(script); }
  catch {
    const temp=await fs.mkdtemp(path.join(root,'prepare-'));
    try{
      await fs.cp(path.join(resources,'payload','runtime'),path.join(temp,'runtime'),{recursive:true,verbatimSymlinks:true});
      for(const file of ['install_helper.py','install_win.py']) await fs.copyFile(path.join(resources,'installer',file),path.join(temp,file));
      await fs.rename(temp,runner);
    } finally { await fs.rm(temp,{recursive:true,force:true}); }
  }
  if([script,target].some(p=>p.includes('"'))) return false;
  if(!shell.writeShortcutLink(lnk,action,{target:interpreter,cwd:runner,icon:exe,iconIndex:0,
    args:`-I -B "${script}" --recover-start "${target}"`,description:'Repair an interrupted update and open OSRS Dashboard'})){
    throw new Error('Could not register the repair shortcut.');
  }
  return true;
}

module.exports={targetFor,helperArgs,prepareJob,startInstaller,pruneInstallerJobs,reportHealthy,ensureWindowsRecoveryShortcut};
