import assert from 'node:assert/strict'
import { loadClientPlugin, createClientHarness, buildList } from './harness.mjs'
const file = new URL('../../../dsh-plugin/client.js', import.meta.url)
const { definition, plugin } = loadClientPlugin(file)
let passed = 0
async function test(name, fn) {
  try { await fn(); passed += 1; console.log('ok - ' + name) }
  catch (error) { console.error('FAIL - ' + name); throw error }
}
const ORDER = [4, 2, 3, 6, 5, 1, 0]
const expectedMax = (a, b) => ORDER.find((state) => state === a || state === b)
const SINGLE = {
  0: {}, 1: { status: { running: true } },
  2: { status: { pendingInteraction: { kind: 'approval' } } },
  3: { status: { pendingInteraction: { kind: 'plan-review' } } },
  4: { status: { pendingInteraction: { kind: 'question' } } },
  5: { status: { completionUnread: true, completionFailed: false } },
  6: { status: { completionUnread: true, completionFailed: true } },
}
const one = (id, spec, archived = []) => ({ ...buildList({ [id]: spec }), archived })
const withTwo = (a, b) => ({ ...buildList({ a: SINGLE[a], b: SINGLE[b] }), archived: [] })
async function initialState(initial, options = {}) {
  const harness = createClientHarness(plugin, { ...initial, ...options })
  await harness.flush()
  return harness
}
function lastReport(harness) {
  const report = harness.calls[harness.calls.length - 1]
  assert.ok(report, 'expected at least one report call')
  return report
}
function addSession(harness, id, status, rowRunning = false) {
  const statuses = new Map(harness.statusStore.getSnapshot())
  if (status !== undefined) statuses.set(id, status)
  harness.statusStore.set(statuses)
  const list = harness.sessionsList.getSnapshot()
  harness.sessionsList.set({ ...list, ids: [...list.ids, id], byId: { ...list.byId, [id]: { id, running: rowRunning } } })
}
function replaceStatus(harness, id, status) {
  const statuses = new Map(harness.statusStore.getSnapshot())
  statuses.set(id, status)
  harness.statusStore.set(statuses)
}
await test('module registration, single-session mapping 0..6, RPC envelope and all 7x7 priority pairs', async () => {
  assert.equal(definition.id, '@local/mk9-status-light'); assert.deepEqual(plugin.inject, ['connection', 'sessions', 'workspaces', 'uiSession:sessionStatus']); assert.equal(typeof plugin.apply, 'function')
  for (let state = 0; state <= 6; state += 1) {
    const harness = await initialState(one('s', SINGLE[state]))
    assert.equal(harness.calls.length, 1, 'state ' + state + ' report count')
    const report = lastReport(harness)
    assert.equal(report.channel, '/mk9-light'); assert.equal(report.method, 'report'); assert.deepEqual(report.payload, { state })
  }
  for (let a = 0; a <= 6; a += 1) {
    for (let b = 0; b <= 6; b += 1) {
      const harness = await initialState(withTwo(a, b))
      assert.equal(lastReport(harness).payload.state, expectedMax(a, b), 'pair ' + a + ',' + b); assert.equal(harness.calls.length, 1, 'pair ' + a + ',' + b + ' reports once')
    }
  }
})
await test('multi-session aggregation, per-session precedence and row.running fallback', async () => {
  const built = buildList({ idle: SINGLE[0], running: SINGLE[1], failed: SINGLE[6], done: SINGLE[5] })
  const harness = await initialState({ ...built, archived: [] })
  assert.equal(lastReport(harness).payload.state, 6)
  addSession(harness, 'approaching', { pendingInteraction: { kind: 'approval' } })
  await harness.flush(); assert.equal(lastReport(harness).payload.state, 2)
  addSession(harness, 'answering', { pendingInteraction: { kind: 'question' } })
  await harness.flush(); assert.equal(lastReport(harness).payload.state, 4)
  const statuses = new Map(harness.statusStore.getSnapshot())
  statuses.delete('approaching'); statuses.delete('answering')
  harness.statusStore.set(statuses)
  const list = harness.sessionsList.getSnapshot()
  harness.sessionsList.set({
    ...list,
    ids: list.ids.filter((id) => id !== 'approaching' && id !== 'answering'),
    byId: Object.fromEntries(Object.entries(list.byId).filter(([id]) => id !== 'approaching' && id !== 'answering')),
  })
  await harness.flush(); assert.equal(lastReport(harness).payload.state, 6)
  const cases = [
    [{ pendingInteraction: { kind: 'approval' }, running: true, completionUnread: true, completionFailed: true }, 2],
    [{ pendingInteraction: { kind: 'plan-review' }, running: true }, 3],
    [{ pendingInteraction: { kind: 'question' }, completionUnread: true }, 4],
    [{ running: true, completionUnread: true, completionFailed: true }, 1],
    [{ running: true, completionUnread: true, completionFailed: false }, 1],
    [{ completionUnread: true, completionFailed: false }, 5],
    [{ completionUnread: true, completionFailed: true }, 6],
    [{ pendingInteraction: { kind: 'other' }, running: true, completionUnread: true }, 1],
    [{ pendingInteraction: { kind: 'other' }, completionUnread: true, completionFailed: true }, 6],
    [{ pendingInteraction: { kind: 'other' } }, 0],
    [{ completionUnread: false, completionFailed: true }, 0],
    [{}, 0],
  ]
  for (const [status, expected] of cases) {
    const h = await initialState({ ...buildList({ s: { status } }), archived: [] })
    assert.equal(lastReport(h).payload.state, expected, JSON.stringify(status))
  }
  let h = await initialState({ ...buildList({ a: { rowRunning: true, status: {} }, b: { rowRunning: false, status: { running: false } } }), archived: [] })
  assert.equal(lastReport(h).payload.state, 1)
  h = await initialState({ ...buildList({ a: { rowRunning: false, status: { running: true } } }), archived: [] })
  assert.equal(lastReport(h).payload.state, 1)
})
await test('running subagents, archived rows and hidden sidebar rows are handled', async () => {
  let h = await initialState({ ...buildList({
    parent: { rowRunning: false, projection: { subagentCatalog: [{ id: 'child', mode: 'local' }] } },
    child: { origin: 'subagent', rowRunning: true, status: undefined },
  }), archived: [] })
  assert.equal(lastReport(h).payload.state, 1)
  h = await initialState({ ...buildList({
    parent: { rowRunning: false, projection: { subagentCatalog: [{ id: 'child' }] } },
    child: { origin: 'subagent', rowRunning: false, status: { running: true } },
  }), archived: [] })
  assert.equal(lastReport(h).payload.state, 1)
  h = await initialState({ ...buildList({
    parent: { rowRunning: false, projection: { subagentCatalog: [{ id: 'child' }] } },
    child: { origin: 'subagent', rowRunning: false, status: { running: false } },
  }), archived: [] })
  assert.equal(lastReport(h).payload.state, 0)
  for (const status of [
    { completionUnread: true, completionFailed: true }, { completionUnread: true, completionFailed: false },
    { running: true }, { pendingInteraction: { kind: 'approval' } },
    { pendingInteraction: { kind: 'plan-review' } }, { pendingInteraction: { kind: 'question' } },
  ]) {
    const a = await initialState({ ...buildList({ a: { rowRunning: true, status } }), archived: ['a'] })
    assert.equal(lastReport(a).payload.state, 0, JSON.stringify(status))
  }
  const archivedOnly = await initialState({
    ...buildList({
      parent: { rowRunning: false, status: { completionUnread: true, completionFailed: true }, projection: { subagentCatalog: [{ id: 'child' }] } },
      child: { origin: 'subagent', rowRunning: true, status: { running: true } },
    }),
    archived: ['parent'],
  })
  assert.equal(lastReport(archivedOnly).payload.state, 0)
  const mixedArchived = await initialState({ ...buildList({ a: { status: { completionUnread: true, completionFailed: true, running: true } }, b: { status: { running: true } } }), archived: ['a'] })
  assert.equal(lastReport(mixedArchived).payload.state, 1)
  for (const extra of [{ origin: 'subagent' }, { origin: 'side' }, { blank: true }, { origin: 'subagent', blank: true }]) {
    for (const status of [
      { completionUnread: true, completionFailed: false }, { completionUnread: true, completionFailed: true },
      { running: true }, { pendingInteraction: { kind: 'question' } },
      { pendingInteraction: { kind: 'approval' } }, { pendingInteraction: { kind: 'plan-review' } },
    ]) {
      const hidden = await initialState({ ...buildList({ h: { ...extra, rowRunning: true, status } }), archived: [] })
      assert.equal(lastReport(hidden).payload.state, 0, JSON.stringify(extra) + ' ' + JSON.stringify(status))
      const withIdle = await initialState({ ...buildList({ h: { ...extra, rowRunning: true, status }, ok: { status: {} } }), archived: [] })
      assert.equal(lastReport(withIdle).payload.state, 0, 'hidden row + eligible idle')
    }
  }
  const mixedHidden = await initialState({ ...buildList({
    side: { origin: 'side', status: { pendingInteraction: { kind: 'question' } } },
    blank: { blank: true, status: { running: true } },
    sub: { origin: 'subagent', status: { completionUnread: true, completionFailed: true } },
    ok: { status: { running: true } },
  }), archived: [] })
  assert.equal(lastReport(mixedHidden).payload.state, 1)
  const hiddenParent = await initialState({ ...buildList({
    side: { origin: 'side', projection: { subagentCatalog: [{ id: 'child' }] } },
    blank: { blank: true, projection: { subagentCatalog: [{ id: 'child' }] } },
    child: { origin: 'subagent', rowRunning: true, status: { running: true } },
    ok: { status: {} },
  }), archived: [] })
  assert.equal(lastReport(hiddenParent).payload.state, 0)
  const ordinary = await initialState({ ...buildList({ fork: { origin: 'fork', status: { completionUnread: true, completionFailed: true } } }), archived: [] })
  assert.equal(lastReport(ordinary).payload.state, 6)
  const eligibleParent = await initialState({ ...buildList({
    parent: { rowRunning: false, status: {}, projection: { subagentCatalog: [{ id: 'child' }] } },
    child: { origin: 'subagent', rowRunning: true, status: { running: true } },
    ok: { status: {} },
  }), archived: [] })
  assert.equal(lastReport(eligibleParent).payload.state, 1)
})
await test('no sessions, readiness gate and reading-baseline resend', async () => {
  const empty = await initialState({ ...buildList({}), archived: [] })
  assert.equal(empty.calls.length, 1); assert.equal(lastReport(empty).payload.state, 0)
  const built = buildList({ a: SINGLE[2] })
  const harness = createClientHarness(plugin, { ...built, archived: [], readingReady: false, list: { ...built.list, phase: 'pending' } })
  await harness.flush(); assert.equal(harness.calls.length, 0)
  harness.readingReady.set(true); await harness.flush(); assert.equal(harness.calls.length, 0, 'still waiting for list phase')
  harness.sessionsList.set({ ...harness.sessionsList.getSnapshot(), phase: 'ready' })
  await harness.flush(); assert.equal(harness.calls.length, 1); assert.equal(lastReport(harness).payload.state, 2)
  harness.readingReady.set(false); harness.readingReady.set(true); await harness.flush()
  assert.equal(harness.calls.length, 2, 'reading baseline re-arrival resends current state'); assert.equal(lastReport(harness).payload.state, 2)
  harness.dispose()
})
await test('connection drop/reconnect, dedupe and in-flight serialization', async () => {
  const harness = await initialState({ ...buildList({ a: SINGLE[2] }), archived: [] })
  assert.equal(harness.calls.length, 1)
  harness.connectionState.set('disconnected')
  replaceStatus(harness, 'a', { pendingInteraction: { kind: 'question' } })
  await harness.flush(); assert.equal(harness.calls.length, 1, 'no report while disconnected')
  harness.connectionState.set('connected'); await harness.flush()
  assert.equal(harness.calls.length, 2); assert.equal(lastReport(harness).payload.state, 4)
  harness.connectionState.set('disconnected'); harness.connectionState.set('connected'); await harness.flush()
  assert.equal(harness.calls.length, 3); assert.equal(lastReport(harness).payload.state, 4)
  harness.dispose()
  const built = buildList({ a: SINGLE[4], b: SINGLE[1], c: SINGLE[0] })
  const d = await initialState({ ...built, archived: [] })
  assert.equal(d.calls.length, 1); assert.equal(lastReport(d).payload.state, 4)
  replaceStatus(d, 'b', { pendingInteraction: { kind: 'approval' } }); await d.flush(); assert.equal(d.calls.length, 1, 'lower-priority change must not report')
  d.statusStore.set(new Map([...d.statusStore.getSnapshot()])); await d.flush(); assert.equal(d.calls.length, 1)
  replaceStatus(d, 'c', { completionUnread: true, completionFailed: true }); await d.flush(); assert.equal(d.calls.length, 1)
  replaceStatus(d, 'a', {}); await d.flush(); assert.equal(d.calls.length, 2); assert.equal(lastReport(d).payload.state, 2)
  replaceStatus(d, 'b', { pendingInteraction: { kind: 'plan-review' } }); await d.flush()
  assert.equal(d.calls.length, 3); assert.equal(lastReport(d).payload.state, 3)
  replaceStatus(d, 'c', {}); await d.flush(); assert.equal(d.calls.length, 3)
  replaceStatus(d, 'b', {}); await d.flush(); assert.equal(d.calls.length, 4); assert.equal(lastReport(d).payload.state, 0)
  let release
  const pending = new Promise((resolve) => { release = resolve })
  let first = true
  const e = createClientHarness(plugin, { ...buildList({ a: SINGLE[2] }), archived: [], callImpl: async () => { if (first) { first = false; return pending } return { ok: true, value: {} } } })
  await e.flush(); assert.equal(e.calls.length, 1); assert.equal(e.calls[0].payload.state, 2)
  replaceStatus(e, 'a', { pendingInteraction: { kind: 'question' } }); await e.flush(); assert.equal(e.calls.length, 1, 'no parallel call while one is in flight')
  release({ ok: true, value: {} }); await e.flush(); await e.flush()
  assert.equal(e.calls.length, 2); assert.equal(e.calls[1].payload.state, 4); e.dispose()
})
await test('failed RPC retries, dispose stops work, diagnostic logs do not change reports', async () => {
  let succeed = false
  const harness = createClientHarness(plugin, {
    ...buildList({ a: SINGLE[0] }), archived: [],
    callImpl: async () => (succeed ? { ok: true, value: {} } : { ok: false, error: { code: 'test', message: 'nope', details: {} } }),
  })
  await harness.flush(); assert.equal(harness.calls.length, 1)
  succeed = true
  await harness.settle(650)
  assert.ok(harness.calls.length >= 2, 'retry after backoff'); assert.equal(harness.calls[harness.calls.length - 1].payload.state, 0)
  const settledAt = harness.calls.length
  await harness.settle(800)
  assert.equal(harness.calls.length, settledAt, 'no retry after success')
  harness.dispose()
  const d = await initialState({ ...buildList({ a: SINGLE[1] }), archived: [] })
  assert.equal(d.calls.length, 1); d.dispose()
  replaceStatus(d, 'a', { pendingInteraction: { kind: 'question' } })
  d.connectionState.set('disconnected'); d.connectionState.set('connected'); await d.flush()
  assert.equal(d.calls.length, 1)
  const h = createClientHarness(plugin, { ...buildList({ a: { status: { running: true } } }), archived: [] })
  try {
    await h.flush()
    assert.equal(h.calls.length, 1, 'exactly one light-state report'); assert.equal(h.calls[0].payload.state, 1)
    const events = h.debugCalls.map((call) => call.payload.event)
    for (const expected of ['start', 'snapshot', 'report_ok']) assert.ok(events.includes(expected), 'missing debug event ' + expected)
    const start = h.debugCalls.find((call) => call.payload.event === 'start')
    assert.equal(start.channel, '/mk9-light'); assert.equal(start.payload.state, 1); assert.equal(start.payload.ready, true); assert.deepEqual(start.payload.readiness, { connection: 'connected', sessionsPhase: 'ready', readingReady: true }); assert.ok(start.payload.active.some((entry) => entry.id === 'a' && entry.state === 1), 'active source should be logged'); assert.ok(start.payload.clientId, 'client id should be logged')
    const ok = h.debugCalls.find((call) => call.payload.event === 'report_ok')
    assert.equal(ok.payload.state, 1); assert.equal(ok.payload.lastSent, 1)
    h.dispose(); await h.flush()
    assert.ok(h.debugCalls.some((call) => call.payload.event === 'dispose'), 'dispose should be logged')
  } finally { h.dispose() }
})
console.log('passed ' + passed + ' tests')
