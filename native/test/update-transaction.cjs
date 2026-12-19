'use strict';
// Exercise an actual portable update in a throwaway installation; never use the installed application as the target.
const assert=require('node:assert/strict');
const {execFile,spawn}=require('node:child_process');
const {createHash}=require('node:crypto');
const {createReadStream}=require('node:fs');
const fs=require('node:fs/promises');
const {tmpdir}=require('node:os');
const path=require('node:path');
const {once}=require('node:events');
const {setTimeout: delay}=require('node:timers/promises');
const {promisify}=require('node:util');
const {prepareJob,startInstaller}=require('../../updates/installer.cjs');
const platform=process.platform;
const mac=platform==='darwin';
const name=mac?'OSRS Dashboard.app':'OSRS Dashboard';
const [source,archive,version]=process.argv.slice(2);

async function windowsAppProcesses(exe,stop=false){
  const command=`
    $ErrorActionPreference = 'Stop'
    $apps = Get-CimInstance Win32_Process -Filter "Name = 'OSRS Dashboard.exe'" |
      Where-Object { $_.ExecutablePath -eq $env:OSRS_TEST_EXE }
    ${stop ? `foreach ($app in $apps) {
      $process = Get-Process -Id $app.ProcessId -ErrorAction SilentlyContinue
      if ($process -and $process.Path -eq $env:OSRS_TEST_EXE) {
        try { $process.Kill() } catch { if (!$process.HasExited) { throw } }
        if (!$process.WaitForExit(5000)) { throw 'Test app did not exit' }
      }
    }` : `$apps | Where-Object { $_.CommandLine -and $_.CommandLine -notmatch ' --type=' } |
      Select-Object -ExpandProperty ProcessId`}
  `;
  const {stdout}=await promisify(execFile)('powershell.exe',[
    '-NoProfile','-NonInteractive','-EncodedCommand',Buffer.from(command,'utf16le').toString('base64'),
  ],{env:{...process.env,OSRS_TEST_EXE:exe},windowsHide:true,timeout:15000});
  return stdout.trim().split(/\s+/).map(Number).filter(pid=>Number.isSafeInteger(pid) && pid>0);
}

async function waitForWindowsInstall(status){
  const deadline=Date.now()+90000;
  let state;
  do {
    state=JSON.parse(await fs.readFile(status,'utf8'));
    if(!['ready','awaiting-health'].includes(state.stage)) return state;
    await delay(250);
  } while(Date.now()<deadline);
  return state;
}

