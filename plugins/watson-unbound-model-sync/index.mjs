import { isDeepStrictEqual as same } from 'node:util'

const VERSION = '0.3.0-rc.4'
const NS = 'llm-pi-ai'
const DEFAULT_NS = 'agent-default-model'
const PROVIDER = 'watson-local'
const BASE_URL = 'http://127.0.0.1:4141/v1'
const API = 'openai-completions'
const PROVIDER_PATH = Object.freeze(['providers', PROVIDER])
const MODELS_PATH = Object.freeze([...PROVIDER_PATH, 'models'])
const MAX_MODELS = 4096

export const MODEL = Object.freeze({
  id: 'inkling2-unbound-fast',
  name: 'Inkling Unbound Fast · PolyStrata',
  contextWindow: 150016,
  maxTokens: 10000,
  input: Object.freeze(['text', 'image']),
})
const ROUTE = `${PROVIDER}/${MODEL.id}`

export class ModelSyncError extends Error {
  constructor(code, message) {
    super(message)
    this.name = 'ModelSyncError'
    this.code = code
  }
}

const fail = (code, message) => { throw new ModelSyncError(code, message) }
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value)
const revision = value => Number.isSafeInteger(value) && value >= 0 && value < Number.MAX_SAFE_INTEGER
const prefix = (shorter, longer) => shorter.length <= longer.length && shorter.every((v, i) => v === longer[i])

function descriptor(rows, ns) {
  const found = Array.isArray(rows) ? rows.filter(row => row?.ns === ns) : []
  const item = found[0]
  if (found.length !== 1 || item.applies !== 'live' || !revision(item.revision) || !Array.isArray(item.secrets)) {
    fail('settings-shape', 'Expected one live, revisioned RC4 redacted settings descriptor.')
  }
  return item
}

function list(value) {
  if (!Array.isArray(value) || value.length < 1 || value.length > MAX_MODELS
      || Array.from(value).some(row => !object(row) || typeof row.id !== 'string' || row.id.length === 0)) {
    fail('models-shape', 'A nonempty literal stored model array is required.')
  }
  const ids = value.map(row => row.id)
  if (new Set(ids).size !== ids.length) fail('duplicate-id', 'Existing model IDs are duplicated.')
  return ids
}

function modelLists(adapter) {
  if (adapter.secrets.some(entry => !Array.isArray(entry?.path) || prefix(entry.path, MODELS_PATH)
      || prefix(MODELS_PATH, entry.path))) {
    fail('redacted-models', 'The model-list view is incomplete; no safe append.')
  }
  const raw = adapter.user?.providers?.[PROVIDER]
  const live = adapter.value?.providers?.[PROVIDER]
  const inherited = adapter.base?.providers?.[PROVIDER]
  if (live?.api !== API || live.baseURL !== BASE_URL) {
    fail('wrong-route', 'Expected the existing Watson Local Chat Completions loopback route.')
  }
  // RC4 appends by numeric index to a stored array, not to an inherited or
  // expression-derived view. Refuse rather than synthesizing a replacement.
  if (!object(raw) || raw.api !== API || raw.baseURL !== BASE_URL) {
    fail('stored-route', 'Expected literal route fields in the stored provider override.')
  }
  for (const profile of [raw, live, inherited]) {
    if (object(profile?.modelOverrides) && Object.hasOwn(profile.modelOverrides, MODEL.id)) {
      fail('model-override', 'An independent override for the candidate already exists.')
    }
  }
  if (Array.isArray(inherited?.models) && inherited.models.some(row => row?.id === MODEL.id)) {
    fail('inherited-collision', 'The candidate already exists in a lower layer.')
  }
  const ids = list(Object.hasOwn(raw, 'models') ? raw.models : undefined)
  if (!same(ids, list(live.models))) fail('layer-drift', 'Stored and effective model IDs or order differ.')
  return { ids, raw: structuredClone(raw.models), live: structuredClone(live.models) }
}

function defaultState(item) {
  const { provider, model, reasoningEffort } = item.value ?? {}
  if (typeof provider !== 'string' || !provider || typeof model !== 'string' || !model
      || (reasoningEffort !== undefined && typeof reasoningEffort !== 'string')) {
    fail('default-shape', 'The current deployment default could not be verified.')
  }
  if (provider === PROVIDER && model === MODEL.id) {
    fail('default-in-use', 'The target model is already selected as the deployment default.')
  }
  return { provider, model, reasoningEffort, revision: item.revision }
}

function isCandidate(row) {
  return object(row) && Object.entries(MODEL).every(([key, val]) => same(row[key], val))
}

/**
 * One explicit registration with same-instance rollback. The caller acts as an
 * authorized owner through a single stable RC4 Remote connection. This module
 * owns no credential, transport, runtime discovery, file, or provider call.
 */
