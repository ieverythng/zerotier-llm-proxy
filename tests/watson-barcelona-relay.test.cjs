'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const {createRelay, relayConfig} = require('../scripts/watson-barcelona-relay.cjs');

const ip = '127.0.0.1'; // Local test sockets only; never bind either deployment address.
const host = '192.0.2.10', peer = '192.0.2.20', authority = `${host}:44141`;
const env = {WATSON_RELAY_HOST_IPV4: host, WATSON_RELAY_PEER_IPV4: peer};
const row = {family: 'IPv4', internal: false, address: host};
const interfaces = {'ZeroTier One': [row]};
const events = [
  'data: {"choices":[{"delta":{"content":"héllo"}}]}\n\n',
  'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
  'data: [DONE]\n\n',
];

test('requires two distinct, explicit unicast IPv4 literals', () => {
  assert.deepEqual(relayConfig(env, interfaces), {host, peer, authority, upstreamPort: 4141});
  for (const key of Object.keys(env)) {
    for (const value of [undefined, '', '*', '0.0.0.0', '::', '127.0.0.1', '239.0.0.2',
      '255.255.255.255', 'localhost', '192.0.2.0/24', `${host},${peer}`]) {
      assert.throws(() => relayConfig({...env, [key]: value}, interfaces), new RegExp(key));
    }
  }
  assert.throws(() => relayConfig({...env, WATSON_RELAY_PEER_IPV4: host}, interfaces), /differ/);
});
test('requires exactly one matching, non-internal ZeroTier interface', () => {
  for (const bindings of [{}, {Ethernet: [row]}, {...interfaces, Ethernet: [row]},
    {'ZeroTier One': [{...row, address: peer}]}, {'ZeroTier One': [{...row, internal: true}]}]) {
    assert.throws(() => relayConfig(env, bindings), /refusing to bind/);
  }
});

async function listen(server) {
  await new Promise(resolve => server.listen(0, ip, resolve));
  return server.address().port;
}
async function fixture(t, allowedPeer = ip) {
  const hits = [];
  const upstream = http.createServer(async (req, res) => {
    const parts = [];
    for await (const p of req) parts.push(p);
    hits.push({headers: req.headers, path: req.url, body: Buffer.concat(parts).toString()});
    if (req.headers.authorization === 'Bearer busy') {res.writeHead(409); return res.end('PRIVATE');}
    if (req.headers.authorization !== 'Bearer fixture') {res.writeHead(401); return res.end('PRIVATE');}
    if (req.method === 'GET') return res.end('{"data":[]}');
    res.writeHead(200, {'content-type': 'text/event-stream'});
    for (const event of events) res.write(event);
    res.end();
  });
  const upstreamPort = await listen(upstream);
  const relay = createRelay({peer: allowedPeer, authority, upstreamPort});
  const port = await listen(relay);
  t.after(async () => {
    for (const server of [relay, upstream]) await new Promise(resolve => server.close(resolve));
  });
  function ask(path, extra = {}, method = 'GET', body) {
    const headers = {host: authority, ...(body ? {'content-type': 'application/json', 'content-length': Buffer.byteLength(body)} : {}), ...extra};
    return new Promise((resolve, reject) => {
      const req = http.request({hostname: ip, port, method, path, agent: false, headers}, res => {
        const parts = [];
        res.on('data', p => parts.push(p));
        res.on('end', () => resolve([res.statusCode, Buffer.concat(parts).toString(), res.headers]));
      });
      req.on('error', reject);
      req.end(body);
    });
  }
  return {hits, ask};
}

test('deny alternate peers before forwarding even when identity header is forged', async t => {
  const f = await fixture(t, peer);
  assert.equal((await f.ask('/v1/models', {'x-forwarded-for': peer, authorization: 'Bearer fixture'}))[0], 403);
  assert.equal(f.hits.length, 0);
});
test('reject control, browser, query, wrong host, missing bearer and other models locally', async t => {
  const f = await fixture(t), h = {authorization: 'Bearer fixture'};
  for (const [path, headers, status] of [
    ['/control/status', h, 404], ['/v1/models?x', h, 404], ['/v1/responses', h, 404],
    ['/v1/models', {...h, origin: 'http://localhost'}, 403], ['/v1/models', {...h, host: 'elsewhere'}, 403], ['/v1/models', {}, 401],
  ]) assert.equal((await f.ask(path, headers))[0], status);
  assert.equal((await f.ask('/v1/chat/completions', h, 'POST', '{"model":"other"}'))[0], 400);
  assert.equal(f.hits.length, 0);
});
test('upstream checks bearer; relay strips extra headers and streams all SSE frames', async t => {
  const f = await fixture(t);
  const [invalid, error] = await f.ask('/v1/models', {authorization: 'Bearer wrong'});
  assert.equal(invalid, 401);
  assert.ok(!error.includes('PRIVATE'));
  const h = {authorization: 'Bearer fixture', cookie: 'no', 'x-forwarded-for': 'no'};
  assert.equal((await f.ask('/v1/models', h))[0], 200);
  const payload = JSON.stringify({model: 'inkling2-mini-long', messages: [{role: 'user', content: 'hi'}], stream: true});
  const [code, stream, headers] = await f.ask('/v1/chat/completions', h, 'POST', payload);
  assert.equal(code, 200);
  assert.equal(stream, events.join(''));
  assert.equal(headers['content-type'], 'text/event-stream');
  assert.equal(f.hits.at(-1).body, payload);
  assert.equal(f.hits.at(-1).headers.cookie, undefined);
  assert.equal(f.hits.at(-1).headers['x-forwarded-for'], undefined);
});
test('preserve upstream 409 without disclosing its body or retrying', async t => {
  const f = await fixture(t);
  const [code, body] = await f.ask('/v1/chat/completions', {authorization: 'Bearer busy'}, 'POST', '{"model":"inkling2-mini-long"}');
  assert.equal(code, 409);
  assert.deepEqual(JSON.parse(body), {error: {message: 'Watson is busy'}});
  assert.equal(f.hits.length, 1);
});
