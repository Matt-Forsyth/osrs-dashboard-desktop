import test from 'node:test';
import assert from 'node:assert/strict';
import worker from './gateway.mjs';

const BASE='https://api.forsythdevelopment.com';
const REPORT='/v1/osrs-dashboard/support';
function env() {
  const calls=[];
  return {calls, OSRS_INGEST_SECRET:'test-only-not-a-credential', SUPPORT_ORIGIN:{
    async fetch(input, options){ calls.push([input, options]);
      return new Response(JSON.stringify({receipt:'00000000-0000-4000-8000-000000000001'}),{status:201,headers:{'Content-Type':'application/json'}});
    },
  }};
}
function post(body='{}', headers={}) {
  return new Request(BASE+REPORT,{method:'POST',headers:{'Content-Type':'application/json','CF-Connecting-IP':'203.0.113.9',...headers},body});
}

test('only the fixed host and write-only route go to the server', async()=>{
  const bindings=env();
  assert.equal((await worker.fetch(new Request(BASE+REPORT),bindings)).status,405);
  assert.equal((await worker.fetch(new Request(BASE+'/internal'),bindings)).status,404);
  assert.equal((await worker.fetch(new Request('https://different.example'+REPORT,{method:'POST'}),bindings)).status,404);
  assert.equal(bindings.calls.length,0);
  const response=await worker.fetch(post('{"schema":1}',{'X-OSRS-Ingest-Secret':'spoof','X-OSRS-Client-IP':'127.0.0.1','Cookie':'spoof'}),bindings);
  assert.equal(response.status,201);
  const [[target,options]]=bindings.calls;
  assert.equal(new URL(target).pathname,REPORT);
  assert.equal(options.headers.get('X-OSRS-Ingest-Secret'), bindings.OSRS_INGEST_SECRET);
  assert.equal(options.headers.get('X-OSRS-Client-IP'),'203.0.113.9');
  assert.equal(options.headers.get('Cookie'),null);
  assert.equal(new TextDecoder().decode(options.body),'{"schema":1}');
});

test('overflow, unsupported payloads, and missing ingress secret never reach the host', async()=>{
  const bindings=env();
  assert.equal((await worker.fetch(post('x'.repeat(256*1024+1)),bindings)).status,413);
  assert.equal((await worker.fetch(post('{}',{'Content-Type':'text/plain'}),bindings)).status,415);
  assert.equal((await worker.fetch(post('{}',{'Content-Encoding':'gzip'}),bindings)).status,415);
  assert.equal((await worker.fetch(post(),{...bindings,OSRS_INGEST_SECRET:''})).status,503);
  assert.equal(bindings.calls.length,0);
});
