// Shared mock-only process harness for the native MK9 HID helper tests.
import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
const here = path.dirname(fileURLToPath(import.meta.url))
const projectRoot = path.resolve(here, '..', '..', '..')
export const EXE = process.env.MK9_HID_EXE || path.join(projectRoot, 'dsh-plugin', 'mk9_hid.exe')
export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
export function baseEnv(extra = {}) {
  const env = { ...process.env }
  delete env.MK9_MOCK_WRITES; delete env.MK9_MOCK_MODE_LOG; delete env.MK9_MODE_RETRY_MS
  env.MK9_LIGHT_MOCK = '1'
  Object.assign(env, extra)
  return env
}
export function runCli(args, envExtra = {}) {
  return spawnSync(EXE, args, { env: baseEnv(envExtra), encoding: 'utf8', timeout: 30000, windowsHide: true })
}
export function readJsonl(file) {
  if (!fs.existsSync(file)) return []
  return fs.readFileSync(file, 'utf8').split('\n').filter((line) => line.length > 0).map((line) => JSON.parse(line))
}
export class Harness {
  constructor(args, envExtra = {}) {
    this.proc = spawn(EXE, args, { stdio: ['pipe', 'pipe', 'pipe'], env: baseEnv(envExtra), windowsHide: true })
    this.events = []; this.stderr = ''; this.exitCode = null; this._waiters = []
    let buffer = ''
    this.proc.stdout.setEncoding('utf8')
    this.proc.stdout.on('data', (chunk) => {
      buffer += chunk
      let index
      while ((index = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, index).replace(/\r$/, '')
        buffer = buffer.slice(index + 1)
        if (!line.trim()) continue
        let event
        try { event = JSON.parse(line) } catch { event = { event: '_unparsed', line } }
        this.events.push(event); this._wake()
      }
    })
    this.proc.stderr.setEncoding('utf8')
    this.proc.stderr.on('data', (chunk) => { this.stderr += chunk })
    this.proc.on('exit', (code) => { this.exitCode = code; this._wake() })
    this.proc.on('error', (error) => { this.spawnError = error; this._wake() })
  }
  _wake() { const waiters = this._waiters; this._waiters = []; for (const wake of waiters) wake() }
  async waitFor(predicate, { after = 0, timeout = 10000, label = 'event' } = {}) {
    const deadline = Date.now() + timeout
    while (true) {
      for (let i = after; i < this.events.length; i++) if (predicate(this.events[i])) return { index: i, event: this.events[i] }
      const remaining = deadline - Date.now()
      if (remaining <= 0) throw new Error('timed out waiting for ' + label + '; events=' + JSON.stringify(this.events) + ' stderr=' + this.stderr)
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, Math.min(remaining, 100))
        this._waiters.push(() => { clearTimeout(timer); resolve() })
      })
    }
  }
  waitEvent(name, match = {}, options = {}) {
    return this.waitFor((event) => event.event === name && Object.entries(match).every(([key, value]) => event[key] === value), { label: name + ' ' + JSON.stringify(match), ...options })
  }
  count(predicate) { return this.events.filter(predicate).length }
  sentStates() { return this.events.filter((e) => e.event === 'sent').map((e) => e.state) }
  errorCodes() { return this.events.filter((e) => e.event === 'error').map((e) => e.code) }
  send(message) { this.proc.stdin.write((typeof message === 'string' ? message : JSON.stringify(message)) + '\n') }
  closeStdin() { try { this.proc.stdin.end() } catch {} }
  async waitExit(timeout = 10000) {
    const deadline = Date.now() + timeout
    while (this.exitCode === null) {
      if (Date.now() > deadline) { this.kill(); throw new Error('process did not exit; events=' + JSON.stringify(this.events) + ' stderr=' + this.stderr) }
      await sleep(20)
    }
    await sleep(40)
    return this.exitCode
  }
  kill() { try { this.proc.kill() } catch {} }
  async dispose() {
    this.closeStdin()
    if (this.exitCode === null) { await sleep(150); if (this.exitCode === null) this.kill() }
  }
}
