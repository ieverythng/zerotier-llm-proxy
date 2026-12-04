import { apply as registerStock, Config } from '@deepseek-ai/dsh-session-title-first-prompt-llm'
import { fallbackSessionTitle, normalizeSessionTitle } from '@deepseek-ai/dsh-session-title'

export const name = 'watson-local-titles'
export const inject = ['sessionTitle', 'llm', 'sessions']
export { Config }

// The stock rc.5 apply exposes its provider through this single registration.
// Capture on a private facade; the real service gets exactly one registration.
export function apply(ctx, config) {
  let stock
  registerStock({
    get llm() { return ctx.llm },
    get sessions() { return ctx.sessions },
    sessionTitle: { register(provider) {
      if (stock) throw new Error('Expected a single stock title provider')
      stock = provider
    } },
  }, config)
  if (stock?.id !== 'session-title-first-prompt-llm' || stock.automatic !== 'first-prompt') {
    throw new Error('Unsupported DSH title provider contract')
  }
  ctx.sessionTitle.register({
    ...stock,
    async generate(request) {
      if ((config.provider ?? request.route?.provider) !== 'watson-local' && request.route?.provider !== 'watson-local') {
        return stock.generate(request)
      }
      request.signal.throwIfAborted()
      const first = request.messages[0]
      if (!first) throw new Error('Watson session title requires an eligible first message')
      const previous = request.currentTitle
      const matchingFallback = previous?.source?.kind === 'fallback'
        && previous.messageSeqs?.length === 1 && previous.messageSeqs[0] === first.seq
      const title = (matchingFallback && normalizeSessionTitle(previous.title, 140))
        || fallbackSessionTitle(first.text, config.targetWords, 140) || 'Watson session'
      return { title, messageSeqs: [first.seq] }
    },
  })
}
