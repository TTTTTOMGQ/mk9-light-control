// Rebuilds dsh-plugin/client.js from the compact client-core source + lifecycle template.
// Usage (from the repository root):
//   node tests/plugin/tests/build-client.mjs            rebuild dsh-plugin/client.js
//   node tests/plugin/tests/build-client.mjs --check    compare only, never writes
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '../../..')
const corePath = path.join(root, 'tests/plugin/status-core/client-core.js')
const templatePath = path.join(here, 'client.template.js')
const outPath = path.join(root, 'dsh-plugin/client.js')
const checkOnly = process.argv.includes('--check')

const source = fs.readFileSync(corePath, 'utf8')
const body = source.replace(/^export (?=(?:const|function|let|class)\b)/gm, '').trim()
if (/^\s*(?:import|export)\s/m.test(body)) throw new Error('client-core must be import/export-free after stripping exports')
const template = fs.readFileSync(templatePath, 'utf8')
const marker = '/*__CLIENT_CORE__*/'
if (!template.includes(marker)) throw new Error('template placeholder missing')
const output = template.replace(marker, body)
const label = path.relative(root, outPath).replaceAll('\\', '/')
if (checkOnly) {
  const current = fs.existsSync(outPath) ? fs.readFileSync(outPath, 'utf8') : null
  if (current === output) {
    process.stdout.write('ok: ' + label + ' matches the generated output (' + Buffer.byteLength(output) + ' bytes)\n')
    process.exit(0)
  }
  process.stderr.write('mismatch: ' + label + ' differs from the generated output (' + Buffer.byteLength(output) + ' bytes); rerun without --check to rebuild\n')
  process.exit(1)
}
fs.writeFileSync(outPath, output, 'utf8')
process.stdout.write('wrote ' + label + ' (' + Buffer.byteLength(output) + ' bytes, ' + output.split('\n').length + ' lines)\n')
