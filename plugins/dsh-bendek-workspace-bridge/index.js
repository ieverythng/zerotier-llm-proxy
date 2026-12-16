import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname } from 'node:path'
import { apply as applyTransport, inject as transportInject } from './lib/index.js'

export const name = 'dsh-session-coordination-workflow'
export const inject = Object.freeze([...transportInject, 'skills'])

const skillNames = ['bendek-multi-session-workflow', 'bendek-dsh-workflow']

export function apply(ctx, config) {
  // Parse the two fixed packaged resources before registering any effects.
  const skills = skillNames.map(name => {
    const path = fileURLToPath(new URL(`./skills/${name}/SKILL.md`, import.meta.url))
    const text = readFileSync(path, 'utf8').replaceAll('\r\n', '\n')
    const match = /^---\nname: ([^\n]+)\ndescription: ([^\n]+)\n---\n([\s\S]*)$/.exec(text)
    if (!match || match[1] !== name) throw new Error(`Invalid packaged skill: ${name}`)
    return {
      name, description: match[2], content: match[3].trim(), path,
      source: 'bundled',
      resourceBase: { kind: 'directory', path: dirname(path) },
      invocation: { modelInvocable: true, userInvocable: true },
    }
  })
  applyTransport(ctx, config)
  for (const skill of skills) ctx.effect(() => ctx.skills.register(skill))
}
