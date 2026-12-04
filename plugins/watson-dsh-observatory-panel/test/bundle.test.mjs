import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {runInNewContext} from 'node:vm';
import {setImmediate as tick} from 'node:timers/promises';
import {apply} from '../index.js';
import {messages} from '../src/messages.mjs';
import {ageSeconds, COUNTERS, EXAMPLE, FILENAME, follow, LIMIT, project, readSnapshot} from '../src/snapshot.mjs';
const read=name=>readFile(new URL('../'+name,import.meta.url),'utf8');
const src=await read('client.js');
const ts='2026-03-16T04:05:06.112233+00:00';
function input(){return {captured_at:ts,active_model:'DO_NOT_SHOW',context:8192,busy:false,operation:null,admission_state:'open',models:[{id:'DO_NOT_SHOW'}],resources:{cpu_utilization_percent:2.5,gpu_utilization_percent:60},resources_sampled_at:ts,resources_stale:false,
 request_flow:{route:'direct',observed_at:ts,counters:Object.fromEntries(COUNTERS.map((key,i)=>[key,i])),active:[{kind:'inference',stage:'response_headers',elapsed_ms:1}],recent:[{kind:'benchmark',last_stage:'benchmark',outcome:'failed',duration_ms:2,arbitrary:'DO_NOT_SHOW'},{kind:'inference',last_stage:'streaming',outcome:'completed',duration_ms:123,first_content_ms:5}],
 nodes:{gateway:{state:'active',source:'observed'},headroom:{state:'bypassed',source:'configured'},litellm:{state:'in_flight',source:'inferred'}},backend:{stale:false,observed_at:ts,state:'processing'}}};}
const file=data=>new File([JSON.stringify(data)],FILENAME,{type:'application/json'});

