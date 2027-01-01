'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const tests = [];
const test = (name, fn) => tests.push({ name, fn });
(async () => {
  const root = path.join(__dirname, '..');
  const core = await import(pathToFileURL(path.join(root, 'status-core.js')).href);
  const { STATE_ID, PRIORITY_ORDER } = core;
  const kindOf = (status, options) => core.deriveDisplayKind(status, options);
  const stateOf = (status, options) => core.deriveDisplayState(status, options);
  const light = ({ ids = ['a'], byId, statuses = new Map(), archived = [], projections = {} } = {}) =>
    core.deriveWorkspaceLightState({
      sessionsList: {
        ids,
        byId: byId ?? Object.fromEntries(ids.map(id => [id, { id, running: false }])),
        phase: 'ready',
        projectionsBySession: projections,
      },
      statuses,
      archivedSessionIds: archived,
    });
  test('state tables, priority order, kind mapping and isStateId', () => {
    assert.deepEqual({ ...STATE_ID }, {
      IDLE: 0, RUNNING: 1, WAITING_APPROVAL: 2, WAITING_PLAN_REVIEW: 3,
      WAITING_ANSWER: 4, UNREAD_COMPLETED: 5, UNREAD_FAILED: 6,
    });
    assert.ok(Object.isFrozen(STATE_ID));; assert.deepEqual([...PRIORITY_ORDER], [4, 2, 3, 6, 5, 1, 0]);; assert.ok(Object.isFrozen(PRIORITY_ORDER));; assert.equal(new Set(PRIORITY_ORDER).size, 7);
    for (const [kind, state] of Object.entries(core.KIND_TO_STATE)) {
      assert.equal(core.STATE_TO_KIND[state], kind);; assert.equal(core.kindToState(kind), state);; assert.equal(core.isStateId(state), true);
    }
    assert.equal(core.kindToState('nope'), undefined);
    for (const bad of [-1, 7, 1.5, '1', NaN]) assert.equal(core.isStateId(bad), false, String(bad));
  });
  test('per-session precedence: pending > running/subagent > unread > idle; archived and malformed inputs', () => {
    for (const status of [undefined, null, {}, { running: false }, { completionUnread: false }, { completionFailed: true }, { pendingInteraction: null }, { pendingInteraction: { kind: 'unknown' } }, 42, 'running']) {
      assert.equal(kindOf(status), 'idle'); assert.equal(stateOf(status), 0);
    }
    assert.equal(stateOf({ running: true }), 1);; assert.equal(stateOf({ running: false }, { running: true }), 1);; assert.equal(stateOf({ running: true }, { running: false }), 0);
    for (const [kind, state] of [['approval', 2], ['plan-review', 3], ['question', 4]]) {
      const loaded = { running: true, completionUnread: true, completionFailed: true, pendingInteraction: { kind } };
      assert.equal(stateOf(loaded), state); assert.equal(stateOf({ pendingInteraction: { kind } }), state);
    }
    assert.equal(kindOf({ pendingInteraction: { kind: 'custom' }, running: true, completionUnread: true }), 'running');; assert.equal(stateOf({ completionUnread: true }), 5);; assert.equal(stateOf({ completionUnread: true, completionFailed: true }), 6);; assert.equal(stateOf({ completionFailed: true }), 0);; assert.equal(stateOf({ completionUnread: true }, { runningSubagentCount: 2 }), 1);; assert.equal(stateOf({ completionUnread: true }, { runningSubagentCount: 0 }), 5);; assert.equal(stateOf({ pendingInteraction: { kind: 'approval' } }, { runningSubagentCount: 3 }), 2);; assert.equal(kindOf({ completionUnread: true }, { archived: true }), 'idle');; assert.equal(stateOf({ running: true, completionUnread: true }, { archived: true }), 1);; assert.equal(stateOf({ pendingInteraction: { kind: 'question' } }, { archived: true }), 4);; assert.equal(stateOf({ archived: true, completionUnread: true, completionFailed: true }), 0);
  });

  test('aggregateSessionKinds: inputs, kind/state mapping, priority chain and all 128 subsets', () => {
    for (const empty of [[], new Set(), undefined, null, '', {}, 0, 7, 'nope', NaN]) assert.equal(core.aggregateSessionKinds(empty), 0);
    for (const [kind, state] of Object.entries(core.KIND_TO_STATE)) {
      assert.equal(core.aggregateSessionKinds([kind]), state);; assert.equal(core.aggregateSessionKinds(kind), state);; assert.equal(core.aggregateSessionKinds([state]), state);; assert.equal(core.aggregateSessionKinds(state), state);
    }
    assert.equal(core.aggregateSessionKinds(new Set([1, 6, 2])), 2);; assert.equal(core.aggregateSessionKinds([-1, 7, 1.5, NaN, 'nope', null, undefined, {}]), 0);; assert.equal(core.aggregateSessionKinds([1, 6]), 6);; assert.equal(core.aggregateSessionKinds([0, 1]), 1);; assert.equal(core.aggregateSessionStates([5, 6]), 6);; assert.equal(core.aggregateSessionStates(undefined), 0);
    const ordered = [['question', 4], ['approval', 2], ['plan-review', 3], ['unread-failed', 6], ['unread-completed', 5], ['running', 1]];
    for (let i = 0; i < ordered.length; i++) {
      const rest = ordered.slice(i).map(entry => entry[0]);
      assert.equal(core.aggregateSessionKinds(rest), ordered[i][1], 'suffix from ' + ordered[i][0]);; assert.equal(core.aggregateSessionKinds([...rest, 'idle']), ordered[i][1]);; assert.equal(core.aggregateSessionKinds([...rest].reverse()), ordered[i][1]);
    }
    assert.equal(core.aggregateSessionKinds(['idle']), 0);; assert.equal(Object.keys(core.KIND_TO_STATE).length, 7)
  });
  test('aggregateSessions: empty/Map/object/iterable, priority chain, archived and subagent fallback', () => {
    for (const empty of [undefined, null, new Map(), [], {}, new Set()]) assert.equal(core.aggregateSessions(empty), 0);
    const mk = over => ({ running: false, completionUnread: false, completionFailed: false, ...over });
    const all = new Map([
      ['q', mk({ pendingInteraction: { kind: 'question' } })],
      ['ap', mk({ pendingInteraction: { kind: 'approval' } })],
      ['pr', mk({ pendingInteraction: { kind: 'plan-review' } })],
      ['fa', mk({ completionUnread: true, completionFailed: true })],
      ['un', mk({ completionUnread: true })],
      ['ru', mk({ running: true })],
      ['id', mk({})],
    ]);
    assert.equal(core.aggregateSessions(all), 4);
    all.delete('q'); assert.equal(core.aggregateSessions(all), 2);
    all.delete('ap'); assert.equal(core.aggregateSessions(all), 3);
    all.delete('pr'); assert.equal(core.aggregateSessions(all), 6);
    all.delete('fa'); assert.equal(core.aggregateSessions(all), 5);
    all.delete('un'); assert.equal(core.aggregateSessions(all), 1);
    all.delete('ru'); assert.equal(core.aggregateSessions(all), 0);
    assert.equal(core.aggregateSessions({ a: { running: true }, b: { completionUnread: true, completionFailed: true } }), 6);; assert.equal(core.aggregateSessions([{ running: true }, { pendingInteraction: { kind: 'approval' } }]), 2);; assert.equal(core.aggregateSessions([{ id: 'a', running: true, completionUnread: true, completionFailed: true }]), 1);; assert.equal(core.aggregateSessions(new Set([{ completionUnread: true }, { running: true }])), 5);
    const opts = archivedSessionIds => ({ archivedSessionIds });
    assert.equal(core.aggregateSessions(new Map([['a', { completionUnread: true }]]), opts(['a'])), 0);; assert.equal(core.aggregateSessions(new Map([['a', { completionUnread: true, completionFailed: true }]]), opts(['a'])), 0);; assert.equal(core.aggregateSessions(new Map([['a', { running: true, completionUnread: true }]]), opts(['a'])), 1);; assert.equal(core.aggregateSessions(new Map([['a', { pendingInteraction: { kind: 'question' } }]]), opts(['a'])), 4);; assert.equal(core.aggregateSessions(new Map([['a', { completionUnread: true, completionFailed: true }], ['b', { completionUnread: true }]]), opts(new Set(['a']))), 5);; assert.equal(core.aggregateSessions(new Map([['a', { completionUnread: true }], ['b', { pendingInteraction: { kind: 'approval' } }]]), opts(['a'])), 2);; assert.equal(core.aggregateSessions([{ completionUnread: true, archived: true }]), 0);; assert.equal(core.aggregateSessions([{ running: true, archived: true, completionUnread: true }]), 1);; assert.equal(core.aggregateSessions(new Map([['a', { running: false, completionUnread: true }]]), { subagentRunningCounts: { a: 2 } }), 1);; assert.equal(core.aggregateSessions(new Map([['a', { running: false, completionUnread: true }]]), { subagentRunningCounts: new Map([['a', 0]]) }), 5);; assert.equal(core.aggregateSessions({ a: {} }, { sessionsById: { a: { running: true } } }), 1);; assert.equal(core.aggregateSessions({ a: { running: false } }, { sessionsById: { a: { running: true } } }), 0);
  });
  test('adapter: empty inputs, summary fallback, pending kinds and unknown kinds', () => {
    assert.deepEqual(core.deriveWorkspaceLightState(), { state: 0, kind: 'idle', perSession: [] });; assert.deepEqual(light({ ids: [] }), { state: 0, kind: 'idle', perSession: [] });
    const ghost = light({ ids: [], statuses: new Map([['ghost', { running: true }]]) });
    assert.equal(ghost.state, 0);; assert.equal(ghost.perSession.length, 0);; assert.equal(light({ ids: [] }).state, 0);
    assert.deepEqual(light({ statuses: new Map([['a', { running: true }]]), byId: { a: { running: false } } }), {
      state: 1, kind: 'running',
      perSession: [{ id: 'a', kind: 'running', state: 1, archived: false, running: true, runningSubagentCount: 0 }],
    });
    assert.equal(light({ statuses: new Map([['a', {}]]), byId: { a: { running: true } } }).state, 1);; assert.equal(light({ statuses: new Map(), byId: { a: { running: true } } }).state, 1);; assert.equal(light({ statuses: new Map([['a', { running: false }]]), byId: { a: { running: true } } }).state, 0);; assert.equal(light({ statuses: new Map([['a', {}]]), byId: { a: { running: false } } }).state, 0);
    const statusWith = pendingKind => new Map([['a', { running: true, completionUnread: true, completionFailed: true, pendingInteraction: { kind: pendingKind } }]]);
    assert.equal(light({ statuses: statusWith('approval') }).state, 2);; assert.equal(light({ statuses: statusWith('plan-review') }).state, 3);; assert.equal(light({ statuses: statusWith('question') }).state, 4);
    const unknown = light({ statuses: statusWith('mystery') });
    assert.equal(unknown.state, 1);; assert.equal(unknown.perSession[0].kind, 'running');; assert.equal(light({ statuses: new Map([['a', { pendingInteraction: { kind: 'mystery' }, completionUnread: true }]]) }).state, 5);; assert.equal(light({ statuses: new Map([['a', { pendingInteraction: { kind: 'mystery' }, completionUnread: true, completionFailed: true }]]) }).state, 6);; assert.equal(light({ statuses: new Map([['a', {}]]) }).state, 0);
  });
  test('adapter: running subagent catalog children, missing statuses and malformed projections', () => {
    const projections = { a: { values: { subagentCatalog: [{ id: 's1' }, { id: 's2' }] } } };
    let result = light({ byId: { a: { running: false } }, statuses: new Map([['a', { running: false }], ['s1', { running: true }], ['s2', { running: false }]]), projections });
    assert.equal(result.state, 1);; assert.equal(result.perSession.length, 1);; assert.deepEqual(result.perSession[0], { id: 'a', kind: 'running', state: 1, archived: false, running: false, runningSubagentCount: 1 });
    result = light({ byId: { a: { running: false }, s1: { running: true } }, statuses: new Map([['a', { running: false }], ['s1', {}]]), projections });
    assert.equal(result.state, 1);; assert.equal(result.perSession[0].runningSubagentCount, 1);
    result = light({ byId: { a: { running: false } }, statuses: new Map([['a', { running: false }]]), projections });
    assert.equal(result.state, 0);; assert.equal(result.perSession[0].runningSubagentCount, 0);
    result = light({ byId: { a: { running: false }, s1: { running: true } }, statuses: new Map([['a', { running: false }], ['s1', { running: false }], ['s2', { running: false }]]), projections });
    assert.equal(result.state, 0);; assert.equal(result.perSession[0].runningSubagentCount, 0);
    result = light({ byId: { a: { running: false } }, statuses: new Map([['a', { running: false, completionUnread: true, completionFailed: true }], ['s1', { running: true }]]), projections });
    assert.equal(result.state, 1);
    result = light({ byId: { a: { running: false } }, statuses: new Map([['a', { running: false, pendingInteraction: { kind: 'approval' } }], ['s1', { running: true }]]), projections });
    assert.equal(result.state, 2);
    result = light({ byId: { a: { running: false } }, statuses: new Map([['s1', { running: true }]]), projections });
    assert.equal(result.state, 1);; assert.equal(result.perSession[0].running, false);; assert.equal(result.perSession[0].runningSubagentCount, 1);
    for (const p of [{ a: null }, { a: { values: {} } }, { a: { values: { subagentCatalog: [{}, { id: 42 }, null] } } }, { a: { values: { subagentCatalog: 'nope' } } }]) {
      assert.equal(light({ projections: p }).state, 0);
    }
  });
  test('adapter: archived rows and sidebar status-dot filter exclude hidden rows entirely', () => {
    const projections = { a: { values: { subagentCatalog: [{ id: 's1' }] } } };
    const statusesToCheck = [
      { completionUnread: true }, { completionUnread: true, completionFailed: true },
      { running: true, completionUnread: true }, { pendingInteraction: { kind: 'plan-review' } },
      { pendingInteraction: { kind: 'question' } }, { pendingInteraction: { kind: 'approval' } },
    ];
    for (const status of statusesToCheck) {
      const result = light({ archived: ['a'], statuses: new Map([['a', status]]) });
      assert.equal(result.state, 0, JSON.stringify(status));; assert.deepEqual(result.perSession, [], 'archived row has no status dot');
    }
    assert.equal(light({ archived: ['a'], statuses: new Map([['a', { running: false, completionUnread: true }], ['s1', { running: true }]]), projections }).state, 0);
    const mixed = light({ ids: ['a', 'b'], byId: { a: { id: 'a', running: false }, b: { id: 'b', running: false } }, archived: ['a'], statuses: new Map([['a', { completionUnread: true, completionFailed: true }], ['b', { running: true }]]) });
    assert.equal(mixed.state, 1);; assert.deepEqual(mixed.perSession.map(row => row.id), ['b']);
    const hiddenSummaries = [{ id: 'h', origin: 'subagent' }, { id: 'h', origin: 'side' }, { id: 'h', blank: true }, { id: 'h', blank: true, running: true }];
    const statuses = [
      { completionUnread: true }, { completionUnread: true, completionFailed: true }, { running: true, completionUnread: true },
      { pendingInteraction: { kind: 'question' } }, { pendingInteraction: { kind: 'approval' } }, { pendingInteraction: { kind: 'plan-review' } },
    ];
    for (const summary of hiddenSummaries) {
      for (const status of statuses) {
        const result = light({ ids: ['h'], byId: { h: summary }, statuses: new Map([['h', status]]) });
        assert.equal(result.state, 0, JSON.stringify(summary) + ' ' + JSON.stringify(status));; assert.deepEqual(result.perSession, []);
      }
    }
    assert.equal(light({ ids: ['ghost'], byId: {}, statuses: new Map([['ghost', { completionUnread: true }]]) }).state, 0);
    const mixed2 = light({ ids: ['side', 'blank', 'sub', 'ok'], byId: { side: { id: 'side', origin: 'side' }, blank: { id: 'blank', blank: true }, sub: { id: 'sub', origin: 'subagent' }, ok: { id: 'ok', running: false } }, statuses: new Map([['side', { pendingInteraction: { kind: 'question' } }], ['blank', { running: true }], ['sub', { completionUnread: true, completionFailed: true }], ['ok', { running: true }]]) });
    assert.equal(mixed2.state, 1);; assert.deepEqual(mixed2.perSession.map(row => row.id), ['ok']);; assert.equal(light({ ids: ['a'], byId: { a: { id: 'a', origin: 'fork', blank: false } }, statuses: new Map([['a', { completionUnread: true }]]) }).state, 5);; assert.equal(light({ ids: ['a'], byId: { a: { id: 'a' } }, statuses: new Map([['a', { completionUnread: true, completionFailed: true }]]) }).state, 6);
    const hiddenParents = { side: { id: 'side', origin: 'side' }, blank: { id: 'blank', blank: true }, sub: { id: 'sub', origin: 'subagent' } };
    const proj = { side: { values: { subagentCatalog: [{ id: 'child' }] } }, blank: { values: { subagentCatalog: [{ id: 'child' }] } }, sub: { values: { subagentCatalog: [{ id: 'child' }] } } };
    for (const id of ['side', 'blank', 'sub']) {
      assert.equal(light({ ids: [id], byId: { [id]: hiddenParents[id] }, statuses: new Map([['child', { running: true }]]), projections: { [id]: proj[id] } }).state, 0, id);
    }
  });
  test('pickStateToSend: dedupe matrix, initial send and invalid-next RangeError', () => {
    for (let previous = 0; previous <= 6; previous++) {
      for (let next = 0; next <= 6; next++) assert.equal(core.pickStateToSend(previous, next), previous === next ? null : next);
    }
    assert.equal(core.pickStateToSend(undefined, 0), 0);; assert.equal(core.pickStateToSend(null, 0), 0);; assert.equal(core.pickStateToSend(undefined, 4), 4);; assert.equal(core.pickStateToSend(0, 0), null);; assert.equal(core.pickStateToSend(6, 0), 0);; assert.equal(core.pickStateToSend('1', 1), 1);
    for (const bad of [-1, 7, 1.5, NaN, Infinity, -Infinity, '1', null, undefined, {}, []]) {
      assert.throws(() => core.pickStateToSend(undefined, bad), RangeError);
    }
  });
  let passed = 0;
  const failures = [];
  for (const { name, fn } of tests) {
    try {
      await fn();
      passed += 1;
      console.log('ok ' + String(passed).padStart(2, '0') + ' - ' + name);
    } catch (error) {
      failures.push({ name, error });
      console.error('not ok - ' + name);
      console.error(error && error.stack ? error.stack : String(error));
    }
  }
  console.log('');
  console.log(passed + '/' + tests.length + ' tests passed');
  if (failures.length > 0) {
    console.error(failures.length + ' test(s) failed');
    process.exitCode = 1;
  }
})().catch(error => {
  console.error(error && error.stack ? error.stack : error);
  process.exitCode = 1;
});
