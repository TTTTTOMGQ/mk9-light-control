/* AUTO-GENERATED from status-core.js by build-global.mjs. Do not edit directly. */
(function (global) {
  'use strict';
/**
 * MK9 light session-state aggregation core.
 *
 * Pure ES module: no imports, no Node or browser APIs, no side effects beyond
 * defining the exported constants and functions. Input/output types live in
 * status-core.d.ts. Compatibility was checked against DSH 0.4.1-alpha.1.
 *
 * Display semantics mirror @deepseek-ai/dsh-client-ui-workspace
 * (tree.ts sessionNode/runningChildCount, Rows.tsx sessionStatuses):
 *   pending interaction (approval | plan-review | question)
 *     > self or direct-subagent running
 *     > unread completion (failed ? error : done)
 *     > idle
 * Archived sessions keep pending and live running but suppress unread and idle.
 * The global aggregation order is the user's custom lamp order in PRIORITY_ORDER.
 */

/** Numeric lamp state ids. */
const STATE_ID = Object.freeze({
  IDLE: 0,
  RUNNING: 1,
  WAITING_APPROVAL: 2,
  WAITING_PLAN_REVIEW: 3,
  WAITING_ANSWER: 4,
  UNREAD_COMPLETED: 5,
  UNREAD_FAILED: 6,
});

/** String display kinds produced by deriveDisplayKind. */
const DISPLAY_KIND = Object.freeze({
  IDLE: 'idle',
  RUNNING: 'running',
  WAITING_APPROVAL: 'approval',
  WAITING_PLAN_REVIEW: 'plan-review',
  WAITING_ANSWER: 'question',
  UNREAD_COMPLETED: 'unread-completed',
  UNREAD_FAILED: 'unread-failed',
});

/** display kind -> numeric state id. */
const KIND_TO_STATE = Object.freeze({
  idle: 0,
  running: 1,
  approval: 2,
  'plan-review': 3,
  question: 4,
  'unread-completed': 5,
  'unread-failed': 6,
});

/** numeric state id -> display kind. */
const STATE_TO_KIND = Object.freeze({
  0: 'idle',
  1: 'running',
  2: 'approval',
  3: 'plan-review',
  4: 'question',
  5: 'unread-completed',
  6: 'unread-failed',
});

/**
 * Global lamp priority, highest first: waiting answer > waiting approval >
 * plan review > failed unread > completed unread > running > idle.
 * This is the user's lamp order, NOT DSH's intra-session pending precedence.
 */
const PRIORITY_ORDER = Object.freeze([4, 2, 3, 6, 5, 1, 0]);

const PRIORITY_RANK = Object.freeze({
  4: 0, 2: 1, 3: 2, 6: 3, 5: 4, 1: 5, 0: 6,
});

/** DSH Workspace row pending kinds. Any other kind is ignored like tree.ts visiblePendingKind. */
const ACCEPTED_PENDING_KINDS = Object.freeze({
  approval: 'approval',
  'plan-review': 'plan-review',
  question: 'question',
});

/** @param {unknown} value @returns {boolean} */
function isStateId(value) {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= 6;
}

/** @param {unknown} kind @returns {number | undefined} */
function kindToState(kind) {
  return typeof kind === 'string' && Object.prototype.hasOwnProperty.call(KIND_TO_STATE, kind)
    ? KIND_TO_STATE[kind]
    : undefined;
}

/**
 * Derive one session's display kind from a uiSession:sessionStatus entry.
 *
 * Priority: recognized pending interaction > running (self or subagent) >
 * archived check > unread completion (failed or not) > idle.
 *
 * @param {object | null | undefined} status SessionStatus-like object.
 * @param {object | boolean} [options] { archived?, running?, runningSubagentCount? }.
 *   `running` overrides status.running when it is a boolean (used by the adapter
 *   for the DSH `status.running ?? summary.running` fallback).
 * @returns {'idle'|'running'|'approval'|'plan-review'|'question'|'unread-completed'|'unread-failed'}
 */
function deriveDisplayKind(status, options) {
  const s = status !== null && typeof status === 'object' ? status : {};
  const opts = options !== null && typeof options === 'object' ? options : {};
  const archived = opts.archived === true || (options === true) || s.archived === true;

  const pending = s.pendingInteraction;
  const pendingKind = pending !== null && typeof pending === 'object' ? pending.kind : undefined;
  if (typeof pendingKind === 'string' && Object.prototype.hasOwnProperty.call(ACCEPTED_PENDING_KINDS, pendingKind)) {
    return ACCEPTED_PENDING_KINDS[pendingKind];
  }

  const selfRunning = typeof opts.running === 'boolean' ? opts.running : s.running === true;
  const subagentRunningCount = typeof opts.runningSubagentCount === 'number' && opts.runningSubagentCount > 0
    ? opts.runningSubagentCount
    : 0;
  if (selfRunning || subagentRunningCount > 0) return DISPLAY_KIND.RUNNING;

  // Archived rows suppress unread reminders and idle (Rows.tsx:389-391).
  if (archived) return DISPLAY_KIND.IDLE;

  if (s.completionUnread === true) {
    return s.completionFailed === true ? DISPLAY_KIND.UNREAD_FAILED : DISPLAY_KIND.UNREAD_COMPLETED;
  }
  return DISPLAY_KIND.IDLE;
}

/**
 * Derive one session's numeric state id (0..6).
 * @param {object | null | undefined} status
 * @param {object | boolean} [options]
 * @returns {number}
 */
function deriveDisplayState(status, options) {
  return KIND_TO_STATE[deriveDisplayKind(status, options)];
}

/**
 * Aggregate display kinds (or numeric state ids) with the global lamp priority.
 * Unknown kinds and invalid ids are ignored. Empty input -> 0 (idle).
 * @param {Iterable<string|number> | string | null | undefined} kinds
 * @returns {number}
 */
function aggregateSessionKinds(kinds) {
  if (kinds === null || kinds === undefined) return STATE_ID.IDLE;
  let best = STATE_ID.IDLE;
  let bestRank = PRIORITY_RANK[best];
  const consider = (value) => {
    let state;
    if (typeof value === 'number') state = isStateId(value) ? value : undefined;
    else if (typeof value === 'string') state = kindToState(value);
    else state = undefined;
    if (state === undefined) return;
    const rank = PRIORITY_RANK[state];
    if (rank < bestRank) {
      best = state;
      bestRank = rank;
    }
  };
  if (typeof kinds === 'string') {
    consider(kinds);
  } else if (typeof kinds[Symbol.iterator] === 'function') {
    for (const value of kinds) consider(value);
  } else {
    consider(kinds);
  }
  return best;
}

/**
 * Aggregate numeric state ids with the same global lamp priority.
 * @param {Iterable<number> | number | null | undefined} states
 * @returns {number}
 */
function aggregateSessionStates(states) {
  return aggregateSessionKinds(states);
}

function toIdSet(ids) {
  if (ids !== null && typeof ids === 'object' && typeof ids.has === 'function') return ids;
  return new Set(ids !== null && ids !== undefined && typeof ids[Symbol.iterator] === 'function' && typeof ids !== 'string' ? ids : []);
}

function statusEntries(statuses) {
  if (statuses === null || statuses === undefined) return [];
  if (typeof statuses === 'object' && typeof statuses.get === 'function' && typeof statuses.entries === 'function') {
    return Array.from(statuses.entries(), ([id, status]) => ({ id, status }));
  }
  if (typeof statuses === 'object' && typeof statuses[Symbol.iterator] === 'function' && typeof statuses !== 'string') {
    return Array.from(statuses, (status) => ({
      id: status !== null && typeof status === 'object' && typeof status.id === 'string' ? status.id : undefined,
      status,
    }));
  }
  if (typeof statuses === 'object') {
    return Object.entries(statuses).map(([id, status]) => ({ id, status }));
  }
  return [];
}

function lookup(container, key) {
  if (container === null || container === undefined) return undefined;
  if (typeof container.get === 'function') return container.get(key);
  return container[key];
}

/**
 * Aggregate a collection of SessionStatus-like values.
 *
 * `statuses` may be a Map<sessionId, status>, a plain object keyed by sessionId,
 * or an iterable of status objects (which may carry an `id` property).
 *
 * @param {Map<string, object> | object | Iterable<object> | null | undefined} statuses
 * @param {object} [options]
 *   archivedSessionIds?: iterable|Set of archived ids (matched by Map/record key).
 *   subagentRunningCounts?: Map|record of parent id -> running direct subagent count.
 *   sessionsById?: record of summary rows used for `status.running ?? summary.running`.
 * @returns {number}
 */
function aggregateSessions(statuses, options) {
  const opts = options !== null && typeof options === 'object' ? options : {};
  const archivedSet = opts.archivedSessionIds === undefined || opts.archivedSessionIds === null
    ? null
    : toIdSet(opts.archivedSessionIds);
  let best = STATE_ID.IDLE;
  let bestRank = PRIORITY_RANK[best];
  for (const entry of statusEntries(statuses)) {
    const status = entry.status !== null && typeof entry.status === 'object' ? entry.status : {};
    const id = typeof entry.id === 'string' ? entry.id : (typeof status.id === 'string' ? status.id : undefined);
    const archived = status.archived === true || (archivedSet !== null && id !== undefined && archivedSet.has(id));
    const summary = id !== undefined ? lookup(opts.sessionsById, id) : undefined;
    const effectiveRunning = status.running !== undefined && status.running !== null
      ? status.running === true
      : (summary !== undefined && summary !== null && summary.running === true);
    const subagentCountRaw = id !== undefined ? lookup(opts.subagentRunningCounts, id) : undefined;
    const subagentCount = typeof subagentCountRaw === 'number' ? subagentCountRaw : 0;
    const kind = deriveDisplayKind(status, {
      archived,
      running: effectiveRunning,
      runningSubagentCount: subagentCount,
    });
    const state = KIND_TO_STATE[kind];
    const rank = PRIORITY_RANK[state];
    if (rank < bestRank) {
      best = state;
      bestRank = rank;
    }
  }
  return best;
}

/**
 * Whether the DSH left sidebar would draw a status dot for this session row.
 *
 * Mirrors @deepseek-ai/dsh-client-ui-workspace 0.4.1-alpha.1:
 *   - tree.ts sessionVisible (240-259): origin 'subagent'/'side' never become
 *     sidebar rows; blank rows are placeholders.
 *   - Rows.tsx 570-573: the status-dot slot renders only when
 *     `!row.archived && !row.blank`. Archived rows never draw a dot, even when
 *     the archived filter is 'show' or 'only' (their live status is hover-only).
 * A missing summary cannot be a visible row (visibleSessionIds requires it).
 */
function sidebarShowsStatusDot(summary, id, archivedSet) {
  if (summary === null || typeof summary !== 'object') return false;
  if (summary.origin === 'subagent' || summary.origin === 'side') return false;
  if (summary.blank === true) return false;
  if (archivedSet.has(id)) return false;
  return true;
}

/**
 * Derive per-session display entries from the Client data shapes:
 * sessionsList (SessionListState-like), statuses (uiSession:sessionStatus snapshot),
 * and archivedSessionIds (registry-global archive set).
 *
 * Sessions are `sessionsList.ids` (Host list membership) **filtered to the rows
 * whose left-sidebar status dot DSH actually renders**: origin 'subagent' and
 * 'side' are excluded, every blank row is excluded (even the selected blank,
 * which has no status dot), and archived rows are excluded regardless of the
 * archived filter. Missing summaries are excluded. Subagent catalog children
 * are not rows; they are counted only toward their parent's running activity
 * using DSH's exact rule:
 *   (statuses.get(child.id)?.running ?? list.byId[child.id]?.running) === true.
 *
 * @param {{ sessionsList?: object, statuses?: Map|object|Iterable, archivedSessionIds?: Iterable|Set }} [input]
 * @returns {{ id: string, kind: string, state: number, archived: boolean, running: boolean, runningSubagentCount: number }[]}
 */
function deriveSessionDisplayList(input) {
  const source = input !== null && typeof input === 'object' ? input : {};
  const sessionsList = source.sessionsList !== null && typeof source.sessionsList === 'object' ? source.sessionsList : {};
  const byId = sessionsList.byId !== null && typeof sessionsList.byId === 'object' ? sessionsList.byId : {};
  const projections = sessionsList.projectionsBySession !== null && typeof sessionsList.projectionsBySession === 'object'
    ? sessionsList.projectionsBySession
    : {};
  const statuses = source.statuses;
  const isStatusMap = statuses !== null && typeof statuses === 'object' && typeof statuses.get === 'function';
  const statusRecord = !isStatusMap && statuses !== null && typeof statuses === 'object' ? statuses : null;
  const getStatus = (id) => {
    if (isStatusMap) return statuses.get(id);
    if (statusRecord !== null && Object.prototype.hasOwnProperty.call(statusRecord, id)) return statusRecord[id];
    return undefined;
  };
  const archivedSet = toIdSet(source.archivedSessionIds);
  const ids = Array.isArray(sessionsList.ids) ? sessionsList.ids : [];
  const result = [];
  for (const id of ids) {
    if (typeof id !== 'string') continue;
    const rawSummary = byId[id];
    const summary = rawSummary !== null && typeof rawSummary === 'object' ? rawSummary : undefined;
    if (!sidebarShowsStatusDot(summary, id, archivedSet)) continue;
    const status = getStatus(id);
    const statusObj = status !== null && typeof status === 'object' ? status : null;
    const effectiveRunning = statusObj !== null && statusObj.running !== undefined && statusObj.running !== null
      ? statusObj.running === true
      : (summary !== undefined && summary.running === true);
    const projection = projections[id];
    const catalog = projection !== null && typeof projection === 'object'
      && projection.values !== null && typeof projection.values === 'object'
      ? projection.values.subagentCatalog
      : undefined;
    let runningSubagentCount = 0;
    if (Array.isArray(catalog)) {
      for (const child of catalog) {
        const childId = child !== null && typeof child === 'object' ? child.id : undefined;
        if (typeof childId !== 'string') continue;
        const childStatus = getStatus(childId);
        const childStatusObj = childStatus !== null && typeof childStatus === 'object' ? childStatus : null;
        const childSummary = byId[childId] !== null && typeof byId[childId] === 'object' ? byId[childId] : undefined;
        const childRunning = childStatusObj !== null && childStatusObj.running !== undefined && childStatusObj.running !== null
          ? childStatusObj.running === true
          : (childSummary !== undefined && childSummary.running === true);
        if (childRunning) runningSubagentCount += 1;
      }
    }
    const archived = archivedSet.has(id);
    const kind = deriveDisplayKind(statusObj, {
      archived,
      running: effectiveRunning,
      runningSubagentCount,
    });
    const state = KIND_TO_STATE[kind];
    result.push({
      id,
      kind,
      state,
      archived,
      running: effectiveRunning,
      runningSubagentCount,
    });
  }
  return result;
}

/**
 * Full workspace adapter: per-session display plus globally aggregated state.
 * @param {{ sessionsList?: object, statuses?: Map|object|Iterable, archivedSessionIds?: Iterable|Set }} [input]
 * @returns {{ state: number, kind: string, perSession: Array<{ id: string, kind: string, state: number, archived: boolean, running: boolean, runningSubagentCount: number }> }}
 */
function deriveWorkspaceLightState(input) {
  const perSession = deriveSessionDisplayList(input);
  let state = STATE_ID.IDLE;
  let bestRank = PRIORITY_RANK[state];
  for (const row of perSession) {
    const rank = PRIORITY_RANK[row.state];
    if (rank < bestRank) {
      state = row.state;
      bestRank = rank;
    }
  }
  return { state, kind: STATE_TO_KIND[state], perSession };
}

/** Convenience wrapper returning only the aggregated numeric state. */
function computeWorkspaceState(input) {
  return deriveWorkspaceLightState(input).state;
}

/**
 * Deduplication helper for Host-side sending.
 * Returns null when the aggregated state equals the last sent state; otherwise
 * returns the next state to send. When previous is null/undefined the next state
 * is sent (including 0, to sync an initially idle lamp).
 * Throws RangeError when next is not a valid STATE_ID integer (0..6).
 * @param {number|null|undefined} previous
 * @param {number} next
 * @returns {number | null}
 */
function pickStateToSend(previous, next) {
  if (!isStateId(next)) {
    throw new RangeError('pickStateToSend: next must be a valid STATE_ID integer (0..6), got ' + String(next));
  }
  return previous === next ? null : next;
}

  const api = Object.freeze({
    STATE_ID, DISPLAY_KIND, KIND_TO_STATE, STATE_TO_KIND, PRIORITY_ORDER, isStateId, kindToState, deriveDisplayKind, deriveDisplayState, aggregateSessionKinds, aggregateSessionStates, aggregateSessions, deriveSessionDisplayList, deriveWorkspaceLightState, computeWorkspaceState, pickStateToSend
  });
  global.Mk9SessionState = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
