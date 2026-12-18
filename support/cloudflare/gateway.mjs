const API='api.forsythdevelopment.com';
const REPORT='/v1/osrs-dashboard/support';
const LIMIT=256*1024;
const headers={'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'};
const result=(status, data, more={})=>new Response(JSON.stringify(data),{status,headers:{...headers,...more}});

async function collect(request) {
  if (!request.body) return new Uint8Array();
  const reader=request.body.getReader(), chunks=[];
  let length=0;
  try {
    for (;;) {
      const {done,value}=await reader.read();
      if(done) break;
      if ((length+=value.length)>LIMIT) {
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

export default {async fetch(request,env) {
  const url=new URL(request.url);
  if (url.protocol!=='https:' || url.hostname!==API || url.search) return result(404,{error:'Not found'});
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
    const body=await collect(request);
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
