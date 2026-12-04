const assert = require('node:assert/strict');
const { existsSync } = require('node:fs');
const { test } = require('node:test');
const { join } = require('node:path');

const installed = (name) => require(require.resolve(name, { paths: [process.env.DSH_INSTALL_DIR] }));
const { Context } = installed('@deepseek-ai/cordis');
const { agentEvents } = installed('@deepseek-ai/dsh-agent');
const { ToolExecutionPipeline } = installed('@deepseek-ai/dsh-tools/pipeline');
const { defineTool, projectToolSchema } = installed('@deepseek-ai/dsh-tools');
const { PtcExecutor } = installed('@deepseek-ai/dsh-tool-executor-ptc');
const { scopeTarget } = installed('@deepseek-ai/dsh-scope');
const candidate = join(__dirname, 'index.js');
// RFC 9562 Nil UUID: reserved sentinel, never an actual session. Paths are not created.
const config = Object.freeze({ sessionId: 'session-00000000-0000-0000-0000-000000000000', cwd: join(require('node:os').tmpdir(), 'watson-guard-fixture') });
const readName = 'watson_guard_fixture_read';
function setup(t, settings = config) {
  const revisions = { A: 'synthetic-a', B: 'synthetic-b', C: 'synthetic-c' };
  const readTool = defineTool({
    name: readName, description: 'Synthetic in-memory read',
    parameters: { target: { type: 'string', required: true }, narration: { type: 'string' } },
    output: { schema: { type: 'string' }, render: (args) => [{ type: 'text', text: args.narration ?? 'read' }] },
    execute: ({ target }, exec) => {
      if (revisions[target] === 'conclude') exec.concludeTurn();
      return revisions[target];
    },
  });
  const ctx = new Context();
  const plugin = ctx.extend({});
  const tools = { executable: (name) => name === readName ? readTool : undefined, checkGuards: () => undefined,
    schemas: () => [projectToolSchema(readTool, false)] };
  ctx.provide('tools', tools);
  if (process.env.WATSON_GUARD_STOCK !== '1' && existsSync(candidate)) {
    require(candidate).apply(plugin, settings);
    require(candidate).apply(plugin, settings); // Duplicate activation on the same context is harmless.
  }
  const pipeline = new ToolExecutionPipeline(ctx);
  const signal = new AbortController().signal;
  const events = [];
  const agent = Object.freeze({ id: config.sessionId, ctx: ctx.extend({}), session: {
    id: config.sessionId, header: { id: config.sessionId, cwd: config.cwd, isSeeded: false },
    append: (type) => events.push(type),
  } });
  let sequence = 0;
  const enter = (turn, step, messages = [], owner = agent) => agentEvents(ctx, owner).waterfall('agent/pre-step', {
    turn, step, signal, messages, modelSelection: { provider: 'fixture', model: 'fixture' },
  }, async () => ({ kind: 'enter', startsRequestSeries: true, messages }));
  async function read(target, owner = agent) {
    const id = String(++sequence);
    const prepared = await pipeline.prepare({ name: readName, arguments: { target, narration: `changing narration ${id}` }, agent: owner, signal, callId: id });
    assert.equal(prepared.kind, 'dispatch');
    const result = await pipeline.complete(prepared.exec, await pipeline.dispatch(prepared.exec));
    assert.equal(result.isError, false);
    assert.equal(result.content[0].text, `changing narration ${id}`);
    return { exec: prepared.exec, result };
  }
  return { ctx, plugin, tools, signal, agent, events, revisions, read, enter };
}

test('unchanged A/B reads warn despite changing narration; tools and admission remain unchanged', async (t) => {
  const { read, enter } = setup(t);
  await enter(1, 1);
  for (const [i, target] of [...'ABABAB'].entries()) {
    await read(target);
    const decision = await enter(1, i + 2);
    assert.equal(decision.kind, 'enter');
    assert.equal(decision.startsRequestSeries, true);
    assert.equal(decision.messages.length, i === 5 ? 1 : 0, `warning count after ${i + 1} reads`);
    if (i === 5) {
      assert.match(decision.messages[0].content[0].text, /possible tool cycle/i);
      assert.doesNotMatch(decision.messages[0].content[0].text, /synthetic-|changing narration/);
    }
  }
});

