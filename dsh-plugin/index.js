/** Host half of the MK9 status light: owner-only RPC receiver + native HID helper supervisor. */
import { spawn } from 'node:child_process'
import { appendFileSync, existsSync, mkdirSync, renameSync, statSync, unlinkSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'

export const inject = ['connection', 'webServer']
const CHANNEL = '/mk9-light'
const DEFAULT_HELPER = fileURLToPath(new URL('./mk9_hid.exe', import.meta.url))
const MAX_RESTART_DELAY_MS = 30000
const LOG_MAX_BYTES = 2 * 1024 * 1024
const LOG_KEEP = 5
const CLIENT_LOG_MAX_CHARS = 16384

function defaultLogPath() {
  const base = process.env.LOCALAPPDATA
    || (process.platform === 'win32' ? join(homedir(), 'AppData', 'Local') : join(homedir() || tmpdir(), '.local', 'share'))
  return join(base || tmpdir(), 'mk9-status-light', 'plugin.log')
}

function rotateLogIfNeeded(logFile) {
  let size = 0
  try { size = statSync(logFile).size } catch { return }
  if (size < LOG_MAX_BYTES) return
  const archive = (index) => logFile + '.' + index
  try { unlinkSync(archive(LOG_KEEP - 1)) } catch {}
  for (let i = LOG_KEEP - 2; i >= 1; i--) {
    try { renameSync(archive(i), archive(i + 1)) } catch {}
  }
  try { renameSync(logFile, archive(1)) } catch {}
}

function appendAuditLog(logFile, level, event, fields = {}, source = 'host') {
  try {
    mkdirSync(dirname(logFile), { recursive: true })
    rotateLogIfNeeded(logFile)
    const now = new Date()
    const record = {
      ts: now.toISOString(),
      local: now.toLocaleString('sv-SE', { hour12: false }),
      level,
      source,
      event,
      pid: process.pid,
      ...fields,
    }
    appendFileSync(logFile, JSON.stringify(record) + '\n', 'utf8')
  } catch {
    // Diagnostic logging is best-effort and must never break the light or the plugin.
  }
}

function readConfig(raw) {
  const s = raw && typeof raw === 'object' ? raw : {}
  const poll = Number(s.pollMs)
  const rawLogPath = typeof s.logPath === 'string' ? s.logPath.trim() : ''
  const envLogPath = typeof process.env.MK9_PLUGIN_LOG === 'string' ? process.env.MK9_PLUGIN_LOG.trim() : ''
  return {
    resetOnUnload: s.resetOnUnload !== false,
    restartHelper: s.restartHelper !== false,
    pollMs: Number.isFinite(poll) ? Math.min(60000, Math.max(50, Math.round(poll))) : 1000,
    helperPath: typeof s.helperPath === 'string' && s.helperPath.trim() !== '' ? s.helperPath.trim() : DEFAULT_HELPER,
    mock: process.env.MK9_LIGHT_MOCK === '1',
    logPath: resolve(rawLogPath || envLogPath || defaultLogPath()),
  }
}

function log(ctx, level, text) {
  try {
    const logger = ctx.logger
    if (logger && typeof logger[level] === 'function') logger[level](text)
    else if (level !== 'debug' && typeof console[level] === 'function') console[level]('[mk9-status-light] ' + text)
  } catch {
    // Logging must never break the Host or the HID loop.
  }
}

export function apply(ctx, rawConfig) {
  const config = readConfig(rawConfig)
  let desired = 0, helperState = 'stopped', connected = false, lastSent = null, lastError = null
  let helper = null, spawnAttempt = null, restartTimer = null, restartDelay = 500
  let stopping = false, disposed = false, lastForwarded = 0
  let errorLogged = false, crashLogged = false, spawnFailureLogged = false

  const audit = (level, event, fields = {}, source = 'host') => appendAuditLog(config.logPath, level, event, fields, source)
  audit('info', 'host.start', {
    logFile: config.logPath,
    helperPath: config.helperPath,
    pollMs: config.pollMs,
    resetOnUnload: config.resetOnUnload,
    restartHelper: config.restartHelper,
    mock: config.mock,
    node: process.version,
    platform: process.platform,
  })
  log(ctx, 'info', 'MK9 status light: diagnostic log ' + config.logPath)

  const summary = () => ({ status: helperState, connected, lastSent, lastError })

  function sendLine(proc, message) {
    if (!proc || !proc.stdin || proc.stdin.destroyed || !proc.stdin.writable) return false
    try { proc.stdin.write(JSON.stringify(message) + '\n'); return true } catch { return false }
  }

  function forward() {
    if (stopping || disposed || !helper || !helper.ready || lastForwarded === desired) return
    const previous = lastForwarded
    if (sendLine(helper.proc, { type: 'state', state: desired })) {
      lastForwarded = desired
      audit('info', 'helper.forward', { state: desired, previous })
    } else {
      audit('warn', 'helper.forward_failed', { state: desired, previous })
    }
  }

  function handleHelperEvent(current, message) {
    if (helper !== current || !message || typeof message !== 'object') return
    const helperEvent = typeof message.event === 'string' && message.event !== '' ? message.event : 'unknown'
    const helperFields = { ...message }
    delete helperFields.event
    audit(helperEvent === 'error' ? 'warn' : 'info', 'helper.' + helperEvent, helperFields, 'helper')
    if (message.event === 'ready') {
      current.ready = true
      helperState = 'ready'; crashLogged = false; restartDelay = 500
      forward()
    } else if (message.event === 'device') {
      if (message.connected === true) {
        connected = true; errorLogged = false
        log(ctx, 'info', 'MK9 status light: keyboard connected')
      } else {
        const was = connected
        connected = false
        if (was) log(ctx, 'info', 'MK9 status light: keyboard disconnected; will resend on reconnect')
      }
    } else if (message.event === 'sent') {
      connected = true
      if (Number.isInteger(message.state)) lastSent = message.state
      lastError = null; errorLogged = false
    } else if (message.event === 'error') {
      lastError = typeof message.code === 'string' ? message.code : 'helper-error'
      // An absent keyboard is already reported by the device event; do not log it twice.
      if (lastError !== 'device-not-found' && !errorLogged) {
        errorLogged = true
        log(ctx, 'warn', 'MK9 status light: HID unavailable (' + lastError + '); will retry without crashing')
      }
    }
  }

  function adopt(proc) {
    if (stopping || disposed) {
      proc.on('error', () => {})
      try { proc.kill() } catch {}
      return
    }
    const current = { proc, ready: false, exited: false, stderr: '' }
    helper = current
    helperState = 'starting'; connected = false
    lastForwarded = desired
    const lines = createInterface({ input: proc.stdout, crlfDelay: Infinity })
    lines.on('line', (line) => {
      let message
      try { message = JSON.parse(line) } catch {
        if (line.trim() !== '') audit('warn', 'helper.raw', { line: line.slice(0, 1000) }, 'helper')
        return
      }
      handleHelperEvent(current, message)
    })
    proc.stderr.setEncoding('utf8')
    proc.stderr.on('data', (chunk) => {
      current.stderr = (current.stderr + chunk).slice(-1000)
      audit('warn', 'helper.stderr', { chunk: String(chunk).slice(0, 1000) }, 'helper')
    })
    proc.stdin.on('error', () => {})
    proc.on('error', (error) => { finishExit(current, null, null, error) })
    proc.on('exit', (code, signal) => {
      lines.close()
      finishExit(current, code, signal, null)
    })
  }

  function finishExit(current, code, signal, error) {
    if (current.exited) return
    current.exited = true
    if (helper === current) { helper = null; helperState = 'stopped'; connected = false }
    const requested = stopping || disposed
    audit(requested ? 'info' : 'warn', 'helper.exit', {
      code,
      signal,
      error: error ? String(error.message || error) : null,
      stderr: current.stderr.trim().slice(-1000),
      requested,
      restartHelper: config.restartHelper,
    })
    if (stopping || disposed) return
    const detail = error ? String(error.message || error)
      : (code === null ? 'signal ' + String(signal) : 'exit code ' + String(code))
        + (current.stderr.trim() === '' ? '' : '; stderr: ' + current.stderr.trim().slice(-300))
    if (!crashLogged) {
      crashLogged = true
      log(ctx, 'warn', 'MK9 status light: HID helper stopped unexpectedly (' + detail + '); restarting with backoff')
    }
    if (!config.restartHelper) { helperState = 'stopped'; return }
    scheduleRestart()
  }

  function scheduleRestart() {
    if (restartTimer !== null || stopping || disposed) return
    const delay = restartDelay
    restartDelay = Math.min(MAX_RESTART_DELAY_MS, restartDelay * 2)
    audit('warn', 'helper.restart_scheduled', { delay, nextDelay: restartDelay })
    restartTimer = setTimeout(() => { restartTimer = null; ensureHelper() }, delay)
  }

  function helperUnavailable(message) {
    helperState = 'unavailable'
    if (!spawnFailureLogged) {
      spawnFailureLogged = true
      log(ctx, 'warn', message)
      audit('warn', 'helper.unavailable', { message })
    }
  }

  function ensureHelper() {
    if (stopping || disposed || helper !== null || spawnAttempt !== null) return
    if (restartTimer !== null) { clearTimeout(restartTimer); restartTimer = null }
    if (process.platform !== 'win32') {
      helperUnavailable('MK9 status light: native HID helper is available on Windows only; the status light stays idle')
      return
    }
    if (!existsSync(config.helperPath)) {
      helperUnavailable('MK9 status light: native HID helper not found at ' + config.helperPath + '; the status light stays idle')
      return
    }
    spawnAttempt = (async () => {
      const args = ['--poll-ms', String(config.pollMs), '--initial-state', String(desired)]
      if (config.mock) args.push('--mock')
      const proc = spawn(config.helperPath, args, { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true, env: process.env })
      const outcome = await new Promise((resolve) => {
        let settled = false
        const onSpawn = () => { if (!settled) { settled = true; cleanup(); resolve({ ok: true }) } }
        const onError = (error) => { if (!settled) { settled = true; cleanup(); resolve({ ok: false, error }) } }
        const cleanup = () => { proc.removeListener('spawn', onSpawn); proc.removeListener('error', onError) }
        proc.once('spawn', onSpawn)
        proc.once('error', onError)
      })
      if (outcome.ok) {
        spawnFailureLogged = false
        audit('info', 'helper.spawn', {
          pid: proc.pid,
          helperPath: config.helperPath,
          pollMs: config.pollMs,
          initialDesired: desired,
          mock: config.mock,
        })
        adopt(proc)
        return
      }
      const detail = outcome.error && outcome.error.code ? String(outcome.error.code) : 'spawn failed'
      try { proc.removeAllListeners(); proc.on('error', () => {}) } catch {}
      audit('warn', 'helper.spawn_failed', { helperPath: config.helperPath, detail })
      helperUnavailable('MK9 status light: cannot start the native HID helper at ' + config.helperPath + ' (' + detail + '); the status light stays idle')
    })().finally(() => { spawnAttempt = null })
  }

  const fail = (code, message) => ({ ok: false, error: { code, message, details: {} } })

  async function handleRpc(method, payload, _signal, peer) {
    if (!peer || !peer.principal || peer.principal.kind !== 'owner') {
      audit('warn', 'rpc.forbidden', { method: String(method).slice(0, 80) })
      return fail('mk9-light/forbidden', 'MK9 status reports require owner access.')
    }
    if (method === 'get') {
      audit('debug', 'rpc.get', { state: desired, helperState, connected, lastSent, lastError })
      return { ok: true, value: { state: desired, helper: summary() } }
    }
    if (method === 'log') {
      const raw = payload && typeof payload === 'object' && !Array.isArray(payload) ? payload : null
      if (!raw || typeof raw.event !== 'string' || raw.event.length === 0 || raw.event.length > 80) {
        audit('warn', 'rpc.log_rejected', { reason: 'bad-envelope' })
        return fail('mk9-light/bad-request', 'log payload must be an object with a short event name.')
      }
      let encoded = ''
      try { encoded = JSON.stringify(raw) } catch {
        audit('warn', 'rpc.log_rejected', { reason: 'unserializable', event: raw.event.slice(0, 80) })
        return fail('mk9-light/bad-request', 'log payload is not serializable.')
      }
      if (typeof encoded !== 'string' || encoded.length > CLIENT_LOG_MAX_CHARS) {
        audit('warn', 'rpc.log_rejected', { reason: 'too-large', event: raw.event.slice(0, 80), size: typeof encoded === 'string' ? encoded.length : null })
        return fail('mk9-light/bad-request', 'log payload is too large.')
      }
      const { event: clientEvent, ...fields } = raw
      const level = clientEvent === 'report_failed' ? 'warn' : (clientEvent === 'heartbeat' ? 'debug' : 'info')
      audit(level, 'client.' + clientEvent, fields, 'client')
      return { ok: true, value: { logged: true } }
    }
    if (method !== 'report') {
      audit('warn', 'rpc.unknown', { method: String(method).slice(0, 80) })
      return fail('mk9-light/unknown-method', 'Unknown MK9 status method: ' + String(method))
    }
    const state = payload && typeof payload === 'object' ? payload.state : undefined
    if (!Number.isInteger(state) || state < 0 || state > 6) {
      audit('warn', 'rpc.report_rejected', { reason: 'bad-state', received: state === undefined ? null : String(state).slice(0, 40) })
      return fail('mk9-light/bad-request', 'state must be an integer from 0 to 6.')
    }
    const previous = desired
    desired = state
    if (helper !== null && helper.ready) forward()
    else ensureHelper()
    audit('info', 'rpc.report', {
      state,
      previous,
      desired,
      changed: previous !== state,
      helperState,
      helperReady: !!(helper && helper.ready),
      lastForwarded,
      lastSent,
      connected,
    })
    return { ok: true, value: { state: desired, previous, changed: previous !== state, helper: summary() } }
  }

  async function stop() {
    if (disposed) return
    disposed = true; stopping = true
    audit('info', 'host.stop', { desired, helperState, connected, lastSent, lastForwarded, resetOnUnload: config.resetOnUnload })
    if (restartTimer !== null) { clearTimeout(restartTimer); restartTimer = null }
    const current = helper
    helper = null; helperState = 'stopped'
    if (!current || current.exited) { connected = false; return }
    try {
      current.proc.stdin.write(JSON.stringify({ type: 'shutdown', state: config.resetOnUnload ? 0 : null }) + '\n')
      current.proc.stdin.end()
    } catch {}
    await new Promise((resolve) => {
      let settled = false
      const finish = () => { if (settled) return; settled = true; clearTimeout(timer); resolve() }
      const timer = setTimeout(() => { try { current.proc.kill() } catch {}; finish() }, 1800)
      if (current.exited) finish()
      else current.proc.once('exit', finish)
    })
    connected = false
  }

  // The channel belongs to this plugin's context, so unloading removes the route.
  ctx.connection.rpc.handle(CHANNEL, handleRpc)
  ctx.effect(() => { ensureHelper(); return stop }, 'mk9-light: HID helper process')
}