test('artifact registers rc.5 native tab, guide, More menu and matching keyed body; unload releases all',async()=>{
 const manifest=JSON.parse(await read('package.json'));
 assert.equal(manifest.engines.dsh,'0.2.2-rc.5'); assert.ok(manifest.dsh.client.inject.includes('@deepseek-ai/dsh-client-ui-sidebar-right'));assert.equal(manifest.dependencies,undefined);
 for(const name of ['en','es','zh']) { assert.ok(JSON.parse(await read('locale/'+name+'.json')).meta.description);assert.deepEqual(Object.keys(messages[name]).sort(),Object.keys(messages.en).sort()); }
 assert.equal(apply(new Proxy({}, {get(){throw Error('Host access');}})),undefined);
 let descriptor;runInNewContext(src,{window:{__ModuleLoader__:{load:entry=>descriptor=entry}}}); assert.equal(descriptor.id,manifest.name);
 const plugin=descriptor.factory(name=>{assert.equal(name,'react');return {};});
 const clean=[], slots=new Map();let type,locale;
 const ctx={effect:setup=>clean.push(setup()),locale:{register:(ns,dict)=>{locale=dict;return ()=>locale=null;},bind:()=>k=>messages.en[k]},
 sidebarRightTabs:{register:d=>{type=d;return ()=>type=null;}},slots:{inject:(slot,cb)=>cb(),register:(info,view)=>{assert.equal(typeof view,'function');slots.set(info.name,info);return ()=>slots.delete(info.name);}}};
 plugin.apply(ctx);assert.equal(locale.en.title,'Watson Observatory');assert.equal(type.id,manifest.name);assert.equal(type.kind,'watson-observatory');assert.equal(type.guide[0].id,'overview');assert.equal(type.guide[0].title(),messages.en.title);
 assert.equal(type.keepMounted,undefined);assert.equal(type.patterns,undefined);assert.equal(slots.get('sidebar.right.pane.tab').key,type.id); assert.ok(slots.has('sidebar.right.tab.guide.actions'));assert.equal(slots.size,2);
 clean.reverse().forEach(fn=>fn());assert.equal(slots.size,0);assert.equal(type,null);assert.equal(locale,null);
});
test('no session access, network, persistent file grant, storage, broad file picker or host service',()=>{
 assert.doesNotMatch(src,/\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon|localStorage|sessionStorage|indexedDB|useSession|useSessions|sessionId|showDirectoryPicker|createWritable|requestPermission|FileReaderSync|eval)\b|\bctx\.(remote|sessions|resources)\b/);
});
test('projects bounded sanitized evidence; no free text; keeps outcomes in newest-first order',async()=>{
 const d=await readSnapshot(file(input()));assert.equal(d.gateway,'active');assert.equal(d.headroom,'bypassed');assert.equal(d.litellm,'inferred');assert.equal(d.backend,'processing');assert.equal(d.gpu,60);assert.equal(d.context,8192);
 assert.equal(d.recent[0].outcome,'completed');assert.equal(d.recent[0].previous,'streaming');assert.equal(d.recent[0].first,5);assert.equal(d.recent[1].outcome,'failed');assert.equal(d.active[0].stage,'response_headers');assert.doesNotMatch(JSON.stringify(d),/DO_NOT_SHOW/);
 assert.equal(ageSeconds(d.captured,d.captured+2500),2);assert.equal(ageSeconds(null,0),null);assert.equal(ageSeconds(4,3),null);assert.equal(EXAMPLE.captured,null);
});
test('unavailable, stale, malformed enum, out-of-range and missing fields never become observations',()=>{
 const v=input();v.request_flow.active[0].stage='DO_NOT_SHOW';v.resources_stale=true;v.request_flow.backend.stale=true;v.request_flow.counters.accepted=-1;v.request_flow.nodes.gateway.source='inferred';v.request_flow.nodes.headroom.source='observed';v.captured_at='2026-02-31T12:00:00Z';
 const d=project(v);assert.equal(d.backend,'unknown');assert.equal(d.active[0].stage,'unknown');assert.equal(d.gpu,null);assert.equal(d.gateway,'unknown');assert.equal(d.headroom,'unknown');assert.equal(d.counters.accepted,null);assert.equal(d.captured,null);
 v.request_flow=null;Object.assign(v,{resources_stale:false});v.resources.gpu_utilization_percent=300;const empty=project(v);assert.equal(empty.gpu,null);assert.equal(empty.active,null);assert.equal(empty.recent,null);assert.equal(empty.route,'unknown');
});
test('RAM/VRAM meters distinguish empty from missing, stale or invalid capacity',()=>{
 const v=input();Object.assign(v.resources,{total_ram_gib:32,available_ram_gib:8,total_vram_mib:8192,free_vram_mib:8192});
 assert.deepEqual(project(v).ram,{used:24,total:32});assert.deepEqual(project(v).vram,{used:0,total:8192});
 v.resources.free_vram_mib=8193;assert.equal(project(v).vram,null);v.resources_stale=true;assert.equal(project(v).ram,null);v.resources_stale=false;delete v.resources.available_ram_gib;assert.equal(project(v).ram,null);
});
test('reject raw status, unsupported shapes, excessive rows, wrong filename and oversized input before reading',async()=>{
 for(const v of [null,{},[],{status:'unavailable'},{...input(),generation:'test'},{...input(),request_flow:{...input().request_flow,version:1}}, {...input(),request_flow:{...input().request_flow,recent:Array(25).fill({})}}])assert.throws(()=>project(v));
 let reads=0;for(const f of [{name:FILENAME,size:LIMIT+1},{name:'private.json',size:5}])await assert.rejects(readSnapshot({...f,text(){reads++;}}));assert.equal(reads,0);
 await assert.rejects(readSnapshot(new File(['broken'],FILENAME)));assert.throws(()=>follow({kind:'directory',name:FILENAME},new AbortController().signal));
});
test('watch is sequential, bounded to one selected file and releases scheduled or outstanding reads',async()=>{
 const op=new AbortController();let reads=0,delivered=0,timer,cleared=false;
 const handle={kind:'file',name:FILENAME,getFile:async()=>{reads++;return file(input());}};
 follow(handle,op.signal,()=>delivered++,assert.fail,(cb,ms)=>{assert.equal(ms,2500);timer=cb;return 12;},id=>{assert.equal(id,12);cleared=true;});
 await tick();assert.equal(reads,1);assert.equal(delivered,1);await timer();assert.equal(reads,2);assert.equal(delivered,2);op.abort();assert.equal(cleared,true);await timer();assert.equal(reads,2);
 let resolve;const op2=new AbortController();let late=0;follow({...handle,getFile:()=>new Promise(r=>resolve=r)},op2.signal,()=>late++,()=>late++);op2.abort();resolve(file(input()));await tick();assert.equal(late,0);
});
test('watch fails closed and stops on a bad replacement',async()=>{
 let errors=0,scheduled=0;follow({kind:'file',name:FILENAME,getFile:async()=>file({status:'unavailable'})},new AbortController().signal,assert.fail,()=>errors++,()=>scheduled++);await tick();assert.equal(errors,1);assert.equal(scheduled,0);
});
