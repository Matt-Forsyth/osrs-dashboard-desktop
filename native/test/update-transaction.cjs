'use strict';
// Exercise an actual portable update in a throwaway installation; never use the installed application as the target.
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {createHash}=require('node:crypto');
const {createReadStream}=require('node:fs');
const fs=require('node:fs/promises');
const {tmpdir}=require('node:os');
const path=require('node:path');
const {once}=require('node:events');
const {setTimeout: delay}=require('node:timers/promises');
const {prepareJob,startInstaller}=require('../../updates/installer.cjs');
const platform=process.platform;
const mac=platform==='darwin';
const name=mac?'OSRS Dashboard.app':'OSRS Dashboard';
const [source,archive,version]=process.argv.slice(2);

async function run(){
  assert.ok(['darwin','win32'].includes(platform) && source && archive && version,'Usage: node test/update-transaction.cjs <old app directory> <new ZIP> <next version>');
  const scratch=await fs.realpath(await fs.mkdtemp(path.join(tmpdir(),'osrs-swap-test-')));
  const children=[];
  const originalHome=process.env.HOME;
  const childExit=child=>child.exitCode!==null || child.signalCode!==null;
  try {
    const home=path.join(scratch,'home');
    const applications=mac?path.join(home,'Applications'):scratch;
    if(mac){await fs.mkdir(applications,{recursive:true});process.env.HOME=home;}
    const target=path.join(applications,name);
    await fs.cp(path.resolve(source),target,{recursive:true,verbatimSymlinks:true});
    const resources=mac?path.join(target,'Contents','Resources'):path.join(target,'resources');
    const marker=path.join(mac?resources:target,'osrs-install.json');
    const installed=JSON.parse(await fs.readFile(marker,'utf8'));
    assert.notEqual(installed.version,version);
    const exe=mac?path.join(target,'Contents','MacOS','OSRS Dashboard'):path.join(target,'OSRS Dashboard.exe');
    const isolated=path.join(scratch,'isolated');
    const sentinel=path.join(isolated,'persist-me');
    await fs.mkdir(isolated);await fs.writeFile(sentinel,'local data survives');
    function launch(){
      const process=spawn(exe,[`--isolated-profile=${isolated}`],{windowsHide:true,stdio:['ignore','inherit','inherit']});
      children.push(process);return process;
    }
    const old=launch();await once(old,'spawn');
    await delay(1200);assert.ok(!childExit(old),'old build must launch');
    const jobDir=path.join(isolated,'electron','updates','verified-a1B2c3');await fs.mkdir(jobDir,{recursive:true,mode:0o700});
    const file=path.join(jobDir,'release.zip');await fs.copyFile(archive,file);
    const hash=createHash('sha256');let size=0;
    for await(const chunk of createReadStream(file)){hash.update(chunk);size+=chunk.length;}
    const job=await prepareJob({file,directory:jobDir,version,asset:{sha256:hash.digest('hex'),size}},
      {resources,current:installed.version,exe,platform,pid:old.pid});
    await startInstaller(job,false,{timeoutMs:120000});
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
  } finally {
    for(const child of children) if(!childExit(child)){
      const stopped=once(child,'exit');child.kill();await stopped;
    }
    if(originalHome===undefined) delete process.env.HOME;
    else process.env.HOME=originalHome;
    await fs.rm(scratch,{recursive:true,force:true,maxRetries:5,retryDelay:200});
  }
}
run().catch(error=>{console.error(error);process.exitCode=1;});
