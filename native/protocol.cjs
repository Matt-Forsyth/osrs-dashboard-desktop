'use strict';

const HOME = 'osrs://dashboard';
const GE_PRICES = '/api/ge-prices';
const TERRAIN = 'https://raw.githubusercontent.com/JoeGandy/RSMap/93d43271e61d2ab8c4e4dbad434087f2bfad35b9/public/tiles/';
const DOCUMENTS = new Set(['/', '/wiki', '/wiki/', '/map', '/map/', '/map/index.html']);
const GET = new Set([
  ...DOCUMENTS, '/api/desktop-health', '/api/data', '/api/wiki', '/api/history', '/api/wealth-history', '/api/avatar', '/api/settings', GE_PRICES,
  '/map/api/markers', '/map/api/location', '/map/api/tiles', '/map/api/route', '/map/api/heatmap',
  '/map/world-labels.json', '/map/app.js', '/map/map.js', '/map/style.css', '/map/styles.css',
  '/assets/theme.css', '/assets/dashboard.css', '/assets/wealth-history.js', '/assets/items.css',
  '/assets/items.js', '/assets/wiki.css', '/assets/wiki.js', '/assets/osrs-plain-11.ttf', '/assets/avatar.js', '/assets/avatar-format.js', '/assets/settings.js', '/assets/settings.css',
  '/api/agent-settings', '/assets/agent-chat.js', '/assets/agent-chat.css',
]);
const POST = new Set(['/api/goals', '/api/state', '/api/avatar', '/api/check-update', '/api/settings', '/api/support/preview', '/api/support/submit', '/api/support/discard', '/api/agent-settings', '/api/agent-chat', GE_PRICES]);
const MAX_JSON = 256 * 1024;
const CSP = [
  "default-src 'none'", "base-uri 'none'", "object-src 'none'", "form-action 'none'",
  "script-src 'self' 'unsafe-inline'", "style-src 'self' 'unsafe-inline'", "font-src 'self'",
  "connect-src 'self'", "frame-src 'self'", "frame-ancestors 'self'",
  `img-src 'self' data: ${TERRAIN}`,
].join('; ');

function dashboardURL(value) {
  const url = URL.parse(value);
  return url?.protocol === 'osrs:' && url.host === 'dashboard' && !url.username && !url.password ? url : null;
}

function dashboardDocument(value) {
  return DOCUMENTS.has(dashboardURL(value)?.pathname);
}

function wikiLink(value) {
  const url = URL.parse(value);
  if (url?.origin !== 'https://oldschool.runescape.wiki' || url.username || url.password || url.search) return false;
  try {
    const title = decodeURIComponent(url.pathname.slice(3));
    return url.pathname.startsWith('/w/') && title.length > 0 && !/^special\s*:/i.test(title.replaceAll('_', ' '));
  } catch { return false; }
}

function allowResource({url, method, resourceType}) {
  if (dashboardURL(url)) return !['mainFrame', 'subFrame'].includes(resourceType) || dashboardDocument(url);
  return method === 'GET' && resourceType === 'image' && url.startsWith(TERRAIN) &&
    /^(?:\d{1,5}\/){3}\d{1,5}\.png$/.test(url.slice(TERRAIN.length));
}

function externalLink(value) {
  return value === 'https://grandexchange.com/' || wikiLink(value);
}

function readRoute(pathname) {
  return GET.has(pathname) || /^\/assets\/(?:item-icons\/[1-9][0-9]{0,5}|skill-icons\/[a-z]{3,15})\.png$/.test(pathname);
}

function responseHeaders() {
  return new Headers({'Content-Security-Policy': CSP, 'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'});
}

function problem(status, error) {
  const headers = responseHeaders();
  headers.set('Content-Type', 'application/json; charset=utf-8');
  return new Response(JSON.stringify({error}), {status, headers});
}

