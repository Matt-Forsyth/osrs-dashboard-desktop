import test from 'node:test';
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {createInterface} from 'node:readline';
import {mkdtemp,readFile,readdir,rm,stat} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import worker from './gateway.mjs';

test('presence writes through the gateway but count stays on a separate loopback listener',{timeout:15000},async t=>{
  const dir=await mkdtemp(join(tmpdir(),'osrs-presence-'));
  const spool=join(dir,'reports');
  const supportSecret='s'.repeat(43), writeSecret='w'.repeat(43), countSecret='c'.repeat(43);
  const file=fileURLToPath(new URL('../origin/receiver.py',import.meta.url));
  const childEnv={...process.env,OSRS_INGEST_SECRET:supportSecret,
    OSRS_PRESENCE_WRITE_SECRET:writeSecret,OSRS_PRESENCE_COUNT_SECRET:countSecret};
  delete childEnv.CREDENTIALS_DIRECTORY;
  const child=spawn(process.env.PYTHON || 'python3',['-IB',file,'--port','0','--spool',spool,
    '--presence-count-port','0','--rate-limit','1'],{env:childEnv,stdio:['ignore','pipe','pipe']});
  const errors=[];
  child.stderr.setEncoding('utf8').on('data',chunk=>errors.push(chunk));
  const exited=once(child,'close');
  t.after(async()=>{
    if(child.exitCode===null && child.signalCode===null) child.kill('SIGTERM');
    await exited;
    await rm(dir,{recursive:true,force:true});
  });
  const lines=createInterface({input:child.stdout})[Symbol.asyncIterator]();
  const port=/^ready (\d+)$/.exec((await lines.next()).value)?.[1];
  assert.ok(port,`receiver did not start: ${errors.join('')}`);
  const countPort=/^presence count ready (\d+)$/.exec((await lines.next()).value)?.[1];
  assert.ok(countPort);
  const origin=`http://127.0.0.1:${port}`, operator=`http://127.0.0.1:${countPort}`;
  const write='/v1/osrs-dashboard/presence', count='/internal/osrs-dashboard/presence/count';
  const writeHeader='X-OSRS-Presence-Write-Secret', countHeader='X-OSRS-Presence-Count-Secret';
  const api='https://api.forsythdevelopment.com';
  const body=JSON.stringify({session_id:'a'.repeat(32)});
  const raw={method:'POST',headers:{'Content-Type':'application/json'},body};
  let upstream=0;
  const env={OSRS_INGEST_SECRET:supportSecret,OSRS_PRESENCE_WRITE_SECRET:writeSecret,
    SUPPORT_ORIGIN:{fetch(url,options){
      upstream++;
      assert.equal(url,`http://127.0.0.1${write}`);
      assert.equal(options.redirect,'manual');
      assert.deepEqual(Object.fromEntries(options.headers),{
        'content-type':'application/json',[writeHeader.toLowerCase()]:writeSecret,
      });
      return fetch(origin+write,options);
    }}};
  assert.equal((await fetch(origin+write,raw)).status,403);
  const input=()=>new Request(api+write,{...raw,headers:{...raw.headers,
    [writeHeader]:'spoof',[countHeader]:'spoof','X-OSRS-Client-IP':'192.0.2.1',
    'CF-Connecting-IP':'192.0.2.1','Cookie':'spoof','User-Agent':'spoof'}});
  for(let i=0;i<2;i++){
    const response=await worker.fetch(input(),env);
    assert.equal(response.status,204);
    assert.equal(await response.text(),'');
    assert.equal(response.headers.get('Cache-Control'),'no-store');
  }
  const countOptions={headers:{[countHeader]:countSecret}};
  assert.equal((await worker.fetch(new Request(api+count,countOptions),env)).status,404);
  assert.equal((await fetch(origin+count,countOptions)).status,404);
  assert.equal((await fetch(operator+write,raw)).status,404);
  assert.equal((await fetch(operator+count,{headers:{[countHeader]:writeSecret}})).status,403);
  const total=await fetch(operator+count,countOptions);
  assert.equal(total.status,200);
  assert.equal(total.headers.get('Cache-Control'),'no-store');
  assert.deepEqual(await total.json(),{active_sessions:1});
  assert.equal(upstream,2);
  assert.deepEqual(await readdir(spool),[]);
  assert.deepEqual(errors,[]);
});

test('synthetic report is forwarded once and stored byte-for-byte, with no public read route',{timeout:15000},async t=>{
  const dir=await mkdtemp(join(tmpdir(),'osrs-gateway-'));
  const spool=join(dir,'reports');
  const secret='t'.repeat(43);
  const file=fileURLToPath(new URL('../origin/receiver.py',import.meta.url));
  const child=spawn(process.env.PYTHON || 'python3',['-B',file,'--port','0','--spool',spool],{
    env:{...process.env,OSRS_INGEST_SECRET:secret},stdio:['ignore','pipe','inherit'],
  });
  t.after(async()=>{
    if(child.exitCode===null){child.kill('SIGTERM');await once(child,'close');}
    await rm(dir,{recursive:true,force:true});
  });
  const line=createInterface({input:child.stdout});
  const [ready]=await once(line,'line');
  const port=/^ready (\d+)$/.exec(ready)?.[1];
  assert.ok(port);
  const origin=`http://127.0.0.1:${port}`;
  const report=JSON.stringify({schema:1,version:'0.0.0',platform:'darwin',generatedAt:'2026-01-01T00:00:00Z',profile:{},diagnostics:{}},null,2);
  const route='/v1/osrs-dashboard/support';
  const raw={method:'POST',headers:{'Content-Type':'application/json'},body:report};
  const untrusted=await fetch(origin+route,raw);
  assert.equal(untrusted.status,403);
  const env={OSRS_INGEST_SECRET:secret,SUPPORT_ORIGIN:{fetch(url,options){return fetch(origin+new URL(url).pathname,options);}}};
  const input=new Request(`https://api.forsythdevelopment.com${route}`,{...raw,headers:{...raw.headers,'CF-Connecting-IP':'203.0.113.1'}});
  const receipt=await worker.fetch(input,env);
  assert.equal(receipt.status,201);
  const {receipt:id}=await receipt.json();
  const stored=(await readdir(spool)).filter(name=>name.includes(id));
  assert.equal(stored.length,1);
  const saved=join(spool,stored[0]);
  assert.equal(await readFile(saved,'utf8'),report);
  assert.equal((await stat(saved)).mode&0o777,0o600);
  const reject=await worker.fetch(new Request(`https://api.forsythdevelopment.com${route}/${id}`),env);
  assert.equal(reject.status,404);
});
