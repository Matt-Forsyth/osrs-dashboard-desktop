'use strict';

const assert = require('node:assert/strict');
const {execFile} = require('node:child_process');
const {mkdtempSync, readFileSync, rmSync, writeFileSync} = require('node:fs');
const {tmpdir} = require('node:os');
const path = require('node:path');
const test = require('node:test');
const {promisify} = require('node:util');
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
    requestSubmit(submitter) { if (!submitter?.disabled) this.dispatchEvent(new Event('submit',{cancelable:true})); }
  }
  const document = {
    body: new Element(),
    getElementById: id => elements.get(id) || null,
    createElement: tag => Object.assign(new Element(), {tag}),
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
    document, Event, TextEncoder, URL,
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

test('Enter sends once, Shift+Enter and IME confirmation stay in the composer', async () => {
  const {get,requests}=mount('agent-chat.js',({url})=>url==='/api/agent-settings'?ok(saved):ok({reply:'Answer'}));
  get('agent-chat-open').click();
  await tick();
  const question=get('agent-chat-question');
  const press=options=>question.dispatchEvent(Object.assign(new Event('keydown',{cancelable:true}),{key:'Enter',...options}));
  question.value='First line';
  assert.equal(press({shiftKey:true}),true);
  question.value+='\nSecond line';
  assert.equal(press({isComposing:true}),true);
  assert.equal(requests.filter(r=>r.method==='POST').length,0);
  assert.equal(press({}),false);
  press({repeat:true});
  await tick();
  assert.deepEqual(requests.filter(r=>r.method==='POST').map(r=>r.body),[
    {messages:[{role:'user',content:'First line\nSecond line'}]},
  ]);
});

test('chat expands and restores without resetting the conversation', async () => {
  const {get, requests} = mount('agent-chat.js', ({url}) => url === '/api/agent-settings' ? ok(saved) : ok({reply:'Answer'}));
  const panel = get('agent-chat-panel');
  const expand = get('agent-chat-expand');
  const question = get('agent-chat-question');
  const history = get('agent-chat-history');
  get('agent-chat-open').click();
  await tick();
  question.value = 'First question';
  fire(get('agent-chat-form'), 'submit');
  await tick();
  const transcript = [...history.children];
  question.value = 'Unsent draft';
  const resize = (action, expanded) => {
    action();
    assert.equal(expand.attributes['aria-expanded'], String(expanded));
    assert.equal(expand.textContent, expanded ? 'Restore' : 'Expand');
    assert.equal(question.value, 'Unsent draft');
    assert.deepEqual(history.children, transcript);
    assert.equal(requests.length, 2, 'resizing must not reload settings or send a request');
  };
  resize(() => expand.click(), true);
  resize(() => expand.click(), false);
  resize(() => expand.click(), true);
  resize(() => panel.dispatchEvent(Object.assign(new Event('keydown', {cancelable:true}), {key:'Escape'})), false);
  assert.equal(panel.hidden, false);
  expand.click();
  get('agent-chat-close').click();
  assert.equal(panel.hidden, true);
  assert.equal(expand.attributes['aria-expanded'], 'false');
  get('agent-chat-open').click();
  await tick();
  fire(get('agent-chat-form'), 'submit');
  await tick();
  assert.deepEqual(requests.at(-1).body.messages, [
    {role:'user', content:'First question'}, {role:'assistant', content:'Answer'}, {role:'user', content:'Unsent draft'},
  ]);
});

// Run with OSRS_CHAT_GUI=1 to check layout in a real, isolated Electron window.
test('native chat layout expands and restores at desktop and narrow widths', {skip: process.env.OSRS_CHAT_GUI !== '1'}, async t => {
  const profile = mkdtempSync(path.join(tmpdir(), 'osrs-chat-layout-'));
  t.after(() => rmSync(profile, {recursive:true, force:true}));
  const entry = path.join(profile, 'main.cjs');
  writeFileSync(entry, `
    const assert = require('node:assert/strict');
    const {app} = require('electron');
    const {ready} = require(${JSON.stringify(path.resolve(__dirname, '../main.cjs'))});
    ready.then(async win => {
      assert.ok(win?.isVisible() && win.getNativeWindowHandle().some(Boolean));
      win.setMinimumSize(320, 320);
      for (const [width, height] of [[1200, 780], [760, 580], [420, 500]]) {
        win.setContentSize(width, height);
        await win.webContents.executeJavaScript(
          '(' + ${JSON.stringify(checkChatLayout.toString())} + ')(' + width + ')');
      }
      app.quit();
    }).catch(error => { console.error(error); app.exit(1); });
  `);
  await promisify(execFile)(require('electron'), [entry, `--isolated-profile=${profile}`], {
    env: {...process.env, OSRS_DESKTOP_PAYLOAD:path.resolve(root, '..')}, timeout:30_000,
  });
});

async function checkChatLayout(width) {
  const wait = async check => {
    for (let attempt = 0; attempt < 100; attempt++) {
      if (check()) return;
      await new Promise(resolve => setTimeout(resolve, 20));
    }
    throw new Error(`Chat layout did not settle at width ${width}`);
  };
  const get = id => document.getElementById(`agent-chat-${id}`);
  const click = id => {
    const button = get(id);
    const rect = button?.getBoundingClientRect();
    if (!rect || !button.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2))) {
      throw new Error(`Chat ${id} is not clickable at width ${width}`);
    }
    button.click();
  };
  const {fetch: originalFetch} = window;
  window.fetch = (url, ...args) => {
    if (url === '/api/agent-settings') return Promise.resolve(Response.json({provider:'openai', endpoint:'https://api.openai.com/v1', hasKey:true, available:true}));
    if (url === '/api/agent-chat') return Promise.resolve(Response.json({reply:'Synthetic answer'}));
    return originalFetch(url, ...args);
  };
  try {
    await wait(() => innerWidth === width);
    click('open');
    await wait(() => !get('send').disabled);
    get('question').value = 'Test prompt';
    click('send');
    await wait(() => get('history').textContent.includes('Synthetic answer'));
    get('question').value = 'Unsent draft';
    const transcript = get('history').lastElementChild;
    const bounds = () => get('panel').getBoundingClientRect();
    const compact = bounds();
    click('expand');
    const expanded = bounds();
    const viewport = document.documentElement.clientWidth;
    if (expanded.height <= compact.height || (width > 640 && expanded.width <= compact.width) ||
        expanded.width < viewport - 32 || expanded.x < 0 || expanded.right > viewport ||
        expanded.y < 0 || expanded.bottom > innerHeight || get('panel').scrollWidth > expanded.width) {
      throw new Error(`Chat did not expand within the viewport at width ${width}: ${JSON.stringify(expanded)}`);
    }
    const verifyContent = () => {
      if (get('question').value !== 'Unsent draft' || get('history').lastElementChild !== transcript) {
        throw new Error('Resizing changed the draft or transcript');
      }
    };
    verifyContent();
    click('expand');
    if (JSON.stringify(bounds()) !== JSON.stringify(compact)) throw new Error('Chat did not restore its compact bounds');
    verifyContent();
    click('reset');
    click('close');
  } finally {
    window.fetch = originalFetch;
  }
}

