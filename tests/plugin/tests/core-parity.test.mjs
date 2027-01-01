import assert from 'node:assert/strict'
import { computeLightState, pickStateToSend } from '../status-core/client-core.js'
import * as reference from '../status-core/status-core.js'
let passed = 0
async function test(name, fn) {
  try { await fn(); passed += 1; console.log('ok - ' + name) }
  catch (error) { console.error('FAIL - ' + name); throw error }
}
function compare(input, label) {
  assert.equal(computeLightState(input), reference.deriveWorkspaceLightState(input).state, label)
}
await test('parity: exhaustive single-session matrix and malformed inputs', async () => {
  let cases = 0
  const origins = [undefined, 'fork', 'side', 'subagent', 'main']
  const blanks = [undefined, false, true]
  const rowRunning = [undefined, false, true]
  const pendingOptions = [undefined, null, {}, { kind: 'approval' }, { kind: 'plan-review' }, { kind: 'question' }, { kind: 'other' }]
  for (const origin of origins) for (const blank of blanks) for (const running of rowRunning) {
    for (const pending of pendingOptions) for (const statusRunning of [undefined, false, true]) {
      for (const unread of [false, true]) for (const failed of [false, true]) {
        for (const statusArchived of [undefined, true]) {
          const summary = { id: 'a', running, origin, blank }
          const status = { pendingInteraction: pending, running: statusRunning, completionUnread: unread, completionFailed: failed }
          if (statusArchived !== undefined) status.archived = statusArchived
          for (const archive of [false, true]) {
            compare({
              sessionsList: { ids: ['a'], byId: { a: summary }, phase: 'ready', projectionsBySession: {} },
              statuses: new Map([['a', status]]),
              archivedSessionIds: archive ? ['a'] : [],
            }, JSON.stringify({ summary, status, archive }))
            cases += 1
          }
        }
      }
    }
  }
  for (const byId of [undefined, {}, { a: null }, { a: 'x' }, { a: [] }, { a: { id: 'a' } }]) {
    for (const statuses of [new Map(), { a: null }, { a: 'x' }, undefined]) {
      compare({ sessionsList: { ids: ['a'], byId, phase: 'ready', projectionsBySession: {} }, statuses, archivedSessionIds: [] }, JSON.stringify({ byId, statuses }))
      cases += 1
    }
  }
  assert.ok(cases > 5000, 'exhaustive matrix size ' + cases)
})
await test('parity: malformed inputs and pickStateToSend', async () => {
  for (const input of [undefined, null, {}, { sessionsList: null }, { sessionsList: { ids: 'nope' } }, { sessionsList: { ids: [] } }]) {
    compare(input, 'malformed ' + JSON.stringify(input))
  }
  for (const previous of [undefined, null, -1, 0, 1, 2, 3, 4, 5, 6, 7]) {
    for (let next = 0; next <= 6; next += 1) {
      assert.equal(pickStateToSend(previous, next), reference.pickStateToSend(previous, next), previous + '->' + next)
    }
  }
  for (const bad of [-1, 7, 1.5, NaN, Infinity, -Infinity, '1', null, undefined, {}, [], true]) {
    assert.throws(() => pickStateToSend(undefined, bad), RangeError); assert.throws(() => reference.pickStateToSend(undefined, bad), RangeError)
  }
})
console.log('passed ' + passed + ' tests')
