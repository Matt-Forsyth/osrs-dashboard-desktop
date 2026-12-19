'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const {HOME, dashboardHandler, allowResource, dashboardDocument, externalLink} = require('../protocol.cjs');

const status = {state:'idle', checkedAt:null, retryAfterSeconds:0};

test('GE status and the empty check request go through the private bridge', async () => {
  const calls = [];
  const handle = dashboardHandler({request: async (...args) => {
    calls.push(args);
    return {status:200, headers:{'content-type':'application/json'}, body:JSON.stringify(status)};
  }});
  const url = `${HOME}/api/ge-prices`;
  const post = (body, origin = HOME) => ({method:'POST', headers:{'content-type':'application/json', origin}, body});
  const get = await handle(new Request(url));
  assert.equal(get.status, 200);
  assert.deepEqual(await get.json(), status);
  assert.equal((await handle(new Request(url, post('{}')))).status, 200);
  for (const [target, init, code] of [
    [url, post('{"account":"fixture"}'), 400],
    [url, post('[]'), 400],
    [url, post('{}', 'https://other.invalid'), 403],
    [url + '?account=fixture', {}, 400],
    [url + '?account=fixture', post('{}'), 400],
    [url, {method:'DELETE'}, 405],
  ]) assert.equal((await handle(new Request(target, init))).status, code);
  assert.deepEqual(calls, [['GET','/api/ge-prices',null], ['POST','/api/ge-prices','{}']]);
  assert.equal(dashboardDocument(url), false);
});

test('only the exact GrandExchange.com homepage may open externally, not as a resource', () => {
  const home = 'https://grandexchange.com/';
  assert.equal(typeof externalLink, 'function', 'there is a native external-link policy');
  assert.equal(externalLink(home), true);
  assert.equal(externalLink('https://oldschool.runescape.wiki/w/Varrock'), true);
  for (const url of [home + 'api', home + '?item=995', home + '#item', 'http://grandexchange.com/',
    'https://www.grandexchange.com/', 'https://grandexchange.com.evil.invalid/', 'https://me@grandexchange.com/']) {
    assert.equal(externalLink(url), false, url);
  }
  assert.equal(allowResource({url:home, method:'GET', resourceType:'xhr'}), false);
});
