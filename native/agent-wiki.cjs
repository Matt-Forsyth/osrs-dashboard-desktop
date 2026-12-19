'use strict';

const {wikiLink} = require('./protocol.cjs');

const ORIGIN = 'https://oldschool.runescape.wiki';
const MAX_BYTES = 32 * 1024;
const MAX_RESULTS = 4;
const TIMEOUT_MS = 8000;
const unavailable = () => new Error('OSRS Wiki search is unavailable.');

async function readJson(response, url, signal) {
  const length = response.headers.get('content-length');
  const type = response.headers.get('content-type')?.split(';', 1)[0].trim().toLowerCase();
  if (signal.aborted || !response.ok || response.redirected || (response.url && response.url !== url)
      || type !== 'application/json' || Number(length) > MAX_BYTES || !response.body) {
    void response.body?.cancel().catch(() => {});
    throw unavailable();
  }
  const reader = response.body.getReader();
  const cancel = () => { void reader.cancel().catch(() => {}); };
  signal.addEventListener('abort', cancel, {once: true});
  try {
    const decoder = new TextDecoder('utf-8', {fatal: true});
    let size = 0;
    let json = '';
    for (;;) {
      const {done, value} = await reader.read();
      if (signal.aborted) throw unavailable();
      if (done) return JSON.parse(json + decoder.decode());
      size += value.byteLength;
      if (size > MAX_BYTES) throw unavailable();
      json += decoder.decode(value, {stream: true});
    }
  } finally {
    signal.removeEventListener('abort', cancel);
    cancel();
    reader.releaseLock();
  }
}

