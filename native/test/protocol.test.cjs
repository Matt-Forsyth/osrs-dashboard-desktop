const assert = require('node:assert/strict');
const test = require('node:test');

const base = 'osrs://dashboard';
const fake = (calls) => ({ async request(...args) {
  calls.push(args);
  return {status: 201, body: Buffer.from([0, 0x80, 0xff]), headers: {
    'Content-Type': 'image/png', 'Cache-Control': 'no-store', 'Set-Cookie': 'bad=1',
    'Access-Control-Allow-Origin': '*',
  }};
}});

test('manual update requests stay in the native updater and do not reach Python', async () => {
  const { dashboardHandler, HOME } = require('../protocol.cjs');
  let called=0;
  const handle=dashboardHandler({request:()=>assert.fail('manual update must not call Python')},{checkUpdate:async()=>{called++;return 'current'}});
  const issue=(body,origin=HOME)=>handle(new Request(`${HOME}/api/check-update`,{method:'POST',headers:{'Content-Type':'application/json',Origin:origin},body}));
  assert.equal((await issue('{}','https://foreign.example')).status,403);
  assert.equal((await issue('{"url":"https://foreign.example"}')).status,400);
  const result=await issue('{}');
  assert.equal(result.status,200);
  assert.deepEqual(await result.json(),{status:'current'});
  assert.equal(called,1);
});

test('agent settings and chat stay in the main process', async () => {
  const {dashboardHandler}=require('../protocol.cjs');
  const seen=[];
  const settings={provider:'openai',endpoint:'https://example.test/v1',model:'example',hasKey:true,available:true};
  class AgentError extends Error { status=400; }
  const agent={
    getSettings:async()=>({...settings,apiKey:'never-return-this'}),
    saveSettings:async body=>{seen.push(body);return settings;},
    chat:async body=>{seen.push(body);if(!body.messages) throw new AgentError('Invalid chat.'); return 'Read the OSRS Wiki.';},
  };
  const handle=dashboardHandler({request:()=>assert.fail('never send credentials to Python')},{agent,AgentError});
  const send=(route,body,origin=base)=>handle(new Request(base+route,body===undefined?{}:{method:'POST',
    headers:{origin,'Content-Type':'application/json'},body:JSON.stringify(body)}));
  assert.deepEqual(await (await send('/api/agent-settings')).json(),settings);
  assert.equal((await send('/api/agent-settings?redirect=x')).status,400);
  assert.equal((await send('/api/agent-settings',{apiKey:'fixture'},'https://example.test')).status,403);
  assert.equal((await send('/api/agent-settings',{apiKey:'fixture'})).status,200);
  assert.deepEqual(await (await send('/api/agent-chat',{messages:[{role:'user',content:'What is OSRS?'}]})).json(),{reply:'Read the OSRS Wiki.'});
  assert.deepEqual(await (await send('/api/agent-chat',{})).json(),{error:'Invalid chat.'});
  assert.equal(seen.length,3);
});

test('handler maps an exact dashboard route with query and binary response', async () => {
  const { dashboardHandler } = require('../protocol.cjs');
  const calls = [];
  const response = await dashboardHandler(fake(calls))(new Request(base + '/api/wiki?title=a%20b'));
  assert.deepEqual(calls, [['GET', '/api/wiki?title=a%20b', null]]);
  assert.equal(response.status, 201);
  assert.equal(response.headers.get('content-type'), 'image/png');
  assert.equal(response.headers.get('set-cookie'), null);
  assert.equal(response.headers.get('access-control-allow-origin'), null);
  assert.deepEqual(new Uint8Array(await response.arrayBuffer()), Uint8Array.of(0, 128, 255));
});

test('handler only forwards supported method/path pairs and rejects foreign origins', async () => {
  const { dashboardHandler } = require('../protocol.cjs');
  const calls = [];
  const handle = dashboardHandler(fake(calls));
  for (const [url, options, status] of [
    ['osrs://other/api/data', {}, 404], [base + ':99/api/data', {}, 404],
    [base + '/api/unknown', {}, 404], [base + '/osrs-dashboard/desktop_bridge.py', {}, 404],
    [base + '/api/data', {method: 'POST'}, 405],
    [base + '/api/state', {method: 'POST', headers: {origin: 'https://other.invalid'}}, 403],
    [base + '/api/state', {method: 'POST', body: 'hi'}, 415],
    [base + '/api/state', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{'}, 400],
    [base + '/api/state', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '"' + 'x'.repeat(262144) + '"'}, 413],
  ]) assert.equal((await handle(new Request(url, options))).status, status, url);
  assert.deepEqual(calls, []);
});

test('handler passes UTF-8 JSON text unchanged, and DELETE accepts a query', async () => {
  const { dashboardHandler } = require('../protocol.cjs');
  const calls = [];
  const handle = dashboardHandler(fake(calls));
  const body = ' {"title":"Café"} ';
  await handle(new Request(base + '/api/goals', {method: 'POST', headers: {'content-type': 'application/json; charset=utf-8', origin: base}, body}));
  await handle(new Request(base + '/api/goals?id=custom-1', {method: 'DELETE'}));
  assert.deepEqual(calls, [['POST', '/api/goals', body], ['DELETE', '/api/goals?id=custom-1', null]]);
});

test('handler keeps internal redirects and strips untrusted redirect destinations', async () => {
  const { dashboardHandler } = require('../protocol.cjs');
  for (const [location, code] of [['/map/?x=1', 302], ['https://evil.invalid/', 502], ['/api/data', 502]]) {
    const response = await dashboardHandler({request: () => ({status: 302, headers: {Location: location}, body: Buffer.alloc(0)})})(new Request(base + '/map?x=1'));
    assert.equal(response.status, code);
    if (code === 302) assert.equal(response.headers.get('location'), base + location);
  }
});

test('navigation and subresource policies only allow dashboard documents, public terrain images, and Wiki external links', () => {
  const { allowResource, dashboardDocument, wikiLink, TERRAIN } = require('../protocol.cjs');
  assert.equal(dashboardDocument(base + '/wiki?title=Varrock'), true);
  assert.equal(dashboardDocument(base + '/api/data'), false);
  assert.equal(dashboardDocument('file:///etc/hosts'), false);
  assert.equal(allowResource({url: TERRAIN + '2/0/0/0.png', method: 'GET', resourceType: 'image'}), true);
  for (const [url, resourceType] of [[TERRAIN + '2/0/0/0.png', 'xhr'], [TERRAIN + '2/0/0/0.png?data=private', 'image'],
    [TERRAIN.replace('raw.githubusercontent.com', 'other.invalid') + '0.png', 'image'], ['https://127.0.0.1/image.png', 'image']]) {
    assert.equal(allowResource({url, method: 'GET', resourceType}), false);
  }
  assert.equal(wikiLink('https://oldschool.runescape.wiki/w/Varrock#Shops'), true);
  for (const url of ['http://oldschool.runescape.wiki/w/Varrock', 'https://oldschool.runescape.wiki.evil.invalid/w/Varrock',
    'https://x@oldschool.runescape.wiki/w/Varrock', 'https://oldschool.runescape.wiki:999/w/Varrock',
    'https://oldschool.runescape.wiki/w/Special:Redirect', 'https://oldschool.runescape.wiki/w/Varrock?private=1']) assert.equal(wikiLink(url), false);
});
