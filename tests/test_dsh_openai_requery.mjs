// Installed-Dsh smoke: run with DSH_NODE_EXECUTABLE and ELECTRON_RUN_AS_NODE=1.
// Fetch is replaced before import. These messages, credentials, and replies are entirely synthetic.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { test } from 'node:test'

const install = process.env.DSH_INSTALL_DIR
assert.ok(install, 'run from a DSH shell with its installed Electron runtime')
const require = createRequire(join(install, 'package.json'))
const version = require('@deepseek-ai/dsh/package.json').version
assert.ok(['0.2.2-rc.5', '0.3.0-rc.4'].includes(version), `Untested Desktop version: ${version}`)
const rc4 = version === '0.3.0-rc.4'
const sdkPath = join(dirname(dirname(install)), '@earendil-works', 'pi-ai', 'dist', 'api', 'openai-completions.js')
const endpoint = 'http://127.0.0.1:49153/v1'
const provider = 'watson-fixture'
const id = 'synthetic-library'
const key = 'fixture-not-a-credential'
const send = []
const requests = []
const originalFetch = globalThis.fetch
const encoder = new TextEncoder()
globalThis.fetch = async (target, init) => {
  assert.equal(String(target), `${endpoint}/chat/completions`)
  assert.equal(init?.method, 'POST')
  assert.ok(send.length > 0, 'unexpected extra SDK request')
  requests.push(JSON.parse(init.body))
  return send.shift()()
}

const [{ PiAiAdapter }, { BlockAssembler, createAssistantMessage, createToolResultMessage, createUserMessage }, { stream, streamSimple }] = await Promise.all([
  import(pathToFileURL(require.resolve('@deepseek-ai/dsh-llm-pi-ai'))),
  import(pathToFileURL(require.resolve('@deepseek-ai/dsh-llm'))),
  import(pathToFileURL(sdkPath)),
])

const model = {id, provider, name: id, api: 'openai-completions', baseUrl: endpoint, reasoning: false,
  input: ['text'], contextWindow: 8192, maxTokens: 200, cost: {input: 0, output: 0, cacheRead: 0, cacheWrite: 0}}
const visionModel = {...model, id: `${id}-vision`, input: ['text', 'image']}
const profiles = new Map([[provider, {
  piProvider: {id: provider, name: provider, stream, streamSimple, getModels: () => [model, visionModel],
    auth: {apiKey: {name: provider, resolve: async () => ({auth: {apiKey: key}, source: provider})}}},
  modelErrors: new Map(), streamIdleTimeoutMs: 2000, timeoutMs: 2000,
  requestImagePixelBudget: 4096,
  ...(rc4 ? {maxRequestImageBytes:8192, requestImageBudgetCount:1, maxImageBytes:4096, maxRequestImages:1}
          : {requestImageMaxBytes:4096}),
}]])
// One generated RGB pixel, with correct PNG CRCs (no source image or metadata).
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNg7bkEAAH9AWS9iSdyAAAAAElFTkSuQmCC', 'base64')
const image = {attachmentId: createHash('sha256').update(png).digest('hex'), mediaType:'image/png', bytes:png.length, width:1, height:1}
let imageReads = 0
const attachments = {async readImageRequest(ref, target) {
  imageReads++
  assert.deepEqual(ref, image)
  assert.deepEqual([target.width, target.height, rc4 ? target.maxImageBytes : target.maxBytes], [1, 1, 4096])
  if (rc4) assert.equal(target.imageTargetBytes, 4096)
  return {...image, variantId:'synthetic-variant', attachment:image, data:png, depth:'uchar', space:'srgb', hasAlpha:false}
}}
const adapter = new PiAiAdapter({profiles: () => profiles, resolveApiKey: async () => key,
  auth: {credentials: {}, authContext: {}}, resolveAttachments: () => attachments})
const user = createUserMessage({source:{kind:'user'}, content: [{type: 'text', text: 'What room is the library workshop in?'}]})
const tool = {name: 'read_library_notice', description: 'Returns a fictional room code.', parameters: {type: 'object', properties: {}}}
const opt = {provider, model: id, messages: [user], tools: [tool], maxTokens: 200}

const event = (delta, finish = null) => `data: ${JSON.stringify({id:'synthetic-stream', object:'chat.completion.chunk', created:1, model:id,
  choices:[{index:0, delta, finish_reason:finish}]})}\n\n`
