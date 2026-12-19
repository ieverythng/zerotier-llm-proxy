import assert from 'node:assert/strict'
import test from 'node:test'
import { createModelSync } from '../plugins/watson-unbound-model-sync/index.mjs'

const route = 'watson-local/inkling2-unbound-fast'
const path = ['providers', 'watson-local', 'models', '2']
const candidate = {
  id: 'inkling2-unbound-fast', name: 'Inkling Unbound Fast · PolyStrata',
  contextWindow: 150016, maxTokens: 10000, input: ['text', 'image'],
}

function fixture() {
  const f = {
    rev: 12, defaultRev: 4, mutations: [], writable: true,
    directory: [{ provider: 'watson-local', settingsNs: 'llm-pi-ai',
      settingsPath: ['providers', 'watson-local'], declared: true }],
    own: { providers: {
      'watson-local': { api: 'openai-completions', baseURL: 'http://127.0.0.1:4141/v1',
        apiKeyEnv: 'SYNTHETIC_REF', headers: { authorization: 'DO-NOT-READ-FIXTURE' },
        streamIdleTimeoutMs: 1200000, models: [
          { id: 'inky-classic', name: 'Old A', contextWindow: 150016, maxTokens: 10000 },
          { id: 'other', name: 'Old B', compat: { supportsStore: false } },
        ] },
      elsewhere: { models: [{ id: 'untouched' }], custom: true },
    } },
    default: { provider: 'somewhere', model: 'fixed', reasoningEffort: 'off' },
    base: {},
  }
  const read = () => {
    const user = structuredClone(f.own)
    const effective = structuredClone(f.own)
    const models = effective.providers['watson-local'].models
    if (models) effective.providers['watson-local'].models = models.map(row => ({ input: [], ...row }))
    for (const section of [user, effective]) {
      for (const key of ['headers', 'apiKeyEnv']) {
        Object.defineProperty(section.providers['watson-local'], key, { get() {
          assert.fail(`adapter read ${key}`)
        } })
      }
    }
    return [{ ns: 'llm-pi-ai', applies: 'live', secrets: f.secretPaths ?? [], revision: f.rev,
      value: effective, user, base: f.base },
    { ns: 'agent-default-model', applies: 'live', secrets: [], revision: f.defaultRev,
      value: structuredClone(f.default) }]
  }
  f.remote = {
    llm: { listConfigurableProviders: async () => structuredClone(f.directory) },
    settings: {
      async describe() { return { writable: f.writable, namespaces: read() } },
      async mutate(ns, ops, expectedRevision) {
        f.mutations.push({ ns, ops: structuredClone(ops), expectedRevision })
        if (f.race) f.rev++
        if (expectedRevision !== f.rev) throw Object.assign(new Error('secret marker'), { code: 'settings/conflict' })
        assert.equal(ns, 'llm-pi-ai')
        assert.equal(ops.length, 1)
        const [op] = ops
        assert.deepEqual(op.path.slice(0, -1), path.slice(0, -1))
        const models = f.own.providers['watson-local'].models
        const i = Number(op.path.at(-1))
        if (op.op === 'set') {
          assert.equal(i, models.length)
          models[i] = op.value
        } else {
          assert.equal(op.op, 'unset')
          assert.equal(i, models.length - 1)
          models.splice(i, 1)
        }
        f.rev++
        if (f.loseAck) throw new Error('DO-NOT-LOG-REPLY-FIXTURE')
        if (f.defaultRace) f.defaultRev++
        return read()[0]
      },
    },
  }
  f.make = () => createModelSync({ runtimeVersion: '0.3.0-rc.4', remote: f.remote })
  return f
}

const approve = { qualifiedRoute: route }

