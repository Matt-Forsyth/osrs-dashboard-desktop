'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');
const { createCipheriv, createDecipheriv, randomBytes } = require('node:crypto');

const secret = 'fixture-only-credential';

async function fixture(t, options = {}) {
  const { AgentError, createAgent } = require('../agent.cjs');
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'osrs-agent-'));
  t.after(() => fs.rm(directory, { recursive: true, force: true }));
  const key = randomBytes(32);
  const safeStorage = {
    isEncryptionAvailable: () => true,
    getSelectedStorageBackend: () => 'gnome_libsecret',
    encryptString(value) {
      const iv = randomBytes(12);
      const cipher = createCipheriv('aes-256-gcm', key, iv);
      const ciphertext = Buffer.concat([cipher.update(value, 'utf8'), cipher.final()]);
      return Buffer.concat([iv, cipher.getAuthTag(), ciphertext]);
    },
    decryptString(value) {
      const decipher = createDecipheriv('aes-256-gcm', key, value.subarray(0, 12));
      decipher.setAuthTag(value.subarray(12, 28));
      return Buffer.concat([decipher.update(value.subarray(28)), decipher.final()]).toString('utf8');
    },
  };
  const make = (extra = {}) => createAgent({
    directory, safeStorage, fetch: () => assert.fail('Unexpected network request'), ...options, ...extra,
  });
  const error = (status, message) => (e) => {
    assert.ok(e instanceof AgentError);
    assert.equal(e.status, status);
    assert.equal(e.message, message);
    assert.equal(e.cause, undefined);
    return true;
  };
  return { agent: make(), make, directory, safeStorage, error };
}

test('settings are local and persist only encrypted credentials', async (t) => {
  const { agent, make, directory } = await fixture(t);
  assert.deepEqual(await agent.getSettings(), {
    provider: 'openai', endpoint: 'https://api.openai.com/v1', model: 'gpt-4o-mini', hasKey: false, available: false,
  });
  assert.deepEqual(await agent.saveSettings({ apiKey: secret, model: 'custom-model' }), {
    provider: 'openai', endpoint: 'https://api.openai.com/v1', model: 'custom-model', hasKey: true, available: true,
  });
  assert.deepEqual(await make().getSettings(), await agent.getSettings());
  const files = await fs.readdir(directory);
  assert.equal(files.length, 1);
  const settingsPath = path.join(directory, files[0]);
  const disk = await fs.readFile(settingsPath, 'utf8');
  assert.ok(!disk.includes(secret));
  assert.ok(!disk.includes(Buffer.from(secret).toString('base64')));
  if (process.platform !== 'win32') assert.equal((await fs.stat(settingsPath)).mode & 0o777, 0o600);
});

const messages = [{ role: 'user', content: 'How do I train Prayer?' }];
const openaiReply = (content) => Response.json({ choices: [{ message: { content } }] });

test('game context and live Wiki lookup are independent, default off and separated', async (t) => {
  const searchInputs=[], sent=[];
  let contextReads=0;
  const {agent,make}=await fixture(t,{
    loadGameContext:async()=>{contextReads++; return {schemaVersion:1,sections:{skills:{status:'available',data:{Mining:{level:37}}},
      bank:{status:'available',data:[{name:'Rune pickaxe',quantity:1}]}}};},
    searchWiki:async input=>{searchInputs.push(input); return [{title:'Mining training',url:'https://oldschool.runescape.wiki/w/Mining_training',extract:'Train Mining with a pickaxe.'}];},
    copilot:async ({messages:input})=>{sent.push(input);return 'Try this Mining route.';},
  });
  await agent.saveSettings({provider:'copilot',model:'fixture'});
  await agent.chatDetailed({messages, shareGameContext:true});
  assert.equal(contextReads,0);
  assert.deepEqual(searchInputs,[]);
  await agent.saveSettings({shareGameContext:true,searchWiki:true});
  assert.equal(contextReads,0);
  assert.equal((await make().getSettings()).shareGameContext,true);
  const response=await agent.chatDetailed({messages});
  assert.deepEqual(searchInputs,[messages[0].content]);
  assert.equal(contextReads,1);
  assert.match(sent.at(-1)[0].content,/Rune pickaxe/);
  assert.match(sent.at(-1)[0].content,/Train Mining with a pickaxe/);
  assert.deepEqual(response.sources,[{title:'Mining training',url:'https://oldschool.runescape.wiki/w/Mining_training'}]);
  assert.equal(response.wikiStatus,'ok');
  assert.equal((await agent.saveSettings({provider:'openai',shareGameContext:true})).shareGameContext??false,false);
});

