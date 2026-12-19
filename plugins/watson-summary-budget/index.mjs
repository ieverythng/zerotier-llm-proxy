/** RC4 compatibility for a summary requested by a previously constructed agent.
 *  Ordinary agent requests are immutable and must always pass through untouched.
 */
export const name = 'watson-summary-budget'
export const inject = ['llm']

const inkling = new Set([
  'inkling2-mini-long',
  'inkling2-mini-100k',
  'inkling2-mini-v31',
  'inkling2-unbound-fast',
])

export function apply(ctx) {
  ctx.on('llm/stream', (options, next) => {
    if (options.purpose !== 'compaction' || options.provider !== 'watson-local'
        || !inkling.has(options.model) || options.maxTokens !== 65536) return next()

    // RC4 summarizes using the preceding answer's route, not necessarily the
    // newly selected model. Preserve that route, history and cancellation signal.
    // Re-enter the public stream once with a new request. The bounded call
    // cannot match the stock value. Do not send the original or retry it.
    return ctx.llm.stream({ ...options, maxTokens: 8192 })
  })
}
