import assert from 'node:assert/strict'
import test from 'node:test'
import {apply} from '../index.js'
import {resolve} from 'node:path'

function fixture() {
  const agents=new Map(), headers=new Map(), denied=new Set(), calls=[], skills=[], listeners=new Set(), effects=[]
  const registry={archivedSessionIds:[],list:()=>[]}
  const add=(id,project,origin)=>{
    const header={id,createdAt:100,origin,cwd:resolve(project)}
    headers.set(id,header)
    const agent={id,session:{id,header},inbox:{nextStep:[],nextTurn:[]},ctx:{on(event,f){listeners.add(f);return ()=>listeners.delete(f)}},
      steer(m){calls.push(['steer',id]);this.inbox.nextStep.push(m);for(const f of listeners)f(this.session,{type:'agent/inbox/spliced',data:{inserted:[m]}})},
      followup(m){calls.push(['queue',id]);this.inbox.nextTurn.push(m)}}
    agents.set(id,agent);return agent
  }
  const a=add('a','alpha'), b=add('b','beta'), c=add('c','gamma')
  agents.delete('c');add('d','alpha','subagent');add('e','alpha');add('f','alpha');add('g','alpha')
  denied.add('f');registry.archivedSessionIds.push('e')
  let tools
  const ctx={agents:{get:id=>agents.get(id),withoutInitiator:f=>f()},subagents:{rootOf:a=>a},
    remoteAccess:{allows:({id})=>!denied.has(id)},get:key=>key==='workspaceRegistry'?registry:undefined,
    sessions:{get:id=>agents.get(id)?.session,flush:async()=>true},sessionPersistence:{stat:async id=>({header:headers.get(id)})},
    sessionController:{async list(){return {items:[...headers.values()].map(h=>({sessionId:h.id,origin:h.origin,cwd:h.cwd,agentAvailable:agents.has(h.id),formatStatus:h.id==='g'?'migration-required':'current',projections:{values:{title:'Shared label',preview:'PRIVATE'}}}))}},
      async resolveAgent(id){calls.push(['resolve',id]);return {agent:agents.get(id)??add(id,headers.get(id).cwd)}}},
    tools:{include:r=>{tools=r}},skills:{register:s=>{skills.push(s.name);return ()=>{}}},effect:f=>effects.push(f())}
  apply(ctx,{scope:'profile'})
  const call=(agent,name,args={})=>tools.get('session_'+name,agent).execute(args,{agent,signal:new AbortController().signal})
  return {a,b,c,tools,skills,calls,call,agents,ctx,registry,denied,listeners,effects,add}
}

test('new ordinary projects discover one another without roles, with filters, paging and no history or wakeup',async()=>{
  const {a,b,tools,skills,calls,call,agents,add}=fixture()
  assert.equal(skills.length,2)
  assert.equal(tools.getAll(add('z','later')).length,4)
  for(const id of ['d','e','f'])assert.equal(tools.getAll(agents.get(id)).length,0)
  const page=await call(a,'list',{query:'SHARED',limit:2})
  assert.equal(page.total,4);assert.equal(page.nextOffset,2);assert.equal(page.callerId,'a')
  assert.deepEqual((await call(a,'list',{offset:2})).sessions.map(r=>r.sessionId),['c','z'])
  assert.equal(JSON.stringify(page).includes('PRIVATE'),false)
  assert.equal((await call(b,'list',{workspace:'ALPHA'})).sessions[0].sessionId,'a')
  const cold=await call(a,'preflight',{session_id:'c'});assert.equal(cold.sessions[0].state,'stored')
  assert.equal(cold.sessions[0].policy.provider,null);assert.deepEqual(calls,[])
  await assert.rejects(call(a,'list',{limit:51}))
})

test('direct A to B, attributed reply, passive wait, cold explicit queue, no extra sends',async()=>{
  const {a,b,calls,call,agents,listeners}=fixture()
  const receipt=await call(a,'send_message',{session_id:'b',message:'Question?'})
  assert.equal(receipt.acceptance,'accepted');assert.equal(receipt.recipientResult,'not_observed')
  assert.equal(b.inbox.nextStep[0].source.senderSessionId,'a')
  const reply=call(a,'wait_for_message',{session_id:'b',literal:'REF-42',timeout_ms:500})
  await call(b,'send_message',{session_id:'a',message:'REF-42: answer'})
  assert.equal((await reply).state,'observed');assert.equal(listeners.size,0)
  await call(a,'send_message',{session_id:'c',message:'Later',delivery:'queue'})
  assert.equal(agents.get('c').inbox.nextTurn[0].source.senderSessionId,'a')
  assert.deepEqual(calls.filter(([kind])=>kind!=='resolve'),[['steer','b'],['steer','a'],['queue','c']])
})

test('refuse self, hidden, archived, managed, migration, title-only, unknown and changed destination',async()=>{
  const {a,call,calls,ctx,registry}=fixture()
  for(const id of ['a','d','e','f','g','Shared label','nonexistent','role:DEV'])await assert.rejects(call(a,'send_message',{session_id:id,message:'stop'}))
  assert.deepEqual(calls,[])
  const resolve=ctx.sessionController.resolveAgent
  ctx.sessionController.resolveAgent=async id=>{const target=await resolve(id);registry.archivedSessionIds.push(id);return target}
  await assert.rejects(call(a,'send_message',{session_id:'b',message:'stop'}),/archived/)
  assert.deepEqual(calls,[['resolve','b']])
})

test('reject replaced caller during list and destination identity drift on cold resume',async()=>{
  const {a,b,call,ctx,add,calls}=fixture()
  const list=ctx.sessionController.list
  ctx.sessionController.list=async()=>{add('a','other');return list()}
  await assert.rejects(call(a,'list'))
  ctx.sessionController.list=list
  ctx.sessionController.resolveAgent=async id=>({agent:add(id,'wrong-project')})
  await assert.rejects(call(b,'send_message',{session_id:'c',message:'stop'}),/identity changed/)
  assert.deepEqual(calls,[])
})