async function jsonBody(request) {
  if (!request.body) return problem(400, 'Expected a JSON body.');
  const reader = request.body.getReader();
  const chunks = [];
  let length = 0;
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      if ((length += value.byteLength) > MAX_JSON) {
        void reader.cancel().catch(() => {});
        return problem(413, 'The dashboard request is too large.');
      }
      chunks.push(value);
    }
    const body = new TextDecoder('utf-8', {fatal: true}).decode(Buffer.concat(chunks, length));
    JSON.parse(body);
    return body;
  } catch {
    return problem(400, 'Expected UTF-8 JSON.');
  } finally { reader.releaseLock(); }
}

function dashboardHandler(bridge, {checkUpdate=async()=> 'disabled', agent, AgentError}={}) {
  return async (request) => {
    const url = dashboardURL(request.url);
    if (!url) return problem(404, 'Unknown dashboard origin.');
    const origin = request.headers.get('origin');
    if (origin && origin !== HOME) return problem(403, 'Only the native dashboard can use this service.');
    const pathname = url.pathname;
    const readable = readRoute(pathname);
    const writable = POST.has(pathname);
    if (!readable && !writable) return problem(404, 'Unknown dashboard route.');
    const method = request.method;
    let body = null;
    if (method === 'POST' && writable) {
      if (request.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') {
        return problem(415, 'Expected application/json.');
      }
      body = await jsonBody(request);
      if (body instanceof Response) return body;
    } else if (!(method === 'GET' && readable) && !(method === 'DELETE' && pathname === '/api/goals')) {
      return problem(405, 'Unsupported dashboard method.');
    }
    if (pathname === GE_PRICES && (url.search || (method === 'POST' && !/^\{\s*\}$/.test(body.trim())))) {
      return problem(400, 'Expected a GE price request without parameters.');
    }
    try {
      if (pathname === '/api/agent-settings' || pathname === '/api/agent-chat') {
        if (url.search) return problem(400, 'Agent requests cannot include a query.');
        if (!agent) return problem(503, 'The dashboard agent is unavailable.');
        try {
          let data;
          if (pathname === '/api/agent-chat') {
            const input=JSON.parse(body);
            data=agent.chatDetailed ? await agent.chatDetailed(input) : {reply:await agent.chat(input)};
          }
          else {
            const {provider,endpoint,model,hasKey,available,internalTrial,shareGameContext,searchWiki}=method==='GET' ? await agent.getSettings() : await agent.saveSettings(JSON.parse(body));
            data={provider,endpoint,model,hasKey,available,...(internalTrial===true?{internalTrial:true}:{}),
              ...(shareGameContext===true?{shareGameContext:true}:{}),...(searchWiki===true?{searchWiki:true}:{})};
          }
          const headers=responseHeaders();
          headers.set('Content-Type','application/json; charset=utf-8');
          return new Response(JSON.stringify(data),{status:200,headers});
        } catch (error) {
          if (AgentError && error instanceof AgentError && Number.isInteger(error.status) && error.status>=400 && error.status<=599) return problem(error.status,error.message);
          return problem(503,'The dashboard agent is unavailable.');
        }
      }
      if (pathname === '/api/check-update') {
        if (url.search || !/^\{\s*\}$/.test(body.trim())) return problem(400,'Expected an empty update request.');
        const headers = responseHeaders();
        headers.set('Content-Type','application/json; charset=utf-8');
        return new Response(JSON.stringify({status:await checkUpdate()}),{status:200,headers});
      }
      const reply = await bridge.request(method, pathname + url.search, body);
      const headers = responseHeaders();
      for (const [name, value] of new Headers(reply.headers)) {
        if (name === 'content-type' || name === 'cache-control') headers.set(name, value);
        if (name === 'location' && [301, 302, 303, 307, 308].includes(reply.status)) {
          const to = new URL(value, url);
          if (!dashboardDocument(to.href)) return problem(502, 'The dashboard returned an unsupported redirect.');
          headers.set('location', to.href);
        }
      }
      return new Response([204, 205, 304].includes(reply.status) ? null : reply.body, {status: reply.status, headers});
    } catch (error) {
      return /timed out/.test(error.message) ? problem(504, 'The local dashboard took too long to respond.') :
        problem(503, 'The local dashboard is unavailable. Restart the app and check its Python runtime.');
    }
  };
}

module.exports = { HOME, TERRAIN, dashboardDocument, wikiLink, externalLink, allowResource, dashboardHandler };
