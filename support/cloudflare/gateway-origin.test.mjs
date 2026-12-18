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
