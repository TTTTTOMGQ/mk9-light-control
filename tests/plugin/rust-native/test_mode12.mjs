import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Harness, readJsonl, runCli, sleep } from './harness.mjs'
const here = path.dirname(fileURLToPath(import.meta.url))
const outDir = path.join(here, 'out-mode12')
fs.rmSync(outDir, { recursive: true, force: true })
fs.mkdirSync(outDir, { recursive: true })
const logPath = (name) => path.join(outDir, name)
const STATE3 = '055303000000'
function modeBytes(mode) {
  const buf = Buffer.alloc(42)
  buf[0] = 0x0a; buf[1] = mode; buf[2] = 0x01; buf[3] = 0x03; buf[4] = 0x04
  for (let i = 5; i < 42; i++) buf[i] = i
  return buf
}
const modeHex = (mode) => modeBytes(mode).toString('hex')
let passed = 0
const failures = []
async function test(name, fn) {
  try { await fn(); passed += 1; console.log('ok - ' + name) }
  catch (error) { failures.push({ name, error }); console.error('FAIL - ' + name); console.error(error && error.stack ? error.stack : String(error)) }
}
async function makeHarness(args, stateLog, modeLog, extra = {}) {
  return new Harness(['--mock', ...args], { MK9_MOCK_WRITES: stateLog, MK9_MOCK_MODE_LOG: modeLog, ...extra })
}
await test('default mock mode 12 never writes 0x0A; mode already 12 only reads', async () => {
  let stateLog = logPath('default-state.jsonl'); let modeLog = logPath('default-mode.jsonl')
  let h = await makeHarness(['--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog)
  try {
    await h.waitEvent('sent', { state: 3 }); h.send({ type: 'state', state: 3 }); await sleep(300)
    assert.deepEqual(h.sentStates(), [3]); assert.deepEqual(readJsonl(stateLog), [{ state: 3, report: STATE3 }]); assert.equal(fs.existsSync(modeLog), false, 'mode 12 must not trigger any 0x0A write'); assert.deepEqual(h.errorCodes(), [])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit'); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
  stateLog = logPath('already12-state.jsonl'); modeLog = logPath('already12-mode.jsonl')
  h = await makeHarness(['--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog)
  try {
    await h.waitEvent('sent', { state: 3 })
    h.send({ type: 'state', state: 5 }); await h.waitEvent('sent', { state: 5 })
    h.send({ type: 'state', state: 2 }); await h.waitEvent('sent', { state: 2 })
    await sleep(200)
    assert.deepEqual(h.sentStates(), [3, 5, 2]); assert.equal(fs.existsSync(modeLog), false); assert.deepEqual(readJsonl(stateLog), [{ state: 3, report: STATE3 }, { state: 5, report: '055305000000' }, { state: 2, report: '055302000000' }])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit'); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
})
await test('mock mode 1 switches to 12 (only byte 1 changes) before the first 0x53 write', async () => {
  const stateLog = logPath('mode1-state.jsonl'); const modeLog = logPath('mode1-mode.jsonl')
  const h = await makeHarness(['--mock-mode', '1', '--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog)
  try {
    await h.waitEvent('sent', { state: 3 })
    const writes = readJsonl(modeLog)
    assert.equal(writes.length, 1); assert.equal(writes[0].mode, 12); assert.equal(writes[0].report.length, 84); assert.equal(writes[0].report, modeHex(12))
    const planned = Buffer.from(writes[0].report, 'hex'); const original = modeBytes(1)
    for (let i = 0; i < 42; i++) {
      if (i === 1) assert.equal(planned[i], 12); else assert.equal(planned[i], original[i], 'byte ' + i + ' must be preserved')
    }
    assert.deepEqual(readJsonl(stateLog), [{ state: 3, report: STATE3 }]); assert.deepEqual(h.errorCodes(), [])
    await sleep(250); assert.equal(readJsonl(modeLog).length, 1, 'no repeated 0x0A writes when nothing is sent')
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit'); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
})
await test('no polling: idle mode changes wait until the next actual 0x53 send', async () => {
  const stateLog = logPath('no-poll-state.jsonl'); const modeLog = logPath('no-poll-mode.jsonl')
  const h = await makeHarness(['--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog)
  try {
    let cursor = 0
    let hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'simulate', mode: 1 }); await sleep(320)
    assert.equal(fs.existsSync(modeLog), false, 'idle polls must not read/switch 0x0A'); assert.deepEqual(h.sentStates(), [3]); assert.deepEqual(h.errorCodes(), [])
    h.send({ type: 'state', state: 3 }); await sleep(200)
    assert.equal(fs.existsSync(modeLog), false); assert.deepEqual(h.sentStates(), [3])
    h.send({ type: 'state', state: 5 })
    hit = await h.waitEvent('sent', { state: 5 }, { after: cursor }); cursor = hit.index + 1
    assert.equal(readJsonl(modeLog).length, 1); assert.equal(readJsonl(modeLog)[0].report, modeHex(12))
    await sleep(250); assert.equal(readJsonl(modeLog).length, 1)
    h.send({ type: 'simulate', mode: 4 }); await sleep(250)
    assert.equal(readJsonl(modeLog).length, 1)
    h.send({ type: 'state', state: 5 }); await sleep(200)
    assert.equal(readJsonl(modeLog).length, 1); assert.deepEqual(h.sentStates(), [3, 5])
    h.send({ type: 'state', state: 6 })
    hit = await h.waitEvent('sent', { state: 6 }, { after: cursor }); cursor = hit.index + 1
    const writes = readJsonl(modeLog)
    assert.equal(writes.length, 2); assert.deepEqual(writes.map((w) => w.report), [modeHex(12), modeHex(12)]); assert.deepEqual(h.sentStates(), [3, 5, 6]); assert.deepEqual(readJsonl(stateLog).map((r) => r.state), [3, 5, 6])
    h.send({ type: 'simulate', mode: '1' })
    hit = await h.waitEvent('error', { code: 'invalid-message' }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
})
await test('reconnect resend ensures mode 12 before resending the current state', async () => {
  const stateLog = logPath('reconnect-state.jsonl'); const modeLog = logPath('reconnect-mode.jsonl')
  const h = await makeHarness(['--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog)
  try {
    let cursor = 0
    let hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'simulate', connected: false, mode: 1 })
    hit = await h.waitEvent('device', { connected: false }, { after: cursor }); cursor = hit.index + 1
    await sleep(200); assert.equal(fs.existsSync(modeLog), false, 'disconnected polls must not touch 0x0A'); assert.deepEqual(h.errorCodes(), [])
    h.send({ type: 'simulate', connected: true })
    hit = await h.waitEvent('device', { connected: true }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)]); assert.deepEqual(h.sentStates(), [3, 3]); assert.deepEqual(readJsonl(stateLog).map((r) => r.state), [3, 3])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
})
await test('write-failure retry checks mode before each retried 0x53 write (read only once 12)', async () => {
  const stateLog = logPath('retry-state.jsonl'); const modeLog = logPath('retry-mode.jsonl')
  const h = await makeHarness(['--mock-mode', '1', '--mock-fail-writes', '--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog, { MK9_MODE_RETRY_MS: '150' })
  try {
    let cursor = 0
    let hit = await h.waitEvent('error', { code: 'write-failed', state: 3 }, { after: cursor }); cursor = hit.index + 1
    await sleep(300)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'write-failed'), 1); assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)], 'mode switched once, later retries only read'); assert.equal(readJsonl(stateLog).length, 0)
    h.send({ type: 'simulate', failWrites: false })
    hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    assert.deepEqual(readJsonl(stateLog), [{ state: 3, report: STATE3 }]); assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
})
await test('mode read failure: latched error, state still sent, recovers on a new streak', async () => {
  const stateLog = logPath('read-fail-state.jsonl'); const modeLog = logPath('read-fail-mode.jsonl')
  const h = await makeHarness(['--mock-mode', '1', '--mock-mode-read-fail', '--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog, { MK9_MODE_RETRY_MS: '150' })
  try {
    let cursor = 0
    let hit = await h.waitEvent('error', { code: 'mode-read-failed' }, { after: cursor })
    assert.match(hit.event.message, /simulated mode read failure/); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    await sleep(250)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-read-failed'), 1); assert.equal(fs.existsSync(modeLog), false)
    h.send({ type: 'state', state: 5 })
    hit = await h.waitEvent('sent', { state: 5 }, { after: cursor }); cursor = hit.index + 1
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-read-failed'), 1)
    h.send({ type: 'simulate', modeReadFail: false }); await sleep(260)
    h.send({ type: 'state', state: 2 })
    hit = await h.waitEvent('sent', { state: 2 }, { after: cursor }); cursor = hit.index + 1
    assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)])
    h.send({ type: 'simulate', modeReadFail: true }); h.send({ type: 'state', state: 4 })
    hit = await h.waitEvent('error', { code: 'mode-read-failed' }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 4 }, { after: cursor }); cursor = hit.index + 1
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-read-failed'), 2); assert.deepEqual(h.sentStates(), [3, 5, 2, 4]); assert.deepEqual(readJsonl(stateLog).map((r) => r.state), [3, 5, 2, 4])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
})
await test('mode write failure and verify failure: latched, state still sent, then recover', async () => {
  let stateLog = logPath('write-fail-state.jsonl'); let modeLog = logPath('write-fail-mode.jsonl')
  let h = await makeHarness(['--mock-mode', '1', '--mock-mode-write-fail', '--mock-fail-writes', '--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog, { MK9_MODE_RETRY_MS: '200' })
  try {
    let cursor = 0
    let hit = await h.waitEvent('error', { code: 'mode-write-failed' }, { after: cursor })
    assert.match(hit.event.message, /simulated mode write failure/); cursor = hit.index + 1
    hit = await h.waitEvent('error', { code: 'write-failed', state: 3 }, { after: cursor }); cursor = hit.index + 1
    await sleep(350)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-write-failed'), 1); assert.equal(h.count((e) => e.event === 'error' && e.code === 'write-failed'), 1); assert.equal(fs.existsSync(modeLog), false); assert.equal(readJsonl(stateLog).length, 0)
    h.send({ type: 'simulate', modeWriteFail: false })
    const modeDeadline = Date.now() + 3000
    while (readJsonl(modeLog).length < 1 && Date.now() < modeDeadline) await sleep(30)
    assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)])
    await sleep(150)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'write-failed'), 1); assert.equal(readJsonl(stateLog).length, 0)
    h.send({ type: 'simulate', failWrites: false })
    hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)]); assert.deepEqual(readJsonl(stateLog), [{ state: 3, report: STATE3 }])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
  stateLog = logPath('verify-fail-state.jsonl'); modeLog = logPath('verify-fail-mode.jsonl')
  h = await makeHarness(['--mock-mode', '1', '--mock-mode-verify-fail', '--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog, { MK9_MODE_RETRY_MS: '150' })
  try {
    let cursor = 0
    let hit = await h.waitEvent('error', { code: 'mode-verify-failed' }, { after: cursor })
    assert.match(hit.event.message, /read-back mode=1/); assert.match(hit.event.message, /restored original report/); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    await sleep(250)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-verify-failed'), 1); assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12), modeHex(1)]); assert.deepEqual(readJsonl(stateLog), [{ state: 3, report: STATE3 }])
    h.send({ type: 'simulate', modeVerifyFail: false }); h.send({ type: 'state', state: 5 })
    hit = await h.waitEvent('sent', { state: 5 }, { after: cursor }); cursor = hit.index + 1
    assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12), modeHex(1), modeHex(12)]); assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-verify-failed'), 1); assert.deepEqual(h.sentStates(), [3, 5])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
})
await test('col06 missing recovers; shutdown, one-shot and --mock-mode validation', async () => {
  let stateLog = logPath('missing-state.jsonl'); let modeLog = logPath('missing-mode.jsonl')
  let h = await makeHarness(['--mock-mode-missing', '--mock-mode', '1', '--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog, { MK9_MODE_RETRY_MS: '150' })
  try {
    let cursor = 0
    let hit = await h.waitEvent('error', { code: 'mode-device-not-found' }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    await sleep(250)
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-device-not-found'), 1); assert.equal(fs.existsSync(modeLog), false)
    h.send({ type: 'simulate', modePresent: true }); await sleep(200)
    assert.equal(fs.existsSync(modeLog), false); assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-device-not-found'), 1)
    h.send({ type: 'state', state: 5 })
    hit = await h.waitEvent('sent', { state: 5 }, { after: cursor }); cursor = hit.index + 1
    assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)])
    h.send({ type: 'simulate', modePresent: false }); h.send({ type: 'state', state: 6 })
    hit = await h.waitEvent('error', { code: 'mode-device-not-found' }, { after: cursor }); cursor = hit.index + 1
    hit = await h.waitEvent('sent', { state: 6 }, { after: cursor }); cursor = hit.index + 1
    assert.equal(h.count((e) => e.event === 'error' && e.code === 'mode-device-not-found'), 2); assert.deepEqual(h.sentStates(), [3, 5, 6])
    h.send({ type: 'shutdown', state: null }); await h.waitEvent('exit', {}, { after: cursor }); assert.equal(await h.waitExit(), 0)
  } finally { await h.dispose() }
  stateLog = logPath('shutdown-state.jsonl'); modeLog = logPath('shutdown-mode.jsonl')
  h = await makeHarness(['--poll-ms', '40', '--initial-state', '3'], stateLog, modeLog)
  try {
    let cursor = 0
    let hit = await h.waitEvent('sent', { state: 3 }, { after: cursor }); cursor = hit.index + 1
    h.send({ type: 'simulate', mode: 1 }); await sleep(200)
    assert.equal(fs.existsSync(modeLog), false, 'idle: mode change must not be switched yet')
    h.send({ type: 'shutdown', state: 0 })
    hit = await h.waitEvent('sent', { state: 0 }, { after: cursor }); cursor = hit.index + 1
    assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)])
    hit = await h.waitEvent('exit', { reason: 'shutdown' }, { after: cursor })
    assert.equal(await h.waitExit(), 0); assert.deepEqual(readJsonl(stateLog).map((r) => r.state), [3, 0])
  } finally { await h.dispose() }
  stateLog = logPath('oneshot-state.jsonl'); modeLog = logPath('oneshot-mode.jsonl')
  let proc = runCli(['--state', '3', '--mock', '--mock-mode', '1', '--json'], { MK9_MOCK_WRITES: stateLog, MK9_MOCK_MODE_LOG: modeLog })
  assert.equal(proc.status, 0, proc.stderr); assert.equal(JSON.parse(proc.stdout.trim()).sent_bytes, 6); assert.deepEqual(readJsonl(modeLog).map((w) => w.report), [modeHex(12)]); assert.deepEqual(readJsonl(stateLog), [{ state: 3, report: STATE3 }])
  const stateLog2 = logPath('oneshot12-state.jsonl'); const modeLog2 = logPath('oneshot12-mode.jsonl')
  proc = runCli(['--state', '2', '--mock', '--json'], { MK9_MOCK_WRITES: stateLog2, MK9_MOCK_MODE_LOG: modeLog2 })
  assert.equal(proc.status, 0, proc.stderr); assert.equal(fs.existsSync(modeLog2), false); assert.deepEqual(readJsonl(stateLog2), [{ state: 2, report: '055302000000' }])
  let bad = runCli(['--state', '3', '--mock', '--mock-mode', '300', '--json'])
  assert.equal(bad.status, 2); assert.match(bad.stderr, /--mock-mode/)
  bad = runCli(['--state', '3', '--mock', '--mock-mode', 'abc', '--json'])
  assert.equal(bad.status, 2); assert.match(bad.stderr, /invalid int value/)
})
console.log('\n' + passed + ' passed, ' + failures.length + ' failed')
if (failures.length > 0) {
  for (const failure of failures) console.error('FAILED: ' + failure.name + '\n' + (failure.error && failure.error.stack ? failure.error.stack : failure.error))
  process.exit(1)
}
