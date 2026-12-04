import assert from 'node:assert/strict'
import { createRequire, registerHooks } from 'node:module'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { test } from 'node:test'

const require = createRequire(join(process.env.DSH_INSTALL_DIR, 'package.json'))
assert.equal(require('@deepseek-ai/dsh/package.json').version, '0.2.2-rc.5')
const supported = new Map(['@deepseek-ai/dsh-session-title-first-prompt-llm', '@deepseek-ai/dsh-session-title'].map(name=>[name,pathToFileURL(require.resolve(name)).href]))
const hook = registerHooks({resolve(specifier, context, next) {
  return supported.has(specifier) ? {url: supported.get(specifier), shortCircuit: true} : next(specifier, context)
}})
const stock = await import(pathToFileURL(require.resolve('@deepseek-ai/dsh-session-title-first-prompt-llm')).href)
const { apply } = process.env.WATSON_TITLE_STOCK === '1' ? stock : await import('./index.js')
hook.deregister()
const config = { targetWords: 5, targetCjkCharacters: 10, maxInputBytes: 4096, maxOutputTokens: 4096, timeoutMs: 30000 }
const route = {provider:'watson-local', model:'inkling2-mini-long'}

function fixture(configOverride = {}) {
  let provider, dispatched = 0, occupied = false
  const events = [], prepares = []
  const ctx = {sessions:{}, sessionTitle: {register(value) { assert.equal(provider, undefined); provider = value }}, llm: {
    async prepareCall(config) {
      prepares.push(config)
      return {config, async *stream() {
        if (occupied) throw new Error('synthetic one-slot 409')
        dispatched++
        yield {type:'text-delta', index:0, text:'Original provider title'}
        yield {type:'finish', reason:{kind:'stop'}}
      }}
    },
  }}
  apply(ctx, {...config, ...configOverride})
  assert.equal(provider.automatic, 'first-prompt')
  const title = (route, extra={}) => provider.generate({session:{id:'synthetic-only', append:type=>events.push(type)},
    messages:[{seq:11,text:'Sort \u001b[31mthe reading room inventory safely today.'}],route,signal:new AbortController().signal,...extra})
  return {title,events,prepares,occupy:()=>{occupied=true},get dispatched(){return dispatched}}
}

test('Watson title returns the existing deterministic fallback without another request', async () => {
  const f=fixture(); f.occupy()
  const ret=await f.title(route,{currentTitle:{title:'Sort the reading room inventory',messageSeqs:[11],source:{kind:'fallback'}}})
  assert.deepEqual(ret,{title:'Sort the reading room inventory',messageSeqs:[11]})
  assert.equal(f.dispatched,0); assert.deepEqual(f.events,[]); assert.deepEqual(f.prepares,[])
})

test('exact route alias and manual generation with no prior fallback are deterministic', async () => {
  const f=fixture(); f.occupy()
  const title=await f.title({provider:'watson-local',model:'saluki27b'})
  assert.equal(title.title,'Sort the reading room inventory');assert.equal(title.model,undefined)
  assert.deepEqual(f.prepares,[])
})

test('unrelated route, even with the same model id, retains original provider', async () => {
  const f=fixture()
  const other={...route,provider:'watson-local-other'}
  assert.deepEqual(await f.title(other),{title:'Original provider title',messageSeqs:[11],model:other})
  assert.equal(f.dispatched,1);assert.deepEqual(f.events,['session/title-llm-request']);assert.equal(f.prepares[0].maxTokens,4096)
})

test('an explicit title route that uses Watson cannot acquire the slot', async () => {
  const f=fixture({provider:'watson-local',model:'inkling2-mini-long'});f.occupy()
  const title=await f.title({provider:'other',model:'other-model'})
  assert.equal(title.model,undefined);assert.deepEqual(f.prepares,[])
})

test('a missing or invalid fallback cannot silently dispatch Watson', async () => {
  const f=fixture();f.occupy()
  const ret=await f.title(route,{messages:[{seq:11,text:'\u001b[31m\u202e'}],currentTitle:{title:'Wrong source',messageSeqs:[21],source:{kind:'fallback'}}})
  assert.deepEqual(ret,{title:'Watson session',messageSeqs:[11]})
  const signal=AbortSignal.abort(new Error('synthetic abort'))
  await assert.rejects(f.title(route,{signal}),/synthetic abort/);assert.deepEqual(f.prepares,[])
})
