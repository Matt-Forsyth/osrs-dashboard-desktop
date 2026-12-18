'use strict';

const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.join(__dirname, '../../payload/osrs-dashboard');
const read = file => readFileSync(path.join(root, file), 'utf8');

function mount(script, respond) {
  const elements = new Map();
  const requests = [];
  const events = new EventTarget();
  class Element extends EventTarget {
    children = [];
    attributes = {};
    value = '';
    textContent = '';
    disabled = false;
    hidden = false;
    open = false;
    set innerHTML(markup) { addMarkup(markup); }
    querySelector(selector) { return selector === 'pre' ? new Element() : elements.get(selector.slice(1)); }
    contains(element) { return element === this || this.children.some(child => child.contains(element)); }
    get firstElementChild() { return this.children[0]; }
    append(...children) { this.children.push(...children); for (const child of children) child.parent = this; }
    replaceChildren() { this.children = []; }
    remove() { this.parent.children = this.parent.children.filter(child => child !== this); }
    setAttribute(name, value) { this.attributes[name] = value; }
    focus() { document.activeElement = this; }
    showModal() { this.open = true; }
    close() { this.open = false; }
    click() { if (!this.disabled) this.dispatchEvent(new Event('click')); }
  }
  const document = {
    body: new Element(),
    getElementById: id => elements.get(id) || null,
    createElement: () => new Element(),
    addEventListener: events.addEventListener.bind(events),
    dispatchEvent: events.dispatchEvent.bind(events),
  };
  function addMarkup(markup) {
    for (const [html, id] of markup.matchAll(/<[a-z][\w-]*\b[^<>]*\bid="([^"]+)"[^<>]*>/gi)) {
      const element = new Element();
      element.hidden = /\shidden(?:\s|>|=)/.test(html);
      element.disabled = /\sdisabled(?:\s|>|=)/.test(html);
      element.type = /\stype="([^"]+)"/.exec(html)?.[1];
      elements.set(id, element);
    }
  }
  const page = read('index.html');
  if (script === 'agent-chat.js') assert.ok(page.includes('<script src="/assets/agent-chat.js" defer>'), 'Chat script is loaded by the dashboard');
  addMarkup(page);
  vm.runInNewContext(read(script), {
    document, Event, TextEncoder,
    fetch: async (url, options) => {
      assert.match(url, /^\/api\//);
      assert.equal(options.redirect, 'error');
      const request = {url, method: options.method || 'GET', body: options.body && JSON.parse(options.body)};
      requests.push(request);
      return respond(request);
    },
  });
  return {get: id => { assert.ok(elements.has(id), `Missing #${id}`); return elements.get(id); }, requests, events};
}

const tick = () => new Promise(resolve => setImmediate(resolve));
const ok = value => ({ok:true, json:async () => value});
const saved = {provider:'openai', endpoint:'https://api.openai.com/v1', model:'test-model', hasKey:true, available:true};
const fire = (element, type) => element.dispatchEvent(new Event(type, {cancelable:true}));

test('chat sends only explicit conversation text and renders replies literally', async () => {
  const markup = '<img src=x onerror=alert(1)>\nAnswer';
  const {get, requests} = mount('agent-chat.js', ({url}) => {
    if (url === '/api/agent-settings') return ok(saved);
    assert.equal(url, '/api/agent-chat');
    return ok({reply:markup});
  });
  assert.deepEqual(requests, []);
  get('agent-chat-open').click();
  await tick();
  assert.equal(get('agent-chat-panel').hidden, false);
  assert.equal(requests.some(r => r.method === 'POST'), false);
  get('agent-chat-question').value = 'What should I train?';
  fire(get('agent-chat-form'), 'submit');
  await tick();
  assert.deepEqual(requests.filter(r => r.method === 'POST'), [{url:'/api/agent-chat', method:'POST', body:{messages:[{role:'user', content:'What should I train?'}]}}]);
  const rendered = get('agent-chat-history').children.at(-1).children.at(-1);
  assert.equal(rendered.textContent, markup);
  assert.deepEqual(rendered.children, []);
});

test('chat identifies NVIDIA and discloses forwarding before enabling Send only for the internal trial', async () => {
  const config = {...saved, endpoint:'https://router.example.ts.net:8443/v1', model:'osrs-internal', hasKey:false};
  const {get, requests, events} = mount('agent-chat.js', () => ok(config));
  get('agent-chat-open').click();
  assert.equal(get('agent-chat-send').disabled, true);
  await tick();
  assert.equal(get('agent-chat-connection').textContent, 'Provider: OpenAI');
  config.internalTrial = true;
  events.dispatchEvent(new Event('osrs-agent-settings-changed'));
  assert.equal(get('agent-chat-send').disabled, true);
  await tick();
  const notice = get('agent-chat-connection').textContent;
  assert.match(notice, /Provider: NVIDIA/i);
  assert.match(notice, /forwarded to NVIDIA/i);
  assert.match(notice, /test data only/i);
  assert.doesNotMatch(notice, /OpenAI/);
  assert.equal(get('agent-chat-send').disabled, false);
  assert.equal(requests.some(r => r.method === 'POST'), false);
});