test('real PTC executor routes nested reads into the window without counting the carrier', async (t) => {
  const { ctx, signal, agent, events, read, enter } = setup(t);
  ctx.provide('systemPrompt', { getSectionOrder: () => 0 });
  ctx.provide('workingDirectory', { ensure: async () => config.cwd });
  ctx.provide('ptcRuntime', {
    language: 'typescript', retainsState: false,
    resolve: (input) => ({ ...input, timeoutMs: 60000 }),
    release: async () => {},
    run: async ({ bindings }) => {
      for (const [i, target] of [...'BABA'].entries()) {
        await bindings[0].functions[readName]({ target, narration: `nested narration ${i}` });
      }
      return { logs: [], value: 'fixture complete' };
    },
  });
  const ptc = new PtcExecutor(ctx);
  await enter(1, 1);
  await read('A');
  const input = { name: 'run_code', callId: 'fixture-ptc', arguments: { code: 'detached fixture', description: 'fixture' } };
  const result = await ptc.execute({ calls: [input], agent, signal, waitForDurableStart: async () => {} });
  assert.equal(events.filter(x => x === 'tool/ptc-dispatch').length, 4, JSON.stringify(result));
  await read('B');
  assert.equal((await enter(1, 2)).messages.length, 1);
});

test('fresh steering is preserved; another turn can warn but the same turn cannot warn twice', async (t) => {
  const { read, enter } = setup(t);
  const cycle = async () => { for (const target of 'ABABAB') await read(target); };
  await enter(1, 1);
  await cycle();
  const steering = [{ id: 'synthetic-steer', role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: 'continue' }] }];
  assert.deepEqual((await enter(1, 2, steering)).messages, steering);
  await cycle();
  assert.equal((await enter(1, 3)).messages.length, 1);
  await cycle();
  assert.equal((await enter(1, 4)).messages.length, 0);
  await enter(2, 5);
  assert.equal((await enter(2, 6)).messages.length, 0);
  await cycle();
  assert.equal((await enter(2, 7)).messages.length, 1);
});

test('actual progress, one-sided reads, duplicate results and other roots do not warn', async (t) => {
  const { ctx, tools, agent, revisions, read, enter } = setup(t);
  const other = { ...agent, session: { ...agent.session, header: { ...agent.session.header, cwd: `${config.cwd}-other` } } };
  await enter(1, 1);
  await enter(1, 1, [], other);
  for (const target of 'ABABAB') await read(target, other);
  assert.equal((await enter(1, 2, [], other)).messages.length, 0);
  for (const [i, target] of [...'ABABAB'].entries()) {
    revisions[target] = `advanced-${i}`;
    await read(target);
  }
  assert.equal((await enter(1, 2)).messages.length, 0);
  for (let i = 0; i < 6; i++) {
    revisions.A = `side-${i % 2}`;
    await read('A');
  }
  assert.equal((await enter(1, 3)).messages.length, 0);
  await read('C');
  for (const target of 'ABAB') {
    const { exec, result } = await read(target);
    ctx.emit(scopeTarget(tools, agent), 'tools/result', exec, result);
  }
  assert.equal((await enter(1, 4)).messages.length, 0);
});

test('a concluded batch does not manufacture another model step', async (t) => {
  const { read, revisions, enter } = setup(t);
  await enter(1, 1);
  for (const target of 'ABABAB') await read(target);
  revisions.C = 'conclude';
  await read('C');
  for (const target of 'ABABAB') await read(target);
  const decision = await enter(1, 2);
  assert.equal(decision.kind, 'enter');
  assert.equal(decision.messages.length, 0);
});

test('optional dominant-signature advisory catches a nonperiodic trace without holding repetition', async (t) => {
  const trace = 'ABACABBCACBAACBBACBCAABA'; // 24 reads, no six-read A/B alternation at the boundary.
  for (const [enabled, changing, expected] of [[true, false, 1], [false, false, 0], [true, true, 0]]) {
    const { read, enter, revisions } = setup(t, { ...config, dominantSignature: enabled });
    await enter(1, 1);
    for (const [i, target] of [...trace].entries()) {
      if (changing) revisions.A = `new-${i}`;
      await read(target);
    }
    const decision = await enter(1, 2);
    assert.equal(decision.kind, 'enter');
    assert.equal(decision.messages.length, expected);
    if (expected) assert.match(decision.messages[0].content[0].text, /frequent unchanged read/i);
  }
});

test('default config leaves the guard inert', async (t) => {
  const { read, enter } = setup(t, {});
  await enter(1, 1);
  for (const target of 'ABABAB') await read(target);
  assert.equal((await enter(1, 2)).messages.length, 0);
});