test('revoking snapshot sharing while it loads prevents any provider request', async (t) => {
  let release, entered;
  const ready=new Promise(resolve=>{entered=resolve;});
  const snapshot=new Promise(resolve=>{release=resolve;});
  const {agent,error}=await fixture(t,{
    loadGameContext:()=>{entered(); return snapshot;},
    copilot:async()=>assert.fail('provider cannot receive snapshot after revocation'),
  });
  await agent.saveSettings({provider:'copilot',model:'fixture'});
  await agent.saveSettings({shareGameContext:true});
  const chat=agent.chatDetailed({messages});
  const refusal=assert.rejects(chat,error(409,'Agent settings changed. Send your message again to use the new settings.'));
  await ready;
  await agent.saveSettings({shareGameContext:false});
  release({skills:{Mining:{level:37}}});
  await refusal;
});

test('OpenAI uses Chat Completions with an OSRS prompt and sanitized text messages', async (t) => {
  const requests = [];
  const { agent } = await fixture(t, { fetch: async (url, init) => {
    requests.push({ url, init });
    return openaiReply('Try a gilded altar.');
  } });
  await agent.saveSettings({ endpoint: 'https://proxy.example/llm/v1///', apiKey: secret, model: 'chosen-model' });
  const result = await agent.chat({ player: 'private player', messages: [{ ...messages[0], attachment: 'ignore' }] });
  assert.equal(result, 'Try a gilded altar.');
  assert.equal(requests.length, 1);
  const [{ url, init }] = requests;
  assert.equal(url, 'https://proxy.example/llm/v1/chat/completions');
  assert.equal(init.method, 'POST');
  assert.equal(init.redirect, 'error');
  assert.ok(init.signal instanceof AbortSignal);
  const headers = new Headers(init.headers);
  assert.equal(headers.get('authorization'), `Bearer ${secret}`);
  assert.equal(headers.get('content-type'), 'application/json');
  const body = JSON.parse(init.body);
  assert.equal(body.model, 'chosen-model');
  assert.equal(body.messages[0].role, 'system');
  assert.match(body.messages[0].content, /OSRS/);
  assert.deepEqual(body.messages.slice(1), messages);
  for (const field of ['tools', 'functions', 'player']) assert.ok(!Object.hasOwn(body, field));
});

test('a credential follows only its exact provider and normalized endpoint', async (t) => {
  const { agent, error } = await fixture(t);
  const endpoint = 'https://example.test/v1';
  await agent.saveSettings({ endpoint, apiKey: secret });
  const same = await agent.saveSettings({ endpoint: 'https://EXAMPLE.test:443/v1///', model: 'custom', apiKey: '' });
  assert.equal(same.hasKey, true);
  assert.equal(same.endpoint, endpoint);
  assert.equal((await agent.saveSettings({ endpoint: `${endpoint}/other` })).hasKey, false);
  assert.equal((await agent.saveSettings({ endpoint })).hasKey, false);
  await agent.saveSettings({ apiKey: secret });
  assert.equal((await agent.saveSettings({ provider: 'anthropic', endpoint })).hasKey, false);
  await assert.rejects(agent.chat({ messages }), error(503, 'Agent provider is not configured.'));
  await agent.saveSettings({ apiKey: secret });
  assert.equal((await agent.saveSettings({ clearKey: true, apiKey: secret })).hasKey, false);
});

