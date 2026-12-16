import assert from 'node:assert/strict'
import test from 'node:test'
import { resolve } from 'node:path'
import { apply } from '../lib/index.js'

const LIST = 'session_list', PREFLIGHT = 'session_preflight', SEND = 'session_send_message', WAIT = 'session_wait_for_message'
const tools = [LIST, PREFLIGHT, SEND, WAIT]
const cfg = suffix => ({ workspacePath: resolve('synthetic-workspaces', suffix), hubRole: 'HUB', roles: { HUB: `fixture-hub-${suffix}`, DEV: `fixture-dev-${suffix}`, QA: `fixture-qa-${suffix}` } })

function host(rosters = [cfg('alpha'), cfg('beta')]) {
  const registered = new Map(), agents = new Map(), workspaces = [], events = [], disposers = []
  function newAgent(id, cwd) {
    const session = { id, header: { id, cwd } }, listeners = new Set()
    const agent = { id, session, status: 'idle', inbox: { nextStep: [], nextTurn: [] },
      listeners, ctx: { on(type, cb) { assert.equal(type, 'session/event'); listeners.add(cb); return () => listeners.delete(cb) } },
      steer(message) { this.inbox.nextStep.push(message); events.push(['steer', id]) },
      followup(message) { this.inbox.nextTurn.push(message); events.push(['queue', id]) },
      emit(messages, senderSession = session) { for (const cb of [...listeners]) cb(senderSession, { type: 'agent/inbox/spliced', data: { inserted: messages } }) },
    }
    agents.set(id, agent)
    return agent
  }
  for (const [i, r] of rosters.entries()) {
    const ids = Object.values(r.roles)
    workspaces.push({ id: `workspace-${i}`, path: r.workspacePath, sessionIds: ids })
    for (const id of ids) newAgent(id, r.workspacePath)
  }
  const outsider = newAgent('fixture-unbound', rosters[0].workspacePath)
  const archivedSessionIds = []
  const registry = {
    archivedSessionIds,
    async resolveByPath(path) { events.push(['workspace', path]); return workspaces.find(ws => ws.path === path) },
    get(id) { return workspaces.find(ws => ws.id === id) },
    list() { assert.fail('no global workspace enumeration') },
  }
  const ctx = {
    effect(cb) { disposers.push(cb()) },
    get: name => name === 'workspaceRegistry' ? registry : undefined,
    tools: { include(source) { for (const tool of source.getAll()) {
      assert.ok(!registered.has(tool.name), 'include globally exactly once')
      registered.set(tool.name, { tool, options: { when: ({agent}) => source.getAll(agent).includes(tool) } })
    } } },
    agents: { get(id) { events.push(['agent', id]); return agents.get(id) }, withoutInitiator: f => f(), list() { assert.fail('no global agent enumeration') } },
    subagents: { rootOf: a => a },
    sessions: { get(id) { events.push(['session', id]); return agents.get(id)?.session }, async flush(s) { events.push(['flush', s.id]); return true } },
    sessionPersistence: { async stat(id) { events.push(['stat', id]); return undefined }, list() { assert.fail('no global session enumeration') } },
    sessionController: { async resolveAgent(id) { events.push(['resolve', id]); return { agent: agents.get(id) } } },
  }
  const context = agent => ({ agent, signal: new AbortController().signal })
  return { apply: config => apply(ctx, config), execute: async (name, args, id) => registered.get(name).tool.execute(args, context(agents.get(id))),
    when: (name, id) => registered.get(name).options.when(context(agents.get(id))), registered, agents, outsider, registry, events, disposers,
    dispose: () => disposers.splice(0).forEach(f => f()) }
}

test('one global catalog lists only the caller’s enrolled roster, even with matching role labels', async () => {
  const a = cfg('alpha'), b = cfg('beta'), h = host([a, b])
  h.apply({ rosters: [a, b] })
  assert.deepEqual([...h.registered.keys()].sort(), [...tools].sort())
  for (const name of tools) {
    assert.equal(h.when(name, a.roles.HUB), true)
    assert.equal(h.when(name, b.roles.HUB), true)
    assert.equal(h.when(name, h.outsider.id), false)
  }
  const [hubA, spokeB] = await Promise.all([h.execute(LIST, {}, a.roles.HUB), h.execute(LIST, {}, b.roles.DEV)])
  assert.equal(hubA.workspace, a.workspacePath)
  assert.deepEqual(hubA.sessions.map(x => [x.sessionId, x.role]), [[a.roles.HUB, 'HUB'], [a.roles.DEV, 'DEV'], [a.roles.QA, 'QA']])
  assert.equal(spokeB.workspace, b.workspacePath)
  assert.deepEqual(spokeB.sessions.map(x => x.sessionId), [b.roles.DEV, b.roles.HUB])
  assert.deepEqual(h.events.filter(([name]) => name === 'workspace').map(([, path]) => path).sort(), [a.workspacePath, b.workspacePath].sort())
})