test('chat bounds pending history, context length, and message size', async () => {
  const {get, requests} = mount('agent-chat.js', ({url}) => url === '/api/agent-settings' ? ok(saved) : ok({reply:'y'.repeat(4100)}));
  get('agent-chat-open').click();
  await tick();
  for (let turn = 0; turn < 8; turn++) {
    get('agent-chat-question').value = `${turn}:${'x'.repeat(4100)}`;
    fire(get('agent-chat-form'), 'submit');
    assert.ok(get('agent-chat-history').children.length <= 12, 'visible history stays bounded even while sending');
    await tick();
  }
  const {messages} = requests.at(-1).body;
  assert.ok(messages.length > 2 && messages.length <= 12);
  assert.equal(messages[0].role, 'user');
  assert.ok(messages.every(message => message.content.length === 4000));
  assert.match(messages.at(-1).content, /^7:/);
  assert.equal(get('agent-chat-history').children.length, 12);
});

test('trial chat keeps an oversized UTF-8 prompt as a draft without sending', async () => {
  const {get, requests} = mount('agent-chat.js', () => ok({...saved, internalTrial:true}));
  get('agent-chat-open').click();
  await tick();
  const draft = '界'.repeat(3000);
  get('agent-chat-question').value = draft;
  fire(get('agent-chat-form'), 'submit');
  await tick();
  assert.equal(get('agent-chat-question').value, draft);
  assert.match(get('agent-chat-status').textContent, /8 KiB.*UTF-8/i);
  assert.equal(requests.some(r => r.method === 'POST'), false);
});

test('trial chat keeps long multibyte replies visible but bounds their follow-up context', async () => {
  const reply = '界'.repeat(3000);
  const {get, requests} = mount('agent-chat.js', ({url}) => url === '/api/agent-settings'
    ? ok({...saved, internalTrial:true}) : ok({reply}));
  get('agent-chat-open').click();
  await tick();
  const ask = text => { get('agent-chat-question').value = text; fire(get('agent-chat-form'), 'submit'); };
  ask('How do I train Crafting?');
  await tick();
  assert.equal(get('agent-chat-history').children.at(-1).children.at(-1).textContent, reply);
  ask('What gear should I bring?');
  await tick();
  const {messages} = requests.at(-1).body;
  assert.ok(messages[1].content === reply.slice(0, 2730), 'assistant context ends on a complete UTF-8 character');
  assert.deepEqual(messages.at(-1), {role:'user', content:'What gear should I bring?'});
  assert.equal(requests.filter(r => r.method === 'POST').length, 2);
});

test('chat restores the typed draft after an error without automatically retrying', async () => {
  const {get, requests} = mount('agent-chat.js', ({url}) => url === '/api/agent-settings' ? ok(saved) : ok({error:'fake-provider-error'}));
  get('agent-chat-open').click();
  await tick();
  get('agent-chat-question').value = 'Which quest next?';
  fire(get('agent-chat-form'), 'submit');
  fire(get('agent-chat-form'), 'submit');
  await tick();
  assert.equal(requests.filter(r => r.method === 'POST').length, 1);
  assert.equal(get('agent-chat-question').value, 'Which quest next?');
  assert.equal(get('agent-chat-history').children.length, 0);
  assert.match(get('agent-chat-status').textContent, /try again/i);
});

test('changing chat settings drops earlier replies and ignores a pending reply', async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  let chatRequests = 0;
  const {get, requests, events} = mount('agent-chat.js', ({url}) => {
    if (url === '/api/agent-settings') return ok(saved);
    return ++chatRequests === 2 ? pending : ok({reply:'First reply'});
  });
  get('agent-chat-open').click();
  await tick();
  const ask = text => { get('agent-chat-question').value = text; fire(get('agent-chat-form'), 'submit'); };
  ask('First question');
  await tick();
  ask('In flight');
  events.dispatchEvent(new Event('osrs-agent-settings-changed'));
  release(ok({reply:'Should not appear'}));
  await tick();
  assert.equal(get('agent-chat-history').children.length, 0);
  ask('Next provider question');
  await tick();
  assert.deepEqual(requests.at(-1).body, {messages:[{role:'user', content:'Next provider question'}]});
});

test('an unavailable provider blocks chat submissions', async () => {
  const {get, requests} = mount('agent-chat.js', () => ok({...saved, available:false}));
  get('agent-chat-open').click();
  await tick();
  get('agent-chat-question').value = 'Can I send this?';
  fire(get('agent-chat-form'), 'submit');
  assert.equal(get('agent-chat-send').disabled, true);
  assert.equal(requests.filter(r => r.method === 'POST').length, 0);
});

