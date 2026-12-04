import { createHmac, randomBytes, randomUUID } from 'node:crypto';
import { isAbsolute } from 'node:path';

export const inject = ['tools'];
const READ = 'watson_guard_fixture_read';
const CYCLE_WINDOW = 6;
const DOMINANT_WINDOW = 24;
const DOMINANT_MIN = 10;
const active = new WeakSet();
const CYCLE_NOTICE = 'Possible tool cycle: two unchanged reads alternated three times. Reassess what evidence is missing before repeating; continue if the repetition is intentional.';
const DOMINANT_NOTICE = 'Frequent unchanged read: one read returned the same revision at least ten times in the last 24 reads. Check whether another source would help; continue if the repetition is intentional.';

function hasDominantRead(reads) {
  if (reads.length !== DOMINANT_WINDOW || new Set(reads.map(entry => entry[0])).size < 3) return false;
  const frequencies = new Map();
  for (const entry of reads) {
    const count = (frequencies.get(entry) ?? 0) + 1;
    if (count >= DOMINANT_MIN) return true;
    frequencies.set(entry, count);
  }
  return false;
}

export function apply(ctx, config = {}) {
  const { sessionId, cwd } = config;
  // The distributed patch is inert. Both exact identities must be enrolled.
  if (typeof sessionId !== 'string' || !/^session-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(sessionId)
      || typeof cwd !== 'string' || !isAbsolute(cwd) || active.has(ctx)) return;
  active.add(ctx);
  ctx.effect(() => () => { active.delete(ctx); });

  const dominantEnabled = config.dominantSignature === true;
  const windowSize = dominantEnabled ? DOMINANT_WINDOW : CYCLE_WINDOW;
  const key = randomBytes(32);
  const agents = new WeakMap();
  const passedPostExecute = new WeakMap();
  const counted = new WeakSet();
  const isEnrolled = (agent) => {
    const header = agent?.session?.header;
    return agent?.id === sessionId && header?.id === sessionId && header.cwd === cwd
      && header.parentSession === undefined && header.origin === undefined && header.isSeeded === false;
  };

  ctx.on('agent/pre-step', async ({ agent, turn, step, messages, signal }, next) => {
    const decision = await next();
    if (!isEnrolled(agent)) return decision;
    if (signal.aborted || decision.kind !== 'enter') {
      agents.delete(agent);
      return decision;
    }
    let state = agents.get(agent);
    if (!state || state.turn !== turn) {
      state = { turn, step, reads: [], warned: false, nestedParents: new Set() };
      agents.set(agent, state);
    }
    const continuation = state.step + 1 === step && state.continuedStep === state.step && !state.concluded;
    if (state.step !== step) {
      state.step = step;
      state.nestedParents.clear();
      if (!continuation) state.reads.length = 0;
    }
    if (messages.length) state.reads.length = 0; // Fresh steering wins; never read its contents.
    if (!continuation || state.warned) return decision;
    const tail = state.reads.slice(-CYCLE_WINDOW);
    const [a, b] = tail;
    const cycle = tail.length === CYCLE_WINDOW && 'AB'.includes(a[0]) && 'AB'.includes(b[0])
      && a[0] !== b[0] && tail.every((entry, i) => entry === (i % 2 ? b : a));
    const dominant = !cycle && dominantEnabled && hasDominantRead(state.reads);
    if (!cycle && !dominant) return decision;
    state.warned = true;
    return { ...decision, messages: [...decision.messages, {
      role: 'user', id: randomUUID(), source: { kind: 'watson-tool-cycle-guard', form: 'notice', summary: cycle ? 'Possible tool cycle' : 'Frequent unchanged read' },
      content: [{ type: 'text', text: cycle ? CYCLE_NOTICE : DOMINANT_NOTICE }],
    }] };
  });

  ctx.on('tools/post-execute', (exec, _result, next) => {
    if (isEnrolled(exec.agent)) {
      const state = agents.get(exec.agent);
      if (state && !exec.signal.aborted) passedPostExecute.set(exec, { state, step: state.step });
    }
    return next();
  });

  // Count only the authoritative result, not a provisional policy decision.
  ctx.on('tools/result', (exec, result) => {
    if (!isEnrolled(exec.agent) || counted.has(exec)) return;
    const state = agents.get(exec.agent);
    if (!state) return;
    counted.add(exec);
    const observed = passedPostExecute.get(exec);
    passedPostExecute.delete(exec);
    if (observed && (observed.state !== state || observed.step !== state.step)) return;
    if (exec.parent !== undefined) {
      if (state.nestedParents.size === 16) state.nestedParents.delete(state.nestedParents.values().next().value);
      state.nestedParents.add(exec.parent);
    }
    if (observed && !result.isError && !exec.signal.aborted) {
      if (exec.parent === undefined) {
        if (result.concludesTurn) {
          state.concluded = true;
          state.reads.length = 0;
          return;
        }
        state.continuedStep = state.step;
      }
      if (exec.name === 'run_code' && state.nestedParents.delete(exec.token)) return;
      const target = exec.arguments?.target;
      // Fixture-only, structured stable value. Do not read the rendered result or narration.
      if (exec.name === READ && (target === 'A' || target === 'B' || (dominantEnabled && target === 'C'))
          && typeof result.value === 'string' && result.value.length > 0 && result.value.length <= 128) {
        const digest = createHmac('sha256', key).update(target).update(result.value).digest('hex');
        state.reads.push(target + digest);
        if (state.reads.length > windowSize) state.reads.shift();
        return;
      }
    }
    state.reads.length = 0;
  });
}