test('each operation rejects a foreign target before target lookup, workspace I/O, or effects', async () => {
  const a = cfg('alpha'), b = cfg('beta'), h = host([a, b])
  h.apply({ rosters: [a, b] })
  for (const [name, extra] of [[PREFLIGHT, {}], [SEND, { message: 'fixture-only' }], [WAIT, { literal: 'fixture-only', timeout_ms: 20 }]]) {
    h.events.length = 0
    await assert.rejects(h.execute(name, { session_id: b.roles.DEV, ...extra }, a.roles.HUB), /edge is not approved/)
    assert.ok(h.events.length > 0)
    assert.ok(h.events.every(([event, value]) => ['agent', 'session'].includes(event) && value === a.roles.HUB), 'only exact caller lookups allowed')
    h.events.length = 0
    await assert.rejects(h.execute(name, { session_id: a.roles.QA, ...extra }, a.roles.DEV), /edge is not approved/)
    assert.ok(h.events.every(([event, value]) => ['agent', 'session'].includes(event) && value === a.roles.DEV))
    h.events.length = 0
    await assert.rejects(h.execute(name, { session_id: a.roles.DEV, ...extra }, h.outsider.id), /caller is not a configured/)
    assert.deepEqual(h.events, [])
  }
  await assert.rejects(h.execute(LIST, {}, h.outsider.id), /caller is not a configured/)
  assert.deepEqual(h.events, [])
})

test('the intended native preflight, steer, and explicit queue work separately in each roster', async () => {
  const a = cfg('alpha'), b = cfg('beta'), h = host([a, b])
  h.apply({ rosters: [a, b] })
  for (const r of [a, b]) {
    const q = await h.execute(PREFLIGHT, { session_id: r.roles.HUB }, r.roles.DEV)
    assert.equal(q.workspace, r.workspacePath)
    assert.deepEqual(q.sessions.map(x => x.sessionId), [r.roles.HUB])
    const steer = await h.execute(SEND, { session_id: r.roles.DEV, message: 'fixture steer' }, r.roles.HUB)
    const queue = await h.execute(SEND, { session_id: r.roles.HUB, message: 'fixture queue', delivery: 'queue' }, r.roles.DEV)
    assert.deepEqual([steer.delivery, queue.delivery, steer.acceptance, queue.acceptance], ['steer', 'queue', 'accepted', 'accepted'])
    assert.equal(h.agents.get(r.roles.DEV).inbox.nextStep[0].source.senderSessionId, r.roles.HUB)
    assert.equal(h.agents.get(r.roles.HUB).inbox.nextTurn[0].source.senderSessionId, r.roles.DEV)
  }
})

test('role selectors resolve locally and preserve delivery, attribution, and wait', async () => {
  const a = cfg('alpha'), b = cfg('beta'), h = host([a, b])
  h.apply({ rosters: [a, b] })
  const [left, right] = await Promise.all([a, b].map(r => h.execute(PREFLIGHT, { session_id: 'role:DEV' }, r.roles.HUB)))
  assert.deepEqual([left.sessions[0].sessionId, right.sessions[0].sessionId], [a.roles.DEV, b.roles.DEV])
  const sent = await h.execute(SEND, { session_id: 'role:HUB', message: 'alias-fixture' }, a.roles.DEV)
  assert.equal(sent.sessionId, a.roles.HUB)
  const observed = await h.execute(WAIT, { session_id: 'role:DEV', literal: 'alias-fixture', timeout_ms: 100 }, a.roles.HUB)
  assert.equal(observed.messageId, sent.messageId)
  assert.equal(h.agents.get(b.roles.HUB).inbox.nextStep.length, 0)
})

test('role selectors cannot enroll a new root, reach sibling spokes, or bypass archive checks', async () => {
  const a = cfg('alpha'), b = cfg('beta'), h = host([a, b])
  h.apply({ rosters: [a, b] })
  await assert.rejects(h.execute(SEND, { session_id: 'role:CREATOR', message: 'fixture' }, a.roles.HUB), /edge is not approved/)
  await assert.rejects(h.execute(PREFLIGHT, { session_id: 'role:QA' }, a.roles.DEV), /edge is not approved/)
  await assert.rejects(h.execute(PREFLIGHT, { session_id: 'role:dev' }, a.roles.HUB), /edge is not approved/)
  h.registry.archivedSessionIds.push(a.roles.DEV)
  await assert.rejects(h.execute(SEND, { session_id: 'role:DEV', message: 'fixture' }, a.roles.HUB), /archived/)
  assert.ok(h.events.every(([event]) => !['resolve', 'stat', 'steer', 'queue', 'flush'].includes(event)))
})