function wikiQuery(prompt) {
  if (typeof prompt !== 'string') return '';
  // Use only the typed prompt. Drop obvious pasted identifiers and question framing,
  // and keep plain words instead of passing through search syntax.
  let subject = prompt.slice(0, 1200).normalize('NFC')
    .replace(/\b(?:[a-z][a-z0-9+.-]*:\/\/|www\.)[^\s<>()]+/gi, ' ')
    .replace(/[\w.+-]+@[\w.-]+\.[a-z]{2,}/gi, ' ')
    .replace(/\b(?:my +)?(?:user *name|account name|character name|ign|rsn)[ \t]*(?:[:=]|\bis\b)[^.!?,;\r\n]*[.!?,;]?/gi, ' ')
    .replace(/\s+/g, ' ').trim().replace(/[.?!]+$/, '');
  subject = subject.replace(/\s+(?:(?:in|for) (?:osrs|old school runescape)|(?:on|in) (?:the )?(?:(?:osrs|old school runescape) )?wiki)$/i, '');
  const topic = subject.match(/^(?:(?:osrs|old school runescape) )?([\p{L}]+ training)(?:\s*[:–—]|\s+based on\b)/iu);
  const training = subject.match(/^(?:best ways? to|how (?:do|can|should) i) train (.+?)(?: (?:from|at|starting at) (?:level )?\d.*)?$/i);
  if (topic) subject = topic[1];
  else if (training) subject = `${training[1]} training`;
  else subject = subject
    .replace(/^(?:(?:can|could|would) you |please )/i, '')
    .replace(/^(?:tell me about|look up|search for|what (?:are|is) (?:the )?requirements? (?:for|to start)|what drops(?: an?)?)\s+/i, '')
    .replace(/^how (?:do|can) i (?:get(?: to)?|unlock|start|complete)\s+/i, '')
    .replace(/^where (?:do|can) i (?:get|find) (?:the |an? )?/i, '');
  const words = subject.replace(/[‘’]/g, "'").match(/[\p{L}\p{N}][\p{L}\p{M}\p{N}]*(?:['-][\p{L}\p{N}][\p{L}\p{M}\p{N}]*)*/gu) ?? [];
  const query = [];
  let size = 0;
  for (const word of words.slice(0, 12)) {
    size += word.length + (query.length ? 1 : 0);
    if (size > 96) break;
    query.push(/^(?:AND|OR|NOT)$/.test(word) ? word.toLowerCase() : word);
  }
  return query.join(' ');
}

const entities = new Map(Object.entries({amp: '&', apos: "'", gt: '>', lt: '<', nbsp: ' ', quot: '"'}));
function plainSnippet(snippet) {
  const strip = (text) => text.replace(/<!--[\s\S]*?(?:-->|$)/g, '')
    .replace(/<(script|style)\b[^>]*>[\s\S]*?(?:<\/\1\s*>|$)/gi, '')
    .replace(/<[^<>]*>/g, '');
  const decoded = strip(snippet).replace(/&(#x[\da-f]{1,6}|#\d{1,7}|[a-z]{2,6});/gi, (whole, entity) => {
    entity = entity.toLowerCase();
    if (!entity.startsWith('#')) return entities.get(entity) ?? whole;
    const code = entity.startsWith('#x') ? parseInt(entity.slice(2), 16) : Number(entity.slice(1));
    return code <= 0x10ffff && !(code >= 0xd800 && code <= 0xdfff) ? String.fromCodePoint(code) : ' ';
  });
  return strip(decoded).replace(/[<>]/g, ' ').replace(/\p{Cf}/gu, '')
    .replace(/[\s\p{Cc}]+/gu, ' ').toWellFormed().slice(0, 600).replace(/[\uD800-\uDBFF]$/, '').trim();
}

function citationResults(hits) {
  const citations = [];
  const seen = new Set();
  for (const hit of hits) {
    const title = hit?.title;
    if (hit?.ns !== 0 || typeof title !== 'string' || title.length > 200 || !title.isWellFormed()
        || /[\p{Cc}\p{Cf}<>#|{}\[\]\\]/u.test(title) || typeof hit.snippet !== 'string') continue;
    const parts = title.trim().replace(/[_\s]+/g, ' ').trim().split('/');
    if (parts.some((part) => !part.trim() || /^\.{1,2}$/.test(part.trim()))) continue;
    const path = parts.map((part) => encodeURIComponent(part.replaceAll(' ', '_'))
      .replace(/[!'()*]/g, (char) => '%' + char.charCodeAt(0).toString(16).toUpperCase())).join('/');
    const url = `${ORIGIN}/w/${path}`;
    if (seen.has(url) || !wikiLink(url)) continue;
    const extract = plainSnippet(hit.snippet);
    if (!extract) continue;
    citations.push({title, url, extract});
    seen.add(url);
    if (citations.length === MAX_RESULTS) break;
  }
  return citations;
}

function createWikiSearch({fetch = globalThis.fetch} = {}) {
  return async function search(prompt) {
    const query = wikiQuery(prompt);
    if (!query) return [];
    const url = new URL('/api.php', ORIGIN);
    url.search = new URLSearchParams({
      action: 'query', list: 'search', srnamespace: '0', srlimit: String(MAX_RESULTS), srprop: 'snippet',
      format: 'json', formatversion: '2', srsearch: query,
    });
    const controller = new AbortController();
    const {signal} = controller;
    let timer;
    try {
      const deadline = new Promise((_, reject) => {
        timer = setTimeout(() => {
          reject(unavailable());
          controller.abort();
        }, TIMEOUT_MS);
      });
      const request = async () => {
        const response = await fetch(url.href, {
          method: 'GET', redirect: 'error', credentials: 'omit', referrerPolicy: 'no-referrer',
          headers: {Accept: 'application/json', 'User-Agent': 'OSRS Dashboard Desktop (public Wiki citations)'},
          signal,
        });
        return readJson(response, url.href, signal);
      };
      const data = await Promise.race([request(), deadline]);
      if (data?.error || !Array.isArray(data?.query?.search)) throw unavailable();
      return citationResults(data.query.search);
    } catch {
      throw unavailable();
    } finally {
      clearTimeout(timer);
    }
  };
}

module.exports = {createWikiSearch};
