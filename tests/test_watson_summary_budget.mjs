import assert from 'node:assert/strict'
import test from 'node:test'
import { apply } from '../plugins/watson-summary-budget/index.mjs'

function fixture() {
  const sent = []
  let hook
  const stream = req => hook(req, () => {
    sent.push(req)
    return (async function* () {
      yield { type: 'finish', reason: { kind: 'max-tokens' } }
    })()
  })
  apply({ on(event, fn) { assert.equal(event, 'llm/stream'); hook = fn }, llm: { stream } })
  return { stream, sent }
}

const stock = Object.freeze({ provider: 'watson-local', model: 'inkling2-unbound-fast',
  purpose: 'compaction', maxTokens: 65536, messages: Object.freeze([]),
  tools: Object.freeze([]), signal: new AbortController().signal })

test('one bounded dispatch including previous routes; truncation reaches the summarizer', async () => {
  for (const model of ['inkling2-mini-long', 'inkling2-mini-v31', 'inkling2-mini-100k', stock.model]) {
    const { stream, sent } = fixture()
    const original = Object.freeze({ ...stock, model })
    const chunks = []
    for await (const chunk of stream(original)) chunks.push(chunk)
    assert.deepEqual(sent, [{ ...original, maxTokens: 8192 }])
    assert.equal(sent[0].messages, original.messages)
    assert.equal(sent[0].tools, original.tools)
    assert.equal(sent[0].signal, original.signal)
    assert.deepEqual(chunks, [{ type: 'finish', reason: { kind: 'max-tokens' } }])
  }
})

test('pass ordinary, explicitly bounded, malformed and unrelated calls through as-is', () => {
  for (const delta of [{ purpose: undefined }, { purpose: 'title' }, { provider: 'other' },
    { model: 'inkling2-mini' }, { model: 'saluki27b' }, { model: 'inkling2-unbound-fast-other' },
    ...[4096, 8192, 10000, 10001, undefined, '65536'].map(maxTokens => ({ maxTokens }))]) {
    const { stream, sent } = fixture()
    const original = Object.freeze({ ...stock, ...delta })
    stream(original)
    assert.equal(sent.length, 1)
    assert.equal(sent[0], original)
  }
})