test('duplicate roots, duplicate workspaces, ambiguous shape and accessors fail before any registration', () => {
  const a = cfg('alpha'), b = cfg('beta')
  const strictArray = [a, b]
  Object.defineProperty(strictArray, '1', { enumerable: true, get() { assert.fail('cannot invoke owner config getter') } })
  const wrappedArray = Object.assign([a, b], { extra: 0 })
  const sparseArray = [a, , b]
  const keyAccessor = { get rosters() { assert.fail('cannot invoke owner config getter') } }
  for (const config of [
    { rosters: [a, { ...b, roles: { ...b.roles, QA: a.roles.DEV } }] },
    { rosters: [a, { ...b, workspacePath: a.workspacePath }] },
    { rosters: [a], ...b }, { rosters: [] }, { rosters: strictArray },
    { rosters: wrappedArray }, { rosters: sparseArray }, keyAccessor,
  ]) {
    const h = host()
    assert.throws(() => h.apply(config), error => /^Error$/.test(error.name) && !/cannot invoke/.test(error.message))
    assert.equal(h.registered.size, 0)
    assert.equal(h.disposers.length, 0)
    assert.deepEqual(h.events, [])
  }
})

test('archived or wrong-workspace exact IDs remain denied with no target resolution or dispatch', async () => {
  const a = cfg('alpha'), b = cfg('beta'), h = host([a, b])
  h.apply({ rosters: [a, b] })
  h.registry.archivedSessionIds.push(a.roles.DEV)
  await assert.rejects(h.execute(LIST, {}, a.roles.DEV), /archived/)
  await assert.rejects(h.execute(SEND, { session_id: a.roles.DEV, message: 'fixture' }, a.roles.HUB), /archived/)
  await assert.rejects(h.execute(WAIT, { session_id: a.roles.DEV, literal: 'fixture', timeout_ms: 20 }, a.roles.HUB), /archived/)
  h.agents.get(b.roles.DEV).session.header.cwd = a.workspacePath
  const eventCount = h.events.length
  assert.equal(h.when(LIST, b.roles.DEV), false)
  await assert.rejects(h.execute(LIST, {}, b.roles.DEV), /outside the configured workspace/)
  assert.ok(h.events.slice(eventCount).every(([event]) => event !== 'workspace'))
  assert.ok(h.events.every(([event]) => !['resolve', 'stat', 'steer', 'queue', 'flush'].includes(event)))
})

test('wait observes only caller inbox and exact same-roster relay, then cleans up on disposal', async () => {
  const a = cfg('alpha'), b = cfg('beta'), h = host([a, b])
  h.apply({ rosters: [a, b] })
  const hubA = h.agents.get(a.roles.HUB), hubB = h.agents.get(b.roles.HUB)
  const message = (id, sender) => ({ id, source: { kind: 'agent-message', form: 'relay', senderSessionId: sender }, content: [{ type: 'text', text: 'fixture-marker' }] })
  hubA.inbox.nextStep.push(message('foreign', b.roles.DEV))
  hubB.inbox.nextStep.push(message('valid-other-inbox', a.roles.DEV))
  hubA.inbox.nextStep.push(message('same-roster-own-inbox', a.roles.DEV))
  const result = await h.execute(WAIT, { session_id: a.roles.DEV, literal: 'fixture-marker', timeout_ms: 100 }, a.roles.HUB)
  assert.equal(result.messageId, 'same-roster-own-inbox')
  assert.equal(hubA.inbox.nextStep.length, 2)
  assert.equal(hubB.inbox.nextStep.length, 1)
  assert.equal(hubA.listeners.size, 0)
  const pending = h.execute(WAIT, { session_id: b.roles.DEV, literal: 'never-present', timeout_ms: 1000 }, b.roles.HUB)
  const rejected = assert.rejects(pending, /disposed/)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(hubB.listeners.size, 1)
  h.dispose()
  await rejected
  assert.equal(hubB.listeners.size, 0)
  assert.ok(h.events.every(([event]) => !['resolve', 'steer', 'queue', 'flush'].includes(event)))
})
