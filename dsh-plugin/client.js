window.__ModuleLoader__.load({
  id: '@local/mk9-status-light',
  factory() {
    // Inlined client-only core: tests/plugin/status-core/client-core.js (see tests/plugin/tests/build-client.mjs).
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
function computeLightState(input) {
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

function pickStateToSend(previous, next) {
  if (typeof next !== 'number' || !Number.isInteger(next) || next < 0 || next > 6) {
    throw new RangeError('next state must be an integer in 0..6')
  }
  return previous === next ? null : next
}
    const CHANNEL = '/mk9-light'
    const RETRY_MS = [500, 1000, 2000, 5000]
    const HEARTBEAT_MS = 60 * 1000

    function apply(ctx) {
      const status = ctx.get('uiSession:sessionStatus') || (ctx.uiSession && ctx.uiSession.sessionStatus)
      const sessions = ctx.get('sessions')
      const workspaces = ctx.get('workspaces')
      const connection = ctx.get('connection')
      if (!status || !sessions || !sessions.list || !workspaces || !workspaces.list
        || !connection || !connection.rpc || !connection.state) return

      ctx.effect(() => {
        let disposed = false
        let sending = false
        let lastSent
        let retryTimer = null
        let retryIndex = 0
        let inflight = null
        let generation = 0
        let reportablePrev = false
        let heartbeatTimer = null
        let lastDebugKey = null
        const clientId = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8)
        const unsubs = []

        const canReport = () => {
          const list = sessions.list.getSnapshot()
          return connection.state.getSnapshot() === 'connected'
            && list != null && list.phase === 'ready'
            && status.readingReady != null && status.readingReady.getSnapshot() === true
        }
        const compute = () => {
          const ws = workspaces.list.getSnapshot()
          return computeLightState({
            sessionsList: sessions.list.getSnapshot(),
            statuses: status.getSnapshot(),
            archivedSessionIds: ws && Array.isArray(ws.archivedSessionIds) ? ws.archivedSessionIds : [],
          })
        }
        const clearRetry = () => {
          if (retryTimer !== null) { clearTimeout(retryTimer); retryTimer = null }
        }
        const scheduleRetry = () => {
          if (disposed || retryTimer !== null || !canReport()) return
          const delay = RETRY_MS[Math.min(retryIndex++, RETRY_MS.length - 1)]
          retryTimer = setTimeout(() => { retryTimer = null; flush() }, delay)
        }

        // Best-effort diagnostics for the Host's persistent JSONL log. These calls are
        // independent of the light protocol and never affect state reporting.
        const buildDebugSnapshot = () => {
          try {
            const list = sessions.list.getSnapshot()
            const listObj = list !== null && typeof list === 'object' ? list : {}
            const ws = workspaces.list.getSnapshot()
            const archived = ws && Array.isArray(ws.archivedSessionIds) ? ws.archivedSessionIds : []
            const statuses = typeof status.getSnapshot === 'function' ? status.getSnapshot() : undefined
            const state = computeLightState({ sessionsList: listObj, statuses, archivedSessionIds: archived })
            const ids = Array.isArray(listObj.ids) ? listObj.ids : []
            let activeCount = 0
            const active = []
            for (const id of ids) {
              if (typeof id !== 'string') continue
              const one = computeLightState({ sessionsList: { ...listObj, ids: [id] }, statuses, archivedSessionIds: archived })
              if (one !== 0) {
                activeCount += 1
                if (active.length < 40) active.push({ id, state: one })
              }
            }
            const connected = connection.state.getSnapshot()
            const readingReady = !!(status.readingReady && typeof status.readingReady.getSnapshot === 'function' && status.readingReady.getSnapshot() === true)
            return {
              state,
              active,
              activeCount,
              activeTruncated: activeCount > active.length,
              listedCount: ids.length,
              readiness: {
                connection: connected === undefined ? null : connected,
                sessionsPhase: listObj.phase === undefined ? null : listObj.phase,
                readingReady,
              },
              ready: connected === 'connected' && listObj.phase === 'ready' && readingReady,
              sending,
              lastSent: lastSent === undefined ? null : lastSent,
              retrying: retryTimer !== null,
              retryIndex,
            }
          } catch (error) {
            return { error: String(error && error.message || error).slice(0, 300) }
          }
        }
        const sendDebug = (event, extra = {}, force = false) => {
          try {
            const snapshot = { clientId, event, ...extra, ...buildDebugSnapshot() }
            if (!force && event === 'snapshot') {
              const key = JSON.stringify(snapshot)
              if (key === lastDebugKey) return
              lastDebugKey = key
            }
            const result = connection.rpc.call(CHANNEL, 'log', snapshot)
            if (result && typeof result.catch === 'function') result.catch(() => {})
          } catch {}
        }

        async function flush() {
          if (disposed || sending || !canReport()) return
          clearRetry()
          const state = pickStateToSend(lastSent, compute())
          if (state === null) return
          const gen = generation
          sending = true
          let controller = null
          try { controller = new AbortController() } catch {}
          inflight = controller
          sendDebug('snapshot', { reason: 'send', sendState: state })
          let ok = false
          let errorText = null
          try {
            const result = await connection.rpc.call(CHANNEL, 'report', { state }, controller ? controller.signal : undefined)
            ok = !!(result && result.ok === true)
            if (!ok) errorText = result && result.error && (result.error.message || result.error.code) ? String(result.error.message || result.error.code) : 'report-not-ok'
          } catch (error) {
            errorText = error && error.message ? String(error.message) : 'report-call-failed'
          }
          if (inflight === controller) inflight = null
          sending = false
          if (disposed) return
          if (ok && gen === generation && canReport()) {
            lastSent = state
            retryIndex = 0
            clearRetry()
            sendDebug('report_ok', { state, gen }, true)
            if (pickStateToSend(lastSent, compute()) !== null) flush()
            return
          }
          if (ok) {
            sendDebug('report_stale', { state, gen, currentGen: generation }, true)
            lastSent = undefined
            sync()
            return
          }
          if (gen !== generation) {
            sendDebug('report_aborted', { state, gen, currentGen: generation }, true)
            sync()
            return
          }
          scheduleRetry()
          sendDebug('report_failed', { state, gen, error: errorText }, true)
        }

        function sync() {
          if (disposed) return
          if (!canReport()) {
            if (reportablePrev) {
              generation += 1
              sendDebug('snapshot', { reason: 'not-ready' })
            }
            reportablePrev = false
            lastSent = undefined
            retryIndex = 0
            clearRetry()
            if (inflight) { try { inflight.abort() } catch {} }
            return
          }
          reportablePrev = true
          flush()
        }

        const watch = (source) => {
          if (source && typeof source.subscribe === 'function') unsubs.push(source.subscribe(sync))
        }
        watch(status)
        watch(sessions.list)
        watch(workspaces.list)
        watch(status.readingReady)
        watch(connection.state)
        sendDebug('start', {}, true)
        heartbeatTimer = setInterval(() => sendDebug('heartbeat', {}, true), HEARTBEAT_MS)
        if (heartbeatTimer && typeof heartbeatTimer.unref === 'function') heartbeatTimer.unref()
        sync()

        return () => {
          disposed = true
          if (heartbeatTimer !== null) { clearInterval(heartbeatTimer); heartbeatTimer = null }
          sendDebug('dispose', {}, true)
          for (const off of unsubs) { try { off() } catch {} }
          clearRetry()
          if (inflight) { try { inflight.abort() } catch {} }
        }
      }, 'mk9-light: global session status reporter')
    }

    return { inject: ['connection', 'sessions', 'workspaces', 'uiSession:sessionStatus'], apply }
  },
})