test('chat identifies NVIDIA and discloses forwarding before enabling Send only for the internal trial', async () => {
  const config = {...saved, endpoint:'https://router.example.ts.net:8443/v1', model:'osrs-internal', hasKey:false};
  const {get, requests, events} = mount('agent-chat.js', () => ok(config));
  get('agent-chat-open').click();
  assert.equal(get('agent-chat-send').disabled, true);
  await tick();
  assert.equal(get('agent-chat-connection').textContent, 'Provider: OpenAI · Destination: https://router.example.ts.net:8443');
  config.internalTrial = true;
  events.dispatchEvent(new Event('osrs-agent-settings-changed'));
  assert.equal(get('agent-chat-send').disabled, true);
  await tick();
  const notice = get('agent-chat-connection').textContent;
  assert.match(notice, /Provider: NVIDIA/i);
  assert.match(notice, /forwarded to NVIDIA/i);
  assert.match(notice, /test data only/i);
  assert.match(notice, /Destination: https:\/\/router\.example\.ts\.net:8443/);
  assert.doesNotMatch(notice, /OpenAI/);
  assert.equal(get('agent-chat-send').disabled, false);
  assert.equal(requests.some(r => r.method === 'POST'), false);
});

test('chat shows only the safe configured origin before Send', async () => {
  const config = {...saved, shareGameContext:true};
  const {get, events, requests} = mount('agent-chat.js', () => ok(config));
  get('agent-chat-open').click();
  await tick();
  for (const [endpoint, suffix] of [
    ['https://proxy.example.test:8443/path-secret?key=query-secret#fragment-secret', ' · Destination: https://proxy.example.test:8443'],
    ['http://127.0.0.1:8000/v1', ' · Destination: http://127.0.0.1:8000'],
    ['https://user:credential@proxy.example.test/v1', ''],
    ['javascript:unsafe', ''],
    ['http://proxy.example.test/v1', ''],
    ['not a URL', ''],
    ['', ''],
    [undefined, ''],
  ]) {
    config.endpoint = endpoint;
    events.dispatchEvent(new Event('osrs-agent-settings-changed'));
    assert.equal(get('agent-chat-send').disabled, true, String(endpoint));
    await tick();
    assert.equal(get('agent-chat-connection').textContent, `Provider: OpenAI${suffix}`, String(endpoint));
    assert.equal(get('agent-chat-send').disabled, false, String(endpoint));
  }
  assert.equal(requests.some(r => r.method === 'POST'), false);
});

