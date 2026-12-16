import assert from 'node:assert/strict'
import test from 'node:test'
import { createRequire } from 'node:module'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { apply } from '../lib/index.js'

const installDir = process.env.DSH_INSTALL_DIR

test('Desktop 0.3 registry scopes live and replaced roots, rejects duplicates, and cleans up', { skip: !installDir }, async () => {
  const require = createRequire(join(installDir, 'package.json'))
  assert.ok(['0.3.0-rc.2', '0.3.0-rc.3'].includes(require('@deepseek-ai/dsh/package.json').version))
  const load = name => import(pathToFileURL(require.resolve(name)).href)
  const { Context } = await load('@deepseek-ai/cordis')
  const { ToolsService } = await load('@deepseek-ai/dsh-tools')
  const { NativeToolRegistry } = await load('@deepseek-ai/dsh-tool-registry-native')
  const ctx = new Context()
  ctx.provide('systemPrompt')
  ctx.set('systemPrompt', { tools() {}, section() {} })
  const service = new ToolsService(ctx)
  service.setRoot(new NativeToolRegistry())
  const cleanups = [], agents = new Map()
  const host = { tools: {register(...args) {cleanups.push(service.register(...args))}, include(source) {cleanups.push(service.include(source))}},
    effect(make) {cleanups.push(make())}, agents, subagents:{rootOf:a=>a}, sessions:{get:id=>agents.get(id)?.session} }
  const config = { rosters: [
    { workspacePath: resolve('synthetic-registered-alpha'), hubRole: 'HUB', roles: { HUB: 'fixture-id-alpha' } },
    { workspacePath: resolve('synthetic-registered-beta'), hubRole: 'HUB', roles: { HUB: 'fixture-id-beta' } },
  ] }
  const make = (id, cwd) => ({id, session:{id,header:{id,cwd}}})
  const first = make('fixture-id-alpha', config.rosters[0].workspacePath)
  agents.set(first.id, first)
  apply(host, config)
  const names = a=>service.getAll(a).map(x=>x.name).sort()
  const expected=['session_list', 'session_preflight', 'session_send_message', 'session_wait_for_message']
  assert.deepEqual(names(first),expected)
  assert.deepEqual(names(make('not-enrolled',first.session.header.cwd)),[])
  const replacement=make(first.id, first.session.header.cwd)
  agents.set(first.id,replacement)
  assert.deepEqual(names(first),[])
  assert.deepEqual(names(replacement),expected)
  const later=make('fixture-id-beta',config.rosters[1].workspacePath)
  agents.set(later.id,later)
  assert.deepEqual(names(later),expected)
  later.session.header.origin='subagent'
  assert.deepEqual(names(later),[])
  assert.throws(() => apply(host, config), /already|conflict|multiple|more than once|several/i)
  for(const stop of cleanups.reverse()) stop()
  assert.deepEqual(names(replacement),[])
  cleanups.length=0
  const registry={archivedSessionIds:[]}
  host.get=name=>name==='workspaceRegistry'?registry:undefined
  host.remoteAccess={allows:()=>true}
  apply(host,{scope:'profile'})
  const third=make('unregistered',resolve('independent-project'))
  agents.set(third.id,third)
  assert.deepEqual(names(third),expected)
  assert.deepEqual(names(later),[])
  assert.deepEqual(names(first),[])
  assert.deepEqual(names(replacement),expected)
  registry.archivedSessionIds.push(third.id)
  assert.deepEqual(names(third),[])
  for(const stop of cleanups.reverse()) stop()
  assert.deepEqual(names(replacement),[])
})
