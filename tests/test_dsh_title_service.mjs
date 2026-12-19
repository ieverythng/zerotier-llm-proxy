// Detached service smoke. No Desktop journal, network or actual adapter is opened.
// DSH_WATSON_TITLE_BUNDLE_DIR points to the exact local bundle under test.
import assert from 'node:assert/strict'
import { createRequire, registerHooks } from 'node:module'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { test } from 'node:test'

assert.ok(process.env.DSH_INSTALL_DIR, 'run using the installed DSH Electron runtime')
assert.ok(process.env.DSH_WATSON_TITLE_BUNDLE_DIR, 'select the exact title bundle directory')
const require = createRequire(join(process.env.DSH_INSTALL_DIR, 'package.json'))
const version = require('@deepseek-ai/dsh/package.json').version
assert.ok(['0.2.2-rc.5','0.3.0-rc.4'].includes(version), `Untested Desktop version: ${version}`)
const url = name => pathToFileURL(require.resolve(name)).href
const mapped = new Map(['@deepseek-ai/dsh-session-title-first-prompt-llm', '@deepseek-ai/dsh-session-title'].map(name => [name, url(name)]))
const hook = registerHooks({resolve(name, context, next) {
  return mapped.has(name) ? {url:mapped.get(name), shortCircuit:true} : next(name, context)
}})
const [{Context}, {default: TitleService}, replacement, stock] = await Promise.all([
  import(url('@deepseek-ai/cordis')), import(url('@deepseek-ai/dsh-session-title')),
  import(pathToFileURL(resolve(process.env.DSH_WATSON_TITLE_BUNDLE_DIR, 'index.js')).href),
  import(url('@deepseek-ai/dsh-session-title-first-prompt-llm')),
])
hook.deregister()
assert.equal(replacement.name, 'watson-local-titles')

const serviceConfig = {fallbackMaxWords:5, fallbackMaxBytes:128, maxTitleBytes:140}
const providerConfig = {targetWords:5, targetCjkCharacters:10, maxInputBytes:4096, maxOutputTokens:4096, timeoutMs:800}

async function harness(plugin, beforeDispose) {
  const ctx = new Context()
  beforeDispose(async () => ctx.fiber.dispose())
  const sessions = new Map()
  const prepares = []
  await ctx.plugin(child => {
    child.provide('sessions', sessions)
    child.provide('agents', new Map())
    child.provide('sessionProjections', {async register(definition) {
      return {stateOf:session => session.snapshotEvents().reduce(definition.apply, definition.init())}
    }})
    child.provide('llm', {async prepareCall(config) {
      prepares.push({provider:config.provider, model:config.model})
      return {config, async *stream() {
        yield {type:'text-delta', index:0, text:'Model-provided library title'}
        yield {type:'finish', reason:{kind:'stop'}}
      }}
    }})
  })
  await ctx.plugin(TitleService, serviceConfig)
  await ctx.plugin(plugin, providerConfig)
  function session(id) {
    const events = []
    const result = {
      id, header:{id, origin:'api', isSeeded:false},
      snapshotEvents:() => [...events],
      requestHeader:() => events.findLast(x => x.type === 'request/header')?.data.header,
      append(type, data) {
        const e = {type, time:Date.now(), seq:events.length, data}
        events.push(e)
        ctx.emit('session/event', result, e)
        return e
      },
    }
    sessions.set(id, result)
    return result
  }
  return {ctx, prepares, session}
}

async function autoTitle(h, provider, id) {
  const session = h.session(id)
  const {promise, resolve:accept, reject} = Promise.withResolvers()
  const timer = setTimeout(() => reject(new Error('no automatic provider title event')), 1500)
  const dispose = h.ctx.on('session/event', (from,event) => {
    if (from === session && event.type === 'session/title' && event.data.source.kind === 'provider') accept(event)
  })
  try {
    const prompt = session.append('user/message', {source:{kind:'user'}, content:[{type:'text',text:'Sort the library inventory today please.'}]})
    session.append('request/header', {header:{config:{provider, model:'synthetic-model'}}})
    const event = await promise
    assert.deepEqual(event.data.messageSeqs, [prompt.seq])
    return {event, session}
  } finally {
    clearTimeout(timer)
    dispose()
  }
}

test('real installed title service accepts Watson automatic title without a model request', async t => {
  const h = await harness(replacement, t.after.bind(t))
  const {event, session} = await autoTitle(h, 'watson-local', 'detached-watson')
  assert.equal(event.data.title, 'Sort the library inventory today')
  assert.equal('model' in event.data.source, false)
  assert.equal(h.ctx.sessionTitle.get(session).eventSeq, event.seq)
  assert.deepEqual(h.prepares, [])
  assert.equal(session.snapshotEvents().some(e => e.type === 'session/title-llm-request'), false)
})

test('stock control schedules an auxiliary generation on the exact Watson route', async t => {
  const h = await harness(stock, t.after.bind(t))
  const {event, session} = await autoTitle(h, 'watson-local', 'detached-stock-watson')
  assert.deepEqual(event.data.source.model, {provider:'watson-local', model:'synthetic-model'})
  assert.deepEqual(h.prepares, [{provider:'watson-local', model:'synthetic-model'}])
  assert.equal(session.snapshotEvents().filter(e => e.type === 'session/title-llm-request').length, 1)
})

test('non-Watson automatic title preserves the stock attribution and wire attempt', async t => {
  const patched = await harness(replacement, t.after.bind(t))
  const original = await harness(stock, t.after.bind(t))
  const a = await autoTitle(patched, 'hosted-fixture', 'detached-delegation')
  const b = await autoTitle(original, 'hosted-fixture', 'detached-stock')
  assert.deepEqual(a.event.data, b.event.data)
  assert.deepEqual(a.event.data.source.model, {provider:'hosted-fixture', model:'synthetic-model'})
  assert.deepEqual(patched.prepares, original.prepares)
  assert.equal(a.session.snapshotEvents().filter(e => e.type === 'session/title-llm-request').length, 1)
})
