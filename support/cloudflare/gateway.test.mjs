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

const PATH='/v1/osrs-dashboard/presence';
const PRESENCE_URL=BASE+PATH;
const HEARTBEAT=`{"session_id":"${'a'.repeat(32)}"}`;
const heartbeat=(body=HEARTBEAT,headers={},url=PRESENCE_URL)=>new Request(url,{
  method:'POST',headers:{'Content-Type':'application/json',...headers},body,duplex:'half',
});
function bindings() {
  const calls=[];
  return {calls,OSRS_INGEST_SECRET:'s'.repeat(43),OSRS_PRESENCE_WRITE_SECRET:'w'.repeat(43),
    SUPPORT_ORIGIN:{async fetch(...args){calls.push(args);return new Response(null,{status:204});}}};
}

test('public presence requires the exact HTTPS POST and valid dedicated secret',async()=>{
  const env=bindings();
  for(const url of [PRESENCE_URL+'?',PRESENCE_URL+'?x=1',PRESENCE_URL+'/',
    'http://api.forsythdevelopment.com'+PATH,'https://api.forsythdevelopment.com:8443'+PATH,
    'https://other.example'+PATH]) {
    assert.equal((await worker.fetch(heartbeat(HEARTBEAT,{},url),env)).status,404);
  }
  const options=await worker.fetch(new Request(PRESENCE_URL,{method:'OPTIONS'}),env);
  assert.equal(options.status,405);
  assert.equal(options.headers.get('Allow'),'POST');
  assert.equal(options.headers.get('Access-Control-Allow-Origin'),null);
  for(const secret of [undefined,'bad',env.OSRS_INGEST_SECRET]) {
    assert.equal((await worker.fetch(heartbeat(),{...env,OSRS_PRESENCE_WRITE_SECRET:secret})).status,503);
  }
  assert.equal(env.calls.length,0);
});

test('presence rejects malformed JSON, compression, and actual stream overflow before forwarding',async()=>{
  const env=bindings();
  for(const body of [HEARTBEAT.toUpperCase(),HEARTBEAT.replace('"session_id"','"session_\\u0069d"'),
    HEARTBEAT.slice(0,-1)+',"x":0}', '\ufeff'+HEARTBEAT, HEARTBEAT+'\u2028']) {
    assert.equal((await worker.fetch(heartbeat(body),env)).status,400);
  }
  for(const headers of [{'Content-Type':'application/json, application/json'},{'Content-Encoding':'gzip'}]) {
    assert.equal((await worker.fetch(heartbeat(HEARTBEAT,headers),env)).status,415);
  }
  for(const headers of [{},{'Content-Length':String(HEARTBEAT.length)}]) {
    let cancelled=false;
    const stream=new ReadableStream({start(controller){
      controller.enqueue(new TextEncoder().encode(HEARTBEAT));
      controller.enqueue(new TextEncoder().encode(' '.repeat(64)));
    },cancel(){cancelled=true;}});
    assert.equal((await worker.fetch(heartbeat(stream,headers),env)).status,413);
    assert.equal(cancelled,true);
  }
  assert.equal(env.calls.length,0);
});

test('presence never relays unexpected upstream bodies, cookies, or redirects',async()=>{
  for(const status of [200,302,400,403,413,503]) {
    const env={OSRS_PRESENCE_WRITE_SECRET:'w'.repeat(43),SUPPORT_ORIGIN:{async fetch(){
      return new Response('{"active_sessions":81}',{status,headers:{'Set-Cookie':'private','Location':'/private'}});
    }}};
    const response=await worker.fetch(heartbeat(),env);
    assert.equal(response.status,[400,413].includes(status)?status:503);
    assert.equal(response.headers.get('Cache-Control'),'no-store');
    assert.equal(response.headers.get('Location'),null);
    assert.equal(response.headers.get('Set-Cookie'),null);
    assert.doesNotMatch(await response.text(),/active_sessions/);
  }
});
