// Input is untrusted even with the expected name. Project into a new view model;
// do not render names, model ids, paths, errors, or arbitrary text from a file.
export const FILENAME = 'watson-observatory.json';
export const LIMIT = 512 * 1024;
export const COUNTERS = ['ingress','accepted','active','completed','failed','rejected','cancelled'];
const STAGES = ['ingress','validated','load_or_validate','forward_wait','response_headers','streaming','first_content','benchmark','completed','failed','rejected','cancelled'];
const OUTCOMES = ['completed','failed','rejected','cancelled'];
const obj = v => v !== null && typeof v === 'object' && !Array.isArray(v);
const pick = (value, allowed) => allowed.includes(value) ? value : 'unknown';
const number = (v, max = Number.MAX_SAFE_INTEGER) => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v <= max ? v : null;
const count = v => Number.isSafeInteger(v) && v >= 0 ? v : null;
const fail = () => { throw Error('Invalid snapshot'); };
function shape(v, keys, optional=[]) {
  if (!obj(v) || keys.some(k => !Object.hasOwn(v,k)) || Object.keys(v).some(k => !keys.includes(k) && !optional.includes(k))) fail();
}
function utc(v) {
  if (typeof v !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:\+00:00|Z)$/.test(v)) return null;
  const ms = Date.parse(v);
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0,19) === v.slice(0,19) ? ms : null;
}
function rows(v, limit) {
  if (!Array.isArray(v) || v.length > limit || v.some(row => !obj(row))) fail();
  return v;
}
function usage(total,free) {
  return number(total)!==null && total>0 && number(free,total)!==null ? {used:total-free,total} : null;
}
function projectRow(row) {
  return { kind:pick(row.kind,['inference','benchmark']), stage:pick(row.stage,STAGES), previous:pick(row.last_stage,STAGES),
    outcome:pick(row.outcome,OUTCOMES), duration:number(row.duration_ms), elapsed:number(row.elapsed_ms), first:number(row.first_content_ms) };
}
function node(row, proxy) {
  if (proxy && row?.source === 'configured' && row.state === 'bypassed') return 'bypassed';
  if (proxy && row?.source === 'inferred' && row.state === 'in_flight') return 'inferred';
  if (!proxy && row?.source === 'observed') return pick(row.state,['active','idle']);
  return 'unknown';
}
export function project(v) {
  shape(v,['active_model','context','busy','operation','admission_state','models','resources','resources_sampled_at','resources_stale','request_flow'],['captured_at']);
  rows(v.models,128);
  if (!obj(v.resources)) fail();
  const f = v.request_flow;
  if (f !== null) {
    // Raw gateway flow contains version, ids/generation, last etc. It is not this contract.
    shape(f,['route','observed_at','counters','active','recent','nodes','backend']);
    if (![f.counters,f.nodes,f.backend].every(obj)) fail();
  }
  const resourceTime = utc(v.resources_sampled_at);
  const haveResources = v.resources_stale === false && resourceTime !== null;
  const haveBackend = f?.backend.stale === false && utc(f.backend.observed_at) !== null;
  return { captured:utc(v.captured_at), observed:utc(f?.observed_at), route:pick(f?.route,['headroom_litellm','direct']),
    counters:Object.fromEntries(COUNTERS.map(k=>[k,count(f?.counters[k])])),
    gateway:node(f?.nodes.gateway,false), headroom:node(f?.nodes.headroom,true), litellm:node(f?.nodes.litellm,true),
    backend:haveBackend ? pick(f.backend.state,['processing','idle']) : 'unknown',
    active:f ? rows(f.active,64).map(projectRow) : null, recent:f ? rows(f.recent,24).slice().reverse().map(projectRow) : null,
    cpu:haveResources ? number(v.resources.cpu_utilization_percent,100) : null,
    gpu:haveResources ? number(v.resources.gpu_utilization_percent,100) : null,
    ram:haveResources ? usage(v.resources.total_ram_gib,v.resources.available_ram_gib) : null,
    vram:haveResources ? usage(v.resources.total_vram_mib,v.resources.free_vram_mib) : null,
    resourceTime: haveResources ? resourceTime : null, context:count(v.context) };
}
export async function readSnapshot(file) {
  if (!file || file.name !== FILENAME || !Number.isSafeInteger(file.size) || file.size < 2 || file.size > LIMIT) fail();
  return project(JSON.parse(await file.text()));
}
export function ageSeconds(ms,now) {return ms === null || ms > now ? null : Math.floor((now-ms)/1000);}
// Sequential file-only polling, with no overlapping reads. Aborting silences in-flight promises.
export function follow(handle, signal, deliver, unavailable, schedule=setTimeout, cancel=clearTimeout) {
  if (!handle || handle.kind !== 'file' || handle.name !== FILENAME) fail();
  let timer;
  signal.addEventListener('abort',()=>cancel(timer),{once:true});
  async function next() {
    if (signal.aborted) return;
    try {
      const file = await handle.getFile();
      if (signal.aborted) return;
      const view = await readSnapshot(file);
      if (signal.aborted) return;
      deliver(view);
      timer = schedule(next,2500);
    } catch { if (!signal.aborted) unavailable(); }
  }
  void next();
}
export const EXAMPLE = {captured:null, observed:null, route:'headroom_litellm', gateway:'active', headroom:'inferred', litellm:'inferred', backend:'unknown',
  counters:{ingress:5,accepted:4,active:1,completed:3,failed:0,rejected:1,cancelled:0},
  active:[{kind:'inference',stage:'forward_wait',elapsed:1200}],
  recent:[{kind:'inference',previous:'validated',outcome:'rejected',duration:9,first:null},{kind:'inference',previous:'streaming',outcome:'completed',duration:1400,first:300}],
  cpu:15,gpu:32,ram:{used:16,total:32},vram:{used:2048,total:8192},resourceTime:null,context:8192};