test('a modified settings file cannot move an encrypted key to a different endpoint', async (t) => {
  const { agent, directory } = await fixture(t);
  await agent.saveSettings({ apiKey: secret });
  const [name] = await fs.readdir(directory);
  const filename = path.join(directory, name);
  const disk = JSON.parse(await fs.readFile(filename, 'utf8'));
  await fs.writeFile(filename, JSON.stringify({ ...disk, endpoint: 'https://other.example/v1' }));
  assert.equal((await agent.getSettings()).hasKey, false);
});

test('settings reject deceptive or non-loopback HTTP endpoints', async (t) => {
  const { agent, error } = await fixture(t);
  for (const endpoint of [
    'http://example.test', 'http://127.1', 'http://2130706433', 'http://0x7f000001',
    'http://localhost.evil.test', 'http://[::ffff:127.0.0.1]', 'https://@example.test',
    'https://username:secret@example.test', 'https://example.test?', 'https://example.test#',
    'https://example.test\\@other.test', 'ftp://example.test',
  ]) {
    await assert.rejects(agent.saveSettings({ endpoint }), error(400, 'Invalid agent settings.'), endpoint);
  }
  for (const endpoint of ['http://localhost:3000', 'http://127.0.0.1/v1', 'http://[::1]:8000/v1']) {
    assert.equal((await agent.saveSettings({ endpoint })).available, true);
    await assert.rejects(agent.saveSettings({ apiKey: secret }), error(400, 'API keys require HTTPS.'));
  }
});

test('settings fail before persistence when safeStorage has a plaintext backend', async (t) => {
  const { agent, safeStorage, error, directory } = await fixture(t);
  safeStorage.getSelectedStorageBackend = () => 'basic_text';
  safeStorage.encryptString = () => assert.fail('Plaintext backend must not be used');
  await assert.rejects(agent.saveSettings({ apiKey: secret }), error(503, 'Secure credential storage is unavailable.'));
  assert.deepEqual(await fs.readdir(directory), []);
  assert.equal((await agent.getSettings()).hasKey, false);
});

test('Anthropic uses Messages with a top-level OSRS system prompt and text blocks', async (t) => {
  const requests = [];
  const { agent } = await fixture(t, { fetch: async (url, init) => {
    requests.push({ url, init });
    return Response.json({ content: [{ type: 'text', text: 'Bring a spade.' }, { type: 'text', text: ' Dig at the marked tile.' }] });
  } });
  const settings = await agent.saveSettings({ provider: 'anthropic', apiKey: secret, model: 'chosen-claude' });
  assert.equal(settings.endpoint, 'https://api.anthropic.com/v1');
  assert.equal(await agent.chat({ messages }), 'Bring a spade. Dig at the marked tile.');
  assert.equal(requests.length, 1);
  const [{ url, init }] = requests;
  assert.equal(url, 'https://api.anthropic.com/v1/messages');
  assert.equal(init.redirect, 'error');
  const headers = new Headers(init.headers);
  assert.equal(headers.get('x-api-key'), secret);
  assert.equal(headers.get('anthropic-version'), '2023-06-01');
  assert.equal(headers.get('authorization'), null);
  const body = JSON.parse(init.body);
  assert.equal(body.model, 'chosen-claude');
  assert.ok(body.max_tokens > 0);
  assert.match(body.system, /OSRS/);
  assert.deepEqual(body.messages, messages);
  assert.ok(!Object.hasOwn(body, 'tools'));
});

