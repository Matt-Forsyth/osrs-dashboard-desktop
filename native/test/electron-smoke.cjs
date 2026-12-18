const assert = require('node:assert/strict');
const { execFile, execFileSync } = require('node:child_process');
const { promisify } = require('node:util');
const fs = require('node:fs');
const path = require('node:path');
const { app, BrowserWindow, shell } = require('electron');
const { TERRAIN } = require('../protocol.cjs');

const isolated = process.argv.find(arg => arg.startsWith('--isolated-profile=')).slice('--isolated-profile='.length);
const real = process.env.OSRS_SMOKE_REAL === '1';
const external = [];
shell.openExternal = async (url) => { external.push(url); };
const { ready, primary } = require('../main.cjs');
if (process.argv.includes('--assert-secondary')) {
  assert.equal(primary, false);
  console.log('SECOND_INSTANCE_REJECTED');
} else (async () => {
  const win = await ready;
  assert.ok(win.isVisible() && !win.getNativeWindowHandle().equals(Buffer.alloc(win.getNativeWindowHandle().length)), 'real visible native window');
  assert.equal(app.getPath('userData'), path.join(isolated, 'electron'));
  const wc = win.webContents;
  if (real) {
    const wiki = await wc.executeJavaScript(`(async () => {
      const { found, title } = await (await fetch('/api/wiki?title=Varrock')).json();
      return { found, title };
    })()`);
    assert.deepEqual(wiki, {found: true, title: 'Varrock'});
    await wc.executeJavaScript(`new Promise(function(resolve, reject) {
      const iframe = document.querySelector('#map-frame');
      iframe.addEventListener('load', () => resolve(), {once: true});
      document.querySelector('[data-tab="map"]').click();
      setTimeout(() => reject(new Error('The map frame did not load.')), 8000);
    })`);
  }
  const observed = await wc.executeJavaScript(`(async () => ({
    url: location.href, origin: location.origin, secure: isSecureContext,
    title: document.title, heading: document.querySelector('h1').textContent,
    frame: document.querySelector('iframe').contentDocument.title,
    node: [typeof require, typeof process],
    write: await fetch('/api/state', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{"name":"Café"}'}).then(
      response => ${real} ? response.status : response.json()),
    denied: await Notification.requestPermission(),
    outside: await fetch('https://example.invalid/').then(() => false, () => true),
  }))()`);
  assert.deepEqual(observed, {
    url: 'osrs://dashboard/', origin: 'osrs://dashboard', secure: true,
    title: real ? 'OSRS Dashboard' : 'Fixture dashboard',
    heading: real ? 'Waiting for RuneLite' : 'OSRS Dashboard',
    frame: real ? 'Gielinor Atlas · OSRS Route Planner' : 'Fixture map',
    node: ['undefined', 'undefined'],
    write: real ? 409 : {method:'POST', path:'/api/state', body:'{"name":"Café"}'}, denied: 'denied', outside: true,
  });
  const dimensions = await wc.executeJavaScript(`(async () => {
    const img = new Image(); img.crossOrigin = 'anonymous';
    img.src = ${JSON.stringify(TERRAIN + '0/6/70/287.png')};
    await img.decode();
    const ctx = document.createElement('canvas').getContext('2d');
    ctx.drawImage(img, 0, 0); ctx.getImageData(0, 0, 1, 1);
    return [img.naturalWidth, img.naturalHeight];
  })()`);
  assert.deepEqual(dimensions, [256, 256]);
  if (real) {
    const mapRoute = await wc.executeJavaScript(`(async()=>{
      const doc=document.querySelector('#map-frame').contentDocument;
      const get=id=>doc.getElementById(id);
      const copy=doc.body.innerText;
      if(/Data coverage|Where are you going\?|The route starts from your character/.test(copy)) throw Error('Removed map text is still visible');
      if(get('route-status').textContent.trim()) throw Error('Idle route status is not blank');
      const manual=get('manual-start');
      await new Promise(resolve=>{manual.addEventListener('toggle',resolve,{once:true}); manual.open=true;});
      for (const [id,value] of [['start-x',3212],['start-y',3218],['end-x',3215],['end-y',3218]]) get(id).value=value;
      get('find-route').click();
      for(let i=0;i<80;i++){
        if(!get('route-result').hidden) return get('distance').textContent;
        await new Promise(resolve=>setTimeout(resolve,100));
      }
      throw Error('Manual route did not finish: '+get('route-status').textContent);
    })()`);
    assert.match(mapRoute,/walk/i);
    console.log('PASS: Route Map omits the introduction and coverage block; a real manual route still works');
    const snapshot = path.join(isolated, 'home/.runelite/osrs-companion/river_knight.json');
    fs.writeFileSync(snapshot, JSON.stringify({lastUpdated:new Date().toISOString(),player:{username:'River Knight'}}));
    const saved = await wc.executeJavaScript(`(async () => {
      const wait = async check => { for(let i=0;i<80;i++){if(check())return; await new Promise(r=>setTimeout(r,100));} throw Error('Profile picture unavailable'); };
      const button = document.querySelector('#profile-picture');
      const input = document.querySelector('#profile-picture-file');
      const photo = document.querySelector('.monitor-mark');
      await wait(()=>!button.disabled);
      let pickerRequested=false;
      input.click=()=>{pickerRequested=true}; button.click();
      const canvas=document.createElement('canvas');canvas.width=80;canvas.height=120;
      const context=canvas.getContext('2d');context.fillStyle='#ff8800';context.fillRect(0,0,80,120);
      const png=await new Promise(r=>canvas.toBlob(r,'image/png'));
      const files=new DataTransfer();files.items.add(new File([png],'test.png',{type:'image/png'}));
      input.files=files.files;input.dispatchEvent(new Event('change',{bubbles:true}));
      await wait(()=>photo.getAttribute('src').startsWith('/api/avatar?'));
      await photo.decode();
      return {pickerRequested, size:[photo.naturalWidth,photo.naturalHeight], src:photo.getAttribute('src')};
    })()`);
    assert.equal(saved.pickerRequested, true);
    assert.deepEqual(saved.size, [192,192]);
    await win.loadURL('osrs://dashboard/');
    const restored = await wc.executeJavaScript(`(async()=>{
      const img=document.querySelector('.monitor-mark');
      for(let i=0;i<80;i++){if(img.getAttribute('src').startsWith('/api/avatar?')){await img.decode();return img.getAttribute('src');} await new Promise(r=>setTimeout(r,100));}
      throw Error('Profile picture was not restored');
    })()`);
    assert.equal(restored, saved.src);
    assert.ok(fs.existsSync(path.join(isolated, 'dashboard/avatar.png')));
    console.log('PASS: clicking the portrait invokes the picker; selected image renders, stays local, and survives reload');
    const settings = await wc.executeJavaScript(`(async()=>{
      const get=id=>document.getElementById('osrs-settings-'+id);
      const wait=async check=>{for(let i=0;i<80;i++){if(check())return;await new Promise(r=>setTimeout(r,80));}throw Error('Settings did not settle');};
      document.getElementById('settings-open').click();
      await wait(()=>!get('share').disabled);
      const off=!get('share').checked;
      get('update').click();
      await wait(()=>get('update-status').textContent.includes('unavailable in this run'));
      get('share').click();
      await wait(()=>!get('review').hidden);
      get('review').click();
      await wait(()=>!get('send').hidden);
      const report=JSON.parse(get('report').querySelector('pre').textContent);
      get('cancel').click();
      await wait(()=>get('report').hidden&&!get('share').disabled);
      get('share').click();
      await wait(()=>!get('share').disabled&&!get('share').checked);
      get('close').click();
      return {version:get('version').textContent,off,schema:report.schema};
    })()`);
    assert.deepEqual(settings,{version:require('../package.json').version,off:true,schema:1});
    console.log('PASS: Settings shows the installed version, invokes the manual updater and previews/cancels an opted-in support report offline');
  }
  await wc.executeJavaScript(`void window.open('https://oldschool.runescape.wiki/w/Varrock');
    void window.open('https://example.invalid/'); void window.open('osrs://dashboard/wiki');`);
  assert.deepEqual(external, ['https://oldschool.runescape.wiki/w/Varrock']);
  await wc.executeJavaScript(`void (location.href = 'https://example.invalid/')`);
  await new Promise(resolve => setTimeout(resolve, 120));
  assert.equal(wc.getURL(), 'osrs://dashboard/');
  assert.equal(BrowserWindow.getAllWindows().length, 1);
  const second = await promisify(execFile)(process.execPath, [__filename, `--isolated-profile=${isolated}`, '--assert-secondary'], {timeout: 8000, encoding: 'utf8'});
  assert.match(second.stdout, /SECOND_INSTANCE_REJECTED/);
  const pids = execFileSync('/usr/bin/pgrep', ['-P', String(process.pid)], {encoding:'utf8'}).trim().split(/\s+/);
  for (const pid of [String(process.pid), ...pids]) {
    try {
      const listening = execFileSync('/usr/sbin/lsof', ['-Pan', '-p', pid, '-iTCP', '-sTCP:LISTEN'], {encoding:'utf8'});
      assert.equal(listening.trim(), '');
    } catch (error) {
      if (error.status !== 1 || error.stdout) throw error;
    }
  }
  const screenshot = path.join(isolated, 'native-smoke.png');
  fs.writeFileSync(screenshot, (await wc.capturePage()).toPNG());
  console.log(`PASS: native window, secure origin + map iframe, ${real ? 'local Wiki + unlinked write rejection' : 'UTF-8 write'}, public tile canvas, permissions/popups/navigation policy, single instance, no TCP listeners`);
  console.log(screenshot);
  app.quit();
})().catch(error => { console.error(error); app.exit(1); });