async function run(){
  assert.ok(['darwin','win32'].includes(platform) && source && archive && version,'Usage: node test/update-transaction.cjs <old app directory> <new ZIP> <next version>');
  if(!mac) assert.equal(process.env.RUNNER_ENVIRONMENT,'github-hosted','Windows test needs a disposable GitHub-hosted runner');
  const scratch=await fs.realpath(await fs.mkdtemp(path.join(tmpdir(),'osrs-swap-test-')));
  const children=[];
  const windowsProfiles=[];
  let windowsExe;
  let windowsJobStatus;
  const originalHome=process.env.HOME;
  const childExit=child=>child.exitCode!==null || child.signalCode!==null;
  try {
    const home=path.join(scratch,'home');
    const applications=mac?path.join(home,'Applications'):scratch;
    if(mac){await fs.mkdir(applications,{recursive:true});process.env.HOME=home;}
    else {
      // ShellExecute relaunches without flags. Reserve the actual default Electron
      // profile and bridge data directory; never reuse an existing profile.
      for(const root of [process.env.APPDATA,process.env.LOCALAPPDATA]){
        assert.ok(root && path.isAbsolute(root),'Expected absolute APPDATA and LOCALAPPDATA paths');
        const profile=path.join(root,name);
        await fs.mkdir(profile);
        windowsProfiles.push(profile);
      }
    }
    const target=path.join(applications,name);
    await fs.cp(path.resolve(source),target,{recursive:true,verbatimSymlinks:true});
    const resources=mac?path.join(target,'Contents','Resources'):path.join(target,'resources');
    const marker=path.join(mac?resources:target,'osrs-install.json');
    const installed=JSON.parse(await fs.readFile(marker,'utf8'));
    assert.notEqual(installed.version,version);
    const exe=mac?path.join(target,'Contents','MacOS','OSRS Dashboard'):path.join(target,'OSRS Dashboard.exe');
    const profile=mac?path.join(scratch,'isolated'):windowsProfiles[0];
    const sentinel=path.join(profile,'persist-me');
    if(mac) await fs.mkdir(profile);
    await fs.writeFile(sentinel,'local data survives');
    function launch(){
      const process=spawn(exe,mac?[`--isolated-profile=${profile}`]:[],{windowsHide:true,stdio:['ignore','inherit','inherit']});
      children.push(process);return process;
    }
    if(!mac) windowsExe=exe;
    const old=launch();await once(old,'spawn');
    await delay(1200);assert.ok(!childExit(old),'old build must launch');
    const userData=mac?path.join(profile,'electron'):profile;
    const jobDir=path.join(userData,'updates','verified-a1B2c3');await fs.mkdir(jobDir,{recursive:true,mode:0o700});
    const file=path.join(jobDir,'release.zip');await fs.copyFile(archive,file);
    const hash=createHash('sha256');let size=0;
    for await(const chunk of createReadStream(file)){hash.update(chunk);size+=chunk.length;}
    const job=await prepareJob({file,directory:jobDir,version,asset:{sha256:hash.digest('hex'),size}},
      {resources,current:installed.version,exe,platform,pid:old.pid});
    if(!mac) windowsJobStatus=job.status;
    await startInstaller(job,!mac,{timeoutMs:120000});
    if(!mac){
      let state;
      try {
        assert.equal(JSON.parse(await fs.readFile(marker,'utf8')).version,installed.version);
      } finally {
        if(!childExit(old)) {const stopped=once(old,'exit');old.kill();await stopped;}
        // Let the detached helper finish before teardown, even if the assertion fails.
        state=await waitForWindowsInstall(job.status);
      }
      assert.equal(state.stage,'installed',state.message || 'helper must confirm bridge health and finalize the update');
      assert.equal(JSON.parse(await fs.readFile(marker,'utf8')).version,version);
      // The app writes this only after a real bridge response, and the helper
      // validates the transaction nonce before publishing `installed`.
      const health=JSON.parse(await fs.readFile(path.join(jobDir,'healthy.json'),'utf8'));
      assert.match(health.nonce,/^[A-Za-z0-9_-]{32}$/);
      assert.ok(!(await fs.readdir(scratch)).some(file=>file.startsWith('.osrs-update-journal-')),'recovery journal must be retired');
      assert.equal(await fs.readFile(sentinel,'utf8'),'local data survives');
      assert.ok((await windowsAppProcesses(exe)).some(pid=>pid!==old.pid),'helper must launch a replacement app process from the updated path');
      console.log(`PASS: ${platform} installed ${version}, relaunched the replacement with a healthy bridge, retained local data, and retired the journal`);
      return;
    }
    assert.equal(JSON.parse(await fs.readFile(marker,'utf8')).version,installed.version);
    const stopped=once(old,'exit');old.kill();await stopped;
    let state;
    for(let i=0;i<200;i++){
      state=JSON.parse(await fs.readFile(job.status,'utf8'));
      if(state.stage!=='ready') break;
      await delay(200);
    }
    assert.equal(state?.stage,'awaiting-health',state?.message);
    assert.equal(JSON.parse(await fs.readFile(marker,'utf8')).version,version);
    assert.equal(await fs.readFile(sentinel,'utf8'),'local data survives');
    const next=launch();await once(next,'spawn');
    for(let i=0;i<100;i++){
      state=JSON.parse(await fs.readFile(job.status,'utf8'));
      if(state.stage!=='awaiting-health'||childExit(next)) break;
      await delay(200);
    }
    assert.ok(!childExit(next),`replacement build must launch (exit ${next.exitCode}, signal ${next.signalCode})`);
    assert.equal(state?.stage,'installed','replacement app must report a healthy bridge');
    console.log(`PASS: ${platform} installed ${version} after old app exit, retained local data, and launched the replacement`);
  } catch(error) {
    if(windowsJobStatus) {
      const state=await fs.readFile(windowsJobStatus,'utf8').then(JSON.parse).catch(()=>null);
      console.error('Windows restart diagnostic:', {stage:state?.stage ?? 'no status',message:state?.message ?? ''});
    }
    throw error;
  } finally {
    for(const child of children) if(!childExit(child)){
      const stopped=once(child,'exit');child.kill();await stopped;
    }
    if(originalHome===undefined) delete process.env.HOME;
    else process.env.HOME=originalHome;
    if(windowsExe) await windowsAppProcesses(windowsExe,true);
    for(const dir of windowsProfiles) await fs.rm(dir,{recursive:true,force:true,maxRetries:5,retryDelay:200}).catch(error=>{
      // The hosted runner is disposable. A locked profile must not hide the
      // actual failure thrown by the installer or the health check.
      console.warn('Windows smoke profile cleanup did not complete:',error.code);
    });
    await fs.rm(scratch,{recursive:true,force:true,maxRetries:5,retryDelay:200});
  }
}
run().catch(error=>{console.error(error);process.exitCode=1;});