test('one fenced numeric append and exact inverse preserve every other setting', async () => {
  const f = fixture()
  const original = structuredClone(f.own)
  const sync = f.make()
  const plan = await sync.preview()
  assert.equal(plan.revision, 12)
  assert.equal(plan.index, 2)
  assert.deepEqual(plan.model, candidate)
  assert.deepEqual(f.mutations, [])
  await assert.rejects(sync.append({ ...plan }, approve), { code: 'state' })
  await assert.rejects(sync.append(plan), { code: 'qualification' })
  const receipt = await sync.append(plan, approve)
  assert.deepEqual(receipt, { status: 'appended', route, index: 2, revisionBefore: 12, revisionAfter: 13 })
  assert.deepEqual(f.mutations, [{ ns: 'llm-pi-ai', ops: [{ op: 'set', path, value: candidate }], expectedRevision: 12 }])
  const withCandidate = structuredClone(original)
  withCandidate.providers['watson-local'].models.push(candidate)
  assert.deepEqual(f.own, withCandidate)
  assert.equal(f.defaultRev, 4)
  await assert.rejects(sync.append(plan, approve), { code: 'state' })
  await assert.rejects(sync.rollback({ ...receipt }), { code: 'state' })
  assert.deepEqual(await sync.rollback(receipt), { status: 'rolled-back', route, revisionAfter: 14 })
  assert.deepEqual(f.mutations[1], { ns: 'llm-pi-ai', ops: [{ op: 'unset', path }], expectedRevision: 13 })
  assert.deepEqual(f.own, original)
  assert.equal(f.defaultRev, 4)
  await assert.rejects(sync.rollback(receipt), { code: 'state' })
})

test('refuses wrong runtime, origin, ownership, layers or conflicts without a write', async () => {
  assert.throws(() => createModelSync({ runtimeVersion: '0.3.0-rc.5' }), { code: 'runtime' })
  const scenarios = [
    ['wrong-route', p => { p.baseURL = 'http://127.0.0.1:4141@remote.invalid/v1' }],
    ['wrong-route', p => { p.baseURL += '/elsewhere' }],
    ['wrong-route', p => { p.api = 'openai-responses' }],
    ['wrong-owner', (_, f) => { f.directory[0].settingsPath = [] }],
    ['models-shape', p => { delete p.models }],
    ['models-limit', p => { p.models = Array.from({ length: 4096 }, (_, id) => ({ id: `m${id}` })) }],
    ['duplicate-id', p => { p.models.push({ ...p.models[0] }) }],
    ['already-present', p => { p.models.push(candidate) }],
    ['model-override', p => { p.modelOverrides = { [candidate.id]: {} } }],
    ['default-in-use', (_, f) => { f.default = { provider: 'watson-local', model: candidate.id } }],
    ['redacted-models', (_, f) => { f.secretPaths = [{ path: [...path, 'hidden'], set: true }] }],
    ['inherited-collision', (_, f) => { f.base = { providers: { 'watson-local': { models: [candidate] } } } }],
    ['not-writable', (_, f) => { f.writable = false }],
  ]
  for (const [code, configure] of scenarios) {
    const f = fixture()
    configure(f.own.providers['watson-local'], f)
    await assert.rejects(f.make().preview(), { code })
    assert.deepEqual(f.mutations, [])
  }
})

test('preview revision, defaults and catalog order are all fenced', async () => {
  for (const drift of [f => f.rev++, f => f.defaultRev++, f => f.own.providers['watson-local'].models.reverse()]) {
    const f = fixture()
    const sync = f.make()
    const plan = await sync.preview()
    drift(f)
    await assert.rejects(sync.append(plan, approve), { code: 'drift' })
    assert.deepEqual(f.mutations, [])
  }
  const f = fixture()
  f.rev = Number.MAX_SAFE_INTEGER - 1
  const sync = f.make()
  await assert.rejects(sync.append(await sync.preview(), approve), { code: 'revision-range' })
  assert.deepEqual(f.mutations, [])
})

test('a concurrent write is not retried and an unverified commit is not auto-rolled back', async () => {
  for (const [flag, code] of [['race', 'conflict'], ['loseAck', 'write-unverified'], ['defaultRace', 'write-unverified']]) {
    const f = fixture()
    const sync = f.make()
    const plan = await sync.preview()
    f[flag] = true
    await assert.rejects(sync.append(plan, approve), error => {
      assert.equal(error.code, code)
      assert.doesNotMatch(error.message, /fixture|marker/i)
      return true
    })
    await assert.rejects(sync.append(plan, approve), { code: 'state' })
    assert.equal(f.mutations.length, 1)
  }
})

test('rollback refuses a changed or moved row and an unrelated revision advance', async () => {
  for (const drift of [
    p => { p.models.at(-1).name = 'Another owner changed it' },
    p => { p.models.unshift(p.models.pop()) },
    (_, f) => { f.rev++ },
  ]) {
    const f = fixture()
    const sync = f.make()
    const receipt = await sync.append(await sync.preview(), approve)
    drift(f.own.providers['watson-local'], f)
    await assert.rejects(sync.rollback(receipt), { code: 'drift' })
    assert.equal(f.mutations.length, 1)
  }
})
