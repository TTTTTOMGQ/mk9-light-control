/**
 * Client-only projection of status-core.js for dsh-plugin/client.js.
 * Scope: left-sidebar status-dot filter + per-session display + global priority + send dedupe.
 * The full status-core.js remains the reference/test oracle; tests/plugin/tests/core-parity.test.mjs
 * compares both implementations across the state matrix and randomized session lists.
 */
const MK9_RANK = [6, 5, 1, 2, 0, 4, 3]
const MK9_PENDING = { approval: 2, 'plan-review': 3, question: 4 }

function mk9ArchivedSet(ids) {
  if (ids !== null && typeof ids === 'object' && typeof ids.has === 'function') return ids
  return new Set(ids !== null && typeof ids === 'object' && typeof ids[Symbol.iterator] === 'function' ? ids : [])
}

/** Sidebar status-dot rows only; returns final state 0..6. */
export function computeLightState(input) {
  const source = input !== null && typeof input === 'object' ? input : {}
  const list = source.sessionsList !== null && typeof source.sessionsList === 'object' ? source.sessionsList : {}
  const byId = list.byId !== null && typeof list.byId === 'object' ? list.byId : {}
  const projections = list.projectionsBySession !== null && typeof list.projectionsBySession === 'object' ? list.projectionsBySession : {}
  const statuses = source.statuses
  const isMap = statuses !== null && typeof statuses === 'object' && typeof statuses.get === 'function'
  const record = !isMap && statuses !== null && typeof statuses === 'object' ? statuses : null
  const getStatus = (id) => isMap ? statuses.get(id) : record !== null && Object.prototype.hasOwnProperty.call(record, id) ? record[id] : undefined
  const archived = mk9ArchivedSet(source.archivedSessionIds)
  const ids = Array.isArray(list.ids) ? list.ids : []
  let best = 0
  let bestRank = MK9_RANK[0]
  for (const id of ids) {
    if (typeof id !== 'string') continue
    const summary = byId[id]
    if (summary === null || typeof summary !== 'object') continue
    if (summary.origin === 'subagent' || summary.origin === 'side') continue
    if (summary.blank === true || archived.has(id)) continue
    const rawStatus = getStatus(id)
    const status = rawStatus !== null && typeof rawStatus === 'object' ? rawStatus : null
    const pending = status !== null ? status.pendingInteraction : undefined
    const pendingKind = pending !== null && typeof pending === 'object' ? pending.kind : undefined
    let state = typeof pendingKind === 'string' && Object.prototype.hasOwnProperty.call(MK9_PENDING, pendingKind)
      ? MK9_PENDING[pendingKind]
      : 0
    if (state === 0) {
      let running = status !== null && status.running !== undefined && status.running !== null
        ? status.running === true
        : summary.running === true
      if (!running) {
        const projection = projections[id]
        const catalog = projection !== null && typeof projection === 'object'
          && projection.values !== null && typeof projection.values === 'object'
          ? projection.values.subagentCatalog
          : undefined
        if (Array.isArray(catalog)) {
          for (const child of catalog) {
            const childId = child !== null && typeof child === 'object' ? child.id : undefined
            if (typeof childId !== 'string') continue
            const childStatus = getStatus(childId)
            const childStatusObj = childStatus !== null && typeof childStatus === 'object' ? childStatus : null
            const childSummary = byId[childId]
            const childSummaryObj = childSummary !== null && typeof childSummary === 'object' ? childSummary : null
            const childRunning = childStatusObj !== null && childStatusObj.running !== undefined && childStatusObj.running !== null
              ? childStatusObj.running === true
              : childSummaryObj !== null && childSummaryObj.running === true
            if (childRunning) { running = true; break }
          }
        }
      }
      if (running) state = 1
      else if (status !== null && status.archived !== true && status.completionUnread === true) state = status.completionFailed === true ? 6 : 5
    }
    const rank = MK9_RANK[state]
    if (rank < bestRank) { best = state; bestRank = rank }
  }
  return best
}

export function pickStateToSend(previous, next) {
  if (typeof next !== 'number' || !Number.isInteger(next) || next < 0 || next > 6) {
    throw new RangeError('next state must be an integer in 0..6')
  }
  return previous === next ? null : next
}