test('chat labels a protected destination without claiming the NVIDIA alias for another model', async () => {
  const {get} = mount('agent-chat.js', () => ok({...saved, endpoint:'https://router.example.ts.net:8443/v1',
    testDataOnly:true, shareGameContext:true, searchWiki:true}));
  get('agent-chat-open').click();
  await tick();
  const notice = get('agent-chat-connection').textContent;
  assert.match(notice, /Provider: OpenAI.*Destination: https:\/\/router\.example\.ts\.net:8443.*test data only/i);
  assert.doesNotMatch(notice, /NVIDIA/);
  assert.equal(get('agent-chat-sharing').textContent, 'Game context: Off · Live Wiki lookup: Off');
});

test('chat discloses both saved options before Send without placing account data in the request', async () => {
  const config = {...saved, shareGameContext:'true'};
  const {get, requests, events} = mount('agent-chat.js', ({url}) => url === '/api/agent-settings' ? ok(config) : ok({reply:'Answer'}));
  const disclosure = get('agent-chat-sharing');
  get('agent-chat-open').click();
  assert.equal(get('agent-chat-send').disabled, true);
  await tick();
  assert.match(disclosure.textContent, /Game context: Off.*Wiki.*Off/);
  config.shareGameContext = true;
  config.searchWiki = true;
  events.dispatchEvent(new Event('osrs-agent-settings-changed'));
  assert.equal(get('agent-chat-send').disabled, true);
  await tick();
  assert.equal(get('agent-chat-send').disabled, false);
  assert.equal(disclosure.textContent, 'Game context: On · Live Wiki lookup: On');
  const page = read('index.html');
  assert.doesNotMatch(page, /Your conversation goes to your selected AI when you press Send/);
  assert.match(page, /id="agent-chat-send"[^>]+aria-describedby="agent-chat-connection agent-chat-sharing"/);
  assert.equal(requests.some(r => r.method === 'POST'), false);
  get('agent-chat-question').value = 'Which quest next?';
  fire(get('agent-chat-form'), 'submit');
  await tick();
  assert.deepEqual(requests.at(-1).body, {messages:[{role:'user', content:'Which quest next?'}]});
  config.internalTrial = true;
  events.dispatchEvent(new Event('osrs-agent-settings-changed'));
  await tick();
  assert.equal(disclosure.textContent, 'Game context: Off · Live Wiki lookup: Off');
  assert.match(get('agent-chat-connection').textContent, /NVIDIA.*test data only/i);
});

