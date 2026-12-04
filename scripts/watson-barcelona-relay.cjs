'use strict';
// One fixed ZeroTier peer, two inference routes. No external dependencies or stored secrets.
const http = require('node:http');
const os = require('node:os');
const {isIPv4} = require('node:net');
const PORT = 44141;
function relayConfig(env, interfaces) {
  function address(name) {
    const value = env[name];
    const first = Number((value || '').split('.')[0]);
    if (!isIPv4(value) || first === 0 || first === 127 || first >= 224)
      throw Error(`${name} must be one explicit unicast overlay IPv4 address`);
    return value;
  }
  const host = address('WATSON_RELAY_HOST_IPV4');
  const peer = address('WATSON_RELAY_PEER_IPV4');
  if (host === peer) throw Error('Relay and peer addresses must differ');
  const owners = Object.entries(interfaces).filter(([, rows]) =>
    (rows || []).some(r => r.address === host && !r.internal && (r.family === 'IPv4' || r.family === 4)));
  if (owners.length !== 1 || !/zerotier/i.test(owners[0][0]))
    throw Error('Expected one ZeroTier IPv4 interface for the relay address; refusing to bind');
  return {host, peer, authority: `${host}:${PORT}`, upstreamPort: 4141};
}
const LIMIT = 1024 * 1024; // Text-only ingress budget. Do not silently truncate.
function deny(res, status, message) {
  res.writeHead(status, {'content-type':'application/json','cache-control':'no-store','connection':'close'});
  res.end(JSON.stringify({error:{message}}));
}
function createRelay({peer, authority, upstreamPort}) {
  const server = http.createServer({maxHeaderSize: 16384, headersTimeout: 10000, requestTimeout: 30000}, async (req, res) => {
    if (req.socket.remoteAddress !== peer) return deny(res,403,'Unapproved network peer');
    if (req.headers.host !== authority || req.headers.origin !== undefined) return deny(res,403,'Invalid destination or browser request');
    const models = req.method === 'GET' && req.url === '/v1/models';
    const chat = req.method === 'POST' && req.url === '/v1/chat/completions';
    if (!models && !chat) return deny(res,404,'Not an inference route');
    const auth = req.headers.authorization;
    if (!/^Bearer [A-Za-z0-9._~+\/-]+=*$/.test(auth || '')) return deny(res,401,'Inference bearer required');
    if (req.headers['transfer-encoding'] || req.headers['content-encoding']) return deny(res,400,'Use a fixed-length uncompressed request');
    const size = Number(req.headers['content-length'] || 0);
    if (!Number.isSafeInteger(size) || size < 0 || size > LIMIT) return deny(res,413,'Request too large');
    if (models && size) return deny(res,400,'Unexpected request body');
    if (chat && (!size || !/^application\/json(?:\s*;|$)/i.test(req.headers['content-type'] || ''))) return deny(res,400,'Expected JSON');
    let body;
    if (chat) {
      try {
        const parts=[]; let received=0;
        for await (const part of req) { received+=part.length; if(received>LIMIT) return deny(res,413,'Request too large'); parts.push(part); }
        if (received!==size) return deny(res,400,'Incomplete request');
        body=Buffer.concat(parts); const data=JSON.parse(body.toString('utf8'));
        if (!data || data.model !== 'inkling2-mini-long') return deny(res,400,'Only inkling2-mini-long is enabled here');
      } catch { if(!res.destroyed) deny(res,400,'Invalid JSON request'); return; }
    }
    if(res.destroyed) return;
    const headers={authorization:auth};
    if (chat) Object.assign(headers,{'content-type':'application/json','content-length':body.length});
    const up=http.request({hostname:'127.0.0.1',port:upstreamPort,path:req.url,method:req.method,headers,agent:false}, reply=>{
      if(res.destroyed){reply.destroy();return;}
      if(reply.statusCode!==200){
        reply.resume(); const status=reply.statusCode>=400 && reply.statusCode<=599 ? reply.statusCode : 502;
        return deny(res,status,status===409?'Watson is busy':status===401?'Inference token not accepted':'Watson did not complete the request');
      }
      res.writeHead(200,{'content-type':reply.headers['content-type'] || 'application/json','cache-control':'no-store'});
      reply.on('error',()=>res.destroy()); reply.pipe(res);
    });
    res.on('close',()=>up.destroy());
    up.setTimeout(900000,()=>up.destroy());
    up.on('error',()=>{if(!res.headersSent && !res.destroyed) deny(res,502,'Watson unavailable'); else res.destroy();});
    up.end(body);
  });
  server.maxConnections=16; server.keepAliveTimeout=3000;
  server.on('checkContinue',(_req,res)=>deny(res,417,'Expect not supported'));
  server.on('clientError',(_err,socket)=>socket.destroy());
  return server;
}
if(require.main===module){
  const config=relayConfig(process.env,os.networkInterfaces());
  const srv=createRelay(config);
  srv.listen(PORT,config.host,()=>console.log('Watson single-peer inference relay listening'));
}
module.exports={createRelay,relayConfig};