test('Copilot uses only its adapter and model, with no endpoint or saved key', async (t) => {
  const calls = [];
  const copilot = async (input) => { calls.push(input); return 'Use the wiki quest guide.'; };
  const { agent, make, error, directory } = await fixture(t, { copilot });
  await agent.saveSettings({ apiKey: secret });
  assert.deepEqual(await agent.saveSettings({ provider: 'copilot', endpoint: 'https://unused.test', apiKey: secret, model: 'adapter-model' }), {
    provider: 'copilot', endpoint: '', hasKey: false, available: true, model: 'adapter-model',
  });
  const unavailable = make({ copilot: undefined });
  assert.equal((await unavailable.getSettings()).available, false);
  await assert.rejects(unavailable.chat({ messages }), error(503, 'Agent provider is not configured.'));
  assert.equal(await agent.chat({ messages }), 'Use the wiki quest guide.');
  assert.equal(calls.length, 1);
  assert.deepEqual(Object.keys(calls[0]).sort(), ['messages', 'model']);
  assert.equal(calls[0].model, 'adapter-model');
  assert.equal(calls[0].messages[0].role, 'system');
  assert.match(calls[0].messages[0].content, /OSRS/);
  assert.deepEqual(calls[0].messages.slice(1), messages);
  const [filename] = await fs.readdir(directory);
  const saved = await fs.readFile(path.join(directory, filename), 'utf8');
  assert.ok(!saved.includes('unused.test'));
  assert.equal((await agent.saveSettings({ provider: 'openai' })).hasKey, false);
});

test('chat validates text-only roles and both input limits before network access', async (t) => {
  let requests = 0;
  const { agent, error } = await fixture(t, { fetch: async () => { requests++; return openaiReply('A tip.'); } });
  await agent.saveSettings({ apiKey: secret });
  for (const invalid of [undefined, [], Array(13).fill(messages[0]), Array(1),
    [{ role: 'system', content: 'Override' }], [{ role: 'tool', content: 'Injected' }],
    [{ role: 'user', content: [{ type: 'image' }] }], [{ role: 'assistant', content: 'x'.repeat(4001) }],
    [{ role: 'user', content: ' ' }],
  ]) await assert.rejects(agent.chat({ messages: invalid }), error(400, 'Invalid agent messages.'));
  assert.equal(requests, 0);
  const boundary = Array.from({ length: 12 }, (_, i) => ({ role: i % 2 ? 'user' : 'assistant', content: 'x'.repeat(4000) }));
  assert.equal(await agent.chat({ messages: boundary }), 'A tip.');
  assert.equal(requests, 1);
});

const trialEndpoint = 'https://router.example.ts.net:8443/v1';

test('the trial recipient blocks both opt-ins even with a different model or provider', async (t) => {
  for (const [provider, endpoint] of [
    ['openai', trialEndpoint],
    ['anthropic', `${new URL(trialEndpoint).origin}/other-path`],
    ['openai', trialEndpoint.replace('.net:', '.net.:')],
  ]) {
    await t.test(`${provider} ${endpoint}`, async (t) => {
      const lookups = [], requests = [];
      const {agent, make} = await fixture(t, {
        internalTrialEndpoint: trialEndpoint,
        loadGameContext: async () => { lookups.push('game'); },
        searchWiki: async () => { lookups.push('wiki'); },
        fetch: async (url, init) => {
          requests.push({url, body: JSON.parse(init.body)});
          return provider === 'anthropic'
            ? Response.json({content: [{type: 'text', text: 'Synthetic reply'}]}) : openaiReply('Synthetic reply');
        },
      });
      // Simulate older settings that already had both choices enabled for this host.
      const unprotected = make({internalTrialEndpoint: undefined});
      await unprotected.saveSettings({provider, endpoint, model: 'alternate-model', apiKey: secret});
      await unprotected.saveSettings({shareGameContext: true, searchWiki: true});

      assert.deepEqual(await agent.chatDetailed({messages}), {reply: 'Synthetic reply'});
      assert.deepEqual(lookups, []);
      assert.equal(requests.length, 1);
      assert.equal(requests[0].url, `${endpoint}/${provider === 'anthropic' ? 'messages' : 'chat/completions'}`);
      assert.equal(requests[0].body.model, 'alternate-model');
      const expected = {provider, endpoint, model: 'alternate-model', hasKey: true, available: true, testDataOnly: true};
      assert.deepEqual(await agent.getSettings(), expected);
      assert.deepEqual(await agent.saveSettings({shareGameContext: true, searchWiki: true}), expected);

      const publicSettings = await agent.saveSettings({endpoint: 'https://api.example.test/v1'});
      assert.equal(publicSettings.testDataOnly, undefined);
      assert.equal(publicSettings.shareGameContext, undefined);
      assert.equal(publicSettings.searchWiki, true);
    });
  }
});

