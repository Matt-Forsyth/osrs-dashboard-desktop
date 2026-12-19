'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const {createWikiSearch} = require('../agent-wiki.cjs');
const {wikiLink} = require('../protocol.cjs');

function json(results) {
  return Response.json({query: {search: results}});
}

function hit(title, snippet = 'A game fact.') {
  return {ns: 0, title, snippet};
}

test('builds a compact title query and retrieves citations in a single fixed Wiki request', async () => {
  const calls = [];
  const search = createWikiSearch({fetch: async (url, options) => {
    calls.push([String(url), options]);
    return json([hit('Dragon Slayer II', '<span class="searchmatch">Dragon Slayer II</span> is a quest.')]);
  }});
  assert.deepEqual(await search('What are the requirements for Dragon Slayer II in OSRS?'), [{
    title: 'Dragon Slayer II', url: 'https://oldschool.runescape.wiki/w/Dragon_Slayer_II',
    extract: 'Dragon Slayer II is a quest.',
  }]);
  assert.equal(calls.length, 1);
  const [[url, options]] = calls;
  assert.equal(url, 'https://oldschool.runescape.wiki/api.php?action=query&list=search&srnamespace=0&srlimit=4&srprop=snippet&format=json&formatversion=2&srsearch=Dragon+Slayer+II');
  assert.equal(options.method, 'GET');
  assert.equal(options.redirect, 'error');
  assert.equal(options.credentials, 'omit');
  assert.equal(options.referrerPolicy, 'no-referrer');
  assert.equal(options.headers.Accept, 'application/json');
  assert.equal(new Headers(options.headers).has('Authorization'), false);
  assert.ok(options.signal instanceof AbortSignal);
});

const unavailable = {message: 'OSRS Wiki search is unavailable.'};

test('returns only a generic error for Wiki failures or unexpected responses', async () => {
  for (const fetch of [
    async () => { throw new Error('private upstream details'); },
    async () => new Response('private details', {status: 503}),
    async () => Response.redirect('https://elsewhere.invalid/'),
    async () => new Response(JSON.stringify({query: {search: []}}), {headers: {'Content-Type': 'text/html'}}),
    async () => new Response('{not json', {headers: {'Content-Type': 'application/json'}}),
    async () => Response.json({error: {info: 'private upstream details'}}),
    async () => Response.json({query: {search: []}}, {headers: {'Content-Length': '32769'}}),
  ]) {
    await assert.rejects(createWikiSearch({fetch})('Varrock'), unavailable);
  }
});

test('enforces a streamed byte cap and cancels an oversized response', async () => {
  let canceled = false;
  const body = new ReadableStream({
    start(controller) { controller.enqueue(new Uint8Array(32 * 1024 + 1)); },
    cancel() { canceled = true; },
  });
  const search = createWikiSearch({fetch: async () => new Response(body, {headers: {'Content-Type': 'application/json'}})});
  await assert.rejects(search('Varrock'), unavailable);
  assert.equal(canceled, true);
});

test('the eight-second deadline aborts and cancels a stalled response body', async (t) => {
  t.mock.timers.enable({apis: ['setTimeout']});
  let signal;
  let canceled = false;
  const body = new ReadableStream({cancel() { canceled = true; }});
  const search = createWikiSearch({fetch: async (_url, options) => {
    signal = options.signal;
    return new Response(body, {headers: {'Content-Type': 'application/json'}});
  }});
  const result = assert.rejects(search('Varrock'), unavailable);
  await Promise.resolve();
  t.mock.timers.tick(7999);
  assert.equal(signal.aborted, false);
  t.mock.timers.tick(1);
  await result;
  assert.equal(signal.aborted, true);
  assert.equal(canceled, true);
});

