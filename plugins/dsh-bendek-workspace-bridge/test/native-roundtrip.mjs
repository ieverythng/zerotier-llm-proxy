// Exercise installed DSH tool dispatch; no real sessions, inferences, network or file persistence.
import assert from 'node:assert/strict'
import {createRequire} from 'node:module'
import {join,resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {apply} from '../index.js'
const req=createRequire(join(process.env.DSH_INSTALL_DIR,'package.json'))
const load=name=>import(pathToFileURL(req.resolve(name)).href)
const {Context}=await load('@deepseek-ai/cordis')
const {ToolsService}=await load('@deepseek-ai/dsh-tools')
const {NativeToolRegistry}=await load('@deepseek-ai/dsh-tool-registry-native')
const ctx=new Context();ctx.provide('systemPrompt');ctx.set('systemPrompt',{tools(){},section(){}})
const tools=new ToolsService(ctx);tools.setRoot(new NativeToolRegistry())
const agents=new Map(), listeners=new Set(), calls=[], cleanups=[], names=[]
for(const id of ['one','two']) {
 const session={id,header:{id,cwd:resolve('demo',id),createdAt:111}}
 agents.set(id,{id,session,ctx:{on(event,fn){assert.equal(event,'session/event');listeners.add(fn);return ()=>listeners.delete(fn)}},inbox:{nextStep:[],nextTurn:[]},steer(m){calls.push([id,m.source.senderSessionId]);this.inbox.nextStep.push(m);for(const cb of listeners)cb(session,{type:'agent/inbox/spliced',data:{inserted:[m]}})}})
}
const rows=[...agents.values()].map(({id,session})=>({sessionId:id,cwd:session.header.cwd,agentAvailable:true,projections:{values:{title:'demo'}}}))
apply({tools,skills:{register(s){names.push(s.name);return ()=>{}}},agents:{get:id=>agents.get(id),withoutInitiator:f=>f()},subagents:{rootOf:a=>a},sessions:{get:id=>agents.get(id)?.session,flush:async()=>true},sessionController:{list:async()=>({items:rows}),resolveAgent:async id=>({agent:agents.get(id)})},get:key=>key==='workspaceRegistry'?{archivedSessionIds:[],list:()=>[]}:undefined,remoteAccess:{allows:()=>true},effect:f=>cleanups.push(f())},{scope:'profile'})
let i=0
async function run(id,name,args){const {results}=await tools.execute({agent:agents.get(id),signal:new AbortController().signal,calls:[{type:'tool-call',name:'session_'+name,id:'case-'+(++i),arguments:JSON.stringify(args)}]}); const r=results[0].result;assert.equal(r.isError,false,JSON.stringify(r));return JSON.parse(r.content[0].text)}
assert.equal((await run('one','list',{query:'demo'})).total,2)
assert.equal((await run('one','preflight',{session_id:'two'})).sessions[0].sessionId,'two')
assert.equal((await run('one','send_message',{session_id:'two',message:'Question'})).acceptance,'accepted')
const pending=run('one','wait_for_message',{session_id:'two',literal:'ANSWER-12',timeout_ms:2000})
assert.equal((await run('two','send_message',{session_id:'one',message:'ANSWER-12'})).acceptance,'accepted')
assert.equal((await pending).state,'observed');assert.equal(listeners.size,0)
assert.deepEqual(calls,[['two','one'],['one','two']]);assert.equal(names.length,2)
console.log(JSON.stringify({version:req('@deepseek-ai/dsh/package.json').version,nativeCalls:i,syntheticProjects:2,skills:names.length,sends:calls.length,wait:'observed',remainingListeners:listeners.size}))