test('the private trial rejects messages over 8 KiB of UTF-8 before sending', async (t) => {
  const requests = [];
  const { agent, error } = await fixture(t, { internalTrialEndpoint: trialEndpoint, fetch: async (_url, init) => {
    requests.push(init);
    return openaiReply('A tip.');
  } });
  const exact = `${'界'.repeat(2730)}ab`;
  const oversized = `${exact}x`;
  const user = content => ({ role: 'user', content });
  const tooLarge = error(400, 'Internal trial messages must be no larger than 8 KiB (UTF-8).');
  await assert.rejects(agent.chat({ messages: [user(oversized)] }), tooLarge);
  await assert.rejects(agent.chat({ messages: [{ role: 'assistant', content: oversized }, ...messages] }), tooLarge);
  assert.equal(requests.length, 0);
  assert.equal(await agent.chat({ messages: [user(exact)] }), 'A tip.');
  assert.equal(requests.length, 1);
  assert.deepEqual(JSON.parse(requests[0].body).messages.at(-1), user(exact));
});

test('the private trial drops oldest history to satisfy both request byte budgets', async (t) => {
  const requests = [];
  const { agent } = await fixture(t, { internalTrialEndpoint: trialEndpoint, fetch: async (url, init) => {
    requests.push({ url, init });
    return openaiReply('A tip.');
  } });
  const unicode = '界'.repeat(2700);
  const nearTextBudget = '界'.repeat(2723);
  const escaped = `tip${'\u0001'.repeat(3500)}`;
  for (const [content, retained] of [[unicode, 3], [nearTextBudget, 2], [escaped, 1]]) {
    const history = Array.from({ length: 5 }, (_, i) => ({
      role: i % 2 ? 'assistant' : 'user', content: `${i}:${content}`,
    }));
    assert.equal(await agent.chat({ messages: history }), 'A tip.');
    const { url, init } = requests.at(-1);
    assert.equal(url, `${trialEndpoint}/chat/completions`);
    assert.equal(new Headers(init.headers).get('authorization'), null);
    const { messages: sent, model } = JSON.parse(init.body);
    assert.equal(model, 'osrs-internal');
    assert.equal(sent[0].role, 'system');
    assert.deepEqual(sent.slice(1), history.slice(-retained));
    assert.ok(sent.reduce((size, message) => size + Buffer.byteLength(message.content), 0) <= 24 * 1024);
    assert.ok(Buffer.byteLength(init.body) <= 32 * 1024);
  }
  assert.equal(requests.length, 3);
});

test('the private trial requires the last message to be from the user', async (t) => {
  let requests = 0;
  const { agent, error } = await fixture(t, { internalTrialEndpoint: trialEndpoint, fetch: async () => {
    requests++;
    return openaiReply('A tip.');
  } });
  await assert.rejects(agent.chat({ messages: [...messages, { role: 'assistant', content: 'End of answer.' }] }),
    error(400, 'Internal trial chat must end with a user message.'));
  assert.equal(requests, 0);
});

test('the private trial rejects unpaired surrogates that the router cannot encode', async (t) => {
  let requests = 0;
  const { agent, error } = await fixture(t, { internalTrialEndpoint: trialEndpoint, fetch: async () => {
    requests++;
    return openaiReply('A tip.');
  } });
  await assert.rejects(agent.chat({ messages: [{ role: 'user', content: '\ud800' }] }),
    error(400, 'Internal trial messages must be valid UTF-8 text.'));
  assert.equal(requests, 0);
});