test('chat renders only allowlisted Wiki citations as literal links and omits them from the next request', async () => {
  const title = '<img src=x onerror=alert(1)>';
  const valid = 'https://oldschool.runescape.wiki/w/Varrock#Shops';
  const rejected = ['javascript:alert(1)', '/w/Varrock', '//oldschool.runescape.wiki/w/Varrock',
    'https://oldschool.runescape.wiki.evil.invalid/w/Varrock', 'https://oldschool.runescape.wiki@evil.invalid/w/Varrock',
    'http://oldschool.runescape.wiki/w/Varrock', 'https://oldschool.runescape.wiki:443/w/Varrock',
    'https://user@oldschool.runescape.wiki/w/Varrock', 'https://oldschool.runescape.wiki/w/',
    'https://oldschool.runescape.wiki/wiki/Varrock', 'https://oldschool.runescape.wiki/w/../api',
    'https://oldschool.runescape.wiki/w/Varrock?private=1', 'https://oldschool.runescape.wiki/w/%53pecial%3ARedirect',
    'https://oldschool.runescape.wiki/w/%E0%A4%A'];
  const sources = [null, {title, url:valid}, {title:'duplicate', url:valid}, ...rejected.map(url => ({title:'Untrusted', url}))];
  const {get, requests} = mount('agent-chat.js', ({url}) => url === '/api/agent-settings' ? ok({...saved, searchWiki:true})
    : ok({reply:'Answer', sources, wikiStatus:'ok'}));
  get('agent-chat-open').click();
  await tick();
  const ask = text => { get('agent-chat-question').value = text; fire(get('agent-chat-form'), 'submit'); };
  ask('First question');
  await tick();
  const last = get('agent-chat-history').children.at(-1);
  const walk = element => [element, ...element.children.flatMap(walk)];
  const links = walk(last).filter(element => element.tag === 'a');
  assert.equal(links.length, 1);
  assert.equal(links[0].href, valid);
  assert.equal(links[0].textContent, title);
  assert.deepEqual(links[0].children, []);
  assert.equal(links[0].target, '_blank');
  assert.equal(links[0].rel, 'noopener noreferrer');
  ask('Follow-up question');
  await tick();
  assert.deepEqual(requests.at(-1).body, {messages:[{role:'user', content:'First question'}, {role:'assistant', content:'Answer'}, {role:'user', content:'Follow-up question'}]});
});