const done = 'data: [DONE]\n\n'
const terminalError = 'data: {"error":{"message":"Watson could not verify stream completion.","code":"stream_completion_unverified"}}\n\n'
const toolCall = event({role:'assistant', tool_calls:[{index:0, id:'call_notice', type:'function', function:{name:tool.name, arguments:'{}'}}]})
const sse = (...fragments) => new Response(new ReadableStream({start(controller) {
  for (const fragment of fragments) controller.enqueue(encoder.encode(fragment))
  controller.close()
}}), {headers:{'content-type': 'text/event-stream'}})

async function run(options) {
  const assembler = new BlockAssembler()
  for await (const chunk of adapter.stream(options)) assembler.push(chunk)
  return assembler
}

test('installed adapter preserves one synthetic tool call and its exact result on requery', async () => {
  send.push(() => sse(toolCall.slice(0, 20), toolCall.slice(20), event({},'tool_calls'), done.slice(0,8), done.slice(8)))
  const first = await run(opt)
  assert.equal(first.finish.kind, 'tool-calls')
  const blocks = first.blocks()
  const calls = blocks.filter(x => x.type === 'tool-call')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].id, 'call_notice')
  send.push(() => sse(event({role:'assistant', content:'B-07'}), event({}, 'stop'), done))
  assert.ok(first.replayState)
  const assistant = createAssistantMessage({content:blocks, source:{provider, model:id, replayState:first.replayState}})
  const result = createToolResultMessage({callId:calls[0].id, isError:false, content:[{type:'text',text:'B-07'}]})
  const second = await run({...opt, messages: [user, assistant, result]})
  assert.equal(second.finish.kind,'stop')
  assert.deepEqual(second.blocks().filter(x => x.type === 'text').map(x => x.text), ['B-07'])
  const results = requests.at(-1).messages.filter(x => x.role === 'tool')
  assert.equal(results.length, 1)
  assert.equal(results[0].tool_call_id, 'call_notice')
  assert.match(JSON.stringify(results[0]), /B-07/)
})

for (const [label, body, finish] of [
  ['text', event({role:'assistant', content:'B-07'}), 'stop'],
  ['tool', toolCall, 'tool_calls'],
]) {
  test(`gateway terminal error overrides an upstream ${label} finish`, async () => {
    send.push(() => sse(body, event({},finish), terminalError))
    const result = await run(opt)
    assert.equal(result.finish.kind, 'error')
    assert.match(result.finish.failure.message, /could not verify stream completion/)
  })
}

test('busy admission becomes one visible adapter failure, not a hidden SDK retry', async () => {
  const before = requests.length
  send.push(() => new Response(JSON.stringify({error:{message: 'A model operation or inference is already active; retry after it finishes.',type:'local_stack_error'}}),
    {status:409, headers:{'content-type':'application/json'}}))
  const result = await run(opt)
  assert.equal(result.finish.kind,'error')
  assert.equal(result.finish.failure.code,'PI_AI_ERROR')
  assert.match(result.finish.failure.message,/already active/)
  assert.equal(requests.length, before + 1)
})

const imageUser = createUserMessage({source:{kind:'user'}, content:[
  {type:'text', text:'Check the synthetic picture.'}, {type:'image', attachment:image},
]})

test('native image data survives the installed adapter on a vision requery', async () => {
  const before = requests.length
  const beforeReads = imageReads
  const options = {...opt, model:visionModel.id, messages:[imageUser]}
  for (const extra of [[], [user]]) {
    send.push(() => sse(event({role:'assistant', content:'OK'}), event({},'stop'), done))
    const result = await run({...options, messages:[...options.messages, ...extra]})
    assert.equal(result.finish.kind, 'stop')
    const inlineImages = requests.at(-1).messages.flatMap(msg => Array.isArray(msg.content) ? msg.content : [])
      .filter(block => block.type === 'image_url')
    assert.equal(inlineImages.length, 1)
    assert.equal(inlineImages[0].image_url.url, `data:image/png;base64,${png.toString('base64')}`)
  }
  assert.equal(requests.length, before + 2)
  assert.equal(imageReads, beforeReads + 2)
})

test('a text-only model refuses an attachment before reading or sending it', async () => {
  const before = [requests.length, imageReads]
  await assert.rejects(run({...opt, messages:[imageUser]}), {code:'UNSUPPORTED_CONTENT'})
  assert.deepEqual([requests.length, imageReads], before)
})

test.after(() => { globalThis.fetch = originalFetch; assert.equal(send.length, 0) })