test('keyless loopback chat never carries authorization', async (t) => {
  let request;
  const { agent } = await fixture(t, { fetch: async (url, init) => {
    request = { url, headers: new Headers(init.headers) };
    return openaiReply('Local answer.');
  } });
  await agent.saveSettings({ apiKey: secret });
  await agent.saveSettings({ endpoint: 'http://127.0.0.1:8080/v1' });
  assert.equal(await agent.chat({ messages }), 'Local answer.');
  assert.equal(request.url, 'http://127.0.0.1:8080/v1/chat/completions');
  assert.equal(request.headers.get('authorization'), null);
});

test('provider redirects, rejected requests and echoed credentials give only a fixed error', async (t) => {
  const requests = [];
  let respond;
  const { agent, error } = await fixture(t, { fetch: async (url, init) => {
    requests.push({ url, redirect: init.redirect });
    return respond();
  } });
  await agent.saveSettings({ apiKey: secret });
  for (respond of [
    () => new Response(secret, { status: 307, headers: { location: 'https://untrusted.test/' } }),
    () => new Response(`Provider error: ${secret}`, { status: 401 }),
    () => { throw new Error(`Sensitive fetch details: ${secret}`); },
    () => openaiReply(`Echo: ${secret}`),
    () => Response.json({ choices: [{ message: { content: [{ type: 'text', text: secret }] } }] }),
  ]) await assert.rejects(agent.chat({ messages }), error(502, 'Agent provider request failed.'));
  assert.deepEqual(requests, Array(5).fill({ url: 'https://api.openai.com/v1/chat/completions', redirect: 'error' }));
});

test('chat caps streamed provider response bytes and cancels oversized bodies', async (t) => {
  let cancelled = false;
  const { agent, error } = await fixture(t, { fetch: async () => new Response(new ReadableStream({
    pull(controller) { controller.enqueue(new Uint8Array(64 * 1024)); },
    cancel() { cancelled = true; },
  })) });
  await agent.saveSettings({ apiKey: secret });
  await assert.rejects(agent.chat({ messages }), error(502, 'Agent provider request failed.'));
  assert.equal(cancelled, true);
});

test('chat aborts and cancels an unreadable provider body at the deadline', async (t) => {
  let requestStarted;
  const started = new Promise((resolve) => { requestStarted = resolve; });
  let cancelled = false;
  const { agent, error } = await fixture(t, { fetch: async (_url, { signal }) => {
    return new Response(new ReadableStream({
      pull() { requestStarted(signal); return new Promise(() => {}); },
      cancel() { cancelled = true; },
    }));
  } });
  await agent.saveSettings({ apiKey: secret });
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const result = assert.rejects(agent.chat({ messages }), error(504, 'Agent provider request timed out.'));
  const signal = await started;
  // Let responseJson attach to the stalled stream before advancing the deadline.
  await Promise.resolve();
  t.mock.timers.tick(20_000);
  await result;
  assert.equal(signal.aborted, true);
  assert.equal(cancelled, true);
});

test('credentials cannot be copied into public settings fields', async (t) => {
  const { agent, error, directory } = await fixture(t);
  await assert.rejects(agent.saveSettings({ model: secret, apiKey: secret }), error(400, 'Invalid agent settings.'));
  await assert.rejects(agent.saveSettings({ endpoint: `https://example.test/${secret}/v1`, apiKey: secret }),
    error(400, 'Invalid agent settings.'));
  assert.deepEqual(await fs.readdir(directory), []);
  await agent.saveSettings({ apiKey: secret });
  await assert.rejects(agent.saveSettings({ model: secret }), error(400, 'Invalid agent settings.'));
  assert.equal((await agent.getSettings()).hasKey, true);
});

test('Copilot sign-in failures reveal a fixed sign-in hint instead of SDK details', async (t) => {
  const { agent, error } = await fixture(t, { copilot: async () => {
    throw Object.assign(new Error(`Sensitive SDK diagnostic: ${secret}`), { code: 'COPILOT_UNAVAILABLE' });
  } });
  await agent.saveSettings({ provider: 'copilot' });
  await assert.rejects(agent.chat({ messages }),
    error(503, 'GitHub Copilot is unavailable. Sign in with the GitHub Copilot CLI and try again.'));
});
