import assert from 'node:assert/strict'
import {test} from 'node:test'
import {fold, reading} from '../plugins/watson-native-meter/index.js'

const route = {provider:'watson-local', model:'inkling2-unbound-fast'}
const response = {...route, api:'openai-completions', kind:'pi-ai', version:2,
  responseId:`chatcmpl-wu1-${'a'.repeat(32)}-41170-40944-261-447900-2518200`}
const usage = {inputTokens:226, cacheReadTokens:40944, outputTokens:261, totalTokens:41431}
const fixture = (r = response, u = usage, source = route) => ({step:1, turn:3, usage:u,
  message:{source:{...source, kind:'model', replayState:{response:r}}}})
const start = {type:'step/start', time:1111, data:{step:1,turn:3}}
const done = {type:'assistant/message', time:5702, data:fixture()}
const first = fold({open:null, sample:null}, start)
const result = fold(first, done)

test('native intervals, disjoint cache, whole-step elapsed time, numeric export only', () => {
  assert.deepEqual(result.sample, {prompt:41170,cached:40944,generated:261,prefillUs:447900,decodeUs:2518200,wallMs:4591})
  assert.equal(((result.sample.generated - 1) * 1e6 / result.sample.decodeUs).toFixed(1), '103.2')
  assert.equal((result.sample.generated * 1000 / result.sample.wallMs).toFixed(1), '56.9')
  assert.equal(fold(result,{type:'turn/end',data:{reason:{kind:'completed'}}}),result)
})

test('ignore malformed, unmatched, unobserved, aborted and unrelated IDs', () => {
  for (const bad of [fixture({...response, model:'different'}), fixture({...response,provider:'other'}),
    fixture({...response, responseId:'chatcmpl-prior'}), fixture({...response, version:3}),
    fixture({...response, responseId:response.responseId+'-1'}), fixture(response,{...usage,inputTokens:41170}),
    fixture(response,{...usage,cacheReadTokens:0}), fixture(response,{...usage,totalTokens:0}),
    fixture(response,usage,{...route,provider:'other'}), {...fixture(),interrupted:true}, {}]) {
    assert.equal(reading(bad,4591),null)
  }
  assert.equal(reading(fixture(),1),null)
  assert.equal(fold(first,{...done, data:{...fixture(),step:2}}).sample,null)
})

test('retry time belongs to the whole step; clear readings at route changes, new work or errors', () => {
  const retry = fold(fold(first,{type:'assistant/attempt'}),{type:'llm/retry-started'})
  assert.deepEqual(fold(retry,done),result)
  for (const e of [start,{type:'turn/start'},{type:'model/selection',data:{...route,model:'other'}},
    {type:'request/header',data:{header:{config:{...route,provider:'other'}}}},
    {type:'request/context',data:{...route,model:'other'}},
    {type:'turn/end',data:{reason:{kind:'max-tokens'}}},{type:'turn/end',data:{reason:{kind:'aborted'}}}]) {
    assert.equal(fold(result,e).sample,null)
  }
})

test('cold cache can be zero without a cache field; single-token rate has no interval', () => {
  const r={...response,responseId:`chatcmpl-wu1-${'b'.repeat(32)}-300-0-1-5000-0`}
  const sample=reading(fixture(r,{inputTokens:300,outputTokens:1}),23)
  assert.equal(sample.cached,0)
  assert.equal(sample.decodeUs,0)
  assert.equal(sample.generated,1)
})
