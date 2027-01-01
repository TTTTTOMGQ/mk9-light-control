import fs from 'node:fs'
export function makeStore(initial) {
  let value = initial
  const listeners = new Set()
  return {
    getSnapshot: () => value,
    subscribe: (listener) => { listeners.add(listener); return () => { listeners.delete(listener) } },
    set: (next) => { value = next; for (const listener of [...listeners]) listener() },
  }
}
export function loadClientPlugin(file) {
  const label = file instanceof URL ? file.href : String(file)
  const code = fs.readFileSync(file, 'utf8')
  let definition
  const window = { __ModuleLoader__: { load(moduleDefinition) { definition = moduleDefinition } } }
  new Function('window', code + '\n//# sourceURL=' + label.replaceAll('\\', '/'))(window)
  if (!definition || typeof definition.factory !== 'function') throw new Error('client module did not register a factory: ' + file)
  const plugin = definition.factory((name) => { throw new Error('unexpected require: ' + name) })
  return { definition, plugin }
}
export function createClientHarness(plugin, options = {}) {
  const connectionState = makeStore(options.connection ?? 'connected')
  const readingReady = makeStore(options.readingReady ?? true)
  const sessionsList = makeStore(options.list ?? { ids: [], byId: {}, phase: 'ready', projectionsBySession: {} })
  const workspacesList = makeStore({ archivedSessionIds: options.archived ?? [] })
  const statusStore = makeStore(new Map(options.statuses ?? []))
  const statusService = { getSnapshot: statusStore.getSnapshot, subscribe: statusStore.subscribe, readingReady }
  const calls = []
  const debugCalls = []
  let callImpl = options.callImpl ?? (async () => ({ ok: true, value: {} }))
  const connection = {
    state: connectionState,
    rpc: {
      call: (channel, method, payload, signal) => {
        const call = { channel, method, payload, signal }
        if (method === 'log') { debugCalls.push(call); return Promise.resolve({ ok: true, value: { logged: true } }) }
        calls.push(call)
        return callImpl(channel, method, payload, signal)
      },
    },
  }
  const services = {
    connection, sessions: { list: sessionsList }, workspaces: { list: workspacesList },
    'uiSession:sessionStatus': statusService, uiSession: { sessionStatus: statusService },
  }
  const cleanups = []
  const ctx = {
    get: (name) => services[name],
    effect: (fn, label) => { const cleanup = fn(); if (typeof cleanup === 'function') cleanups.push(cleanup); return cleanup },
  }
  plugin.apply(ctx)
  return {
    calls, debugCalls, connectionState, readingReady, sessionsList, workspacesList, statusStore,
    setCallImpl(fn) { callImpl = fn },
    async flush() { await new Promise((resolve) => setTimeout(resolve, 0)) },
    async settle(ms = 0) { await new Promise((resolve) => setTimeout(resolve, ms)) },
    dispose() { for (const cleanup of cleanups.splice(0)) cleanup() },
  }
}
export function session(status, extra = {}) {
  const { rowRunning = false, ...rest } = extra
  return { row: { running: rowRunning }, status, ...rest }
}
export function buildList(sessions) {
  const ids = []
  const byId = {}
  const statuses = new Map()
  const projectionsBySession = {}
  for (const [id, entry] of Object.entries(sessions)) {
    ids.push(id)
    byId[id] = {
      id, running: entry.rowRunning === true,
      ...(entry.origin !== undefined ? { origin: entry.origin } : {}),
      ...(entry.blank === true ? { blank: true } : {}),
    }
    if (entry.status !== undefined && entry.status !== null) statuses.set(id, entry.status)
    if (entry.projection !== undefined) projectionsBySession[id] = { values: entry.projection }
  }
  return { list: { ids, byId, phase: 'ready', projectionsBySession }, statuses }
}
export async function waitFor(check, { timeout = 5000, interval = 25, label = 'condition' } = {}) {
  const started = Date.now()
  let last
  while (Date.now() - started < timeout) {
    try { last = await check(); if (last) return last } catch (error) { last = error }
    await new Promise((resolve) => setTimeout(resolve, interval))
  }
  throw new Error('timed out waiting for ' + label + (last instanceof Error ? ': ' + last.message : ''))
}
export function readMockWrites(file) {
  if (!fs.existsSync(file)) return []
  const text = fs.readFileSync(file, 'utf8').trim()
  if (text === '') return []
  return text.split(/\r?\n/).map((line) => JSON.parse(line))
}
