import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'

export const name = 'watson-native-meter'
export const inject = ['sessionProjections']
const target = source => source?.provider === 'watson-local' && source.model === 'inkling2-unbound-fast'
const receipt = /^chatcmpl-wu1-[a-f0-9]{32}-(\d{1,6})-(\d{1,6})-(\d{1,5})-(\d{1,10})-(\d{1,10})$/

// Pure per-session fold. No transcript scans, shared latest counters, requests,
// session mutations, settings changes, or rendering of assistant content.
export function reading(data, wallMs) {
  const source = data?.message?.source
  if (!target(source) || source.kind !== 'model' || data.interrupted) return null
  const r = source.replayState?.response
  if (!target(r) || r.api !== 'openai-completions' || r.kind !== 'pi-ai' || r.version !== 2 ||
      typeof r.responseId !== 'string' || r.responseId.length > 96) return null
  const fields = receipt.exec(r.responseId)
  if (!fields) return null
  const [prompt, cached, generated, prefillUs, decodeUs] = fields.slice(1).map(Number)
  const u = data.usage
  if (!u || prompt < 1 || prompt > 140016 || cached > prompt || generated < 1 || generated > 10000 ||
      u.inputTokens !== prompt - cached || (u.cacheReadTokens ?? 0) !== cached ||
      (u.cacheWriteTokens ?? 0) !== 0 || u.outputTokens !== generated ||
      (u.totalTokens != null && u.totalTokens !== prompt + generated) ||
      !Number.isSafeInteger(wallMs) || wallMs <= 0 || prefillUs + decodeUs > (wallMs + 5) * 1000) return null
  return { prompt, cached, generated, prefillUs, decodeUs, wallMs }
}

const empty = { open: null, sample: null }
export function fold(state, event) {
  const { type, time, data } = event
  switch (type) {
    case 'turn/start':
      return empty
    case 'model/selection':
      return target(data) ? state : empty
    case 'request/header':
      return target(data.header?.config) ? state : empty
    case 'request/context':
      return target(data) ? state : empty
    case 'step/start':
      // SDK retries remain within this step. Only a committed response can
      // supply its native reading; elapsed step time includes any retries.
      return { open: { turn: data.turn, step: data.step, time }, sample: null }
    case 'assistant/message': {
      const o = state.open
      if (!o || o.step !== data.step || o.turn !== data.turn) return empty
      const sample = reading(data, time - o.time)
      return sample ? { open: null, sample } : empty
    }
    case 'step/end':
      return state.open ? empty : state
    case 'turn/end':
      return data.reason?.kind === 'completed' ? state : empty
    default:
      return state
  }
}

export async function apply(ctx) {
  // Use the host's schema runtime; don't load or install a second copy.
  const root = process.versions.electron
    ? join(dirname(process.execPath), 'resources', 'app.asar', 'dsh')
    : process.env.DSH_INSTALL_DIR
  const { z } = createRequire(root ? join(root, 'package.json') : import.meta.url)('zod')
  const count = z.number().int().nonnegative()
  const sample = z.object({prompt: count, cached: count, generated: count,
    prefillUs: count, decodeUs: count, wallMs: count}).strict().nullable()
  const open = z.object({turn: count, step: count, time: count}).strict().nullable()
  await ctx.sessionProjections.register({
    key: 'watsonNativeMeter', stateVersion: 2,
    init: () => empty, apply: fold, stateSchema: z.object({open, sample}).strict(),
    wire: {viewSchema: sample, view: state => state.sample, summary: false},
  })
}
