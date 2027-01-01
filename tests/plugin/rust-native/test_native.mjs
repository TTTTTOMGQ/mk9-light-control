import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { EXE, Harness, readJsonl, runCli, sleep } from './harness.mjs'
const here = path.dirname(fileURLToPath(import.meta.url))
const outDir = path.join(here, 'out')
fs.rmSync(outDir, { recursive: true, force: true })
fs.mkdirSync(outDir, { recursive: true })
assert.ok(fs.existsSync(EXE), 'helper exe not found: ' + EXE)
const logPath = (name) => path.join(outDir, name)
const expectedHex = (state) => '0553' + state.toString(16).padStart(2, '0') + '000000'
let passed = 0
const failures = []
async function test(name, fn) {
  try { await fn(); passed += 1; console.log('ok - ' + name) }
  catch (error) { failures.push({ name, error }); console.error('FAIL - ' + name); console.error(error && error.stack ? error.stack : String(error)) }
}
const readWrites = (file) => readJsonl(file)
await test('one-shot dry-run states 0..6, exact mock JSONL and MK9_LIGHT_MOCK env', async () => {
  for (let state = 0; state <= 6; state++) {
    const proc = runCli(['--state', String(state), '--dry-run', '--json'])
    assert.equal(proc.status, 0, proc.stderr); assert.equal(proc.stderr, '')
    const lines = proc.stdout.split(/\r?\n/).filter((line) => line.length > 0)
    assert.equal(lines.length, 1)
    assert.deepEqual(JSON.parse(lines[0]), {
      ok: true, state, dry_run: true, device_found: null, path: null,
      report: expectedHex(state), sent_bytes: 0, error: null, error_code: null, mock: true,
    })
  }
  const log = logPath('nested/dir/writes.jsonl')
  const proc = runCli(['--state', '5', '--mock', '--json'], { MK9_MOCK_WRITES: log })
  assert.equal(proc.status, 0, proc.stderr)
  const result = JSON.parse(proc.stdout.trim())
  assert.equal(result.ok, true); assert.equal(result.mock, true); assert.equal(result.state, 5); assert.equal(result.report, '055305000000'); assert.equal(result.sent_bytes, 6); assert.equal(result.path, '\\\\?\\hid#vid_17ef&pid_61b6&mi_01&col03#mk9-mock'); assert.deepEqual(readWrites(log), [{ state: 5, report: '055305000000' }])
  const log2 = logPath('env-mock.jsonl')
  const envProc = runCli(['--state', '4', '--json'], { MK9_LIGHT_MOCK: 'true', MK9_MOCK_WRITES: log2 })
  assert.equal(envProc.status, 0, envProc.stderr)
  const envResult = JSON.parse(envProc.stdout.trim())
  assert.equal(envResult.ok, true); assert.equal(envResult.mock, true); assert.deepEqual(readWrites(log2), [{ state: 4, report: '055304000000' }])
})
await test('one-shot invalid input, failure exit codes, human output and argument validation', async () => {
  for (const bad of ['9', '-1', '7', '255']) {
    const proc = runCli(['--state', bad, '--dry-run', '--json'])
    assert.equal(proc.status, 2, bad + ': ' + proc.stderr)
    const result = JSON.parse(proc.stdout.trim())
    assert.equal(result.ok, false); assert.equal(result.error_code, 'invalid-state'); assert.equal(result.sent_bytes, 0); assert.equal(result.report, null); assert.equal(result.state, Number(bad))
  }
  const nonInt = runCli(['--state', 'abc', '--json'])
  assert.equal(nonInt.status, 2); assert.equal(nonInt.stdout.trim(), ''); assert.match(nonInt.stderr, /invalid int value/)
  const disconnected = runCli(['--state', '2', '--mock', '--mock-disconnected', '--json'], { MK9_MOCK_WRITES: logPath('disconnected.jsonl') })
  assert.equal(disconnected.status, 3, disconnected.stderr)
  const dResult = JSON.parse(disconnected.stdout.trim())
  assert.equal(dResult.ok, false); assert.equal(dResult.error_code, 'device-not-found'); assert.equal(dResult.device_found, false); assert.equal(dResult.sent_bytes, 0)
  const writeFail = runCli(['--state', '2', '--mock', '--mock-fail-writes', '--json'], { MK9_MOCK_WRITES: logPath('write-fail.jsonl') })
  assert.equal(writeFail.status, 4, writeFail.stderr)
  const wResult = JSON.parse(writeFail.stdout.trim())
  assert.equal(wResult.ok, false); assert.equal(wResult.error_code, 'write-failed'); assert.equal(wResult.device_found, true); assert.equal(wResult.sent_bytes, 0)
  const enumerateFail = runCli(['--state', '3', '--mock', '--mock-fail-lookup', '--json'])
  assert.equal(enumerateFail.status, 1, enumerateFail.stderr)
  const eResult = JSON.parse(enumerateFail.stdout.trim())
  assert.equal(eResult.ok, false); assert.equal(eResult.error_code, 'enumerate-failed'); assert.equal(eResult.device_found, null); assert.equal(eResult.sent_bytes, 0)
  const human = runCli(['--state', '1', '--dry-run'])
  assert.equal(human.status, 0); assert.match(human.stdout, /dry-run: would send state 1 report 055301000000 \(no HID access performed\)/); assert.equal(human.stderr, '')
  const badHuman = runCli(['--state', '12', '--dry-run'])
  assert.equal(badHuman.status, 2); assert.equal(badHuman.stdout.trim(), ''); assert.match(badHuman.stderr, /invalid-state/)
  const missing = runCli([])
  assert.equal(missing.status, 2); assert.equal(missing.stdout.trim(), ''); assert.match(missing.stderr, /--state/)
  const conflict = runCli(['--state', '3', '--poll-ms', '1000', '--mock'])
  assert.equal(conflict.status, 2); assert.match(conflict.stderr, /cannot be combined/)
  const badPoll = runCli(['--serve', '--poll-ms', '0', '--mock'])
  assert.equal(badPoll.status, 2); assert.match(badPoll.stderr, /--poll-ms/)
  const unknown = runCli(['--nope'])
  assert.equal(unknown.status, 2); assert.match(unknown.stderr, /unrecognized arguments/)
  const help = runCli(['--help'])
  assert.equal(help.status, 0); assert.match(help.stdout, /--poll-ms/); assert.match(help.stdout, /--initial-state/)
})
await test('daemon full flow: ready/device/sent/error, dedupe, failure latch, reconnect, shutdown 0', async () => {
  const log = logPath('daemon-full.jsonl')
  const h = new Harness(['--mock', '--poll-ms', '40', '--initial-state', '3'], { MK9_MOCK_WRITES: log })
  try {
    let cursor = 0
    let hit = await h.waitEvent('ready', {}, { after: cursor })
    assert.equal(hit.event.mock, true); assert.equal(hit.event.poll_ms, 40); assert.equal(hit.event.initial_state, 3); assert.equal(Number.isInteger(hit.event.pid), true)
    cursor = hit.index + 1
    hit = await h.waitEvent('device', { connected: true }, { after: cursor })
    assert.match(hit.event.path, /mi_01&col03#/i); assert.match(hit.event.path, /vid_17ef&pid_61b6/i)
    cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 3 }, { after: cursor })
    assert.equal(hit.event.report, '055303000000'); cursor = hit.index + 1
    await sleep(250)
    assert.deepEqual(h.events.filter((e) => e.event === 'sent').map((e) => e.state), [3]); assert.deepEqual(readWrites(log), [{ state: 3, report: '055303000000' }])
    const before = h.events.length
    h.send({ type: 'state', state: 3 })
    await sleep(250)
    assert.equal(h.events.length, before); assert.equal(readWrites(log).length, 1)
    h.send({ type: 'state', state: 5 })
    hit = await h.waitEvent('sent', { state: 5 }, { after: cursor })
    assert.equal(hit.event.report, '055305000000'); cursor = hit.index + 1
    assert.equal(readWrites(log).length, 2)
    h.send({ type: 'state', state: 9 })
    hit = await h.waitEvent('error', { code: 'invalid-state' }, { after: cursor }); assert.equal(hit.event.state, 9); cursor = hit.index + 1
    h.send('not json at all')
    hit = await h.waitEvent('error', { code: 'invalid-message' }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'nope' })
    hit = await h.waitEvent('error', { code: 'invalid-message' }, { after: cursor }); cursor = hit.index + 1
    for (const [payload, expected] of [[{ type: 'state', state: true }, true], [{ type: 'state', state: '3' }, '3'], [{ type: 'state' }, null]]) {
      h.send(payload)
      hit = await h.waitEvent('error', { code: 'invalid-state' }, { after: cursor })
      assert.equal(hit.event.state, expected); cursor = hit.index + 1
    }
    assert.equal(readWrites(log).length, 2)
    h.send({ type: 'simulate', failWrites: true })
    h.send({ type: 'state', state: 2 })
    hit = await h.waitEvent('error', { code: 'write-failed', state: 2 }, { after: cursor }); cursor = hit.index + 1
    await sleep(350)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'write-failed'), 1); assert.equal(readWrites(log).length, 2)
    h.send({ type: 'simulate', failWrites: false })
    hit = await h.waitEvent('sent', { state: 2 }, { after: cursor }); cursor = hit.index + 1
    assert.equal(readWrites(log).length, 3)
    h.send({ type: 'simulate', connected: false })
    hit = await h.waitEvent('device', { connected: false }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'state', state: 4 })
    hit = await h.waitEvent('error', { code: 'device-not-found', state: 4 }, { after: cursor }); cursor = hit.index + 1
    await sleep(350)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'device-not-found'), 1)
    h.send({ type: 'simulate', connected: true })
    hit = await h.waitEvent('device', { connected: true }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 4 }, { after: cursor })
    assert.equal(hit.event.report, '055304000000'); cursor = hit.index + 1
    assert.equal(readWrites(log).length, 4)
    h.send({ type: 'simulate', connected: false })
    hit = await h.waitEvent('device', { connected: false }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'simulate', connected: true })
    hit = await h.waitEvent('device', { connected: true }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 4 }, { after: cursor }); cursor = hit.index + 1
    assert.equal(readWrites(log).length, 5)
    h.send({ type: 'simulate', connected: 'yes' })
    hit = await h.waitEvent('error', { code: 'invalid-message' }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'simulate' })
    hit = await h.waitEvent('error', { code: 'invalid-message' }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'shutdown', state: 0 })
    hit = await h.waitEvent('sent', { state: 0 }, { after: cursor })
    assert.equal(hit.event.report, '055300000000'); cursor = hit.index + 1
    hit = await h.waitEvent('exit', {}, { after: cursor })
    assert.equal(hit.event.reason, 'shutdown'); assert.equal(await h.waitExit(), 0); assert.equal(h.stderr, ''); assert.equal(h.events.some((e) => e.event === '_unparsed'), false); assert.deepEqual(readWrites(log), [3, 5, 2, 4, 4, 0].map((state) => ({ state, report: expectedHex(state) })))
  } finally { await h.dispose() }
})
await test('daemon shutdown variants: null, forced 0, invalid state and missing device', async () => {
  let log = logPath('shutdown-null.jsonl')
  let h = new Harness(['--mock', '--poll-ms', '40', '--initial-state', '3'], { MK9_MOCK_WRITES: log })
  try {
    await h.waitEvent('sent', { state: 3 }); h.send({ type: 'shutdown', state: null })
    const exit = await h.waitEvent('exit'); assert.equal(exit.event.reason, 'shutdown'); assert.equal(await h.waitExit(), 0)
    assert.deepEqual(readWrites(log), [{ state: 3, report: '055303000000' }])
  } finally { await h.dispose() }
  log = logPath('shutdown-zero-twice.jsonl')
  h = new Harness(['--mock', '--poll-ms', '40', '--initial-state', '0'], { MK9_MOCK_WRITES: log })
  try {
    await h.waitEvent('sent', { state: 0 }); h.send({ type: 'shutdown', state: 0 })
    await h.waitEvent('exit'); assert.equal(await h.waitExit(), 0)
    assert.deepEqual(readWrites(log), [{ state: 0, report: '055300000000' }, { state: 0, report: '055300000000' }])
  } finally { await h.dispose() }
  log = logPath('shutdown-invalid.jsonl')
  h = new Harness(['--mock', '--poll-ms', '40', '--initial-state', '2'], { MK9_MOCK_WRITES: log })
  try {
    await h.waitEvent('sent', { state: 2 }); h.send({ type: 'shutdown', state: 3 })
    const hit = await h.waitEvent('error', { code: 'invalid-state' }); assert.equal(hit.event.state, 3)
    const exit = await h.waitEvent('exit'); assert.equal(exit.event.reason, 'shutdown'); assert.equal(await h.waitExit(), 0)
    assert.deepEqual(readWrites(log), [{ state: 2, report: '055302000000' }])
  } finally { await h.dispose() }
  log = logPath('shutdown-missing.jsonl')
  h = new Harness(['--mock', '--poll-ms', '40', '--initial-state', '2', '--mock-disconnected'], { MK9_MOCK_WRITES: log })
  try {
    await h.waitEvent('error', { code: 'device-not-found', state: 2 })
    h.send({ type: 'shutdown', state: 0 })
    const hit = await h.waitEvent('error', { code: 'device-not-found', state: 0 })
    assert.match(hit.event.message, /shutdown state 0 not written/)
    const exit = await h.waitEvent('exit'); assert.equal(exit.event.reason, 'shutdown'); assert.equal(await h.waitExit(), 0)
    assert.deepEqual(readWrites(log), [])
  } finally { await h.dispose() }
})
await test('daemon stdin EOF and invalid --initial-state', async () => {
  let log = logPath('stdin-eof.jsonl')
  let h = new Harness(['--mock', '--poll-ms', '40', '--initial-state', '2'], { MK9_MOCK_WRITES: log })
  try {
    await h.waitEvent('sent', { state: 2 }); h.closeStdin()
    const exit = await h.waitEvent('exit'); assert.equal(exit.event.reason, 'stdin-eof'); assert.equal(await h.waitExit(), 0)
    assert.deepEqual(readWrites(log), [{ state: 2, report: '055302000000' }])
  } finally { await h.dispose() }
  log = logPath('invalid-initial.jsonl')
  h = new Harness(['--mock', '--initial-state', '9'], { MK9_MOCK_WRITES: log })
  try {
    const error = await h.waitEvent('error'); assert.equal(error.event.code, 'invalid-state'); assert.equal(error.event.state, 9)
    const exit = await h.waitEvent('exit'); assert.equal(exit.event.reason, 'invalid-arguments'); assert.equal(await h.waitExit(), 2)
    assert.equal(fs.existsSync(log), false)
  } finally { await h.dispose() }
})
await test('daemon device/enumerate/write failures are latched and recover', async () => {
  let log = logPath('start-missing.jsonl')
  let h = new Harness(['--mock', '--poll-ms', '40', '--initial-state', '3', '--mock-disconnected'], { MK9_MOCK_WRITES: log })
  try {
    let cursor = 0
    let hit = await h.waitEvent('device', { connected: false }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('error', { code: 'device-not-found', state: 3 }, { after: cursor }); cursor = hit.index + 1
    await sleep(300)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'device-not-found'), 1)
    h.send({ type: 'state', state: 3 }); await sleep(200)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'device-not-found'), 1)
    h.send({ type: 'state', state: 4 })
    hit = await h.waitEvent('error', { code: 'device-not-found', state: 4 }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'state', state: 4 }); await sleep(200)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'device-not-found'), 2)
    h.send({ type: 'simulate', connected: true })
    hit = await h.waitEvent('device', { connected: true }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 4 }, { after: cursor }); cursor = hit.index + 1
    await sleep(200)
    assert.deepEqual(readWrites(log), [{ state: 4, report: '055304000000' }])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
  log = logPath('enum-fail.jsonl')
  h = new Harness(['--mock', '--mock-fail-lookup', '--poll-ms', '40', '--initial-state', '3'], { MK9_MOCK_WRITES: log })
  try {
    let cursor = 0
    let hit = await h.waitEvent('device', { connected: false }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('error', { code: 'enumerate-failed', state: 3 }, { after: cursor })
    assert.match(hit.event.message, /simulated enumeration failure/); cursor = hit.index + 1
    await sleep(350)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'enumerate-failed'), 1); assert.equal(readWrites(log).length, 0)
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
  log = logPath('start-write-fail.jsonl')
  h = new Harness(['--mock', '--mock-fail-writes', '--poll-ms', '40', '--initial-state', '3'], { MK9_MOCK_WRITES: log })
  try {
    let cursor = 0
    let hit = await h.waitEvent('device', { connected: true }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('error', { code: 'write-failed', state: 3 }, { after: cursor })
    assert.match(hit.event.message, /simulated write failure/); cursor = hit.index + 1
    await sleep(350)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'write-failed'), 1); assert.equal(readWrites(log).length, 0)
    h.send({ type: 'simulate', failWrites: false })
    hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    assert.equal(hit.event.report, '055303000000'); assert.deepEqual(readWrites(log), [{ state: 3, report: '055303000000' }])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
  const blocker = logPath('blocker-file')
  fs.writeFileSync(blocker, 'not a directory')
  h = new Harness(['--mock', '--poll-ms', '40', '--initial-state', '3'], { MK9_MOCK_WRITES: path.join(blocker, 'writes.jsonl') })
  try {
    let cursor = 0
    let hit = await h.waitEvent('device', { connected: true }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('error', { code: 'write-failed', state: 3 }, { after: cursor })
    assert.match(hit.event.message, /mock write log failed/); cursor = hit.index + 1
    await sleep(250)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'write-failed'), 1)
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
})
console.log('\n' + passed + ' passed, ' + failures.length + ' failed')
if (failures.length > 0) {
  for (const failure of failures) console.error('FAILED: ' + failure.name + '\n' + (failure.error && failure.error.stack ? failure.error.stack : failure.error))
  process.exit(1)
}