export function createModelSync({ runtimeVersion, remote } = {}) {
  if (runtimeVersion !== VERSION) fail('runtime', 'This adapter requires DSH 0.3.0-rc.4 exactly.')
  if (typeof remote?.llm?.listConfigurableProviders !== 'function'
      || typeof remote?.settings?.describe !== 'function' || typeof remote?.settings?.mutate !== 'function') {
    fail('interface', 'The authorized RC4 Remote settings and provider directory are required.')
  }
  const routes = remote.llm.listConfigurableProviders.bind(remote.llm)
  const describe = remote.settings.describe.bind(remote.settings)
  const mutate = remote.settings.mutate.bind(remote.settings)
  let state = 'new'
  let before, after, plan, receipt

  async function snapshot() {
    let rows, doc
    try {
      rows = await routes()
      doc = await describe()
    } catch {
      fail('read-refused', 'Could not read the RC4 directory or redacted settings; no further writes.')
    }
    const matches = Array.isArray(rows) ? rows.filter(item => item?.provider === PROVIDER) : []
    const route = matches[0]
    if (matches.length !== 1 || route.settingsNs !== NS || !same(route.settingsPath, PROVIDER_PATH)
        || route.declared !== true || route.error !== undefined) {
      fail('wrong-owner', 'The exact legacy llm-pi-ai Watson Local provider profile does not own this route.')
    }
    if (doc?.writable !== true) fail('not-writable', 'The settings service is not writable.')
    const adapter = descriptor(doc.namespaces, NS)
    return { ...modelLists(adapter), revision: adapter.revision,
      default: defaultState(descriptor(doc.namespaces, DEFAULT_NS)) }
  }

  async function change(op, from, verify) {
    if (!revision(from.revision + 1)) fail('revision-range', 'The next settings revision cannot be verified.')
    let response
    try {
      response = await mutate(NS, [op], from.revision)
    } catch (error) {
      if (error?.code === 'settings/conflict') fail('conflict', 'RC4 rejected the stale revision; no retry.')
      fail('write-unverified', 'Settings may have changed; inspect natively before any further operation.')
    }
    let observed
    try {
      if (response?.ns !== NS || response.revision !== from.revision + 1) throw new Error()
      observed = await snapshot()
      if (observed.revision !== response.revision || !same(observed.default, from.default) || !verify(observed)) {
        throw new Error()
      }
    } catch {
      fail('write-unverified', 'The write may have saved, but exact postconditions were not verified. Do not retry.')
    }
    return observed
  }

  return Object.freeze({
    async preview() {
      if (state !== 'new') fail('state', 'This one-shot adapter cannot preview again.')
      state = 'closed'
      before = await snapshot()
      if (before.ids.includes(MODEL.id)) fail('already-present', 'The target ID already exists; no model was replaced.')
      if (before.ids.length === MAX_MODELS) fail('models-limit', 'The existing model array exceeds the safe append bound.')
      plan = Object.freeze({ mode: 'append', route: ROUTE, revision: before.revision, index: before.ids.length,
        model: MODEL })
      state = 'reviewed'
      return plan
    },

    async append(ownerPlan, { qualifiedRoute } = {}) {
      if (state !== 'reviewed' || ownerPlan !== plan) fail('state', 'The original preview from this adapter is required.')
      if (qualifiedRoute !== ROUTE) fail('qualification', 'An explicit owner qualification acknowledgement is required.')
      state = 'closed'
      const current = await snapshot()
      if (!same(current, before)) fail('drift', 'Settings, model list, or default drifted since preview; no write.')
      const path = [...MODELS_PATH, String(plan.index)]
      after = await change({ op: 'set', path, value: structuredClone(MODEL) }, current, value => (
        same(value.raw, [...before.raw, MODEL]) && same(value.live.slice(0, -1), before.live)
        && isCandidate(value.live.at(-1)) && same(value.ids, [...before.ids, MODEL.id])
      ))
      receipt = Object.freeze({ status: 'appended', route: ROUTE, index: plan.index,
        revisionBefore: before.revision, revisionAfter: after.revision })
      state = 'appended'
      return receipt
    },

    async rollback(ownerReceipt) {
      if (state !== 'appended' || ownerReceipt !== receipt) fail('state', 'The exact successful receipt from this adapter is required.')
      state = 'closed'
      const current = await snapshot()
      if (!same(current, after)) fail('drift', 'Settings drifted since append; rollback refused without a write.')
      const path = [...MODELS_PATH, String(receipt.index)]
      const restored = await change({ op: 'unset', path }, current,
        value => same(value.raw, before.raw) && same(value.live, before.live) && same(value.ids, before.ids))
      return Object.freeze({ status: 'rolled-back', route: ROUTE, revisionAfter: restored.revision })
    },
  })
}
