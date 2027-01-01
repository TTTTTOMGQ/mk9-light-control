import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { apply as applyHost } from '../../../dsh-plugin/index.js'
import { readMockWrites, waitFor, buildList, createClientHarness, loadClientPlugin } from './harness.mjs'
const here = path.dirname(fileURLToPath(import.meta.url))
const outDir = path.join(here, 'out')
fs.mkdirSync(outDir, { recursive: true })
const OWNER = { principal: { kind: 'owner' } }
const GUEST = { principal: { kind: 'guest' } }
let hostLogSeq = 0
let passed = 0
async function test(name, fn) {
  try { await fn(); passed += 1; console.log('ok - ' + name) }
  catch (error) { console.error('FAIL - ' + name); throw error }
}
function makeHost(config, writesFile) {
  process.env.MK9_LIGHT_MOCK = '1'
  process.env.MK9_MOCK_WRITES = writesFile
  let handler
  const logs = []
  const cleanups = []
  const logFile = path.join(outDir, 'host-log-' + process.pid + '-' + (++hostLogSeq) + '.ndjson')
  try { fs.unlinkSync(logFile) } catch {}
  const ctx = {
    logger: {
      info: (message) => logs.push({ level: 'info', message }),
      warn: (message) => logs.push({ level: 'warn', message }),
      error: (message) => logs.push({ level: 'error', message }),
      debug: (message) => logs.push({ level: 'debug', message }),
    },
    connection: { rpc: { handle: (channel, fn) => { assert.equal(channel, '/mk9-light'); handler = fn; return async () => {} } } },
    effect: (fn) => { const cleanup = fn(); if (typeof cleanup === 'function') cleanups.push(cleanup); return cleanup },
  }
  applyHost(ctx, { ...config, logPath: logFile })
  return {
    logs, logFile,
    call: (method, payload, peer = OWNER) => { assert.ok(handler, 'RPC handler registered'); return handler(method, payload, new AbortController().signal, peer) },
    async dispose() { for (const cleanup of cleanups.splice(0).reverse()) await cleanup() },
  }
}
function freshWrites(name) {
  const file = path.join(outDir, name + '-' + process.pid + '.jsonl')
  try { fs.unlinkSync(file) } catch {}
  return file
}
await test('Host reports state once, rejects invalid calls, restores idle on unload and honors resetOnUnload=false', async () => {
  const writesFile = freshWrites('host-main')
  const host = makeHost({ pollMs: 50, resetOnUnload: true }, writesFile)
  try {
    await waitFor(() => readMockWrites(writesFile).length >= 1, { label: 'startup idle write' })
    let writes = readMockWrites(writesFile)
    assert.equal(writes[0].state, 0); assert.equal(writes[0].report, '055300000000')
    const first = await host.call('report', { state: 2 })
    assert.equal(first.ok, true); assert.equal(first.value.state, 2); assert.equal(first.value.previous, 0); assert.equal(first.value.changed, true)
    await waitFor(() => readMockWrites(writesFile).length >= 2, { label: 'state 2 write' })
    writes = readMockWrites(writesFile)
    assert.equal(writes[1].state, 2); assert.equal(writes[1].report, '055302000000')
    const duplicate = await host.call('report', { state: 2 })
    assert.equal(duplicate.ok, true); assert.equal(duplicate.value.changed, false)
    await new Promise((resolve) => setTimeout(resolve, 200))
    assert.equal(readMockWrites(writesFile).length, 2, 'duplicate report suppressed')
    const question = await host.call('report', { state: 4 })
    assert.equal(question.ok, true)
    await waitFor(() => readMockWrites(writesFile).length >= 3, { label: 'state 4 write' })
    assert.equal(readMockWrites(writesFile)[2].report, '055304000000')
    await host.call('report', { state: 4 })
    await new Promise((resolve) => setTimeout(resolve, 150))
    assert.equal(readMockWrites(writesFile).length, 3, 'duplicate question suppressed')
    for (const payload of [{ state: 7 }, { state: -1 }, { state: '2' }, { state: 2.5 }, {}, null]) {
      const bad = await host.call('report', payload)
      assert.equal(bad.ok, false, JSON.stringify(payload)); assert.equal(bad.error.code, 'mk9-light/bad-request')
    }
    const guest = await host.call('report', { state: 1 }, GUEST); assert.equal(guest.ok, false); assert.equal(guest.error.code, 'mk9-light/forbidden')
    const unknown = await host.call('nope', {}); assert.equal(unknown.ok, false); assert.equal(unknown.error.code, 'mk9-light/unknown-method')
    await new Promise((resolve) => setTimeout(resolve, 150))
    assert.equal(readMockWrites(writesFile).length, 3, 'rejected calls never reach HID')
    const info = await host.call('get', null)
    assert.equal(info.ok, true); assert.equal(info.value.state, 4); assert.equal(info.value.helper.connected, true); assert.equal(info.value.helper.lastSent, 4)
    await host.dispose()
    await waitFor(() => readMockWrites(writesFile).length >= 4, { label: 'idle restore on unload' })
    writes = readMockWrites(writesFile)
    assert.equal(writes[writes.length - 1].state, 0); assert.equal(writes[writes.length - 1].report, '055300000000'); assert.equal(host.logs.filter((entry) => entry.level === 'warn').length, 0, 'clean run has no warnings'); assert.ok(host.logs.some((entry) => entry.level === 'info' && entry.message.includes('keyboard connected')))
  } finally { await host.dispose() }
  const noResetFile = freshWrites('host-no-reset')
  const noReset = makeHost({ pollMs: 50, resetOnUnload: false }, noResetFile)
  try {
    await waitFor(() => readMockWrites(noResetFile).length >= 1, { label: 'startup idle write' })
    const result = await noReset.call('report', { state: 3 })
    assert.equal(result.ok, true)
    await waitFor(() => readMockWrites(noResetFile).length >= 2, { label: 'state 3 write' })
    await noReset.dispose()
    await new Promise((resolve) => setTimeout(resolve, 250))
    const writes = readMockWrites(noResetFile)
    assert.equal(writes.length, 2); assert.equal(writes[writes.length - 1].state, 3)
  } finally { await noReset.dispose() }
})
await test('missing native helper warns once and keeps RPC alive', async () => {
  const writesFile = freshWrites('host-no-native-helper')
  const missingHelper = path.join(outDir, 'missing-mk9_hid-' + process.pid + '.exe')
  const host = makeHost({ helperPath: missingHelper, pollMs: 50, resetOnUnload: true }, writesFile)
  try {
    await waitFor(() => host.logs.some((entry) => entry.level === 'warn' && entry.message.includes('native HID helper not found')), { label: 'native helper warning' })
    const first = await host.call('report', { state: 5 })
    assert.equal(first.ok, true); assert.equal(first.value.state, 5); assert.equal(first.value.helper.status, 'unavailable')
    await host.call('report', { state: 6 })
    await new Promise((resolve) => setTimeout(resolve, 250))
    const warnings = host.logs.filter((entry) => entry.level === 'warn' && entry.message.includes('native HID helper not found'))
    assert.equal(warnings.length, 1, 'missing native helper warning is not repeated'); assert.equal(readMockWrites(writesFile).length, 0)
  } finally { await host.dispose() }
})
await test('default launch uses mk9_hid.exe directly and starts no Python process', async () => {
  if (process.platform !== 'win32') { console.log('  (skipped: Windows-only process check)'); return }
  const writesFile = freshWrites('host-native-process')
  const host = makeHost({ pollMs: 50, resetOnUnload: true }, writesFile)
  try {
    await waitFor(() => readMockWrites(writesFile).length >= 1, { label: 'native helper startup write' })
    const script = "Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq " + process.pid + " } | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    const raw = execFileSync('powershell.exe', ['-NoProfile', '-Command', script], { encoding: 'utf8' }).trim()
    const parsed = raw === '' ? [] : JSON.parse(raw)
    const children = Array.isArray(parsed) ? parsed : [parsed]
    const helpers = children.filter(proc => String(proc.Name).toLowerCase() === 'mk9_hid.exe')
    const pythons = children.filter(proc => /^(python|python3|py)(\.exe)?$/i.test(String(proc.Name)))
    assert.equal(helpers.length, 1, 'exactly one mk9_hid.exe child expected: ' + raw); assert.equal(pythons.length, 0, 'no Python process may be started: ' + raw)
    const command = String(helpers[0].CommandLine)
    assert.ok(command.includes('--poll-ms 50'), 'helper receives configured pollMs: ' + command); assert.ok(command.includes('--initial-state 0'), 'helper receives initial state: ' + command)
  } finally { await host.dispose() }
})
await test('structured audit log events and rotation above the size cap', async () => {
  const writesFile = freshWrites('host-audit')
  const host = makeHost({ pollMs: 50, resetOnUnload: true }, writesFile)
  const readLog = () => {
    try { return fs.readFileSync(host.logFile, 'utf8').trim().split('\n').filter(Boolean).map((line) => JSON.parse(line)) } catch { return [] }
  }
  try {
    await waitFor(() => readMockWrites(writesFile).length >= 1, { label: 'audit startup write' })
    const heartbeat = await host.call('log', { event: 'heartbeat', clientId: 'test-client', state: 2, active: [{ id: 's-test', state: 2 }], readiness: { connection: 'connected', sessionsPhase: 'ready', readingReady: true } })
    assert.equal(heartbeat.ok, true)
    const guest = await host.call('log', { event: 'heartbeat' }, GUEST); assert.equal(guest.ok, false); assert.equal(guest.error.code, 'mk9-light/forbidden')
    const bad = await host.call('log', null); assert.equal(bad.ok, false); assert.equal(bad.error.code, 'mk9-light/bad-request')
    const report = await host.call('report', { state: 2 }); assert.equal(report.ok, true)
    await waitFor(() => readMockWrites(writesFile).length >= 2, { label: 'audit report write' })
    await waitFor(() => readLog().some((entry) => entry.event === 'helper.sent' && entry.state === 2), { label: 'audit helper sent 2' })
    await host.dispose()
    await waitFor(() => readLog().some((entry) => entry.event === 'host.stop'), { label: 'audit host stop' })
    await waitFor(() => readLog().some((entry) => entry.event === 'helper.sent' && entry.state === 0), { label: 'audit helper sent 0' })
    const lines = readLog()
    const events = lines.map((entry) => entry.event)
    for (const expected of ['host.start', 'client.heartbeat', 'rpc.report', 'helper.spawn', 'helper.forward', 'helper.sent', 'rpc.log_rejected', 'rpc.forbidden', 'host.stop', 'helper.exit']) {
      assert.ok(events.includes(expected), 'audit log missing ' + expected)
    }
    assert.equal(lines.find((entry) => entry.event === 'host.start').logFile, host.logFile)
    const hb = lines.find((entry) => entry.event === 'client.heartbeat')
    assert.equal(hb.source, 'client'); assert.equal(hb.clientId, 'test-client'); assert.equal(hb.state, 2); assert.equal(hb.active[0].id, 's-test')
    const received = lines.find((entry) => entry.event === 'rpc.report' && entry.state === 2)
    assert.equal(received.changed, true); assert.ok(lines.some((entry) => entry.source === 'helper' && entry.event === 'helper.sent' && entry.state === 2))
  } finally { await host.dispose() }
  const rotateFile = freshWrites('host-audit-rotate')
  const rot = makeHost({ pollMs: 50, resetOnUnload: true }, rotateFile)
  try {
    await waitFor(() => fs.existsSync(rot.logFile), { label: 'audit log exists' })
    fs.appendFileSync(rot.logFile, 'x'.repeat(2 * 1024 * 1024 + 16))
    const logged = await rot.call('log', { event: 'heartbeat', clientId: 'rotation-test', state: 0 })
    assert.equal(logged.ok, true); assert.ok(fs.existsSync(rot.logFile + '.1'), 'old log should be rotated to .1')
    const current = fs.readFileSync(rot.logFile, 'utf8').trim().split('\n').map((line) => JSON.parse(line))
    assert.ok(current.some((entry) => entry.event === 'client.heartbeat' && entry.clientId === 'rotation-test'))
  } finally { await rot.dispose() }
})
await test('session state -> Client aggregation -> RPC -> Host -> native helper mock HID, end to end', async () => {
  const { plugin } = loadClientPlugin(new URL('../../../dsh-plugin/client.js', import.meta.url))
  const writesFile = freshWrites('chain')
  const host = makeHost({ pollMs: 40, resetOnUnload: true }, writesFile)
  const initial = buildList({ idle: { rowRunning: false, status: {} } })
  const client = createClientHarness(plugin, { list: initial.list, statuses: [...initial.statuses], archived: [], callImpl: (_channel, method, payload) => host.call(method, payload, OWNER) })
  const states = () => readMockWrites(writesFile).map((write) => write.state)
  const reports = () => client.calls.map((call) => call.payload.state)
  const addSessions = async (entries) => {
    const statuses = new Map(client.statusStore.getSnapshot())
    const list = client.sessionsList.getSnapshot()
    let ids = [...list.ids]
    let byId = { ...list.byId }
    for (const [id, status, running] of entries) {
      statuses.set(id, status)
      ids = [...ids, id]
      byId = { ...byId, [id]: { id, running } }
    }
    client.statusStore.set(statuses)
    client.sessionsList.set({ ...list, ids, byId })
    await client.flush()
  }
  const setStatus = async (id, status) => {
    const statuses = new Map(client.statusStore.getSnapshot())
    statuses.set(id, status)
    client.statusStore.set(statuses)
    await client.flush()
  }
  try {
    await waitFor(() => states().length >= 1, { label: 'chain idle write' })
    assert.deepEqual(states(), [0]); assert.deepEqual(reports(), [0]); assert.equal(readMockWrites(writesFile)[0].report, '055300000000')
    await addSessions([['running', { running: true }, true]])
    await waitFor(() => states().length >= 2, { label: 'chain running write' })
    assert.deepEqual(states(), [0, 1]); assert.deepEqual(reports(), [0, 1])
    await addSessions([['question', { pendingInteraction: { kind: 'question' } }, false], ['approval', { pendingInteraction: { kind: 'approval' } }, false]])
    await waitFor(() => states().length >= 3, { label: 'chain question write' })
    await new Promise((resolve) => setTimeout(resolve, 150))
    assert.deepEqual(states(), [0, 1, 4]); assert.deepEqual(reports(), [0, 1, 4])
    await setStatus('question', { pendingInteraction: undefined })
    await waitFor(() => states().length >= 4, { label: 'chain approval write' })
    assert.deepEqual(states(), [0, 1, 4, 2])
    await setStatus('approval', { pendingInteraction: { kind: 'plan-review' } })
    await waitFor(() => states().length >= 5, { label: 'chain plan-review write' })
    assert.deepEqual(states(), [0, 1, 4, 2, 3])
    await addSessions([['failed', { completionUnread: true, completionFailed: true }, false]])
    await new Promise((resolve) => setTimeout(resolve, 150))
    assert.deepEqual(states(), [0, 1, 4, 2, 3], 'error hides below plan review')
    await setStatus('approval', { pendingInteraction: undefined })
    await waitFor(() => states().length >= 6, { label: 'chain error write' })
    assert.deepEqual(states(), [0, 1, 4, 2, 3, 6]); assert.equal(readMockWrites(writesFile)[5].report, '055306000000')
    client.workspacesList.set({ archivedSessionIds: ['failed'] })
    await waitFor(() => states().length >= 7, { label: 'chain archived write' })
    assert.deepEqual(states(), [0, 1, 4, 2, 3, 6, 1])
    await setStatus('running', { running: false })
    await waitFor(() => states().length >= 8, { label: 'chain idle write' })
    assert.deepEqual(states(), [0, 1, 4, 2, 3, 6, 1, 0])
    client.dispose()
    await host.dispose()
    await waitFor(() => states().length >= 9, { label: 'chain shutdown idle write' })
    assert.equal(states()[states().length - 1], 0); assert.equal(readMockWrites(writesFile)[states().length - 1].report, '055300000000'); assert.equal(host.logs.filter((entry) => entry.level === 'warn').length, 0, JSON.stringify(host.logs))
  } finally { client.dispose(); await host.dispose() }
})
console.log('passed ' + passed + ' tests')