test('Wiki status is attached to each reply without blocking the AI answer', async () => {
  const responses = ['unavailable', 'none', 'ok', 'unexpected'];
  const {get} = mount('agent-chat.js', ({url}) => url === '/api/agent-settings' ? ok({...saved, searchWiki:true})
    : ok({reply:'Answer', wikiStatus:responses.shift()}));
  get('agent-chat-open').click();
  await tick();
  const history = get('agent-chat-history');
  for (const match of [/Wiki lookup.*unavailable/i, /No.*Wiki sources.*found/i, /No verified.*Wiki links/i, null]) {
    get('agent-chat-question').value = 'Question';
    fire(get('agent-chat-form'), 'submit');
    await tick();
    const reply = history.children.at(-1);
    assert.equal(reply.children[1].textContent, 'Answer');
    if (match) assert.match(reply.children[2].textContent, match);
    else assert.equal(reply.children.length, 2);
  }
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

const withoutSecret = ({provider, endpoint, model, shareGameContext = false, searchWiki = false}) => ({
  provider, endpoint, model, shareGameContext, searchWiki,
});

test('settings default to off and save and reload the independent opt-ins', async () => {
  let stored = {...saved, shareGameContext:'true'};
  const {get, field, requests} = await openSettings(({method, body}) => {
    if (method === 'POST') stored = {...stored, ...body};
    return ok(stored);
  });
  const context = field('share-game-context');
  const wiki = field('search-wiki');
  assert.equal(context.type, 'checkbox');
  assert.equal(wiki.type, 'checkbox');
  assert.equal(context.checked, false);
  assert.equal(wiki.checked, false);
  assert.match(read('settings.js'), /linked character’s current gameplay details.*skills.*quests.*unlocks.*location.*items.*equipment.*bank.*goals.*selected AI.*press Send.*never.*credentials.*raw files/i);
  assert.match(read('settings.js'), /only your question text to the public OSRS Wiki.*never.*game snapshot/i);
  context.checked = true;
  fire(field('form'), 'submit');
  await tick();
  get('osrs-settings-close').click();
  get('settings-open').click();
  await tick();
  assert.equal(context.checked, true);
  assert.equal(wiki.checked, false);
  context.checked = false;
  wiki.checked = true;
  fire(field('form'), 'submit');
  await tick();
  assert.deepEqual(requests.filter(r => r.method === 'POST').map(r => r.body), [
    {...withoutSecret(saved), shareGameContext:true}, {...withoutSecret(saved), searchWiki:true},
  ]);
});

test('the NVIDIA trial disables both opt-ins without replacing the saved Wiki preference', async () => {
  const endpoint = 'https://router.example.ts.net:8443/v1';
  let stored = {...saved, endpoint, hasKey:false, internalTrial:true, shareGameContext:true, searchWiki:true};
  const {field, requests} = await openSettings(({method, body}) => {
    if (method === 'POST') {
      const changed = body.provider !== stored.provider || body.endpoint !== stored.endpoint;
      stored = {...stored, ...body, internalTrial:body.endpoint === endpoint};
      if (changed || stored.internalTrial) stored.shareGameContext = false;
    }
    if (stored.internalTrial) {
      const {shareGameContext, searchWiki, ...trial} = stored;
      return ok(trial);
    }
    return ok(stored);
  });
  const context = field('share-game-context');
  const wiki = field('search-wiki');
  assert.equal(context.disabled, true);
  assert.equal(context.checked, false);
  assert.match(field('preferences-note').textContent, /NVIDIA.*test data only/i);
  assert.equal(wiki.disabled, true);
  assert.equal(wiki.checked, false);
  fire(field('form'), 'submit');
  await tick();
  assert.deepEqual(requests.at(-1).body, {provider:saved.provider, endpoint, model:saved.model});
  field('provider').value = 'copilot';
  fire(field('provider'), 'change');
  assert.equal(context.disabled, true);
  fire(field('form'), 'submit');
  await tick();
  assert.equal(context.disabled, false);
  assert.equal(context.checked, false);
  assert.equal(wiki.disabled, false);
  assert.equal(wiki.checked, true);
  assert.match(field('status').textContent, /re-enable.*game context/i);
});

test('Settings masks both opt-ins on a protected recipient without hiding ordinary API key controls', async () => {
  const config = {...saved, endpoint:'https://router.example.ts.net:8443/v1', testDataOnly:true,
    shareGameContext:true, searchWiki:true};
  const {field, requests} = await openSettings(() => ok(config));
  for (const name of ['share-game-context', 'search-wiki']) {
    assert.equal(field(name).checked, false);
    assert.equal(field(name).disabled, true);
  }
  assert.match(field('preferences-note').textContent, /test data only/i);
  assert.equal(field('key').disabled, false);
  fire(field('form'), 'submit');
  await tick();
  assert.deepEqual(requests.at(-1).body, {provider:config.provider, endpoint:config.endpoint, model:config.model});
});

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
  assert.deepEqual(writes().map(r => r.body), [{...withoutSecret(saved), provider:'anthropic', endpoint:endpoint.value, model:field('model').value, apiKey:'fake-replacement'}]);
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
  assert.deepEqual(requests.at(-1).body, {...withoutSecret(saved), provider:'copilot', endpoint:'', model:field('model').value, clearKey:true});
});

test('settings explicitly clear a saved key without submitting a password or other edits', async () => {
  const {field, requests} = await openSettings(({method}) => method === 'POST'
    ? ok({...saved, hasKey:false, available:false, shareGameContext:true}) : ok({...saved, shareGameContext:true}));
  field('key').value = 'fake-unsaved';
  field('model').value = 'unsaved-model';
  field('share-game-context').checked = false;
  field('search-wiki').checked = true;
  field('clear').click();
  await tick();
  assert.deepEqual(requests.at(-1).body, {...withoutSecret(saved), shareGameContext:true, clearKey:true});
  assert.equal(field('key').value, '');
  assert.equal(field('clear').hidden, true);
});