async function openSettings(respond) {
  const ui = mount('settings.js', request => request.url === '/api/settings'
    ? ok({version:'test', shareSupport:false, shareOnlinePresence:false}) : respond(request));
  ui.get('settings-open').click();
  await tick();
  return {...ui, field: id => ui.get(`osrs-settings-agent-${id}`)};
}

const withoutSecret = ({provider, endpoint, model}) => ({provider, endpoint, model});

test('settings omit an unchanged saved key and never display secrets from responses', async () => {
  const {field, requests} = await openSettings(({method}) => method === 'POST'
    ? ok({...saved, model:'replacement'}) : ok({...saved, apiKey:'fake-should-not-render'}));
  assert.equal(field('key').type, 'password');
  assert.equal(field('key').value, '');
  assert.equal(field('model').value, saved.model);
  field('model').value = 'replacement';
  fire(field('form'), 'submit');
  await tick();
  assert.deepEqual(requests.at(-1), {url:'/api/agent-settings', method:'POST', body:{...withoutSecret(saved), model:'replacement'}});
  assert.equal(field('key').value, '');
  assert.match(field('status').textContent, /saved/i);
});

test('a different provider or endpoint requires re-entering the key', async () => {
  const {field, requests} = await openSettings(({method, body}) => method === 'POST'
    ? ok({...saved, ...withoutSecret(body)}) : ok(saved));
  const writes = () => requests.filter(r => r.method === 'POST');
  const endpoint = field('endpoint');
  const provider = field('provider');
  const key = field('key');
  key.value = 'fake-previous-entry';
  provider.value = 'anthropic';
  fire(provider, 'change');
  assert.equal(endpoint.value, 'https://api.anthropic.com/v1');
  assert.equal(key.value, '');
  fire(field('form'), 'submit');
  assert.equal(writes().length, 0);
  assert.match(field('status').textContent, /enter.*key/i);
  key.value = 'fake-entry-for-old-endpoint';
  endpoint.value = 'https://example.invalid/v1';
  fire(endpoint, 'input');
  assert.equal(key.value, '');
  key.value = 'fake-replacement';
  fire(field('form'), 'submit');
  await tick();
  assert.deepEqual(writes().map(r => r.body), [{provider:'anthropic', endpoint:endpoint.value, model:field('model').value, apiKey:'fake-replacement'}]);
  assert.equal(key.value, '');
});

test('settings allow changing to exact keyless HTTP loopback endpoints', async () => {
  const {field, requests} = await openSettings(({method, body}) => method === 'POST'
    ? ok({...withoutSecret(body), hasKey:false, available:true}) : ok(saved));
  const writes = () => requests.filter(r => r.method === 'POST').map(r => r.body);
  const endpoints = ['http://localhost:3000/v1', 'http://127.0.0.1/v1', 'http://[::1]:8000/v1'];
  for (const endpoint of endpoints) {
    field('endpoint').value = endpoint;
    fire(field('endpoint'), 'input');
    assert.match(field('hint').textContent, /no API key/i);
    fire(field('form'), 'submit');
    await tick();
  }
  assert.deepEqual(writes(), endpoints.map(endpoint => ({...withoutSecret(saved), endpoint})));
  for (const endpoint of ['http://localhost.example/v1', 'http://127.1/v1', 'http://localhost@example.test/v1', 'https://localhost/v1']) {
    field('endpoint').value = endpoint;
    fire(field('endpoint'), 'input');
    fire(field('form'), 'submit');
    assert.equal(writes().length, endpoints.length);
  }
});

test('Copilot uses native sign-in and clears credentials when switching', async () => {
  const {field, requests} = await openSettings(({method, body}) => method === 'POST'
    ? ok({...withoutSecret(body), hasKey:false, available:false}) : ok(saved));
  field('provider').value = 'copilot';
  fire(field('provider'), 'change');
  assert.equal(field('endpoint').disabled, true);
  assert.equal(field('key').disabled, true);
  assert.match(field('hint').textContent, /sign in.*copilot/i);
  fire(field('form'), 'submit');
  await tick();
  assert.deepEqual(requests.at(-1).body, {provider:'copilot', endpoint:'', model:field('model').value, clearKey:true});
});

test('settings explicitly clear a saved key without submitting a password or other edits', async () => {
  const {field, requests} = await openSettings(({method}) => method === 'POST'
    ? ok({...saved, hasKey:false, available:false}) : ok(saved));
  field('key').value = 'fake-unsaved';
  field('model').value = 'unsaved-model';
  field('clear').click();
  await tick();
  assert.deepEqual(requests.at(-1).body, {...withoutSecret(saved), clearKey:true});
  assert.equal(field('key').value, '');
  assert.equal(field('clear').hidden, true);
});
