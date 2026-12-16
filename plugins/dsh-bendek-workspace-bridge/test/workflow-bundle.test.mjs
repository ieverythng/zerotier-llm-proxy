import assert from 'node:assert/strict'
import test from 'node:test'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { apply, inject } from '../index.js'

function fixture() {
  const tools = new Map(), skills = new Map(), disposers = []
  const ctx = {
    effect(factory) { const dispose = factory(); disposers.push(dispose); return dispose },
    tools: { include(source) { for (const tool of source.getAll()) tools.set(tool.name, tool); disposers.push(() => tools.clear()) } },
    skills: { register(skill) { assert.ok(!skills.has(skill.name)); skills.set(skill.name, skill); return () => skills.delete(skill.name) } },
  }
  return { ctx, tools, skills, dispose() { for (const stop of disposers.reverse()) stop?.() } }
}
const config = { workspacePath: resolve('synthetic-workspace'), hubRole: 'HUB', roles: { HUB: 'synthetic-hub', DEV: 'synthetic-dev' } }

test('bundle registers exactly four gated Tools and both discoverable skills, then releases them', () => {
  const host = fixture()
  assert.ok(inject.includes('skills'))
  apply(host.ctx, config)
  assert.deepEqual([...host.tools.keys()].sort(), ['session_list', 'session_preflight', 'session_send_message', 'session_wait_for_message'])
  assert.deepEqual([...host.skills.keys()], ['bendek-multi-session-workflow', 'bendek-dsh-workflow'])
  for (const skill of host.skills.values()) {
    assert.deepEqual(skill.invocation, { modelInvocable: true, userInvocable: true })
    assert.equal(skill.source, 'bundled')
    const file = readFileSync(skill.path, 'utf8')
    assert.equal(skill.content, file.split('---')[2].trim())
    assert.equal(skill.resourceBase.kind, 'directory')
    assert.ok(skill.content.includes('human') || skill.content.includes('owner'))
  }
  assert.ok(host.skills.get('bendek-dsh-workflow').content.includes('`subagent`'))
  host.dispose()
  assert.equal(host.tools.size, 0)
  assert.equal(host.skills.size, 0)
})

test('invalid binding fails closed without registering skills or tools', () => {
  const host = fixture()
  assert.throws(() => apply(host.ctx, {}))
  assert.equal(host.tools.size, 0)
  assert.equal(host.skills.size, 0)
})

test('manifest includes resources, no dependencies or install scripts, and a private package', () => {
  const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url)))
  assert.equal(pkg.private, true)
  assert.equal(pkg.dependencies, undefined)
  assert.deepEqual(Object.keys(pkg.scripts), ['test'])
  assert.ok(pkg.exports['./locale/*.json'])
  assert.ok(pkg.exports['./icon'])
  for (const path of ['index.js', 'skills', 'README.md', 'locale', 'icon.svg', 'UAH-LICENSE', 'LICENSE', 'cordis.patch.yml']) assert.ok(pkg.files.includes(path))
  for (const path of pkg.files) assert.ok(existsSync(new URL('../' + path, import.meta.url)), path)
  const locale = JSON.parse(readFileSync(new URL('../locale/en.json', import.meta.url)))
  assert.ok(locale.meta.title && locale.meta.description.includes('GRILL'))
})

test('portable default enables profile mode and ships no personal alias map', () => {
  const patch = readFileSync(new URL('../cordis.patch.yml', import.meta.url), 'utf8')
  assert.match(patch, /^        scope: profile\s*$/m)
  assert.doesNotMatch(patch, /rosters:|workspacePath:|roles:/)
})