test('keeps bounded, deduplicated main-namespace citations with safe links and plain-text excerpts', async () => {
  const search = createWikiSearch({fetch: async () => json([
    null, hit('Special:Redirect'), hit('Unsafe/..'), hit('Bad\u202eTitle'),
    {ns: 1, title: 'Talk:Varrock', snippet: 'Not an article'},
    {...hit('Abyssal Sire/Strategies', '<!-- hidden --><script>drop me</script><span class="searchmatch">Abyssal Sire</span> uses &amp; abilities&nbsp;&#39;here&#39; &lt;b&gt;now&lt;/b&gt;.\u202e'), url: 'https://elsewhere.invalid/'},
    hit('Abyssal_Sire/Strategies'), hit('Abyssal whip (or)', 'é'.repeat(1000)),
    hit('Recipe for Disaster: Finale'), hit('Giant’s Foundry'), hit('Varrock'),
  ])});
  const sources = await search('Abyssal Sire');
  assert.deepEqual(sources.map(({title}) => title), ['Abyssal Sire/Strategies', 'Abyssal whip (or)', 'Recipe for Disaster: Finale', 'Giant’s Foundry']);
  assert.deepEqual(sources[0], {
    title: 'Abyssal Sire/Strategies', url: 'https://oldschool.runescape.wiki/w/Abyssal_Sire/Strategies',
    extract: "Abyssal Sire uses & abilities 'here' now.",
  });
  assert.equal(sources[1].url, 'https://oldschool.runescape.wiki/w/Abyssal_whip_%28or%29');
  assert.ok(sources[1].extract.length <= 600);
  for (const {url} of sources) assert.ok(wikiLink(url));
});

test('returns an empty result for a successful search with no hits', async () => {
  const search = createWikiSearch({fetch: async () => json([])});
  assert.deepEqual(await search('Unmatched subject'), []);
});

test('removes conversational framing and keeps Wiki article words and apostrophes', async () => {
  const queries = [];
  const search = createWikiSearch({fetch: async (url) => {
    queries.push(new URL(url).searchParams.get('srsearch'));
    return json([]);
  }});
  for (const prompt of [
    'Can you look up "A Kingdom Divided" on the OSRS Wiki?',
    'How do I get Iban’s staff?',
    'What drops an abyssal whip?',
    'Where can I find the Grand Exchange?',
    'Best ways to train Agility from level 60 to 70?',
    'OSRS Mining training: based on my attached character snapshot, state my Mining level and one way to train it.',
  ]) await search(prompt);
  assert.deepEqual(queries, ['A Kingdom Divided', "Iban's staff", 'abyssal whip', 'Grand Exchange', 'Agility training','Mining training']);
});

test('sends only bounded search words, without fetching pasted URLs or using other context', async () => {
  const urls = [];
  const search = createWikiSearch({fetch: async (url) => {
    urls.push(new URL(url));
    return json([]);
  }});
  await search('My username is Example Player. Tell me about Fairy rings https://example.invalid/?format=xml&action=delete me@example.invalid', {
    account: 'Do not send', history: ['Do not send'],
  });
  await search('αβγδε ζηθικ ' + 'extra keywords and details '.repeat(100));
  assert.equal(urls.length, 2);
  assert.equal(urls[0].origin + urls[0].pathname, 'https://oldschool.runescape.wiki/api.php');
  assert.equal(urls[0].searchParams.get('srsearch'), 'Fairy rings');
  assert.equal(urls[0].searchParams.get('format'), 'json');
  assert.equal(urls[0].searchParams.get('action'), 'query');
  const bounded = urls[1].searchParams.get('srsearch');
  assert.ok(bounded.startsWith('αβγδε ζηθικ '));
  assert.ok(bounded.length <= 96);
  assert.ok(bounded.split(' ').length <= 12);
});

test('makes no request for a blank, non-text, or URL-only prompt', async () => {
  const search = createWikiSearch({fetch: async () => assert.fail('Unexpected network request')});
  for (const prompt of [null, {}, ' \n ', '?!', 'https://example.invalid/?format=xml']) {
    assert.deepEqual(await search(prompt), []);
  }
});
