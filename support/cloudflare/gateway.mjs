const API='api.forsythdevelopment.com';
const REPORT='/v1/osrs-dashboard/support';
const PRESENCE='/v1/osrs-dashboard/presence';
const PRESENCE_LIMIT=64;
const LIMIT=256*1024;
const headers={'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'};
const result=(status, data, more={})=>new Response(JSON.stringify(data),{status,headers:{...headers,...more}});

async function collect(request, limit) {
  if (!request.body) return new Uint8Array();
  const reader=request.body.getReader(), chunks=[];
  let length=0;
  try {
    for (;;) {
      const {done,value}=await reader.read();
      if(done) break;
      if(value.length===0) continue;
      if ((length+=value.length)>limit) {
        void reader.cancel().catch(()=>{});
        return null;
      }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const body=new Uint8Array(length);
  let pos=0;
  for(const chunk of chunks){body.set(chunk,pos);pos+=chunk.length;}
  return body;
}

async function presence(request,env) {
  if(request.url!==`https://${API}${PRESENCE}`) return result(404,{error:'Not found'});
  if(request.method!=='POST') return result(405,{error:'Only POST is allowed'},{Allow:'POST'});
  const media=request.headers.get('Content-Type');
  if(!/^application\/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8"))?$/i.test(media??'') || request.headers.has('Content-Encoding')) {
    return result(415,{error:'Expected uncompressed JSON'});
  }
  const secret=env.OSRS_PRESENCE_WRITE_SECRET;
  const unavailable=()=>result(503,{error:'Presence is unavailable'});
  if(typeof secret!=='string' || !/^[A-Za-z0-9_-]{32,256}$/.test(secret)
      || secret===env.OSRS_INGEST_SECRET || !env.SUPPORT_ORIGIN) return unavailable();
  const tooLarge=()=>result(413,{error:'Presence exceeds size limit'});
  const announced=request.headers.get('Content-Length');
  if(announced!==null && (!/^\d+$/.test(announced) || Number(announced)>PRESENCE_LIMIT)) return tooLarge();
  try {
    const body=await collect(request,PRESENCE_LIMIT);
    if(body===null) return tooLarge();
    // Validate the literal byte shape before forwarding; do not normalize JSON.
    if(!/^[ \t\r\n]*\{[ \t\r\n]*"session_id"[ \t\r\n]*:[ \t\r\n]*"[0-9a-f]{32}"[ \t\r\n]*\}[ \t\r\n]*$/.test(String.fromCharCode(...body))) {
      return result(400,{error:'Invalid presence heartbeat'});
    }
    // Bound origin traffic per edge location without using client IPs as keys.
    if(env.PRESENCE_LIMITER && !(await env.PRESENCE_LIMITER.limit({key:'presence'})).success) {
      return result(429,{error:'Presence rate limit reached'});
    }
    const upstreamHeaders=new Headers({'Content-Type':'application/json','X-OSRS-Presence-Write-Secret':secret});
    const response=await env.SUPPORT_ORIGIN.fetch(`http://127.0.0.1${PRESENCE}`,{method:'POST',headers:upstreamHeaders,body,redirect:'manual'});
    void response.body?.cancel().catch(()=>{});
    if(response.status===204) return new Response(null,{status:204,headers:{'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}});
    if(response.status===400) return result(400,{error:'Invalid presence heartbeat'});
    if(response.status===413) return tooLarge();
  } catch { /* Never log presence, connection metadata or credentials. */ }
  return unavailable();
}

export default {async fetch(request,env) {
  const url=new URL(request.url);
  if (url.protocol!=='https:' || url.hostname!==API || url.search) return result(404,{error:'Not found'});
  if(url.pathname===PRESENCE) return presence(request,env);
  if(url.pathname==='/healthz' && request.method==='GET') return result(200,{service:'osrs-support-gateway'});
  if(url.pathname!==REPORT) return result(404,{error:'Not found'});
  if(request.method!=='POST') return result(405,{error:'Only POST is allowed'},{Allow:'POST'});
  if(request.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()!=='application/json' || request.headers.has('Content-Encoding')) {
    return result(415,{error:'Expected uncompressed JSON'});
  }
  if(!env.OSRS_INGEST_SECRET || !env.SUPPORT_ORIGIN) return result(503,{error:'Support reports are unavailable'});
  const clientIp=request.headers.get('CF-Connecting-IP');
  if(!clientIp || !/^[0-9a-f:.]{3,48}$/i.test(clientIp)) return result(400,{error:'Invalid request source'});
  const announced=request.headers.get('Content-Length');
  if (announced!==null && (!/^\d+$/.test(announced) || Number(announced)>LIMIT)) return result(413,{error:'Report exceeds size limit'});
  try {
    const body=await collect(request,LIMIT);
    if(body===null) return result(413,{error:'Report exceeds size limit'});
    const upstreamHeaders=new Headers({'Content-Type':'application/json','X-OSRS-Ingest-Secret':env.OSRS_INGEST_SECRET,
      'X-OSRS-Client-IP':clientIp});
    const response=await env.SUPPORT_ORIGIN.fetch(`http://127.0.0.1${REPORT}`,{method:'POST',headers:upstreamHeaders,body,redirect:'manual'});
    if(response.status===201 || response.status===200) {
      const body=await response.json();
      if (typeof body.receipt==='string' && /^[a-f0-9-]{36}$/i.test(body.receipt)) return result(201,{receipt:body.receipt});
      return result(502,{error:'Invalid receipt'});
    }
    void response.body?.cancel().catch(()=>{});
    if(response.status===429) return result(429,{error:'Support report rate limit reached'});
    if(response.status===400 || response.status===413 || response.status===422) return result(response.status,{error:'Invalid support report'});
  } catch { /* Do not log request content, Cloudflare metadata, or credentials. */ }
  return result(503,{error:'Support reports are unavailable'});
}};
