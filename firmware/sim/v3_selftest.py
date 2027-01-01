from __future__ import annotations
from common import Recorder
from v3_reference import HtmlReferenceModel, LOCKED, expected_steady_patterns, smooth_ease, weight_levels_to_8bit

def _imm(state, anim_ms=0.0):
    m = HtmlReferenceModel()
    m.set_state_immediate(state, anim_ms)
    return m

def _f5_8(vals):
    return list(vals[4:8])

def _c(label, ok, got=None, expected=None):
    return (label + (' got=%r expected=%r' % (got, expected) if not ok else ''), bool(ok))

def _agg(rec, name, checks, detail=''):
    bad = [label for label, ok in checks if not ok]
    rec.check(name, not bad, 'failed: ' + '; '.join(bad) + (' | ' + detail if detail else '') if bad else detail)

def selftest_v3_reference():
    rec = Recorder('v3-reference')
    pats = expected_steady_patterns()
    _agg(rec, 'v3 steady-state patterns use F5-F8 50/80/80/50 (unread, error A/B, approval, plan)', [_c('unread', pats['unread'][4:8] == [128, 204, 204, 128], pats['unread'][4:8], [128, 204, 204, 128]), _c('error A', [pats['error_a'][i] for i in (4, 6)] == [128, 204], [pats['error_a'][i] for i in (4, 6)], [128, 204]), _c('error B', [pats['error_b'][i] for i in (5, 7)] == [204, 128], [pats['error_b'][i] for i in (5, 7)], [204, 128]), _c('approval peak', pats['approval_peak'][4:8] == [128, 204, 204, 128], pats['approval_peak'][4:8], [128, 204, 204, 128]), _c('approval valley', pats['approval_valley'][4:8] == [19, 31, 31, 19], pats['approval_valley'][4:8], [19, 31, 31, 19]), _c('plan peak', pats['plan_peak'][4:8] == [61, 98, 98, 61], pats['plan_peak'][4:8], [61, 98, 98, 61])])
    m = HtmlReferenceModel()
    m.set_state_immediate(1)
    m.advance_anim(90.0)
    t90 = m.render().table8[:4]
    m = HtmlReferenceModel()
    m.set_state_immediate(1)
    m.advance_anim(720.0)
    t720 = m.render().table8[:4]
    _agg(rec, 'v3 running keeps weights 30/80/80/30 and unchanged t=90/t=720 frames', [_c('running weights', LOCKED['running_weights'] == (0.3, 0.8, 0.8, 0.3), LOCKED['running_weights'], (0.3, 0.8, 0.8, 0.3)), _c('t=90 F1..F4', t90 == [68, 0, 0, 0], t90, [68, 0, 0, 0]), _c('t=720 F1..F4', t720 == [77, 204, 204, 89], t720, [77, 204, 204, 89])])
    checks = []
    for anim, want in ((0.0, [0, 0, 0, 0]), (1000.0, [128, 204, 204, 128]), (2500.0, [128, 204, 204, 128])):
        got = _f5_8(_imm(5, anim).render().table8)
        checks.append(_c('unread anim %s' % anim, got == want, got, want))
    for anim in (250.0, 500.0):
        rise = smooth_ease(anim / 1000.0)
        exp = weight_levels_to_8bit([0, 0, 0, 0, 0.5 * rise, 0.8 * rise, 0.8 * rise, 0.5 * rise, 0, 0, 0, 0])[4:8]
        got = _f5_8(_imm(5, anim).render().table8)
        checks.append(_c('unread anim %s' % anim, got == exp, got, exp))
    _agg(rec, 'v3 unread rises by smoothEase(anim/1000) and holds steady 128/204/204/128 after 1000 anim ms', checks)
    checks = []
    for st, anim, want in ((2, 0.0, [19, 31, 31, 19]), (2, 1200.0, [128, 204, 204, 128]), (3, 0.0, [9, 15, 15, 9]), (3, 1200.0, [61, 98, 98, 61]), (4, 600.0, [128, 204, 204, 128]), (4, 1200.0, [19, 31, 31, 19])):
        got = _f5_8(_imm(st, anim).render().table8)
        checks.append(_c('state %d anim %s' % (st, anim), got == want, got, want))
    _agg(rec, 'v3 approval/plan/answer breathing peaks and valleys match locked F5-F8 weights', checks)
    checks = []
    for t, want in ((0.0, [128, 0, 204, 0]), (219.9, [128, 0, 204, 0]), (220.0, [0, 204, 0, 128]), (440.0, [128, 0, 204, 0])):
        got = _f5_8(_imm(6, t).render().table8)
        checks.append(_c('error anim %s' % t, got == want, got, want))
    _agg(rec, 'v3 error alternates F5/F7 and F6/F8 on 220 anim-ms boundaries', checks)
    m = _imm(5, 1500.0)
    snap = list(m.last_visible)
    snap8 = weight_levels_to_8bit(snap)
    changed = m.request_state(2)
    fr0 = m.render()
    _agg(rec, 'v3 transition request starts at elapsed 0 from the visible snapshot (target state, anim reset)', [_c('snapshot is unread steady', _f5_8(snap8) == [128, 204, 204, 128], _f5_8(snap8), [128, 204, 204, 128]), _c('request returns changed', changed is True, changed, True), _c('target state / anim / elapsed', (m.state, m.anim_ms, m.transition['elapsed']) == (2, 0.0, 0.0), (m.state, m.anim_ms, m.transition['elapsed']), (2, 0.0, 0.0)), _c('elapsed0 frame equals snapshot', fr0.table8 == snap8, fr0.table8, snap8), _c('elapsed0 phase', fr0.transition_phase == 'full', fr0.transition_phase, 'full')])
    m.advance(250.0)
    ft = smooth_ease(250.0 / 1000.0)
    exp250 = weight_levels_to_8bit([snap[k] + (1.0 - snap[k]) * ft for k in range(12)])
    got250 = m.render().table8
    m.advance(250.0)
    ft = smooth_ease(0.5)
    exp500 = weight_levels_to_8bit([snap[k] + (1.0 - snap[k]) * ft for k in range(12)])
    got500 = m.render().table8
    _agg(rec, 'v3 transition full phase interpolates snapshot -> 1.0 by smoothEase(elapsed/1000) at 250/500ms', [_c('+250ms', got250 == exp250, got250, exp250), _c('+250ms dark keys lifted', all((0 <= exp250[k] <= 255 for k in range(12))) and exp250[0] > 0 and (exp250[1] > 0) and (exp250[4] > 128), exp250, 'all keys in range, dark keys lifted'), _c('+500ms', got500 == exp500, got500, exp500)])
    m.advance(500.0)
    fr1000 = m.render()
    _agg(rec, 'v3 transition full phase ends at real 1000ms; fade starts at all 255', [_c('phase/table', (fr1000.transition_phase, fr1000.table8) == ('fade', [255] * 12), (fr1000.transition_phase, fr1000.table8), ('fade', [255] * 12))])
    m.advance(500.0)
    got1500 = m.render().table8
    m.advance(450.0)
    ft = 1.0 - smooth_ease(950.0 / 1000.0)
    exp1950 = weight_levels_to_8bit([ft] * 12)
    got1950 = m.render().table8
    _agg(rec, 'v3 transition fade is synchronous and follows 1-smoothEase(elapsed-1000)', [_c('+1500ms all 128', got1500 == [128] * 12, got1500, [128] * 12), _c('+1950ms near dark', got1950 == exp1950, got1950, exp1950)])
    m.advance(42.0)
    fr1992 = m.render()
    _agg(rec, 'v3 transition is still active at elapsed 1992ms', [_c('phase/still active', fr1992.transition_phase == 'fade' and m.transition is not None, (fr1992.transition_phase, m.transition is not None), ('fade', True))])
    m.advance(8.0)
    fr2000 = m.render()
    m.advance(8.0)
    _agg(rec, 'v3 transition ends at 2000ms, renders target at anim 0, then target advances +7.2 anim ms per 8ms', [_c('2000ms target', (fr2000.transition_phase, fr2000.anim_ms, m.state, fr2000.table8) == ('none', 0.0, 2, pats['approval_valley']), (fr2000.transition_phase, fr2000.anim_ms, m.state, fr2000.table8), ('none', 0.0, 2, pats['approval_valley'])), _c('overlay cleared', m.transition is None, m.transition is not None, False), _c('+8ms anim', round(m.anim_ms, 6) == 7.2, round(m.anim_ms, 6), 7.2)])
    m = _imm(6, 0.0)
    m.request_state(0)
    start_ok = m.state == 0 and m.transition is not None and (_f5_8(weight_levels_to_8bit(m.last_visible)) == [128, 0, 204, 0])
    m.advance(500.0)
    t500 = m.render().table8
    m.advance(500.0)
    t1000 = m.render().table8
    m.advance(1000.0)
    t2000 = m.render().table8
    _agg(rec, 'v3 transition to idle runs full 1000ms + fade 1000ms even from a visible state and ends all dark', [_c('start', start_ok, start_ok, True), _c('+500ms all keys >0', all((v > 0 for v in t500)), t500, 'all keys > 0'), _c('+1000ms all 255', t1000 == [255] * 12, t1000, [255] * 12), _c('+2000ms idle dark', m.transition is None and all((b == 0 for b in t2000)), (m.transition is not None, t2000[:6]), (False, 'all zero'))])
    checks = []
    for setup in ('steady_unread', 'full_mid', 'fade_mid'):
        if setup == 'steady_unread':
            m = _imm(5, 1500.0)
        else:
            m = _imm(0, 0.0)
            m.request_state(5)
            m.advance(500.0 if setup == 'full_mid' else 1500.0)
        before_state, before_overlay = (m.state, m.transition is not None)
        changed = m.request_state(1)
        fr = m.render()
        checks.append(_c(setup + ' direct/t0/dark', changed is True and before_state != 1 and (setup == 'steady_unread' or before_overlay) and (m.transition is None) and (m.state == 1) and (m.anim_ms == 0.0) and (fr.table8 == [0] * 12), (changed, before_state, m.transition is not None, m.state, m.anim_ms, fr.table8), 'changed/state=1/no overlay/t=0/dark'))
        m.advance(16.0)
        fr = m.render()
        checks.append(_c(setup + ' +16ms', fr.table8[1:] == [0] * 11 and fr.table8[0] > 0 and (m.anim_ms == 16.0 * 0.9), (fr.table8, m.anim_ms), 'only F1 lit, anim=14.4'))
    _agg(rec, 'v3 switching to running from steady/full-overlay/fade-overlay is always direct t=0 and starts fill from zero', checks)
    m = _imm(5, 1500.0)
    m.request_state(6)
    m.advance(500.0)
    cur = list(m.last_visible)
    cur_tbl = weight_levels_to_8bit(cur)
    changed = m.request_state(0)
    fr = m.render()
    _agg(rec, 'v3 retarget during overlay restarts at elapsed 0 from the current visible snapshot', [_c('latest target/t0/snapshot', changed is True and m.state == 0 and (m.transition is not None) and (m.transition['elapsed'] == 0.0) and (fr.table8 == cur_tbl) and (fr.transition_phase == 'full'), (changed, m.state, m.transition, fr.table8[:6]), 'state 0, elapsed 0, frame=snapshot, full')])
    m.advance(500.0)
    ft = smooth_ease(0.5)
    exp500 = weight_levels_to_8bit([cur[k] + (1.0 - cur[k]) * ft for k in range(12)])
    got500 = m.render().table8
    m.advance(500.0)
    got1000 = m.render().table8
    m.advance(500.0)
    got1500 = m.render().table8
    m.advance(500.0)
    got2000 = m.render().table8
    _agg(rec, 'v3 retarget full ramp: +500ms interpolation, +1000ms all 255, +1500ms 128, +2000ms idle dark', [_c('+500ms', got500 == exp500, got500, exp500), _c('+1000ms', got1000 == [255] * 12, got1000, [255] * 12), _c('+1500ms', got1500 == [128] * 12, got1500, [128] * 12), _c('+2000ms', m.transition is None and m.state == 0 and all((b == 0 for b in got2000)), (m.transition is not None, m.state, got2000[:6]), (False, 0, 'all zero'))])
    m = _imm(6, 0.0)
    m.request_state(2)
    m.advance(1500.0)
    m.request_state(5)
    m.advance(2000.0)
    fr = m.render()
    first = (m.state, fr.anim_ms, _f5_8(fr.table8))
    m.advance(500.0)
    rise = smooth_ease(500.0 * 0.9 / 1000.0)
    exp = weight_levels_to_8bit([0, 0, 0, 0, 0.5 * rise, 0.8 * rise, 0.8 * rise, 0.5 * rise, 0, 0, 0, 0])
    got = m.render().table8
    _agg(rec, 'v3 retarget to unread: overlay ends at anim 0 and unread rises at 0.9x speed', [_c('+2s dark t=0', first == (5, 0.0, [0, 0, 0, 0]), first, (5, 0.0, [0, 0, 0, 0])), _c('+500ms rise', got == exp, got, exp)])
    checks = []
    m = _imm(5, 1500.0)
    before = (m.state, m.anim_ms, m.transition, list(m.last_visible))
    checks.append(_c('steady unread', m.request_state(5) is False and (m.state, m.anim_ms, m.transition, list(m.last_visible)) == before))
    m = _imm(1, 40.0)
    before = (m.state, m.anim_ms, list(m.run_since), list(m.last_visible))
    checks.append(_c('running', m.request_state(1) is False and (m.state, m.anim_ms, list(m.run_since), list(m.last_visible)) == before))
    m = _imm(0, 0.0)
    m.request_state(6)
    m.advance(500.0)
    before = (m.state, m.anim_ms, m.transition['elapsed'], list(m.transition['snapshot']), list(m.last_visible))
    checks.append(_c('during overlay', m.request_state(6) is False and (m.state, m.anim_ms, m.transition['elapsed'], list(m.transition['snapshot']), list(m.last_visible)) == before))
    m = _imm(0, 0.0)
    m.request_state(6)
    m.advance(500.0)
    checks.append(_c('different target changes', m.request_state(5) is True))
    _agg(rec, 'v3 same-state writes are pure no-ops (steady, running, overlay) and a different target still changes', checks)
    checks = []
    for bad in (7, 8, 127, 255, -1):
        m = _imm(5, 1500.0)
        checks.append(_c('state %s' % bad, m.request_state(bad) is False and m.state == 5, (m.state,), 5))
    _agg(rec, 'v3 out-of-range state writes are ignored', checks)
    m = _imm(5, 0.0)
    entry_ok = (m.transition is None, _f5_8(m.render().table8)) == (True, [0, 0, 0, 0])
    m.advance(500.0)
    rise = smooth_ease(500.0 * 0.9 / 1000.0)
    exp = weight_levels_to_8bit([0, 0, 0, 0, 0.5 * rise, 0.8 * rise, 0.8 * rise, 0.5 * rise, 0, 0, 0, 0])
    got = m.render().table8
    _agg(rec, 'v3 mode12 entry renders unread directly at t=0 and rises at 0.9x (anim 450ms after 500ms real)', [_c('entry t=0 dark, no overlay', entry_ok, entry_ok, True), _c('+500ms', got == exp, got, exp)])
    _agg(rec, 'v3 unread rise completes at real 1000/0.9 = 1111.11ms', [_c('real time', abs(1000.0 / 0.9 - 1111.1111111) < 1e-06, round(1000.0 / 0.9, 4), 1111.1111111), _c('anim 1111 steady', _f5_8(_imm(5, 1111.0).render().table8) == [128, 204, 204, 128], _f5_8(_imm(5, 1111.0).render().table8), [128, 204, 204, 128])])
    return rec
if __name__ == '__main__':
    rec = selftest_v3_reference()
    for r in rec.items:
        if r.status not in ('PASS', 'INFO'):
            print(r.status, '|', r.name, '|', r.detail)
    print(rec.summary())
    raise SystemExit(1 if rec.failed else 0)
