// Detached RC4 fixture: installed summarizer, real Watson middleware, no sessions,
// credentials, or network. Run from test_dsh_compaction_bundle.py via Electron.
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { createRequire } = require('node:module')
const { join } = require('node:path')
const vm = require('node:vm')
const req = createRequire(join(process.env.DSH_INSTALL_DIR, 'package.json'))
const pkg = '@deepseek-ai/dsh-compaction-basic'
assert.equal(req(`${pkg}/package.json`).version, '0.3.0-rc.4')
const code = readFileSync(req.resolve(pkg), 'utf8')
function section(name) {
  const start = code.indexOf(`//#region lib/types/${name}.js`)
  const end = code.indexOf('//#endregion', start)
  assert.ok(start >= 0 && end > start)
  return code.slice(start, end)
}
const { BlockAssembler, LlmError, contentHasImage } = req('@deepseek-ai/dsh-llm')
const { deepFreeze } = req('@deepseek-ai/dsh-util-values')
const api = vm.runInNewContext(section('config') + '\n' + section('summarizer') +
  '\n;({resolveConfig, resolveTargetPolicy, resolveCompactSpec, summarizeWithLlm})',
  {BlockAssembler, LlmError, contentHasImage, deepFreeze})

async function main() {
  const budget = await import('../plugins/watson-summary-budget/index.mjs')
  const user = {role:'user', content:[{type:'text', text:'Test shelf.'}]}
  const agent = {session:{id:'offline', toolHistory:() => []}}
  const calls = []
  const target = {provider:'watson-local', model:'inkling2-unbound-fast'}
  let hook, truncate = false
  async function* terminal(request) {
    assert.equal(request.purpose, 'compaction')
    assert.equal(request.messages[0], user)
    assert.equal(request.messages.length, 2)
    calls.push(request.maxTokens)
    yield {type:'text-delta', index:0, text:'Shelf C.'}
    yield {type:'finish', reason:{kind:truncate ? 'max-tokens' : 'stop'}}
  }
  const ctx = {
    llm:{stream: opt => hook(opt, () => terminal(opt))},
    on(name, fn) { assert.equal(name, 'llm/stream'); hook = fn },
  }
  budget.apply(ctx)
  const summarize = route => {
    const policy = api.resolveTargetPolicy(api.resolveConfig({}), route)
    const spec = api.resolveCompactSpec(policy, 150016, 10000)
    assert.equal(spec.maxTokens, 65536)
    assert.equal(spec.thresholdTokens, 74480)
    return api.summarizeWithLlm(ctx, policy, {messages:[user]}, agent, route)
  }
  for (const route of [target, {...target,model:'inkling2-mini-long'},
      {...target,provider:'unrelated'}, {...target,model:'synthetic'}]) {
    assert.equal((await summarize(route)).summary[0].text, 'Shelf C.')
  }
  assert.deepEqual(calls, [8192, 8192, 65536, 65536])
  truncate = true
  await assert.rejects(summarize(target), {code:'MAX_TOKENS'})
  assert.equal(calls.pop(), 8192)
  process.stdout.write(JSON.stringify(calls))
}
main().catch(error => { console.error(error); process.exitCode = 1 })
