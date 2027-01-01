from __future__ import annotations
import statistics
from common import Recorder
from v2_machine import V2Layout, V2Machine
from v2_timeline import V2Timeline
from v3_reference import (HtmlReferenceModel, LOCKED, expected_steady_patterns, pattern_to_internal_table)
from v3_reference import HtmlReferenceModel as V3Ref
TICK_MS = 8
SP_TICK = 0x86
PWM_STUB = 0x4412
TICK_RET = 0x3A0A
PATS = expected_steady_patterns()
PAT_UNREAD = PATS["unread"]
PAT_ERR_A = PATS["error_a"]
PAT_ERR_B = PATS["error_b"]
TABLE_UNREAD = pattern_to_internal_table(PAT_UNREAD)
TABLE_ERR_A = pattern_to_internal_table(PAT_ERR_A)
TABLE_ERR_B = pattern_to_internal_table(PAT_ERR_B)
def _outside_f12_zero(table):
    return all(b == 0 for i, b in enumerate(table) if i < 2 or i > 13)
def _outcome_checks(rec, prefix, recs, tol, steps_max=8000):
    if not recs:
        rec.fail(prefix + ": records present", "no records")
        return
    bad_kind = [r for r in recs if r.outcome_kind != "returned"]
    bad_stub = [r for r in recs if r.stub_hits != [PWM_STUB]]
    bad_sp = [r for r in recs if r.sp_after != SP_TICK]
    bad_steps = [r for r in recs if not (20 <= r.steps <= steps_max)]
    bad_shape = [r for r in recs if not _outside_f12_zero(r.got_table)]
    rec.check(prefix + ": every tick returns via 0x4412 RET to 0x3A0A with one stub hit, original SP and steps within 20..%d" % steps_max,
              not bad_kind and not bad_stub and not bad_sp and not bad_steps,
              "kind=%d stub=%d sp=%d steps=%d max_steps=%d" % (len(bad_kind), len(bad_stub), len(bad_sp), len(bad_steps), max(r.steps for r in recs)))
    rec.check(prefix + ": table bytes outside F1-F12 (indices 2..13) are zero", not bad_shape, "bad=%d" % len(bad_shape))
    worst = max(recs, key=lambda r: r.max_diff)
    rec.check(prefix + ": machine vs v3 HTML reference per-channel max diff <= %d" % tol, worst.max_diff <= tol, "maxdiff=%d at t=%d got=%s exp=%s" % (worst.max_diff, worst.time_ms, worst.got12, worst.exp12))
    rec.info(prefix + ": quantization stats", "n=%d maxdiff=%d mean_maxdiff=%.2f worst_t=%d" % (len(recs), worst.max_diff, statistics.mean(r.max_diff for r in recs), worst.time_ms))
def _timeline(image):
    return V2Timeline(image, tick_ms=TICK_MS, ref_class=V3Ref)
def _mode_entry_state(image, state):
    tl = _timeline(image)
    tl.tick(False)  # t=8ms: mode12 off, no table writes
    tl.command(state)  # state latched while engine inactive
    entry = tl.tick(True)  # t=16ms: mode12 entry, direct t=0 render
    return tl, entry
def _from_idle(image, state, n):
    tl = _timeline(image)
    tl.tick(True)  # t=8 mode entry idle
    tl.command(state)
    recs = tl.ticks(n)  # first is state-change tick at t=16
    return tl, recs
def _anim_t(tl):
    x = tl.machine.sim.xram
    L = tl.L
    return x[L.anim_t_lo_addr] | (x[L.anim_t_hi_addr] << 8)
def _centroid(v):
    s = sum(v)
    return (sum(i * x for i, x in enumerate(v)) / s) if s else None
def test_poweron_idle(rec, image):
    m = V2Machine(image)
    m.power_on(mask_fill=0xA5, mode12=False)
    rec.eq("v3 power-on default state byte is 0", m.state_byte(), 0)
    rec.check("v3 power-on mask untouched before first tick (canary intact)", m.mask_table() == bytes([0xA5]) * 126)
    tl = _timeline(image)
    first = tl.tick(True)
    recs = [first] + tl.ticks(5)
    p = "v3 idle[0] power-on"
    _outcome_checks(rec, p, recs, 0)
    rec.eq(p + ": first tick is mode-12 entry at t=8", (first.time_ms, first.phase, first.mode12), (8, "mode-enter", True))
    rec.check(p + ": state stays 0, engine active, eng_state=0, no transition", all(r.machine_flags.get("state") == 0 and r.machine_flags.get("mode_active") == 1 and r.machine_flags.get("eng_state") == 0 and r.machine_flags.get("trans_active") == 0 for r in recs), str(recs[0].machine_flags))
    rec.check(p + ": all 126 table bytes zero on every idle tick", all(all(b == 0 for b in r.got_table) for r in recs))
    rec.eq(p + ": idle reference difference", max(r.max_diff for r in recs), 0)
def test_weights_new_breath(rec, image):
    for state, name, peak_ref, valley_ref in ((2, "approval", 204, 31), (3, "plan", 98, 15), (4, "answer", 204, 31)):
        tl, entry = _mode_entry_state(image, state)
        recs = [entry] + tl.ticks(760)
        p = "v3 state%d %s (mode entry direct)" % (state, name)
        _outcome_checks(rec, p, recs, 6)
        rec.check(p + ": mode entry is direct t=0 (no transition)", entry.phase == "mode-enter" and entry.machine_flags.get("trans_active") == 0 and entry.machine_flags.get("eng_state") == state)
        rec.check(p + ": only F5-F8 nonzero on every tick", all(r.got12[:4] == [0, 0, 0, 0] and r.got12[8:] == [0, 0, 0, 0] for r in recs))
        rec.check(p + ": symmetric pairs F5=F8 and F6=F7 within 1 count", all(abs(r.got12[4] - r.got12[7]) <= 1 and abs(r.got12[5] - r.got12[6]) <= 1 for r in recs))
        f6 = [r.got12[5] for r in recs]
        tail = f6[20:]
        mx, mn = max(tail), min(tail)
        rec.check(p + ": F6 peak %d within 3 counts of new-weight %d" % (mx, peak_ref), abs(mx - peak_ref) <= 3, "max=%d" % mx)
        rec.check(p + ": F6 valley %d within 3 counts of new-weight %d" % (mn, valley_ref), abs(mn - valley_ref) <= 3, "min=%d" % mn)
        starts = []
        prev = False
        for r in recs:
            cur = r.got12[5] >= mx - 1
            if cur and not prev:
                starts.append(r.time_ms)
            prev = cur
        diffs = [starts[i + 1] - starts[i] for i in range(len(starts) - 1)]
        period_ms = (2400.0 if state in (2, 3) else 1200.0) / 0.9
        need = 1 if state in (2, 3) else 2
        rec.check(p + ": peak-to-peak period ~%.2f ms real (anim period / 0.9), tolerance 16ms" % period_ms, len(diffs) >= need and all(abs(d - period_ms) <= 16 for d in diffs), "peak_starts=%s diffs=%s" % (starts, diffs))
        if state == 2:
            wraps = [r for r in recs if r.time_ms % 1000 == 0]
            rec.check(p + ": 1ms counter wrap ticks (t%1000==0) render normally", len(wraps) >= 5 and all(r.outcome_kind == "returned" and r.max_diff <= 6 and r.steps < 8000 for r in wraps), "wrap_times=%s" % [r.time_ms for r in wraps])
def test_unread_rise(rec, image):
    tl, entry = _mode_entry_state(image, 5)
    recs = [entry] + tl.ticks(165)
    p = "v3 unread rise from mode12 entry"
    _outcome_checks(rec, p, recs, 3)
    rec.check(p + ": entry tick state5 t=0 is dark (rise=0, no overlay)", entry.phase == "mode-enter" and all(b == 0 for b in entry.got_table) and entry.machine_flags.get("trans_active") == 0 and entry.machine_flags.get("eng_state") == 5)
    rec.check(p + ": only F5-F8 ever nonzero (F1-F4/F9-F12 zero)", all(r.got12[:4] == [0, 0, 0, 0] and r.got12[8:] == [0, 0, 0, 0] for r in recs))
    f6 = [r.got12[5] for r in recs]
    rec.check(p + ": F6 rises monotonically from 0 to steady (no flicker)", all(f6[i] <= f6[i + 1] for i in range(len(f6) - 1)) and f6[0] == 0, "first=%s last=%s" % (f6[:6], f6[-6:]))
    steady = [r for r in recs if r.got12 == PAT_UNREAD and r.got_table == TABLE_UNREAD]
    rec.check(p + ": unread steady frames equal 128/204/204/128 on F5-F8 and rest zero", len(steady) >= 20, "steady_n=%d sample=%s" % (len(steady), steady[0].got12 if steady else None))
    if steady:
        first_steady = steady[0]
        rec.eq(p + ": first steady tick occurs 139 ticks = 1112ms real after entry (1000 anim ms / 0.9, 8ms ticks)", first_steady.time_ms - entry.time_ms, 1112)
        rec.check(p + ": just before steady, F6 is still below 204 (age<1000 anim ms)", any(0 < r.got12[5] < 204 for r in recs if r.time_ms < first_steady.time_ms), "f6_head=%s" % f6[:10])
        rec.eq(p + ": steady F6 value", first_steady.got12[5], 204)
    rec.check(p + ": state byte/eng_state stay 5", all(r.machine_flags.get("state") == 5 and r.machine_flags.get("eng_state") == 5 for r in recs))
    wraps = [r for r in recs if r.time_ms % 1000 == 0]
    rec.check(p + ": unread rise crosses 1ms counter wrap (t=1000) normally", len(wraps) >= 1 and all(r.max_diff <= 3 for r in wraps), "wrap_t=%s" % [r.time_ms for r in wraps])
    tl2, r2 = _from_idle(image, 5, 400)
    p2 = "v3 unread via idle transition"
    sc = r2[0]
    _outcome_checks(rec, p2, r2, 3)
    rec.eq(p2 + ": transition state-change tick t=16, overlay active at elapsed 0", (sc.time_ms, sc.phase, sc.machine_flags.get("trans_active"), sc.machine_flags.get("eng_state")), (16, "state-change", 1, 5))
    rec.check(p2 + ": target unread t=0 occurs at change+2000ms and is dark (all-zero table)", all(b == 0 for b in next(r for r in r2 if r.time_ms == sc.time_ms + 2000).got_table))
    steady2 = [r for r in r2 if r.got12 == PAT_UNREAD and r.got_table == TABLE_UNREAD]
    rec.check(p2 + ": unread steady reached after 2000ms transition + 1112ms rise (total 3112ms real)", bool(steady2) and steady2[0].time_ms - sc.time_ms == 3112, "first_steady_rel=%s" % ((steady2[0].time_ms - sc.time_ms) if steady2 else None))
    rec.check(p2 + ": no steady unread frame before change+3112ms", all(r.got12 != PAT_UNREAD for r in r2 if r.time_ms < sc.time_ms + 3112))
def test_error(rec, image):
    tl, entry = _mode_entry_state(image, 6)
    recs = [entry] + tl.ticks(500)
    p = "v3 state6 error (mode entry direct)"
    _outcome_checks(rec, p, recs, 3)
    rec.check(p + ": only F5-F8 nonzero", all(r.got12[:4] == [0, 0, 0, 0] and r.got12[8:] == [0, 0, 0, 0] for r in recs))
    rec.check(p + ": every frame is exactly phase A [F5=128,F7=204] or phase B [F6=204,F8=128]", all(r.got12 == PAT_ERR_A or r.got12 == PAT_ERR_B for r in recs), "first=%s" % recs[0].got12)
    rec.check(p + ": both phases observed", any(r.got12 == PAT_ERR_A for r in recs) and any(r.got12 == PAT_ERR_B for r in recs))
    rec.check(p + ": mode entry state6 shows phase A at t=0", entry.got12 == PAT_ERR_A)
    seq = []
    for r in recs:
        k = tuple(r.got12[4:8])
        if not seq or seq[-1][0] != k:
            seq.append([k, 1])
        else:
            seq[-1][1] += 1
    interior = [n for _, n in seq[1:-1]]
    rec.check(p + ": phase run lengths 30-31 ticks (220 anim ms / 0.9 / 8ms = 30.56)", len(interior) >= 8 and all(30 <= n <= 31 for n in interior), "runs=%s" % [n for _, n in seq])
    rec.check(p + ": no all-dark gap between error phases", all(any(v > 0 for v in r.got12) for r in recs))
def _check_transition(rec, p, recs, sc, tol=3, prev12=None):
    rel = lambda r: r.time_ms - sc.time_ms
    _outcome_checks(rec, p, recs, tol)
    trans = [r for r in recs if rel(r) < 2000]
    full = [r for r in trans if rel(r) < 1000]
    fade = [r for r in trans if rel(r) >= 1000]
    timing_bad = []
    if not (len(trans) == 250 and all(r.machine_flags.get("trans_active") == 1 and r.machine_flags.get("trans_elapsed") == rel(r) for r in trans) and trans[0].time_ms == sc.time_ms and trans[-1].time_ms == sc.time_ms + 1992):
        timing_bad.append("trans n=%d active/elapsed bad=%d" % (len(trans), sum(1 for r in trans if r.machine_flags.get("trans_active") != 1 or r.machine_flags.get("trans_elapsed") != rel(r))))
    if not (len(full) == 125 and rel(full[0]) == 0 and rel(full[-1]) == 992):
        timing_bad.append("full n=%d %s..%s" % (len(full), rel(full[0]) if full else None, rel(full[-1]) if full else None))
    if not (len(fade) == 125 and rel(fade[0]) == 1000 and rel(fade[-1]) == 1992):
        timing_bad.append("fade n=%d %s..%s" % (len(fade), rel(fade[0]) if fade else None, rel(fade[-1]) if fade else None))
    rec.check(p + ": transition active for 250 real ticks (full 125 at elapsed 0..992, fade 125 at 1000..1992), trans_active=1 and elapsed=real ms", not timing_bad, "; ".join(timing_bad))
    if prev12 is None:
        prev12 = full[0].got12
    mono_full = all(all(full[i + 1].got12[k] >= full[i].got12[k] for k in range(12)) for i in range(len(full) - 1))
    mono_fade = all(all(fade[i + 1].got12[k] <= fade[i].got12[k] for k in range(12)) for i in range(len(fade) - 1))
    full_bad = []
    if full[0].got12 != list(prev12):
        full_bad.append("first=%s snapshot=%s" % (full[0].got12, list(prev12)))
    if not mono_full:
        full_bad.append("not nondecreasing")
    if not (fade[0].got12 == [255] * 12 and all(b == 255 for b in fade[0].got_table[2:14])):
        full_bad.append("elapsed1000=%s" % fade[0].got12)
    rec.check(p + ": full phase starts at snapshot, every key nondecreasing, at elapsed 1000ms all 12 keys are 255", not full_bad, "; ".join(full_bad))
    fade_bad = []
    if not all(len(set(r.got12)) == 1 for r in fade):
        fade_bad.append("not synchronous")
    if not mono_fade:
        fade_bad.append("not nonincreasing")
    if not (trans[-1].machine_flags.get("trans_active") == 1 and max(trans[-1].got12) <= 3):
        fade_bad.append("elapsed1992 last=%s active=%s" % (trans[-1].got12, trans[-1].machine_flags.get("trans_active")))
    if not all(r.machine_flags.get("anim_t") == 0 for r in trans):
        fade_bad.append("anim_t nonzero on %d ticks" % sum(1 for r in trans if r.machine_flags.get("anim_t") != 0))
    rec.check(p + ": fade phase is synchronous/nonincreasing, 1992ms still active and <=3, target animation frozen at anim_t=0", not fade_bad, "; ".join(fade_bad))
    after = [r for r in recs if rel(r) >= 2000]
    rec.check(p + ": transition ends exactly at change+2000ms real (not scaled by 0.9), then stays inactive", len(after) >= 1 and after[0].time_ms - sc.time_ms == 2000 and after[0].machine_flags.get("trans_active") == 0 and all(r.machine_flags.get("trans_active") == 0 for r in after), "first_after=%s" % (after[0].time_ms - sc.time_ms if after else None))
    return full, fade, after
def test_transitions(rec, image):
    tl, recs = _from_idle(image, 5, 320)
    sc = recs[0]
    p = "v3 transition idle->unread"
    rec.eq(p + ": state-change tick at t=16, target 5, overlay starts", (sc.time_ms, sc.phase, sc.desired_state, sc.machine_flags.get("eng_state"), sc.machine_flags.get("trans_active"), sc.machine_flags.get("trans_elapsed")), (16, "state-change", 5, 5, 1, 0))
    full, fade, after = _check_transition(rec, p, recs, sc, tol=3, prev12=[0] * 12)
    rec.check(p + ": full-bright ramp from all-zero snapshot keeps all 12 keys equal each tick", all(len(set(r.got12)) == 1 for r in full))
    mid_full = next(r for r in full if r.time_ms - sc.time_ms == 504)
    rec.check(p + ": at +504ms real all 12 keys (including F1-F4/F9-F12) are bright ~129", all(100 <= v <= 160 for v in mid_full.got12), "table=%s" % mid_full.got12)
    mid_fade = next(r for r in fade if r.time_ms - sc.time_ms == 1504)
    rec.check(p + ": at +1504ms real all 12 keys are mid-fade ~128", all(100 <= v <= 160 for v in mid_fade.got12), "table=%s" % mid_fade.got12)
    tgt = next(r for r in recs if r.time_ms - sc.time_ms == 2000)
    rec.check(p + ": target unread starts at t=0 (anim_t=0) with dark frame; no overlay remains", tgt.machine_flags.get("trans_active") == 0 and tgt.machine_flags.get("eng_state") == 5 and tgt.machine_flags.get("anim_t") == 0 and all(b == 0 for b in tgt.got_table), "flags=%s" % tgt.machine_flags)
    rec.check(p + ": unread rise has started by end of run (F6>0, still below 204, only F5-F8)", recs[-1].got12[5] > 0 and recs[-1].got12[5] < 204 and recs[-1].got12[:4] == [0, 0, 0, 0] and recs[-1].got12[8:] == [0, 0, 0, 0], "last=%s" % recs[-1].got12)
    tl, entry = _mode_entry_state(image, 5)
    tl.ticks(160)  # steady unread
    prev_table = tl.machine.mask_table()
    prev12 = list(prev_table[2:14])
    tl.command(2)
    recs = tl.ticks(300)
    sc = recs[0]
    p = "v3 transition unread->approval"
    rec.eq(p + ": state-change tick target 2 with overlay elapsed 0", (sc.phase, sc.desired_state, sc.machine_flags.get("eng_state"), sc.machine_flags.get("trans_active"), sc.machine_flags.get("trans_elapsed")), ("state-change", 2, 2, 1, 0))
    rec.eq(p + ": transition elapsed0 frame equals previous visible unread table exactly", sc.got12, prev12)
    full, fade, after = _check_transition(rec, p, recs, sc, tol=3, prev12=prev12)
    f504 = next(r for r in full if r.time_ms - sc.time_ms == 504)
    rec.check(p + ": +504ms full phase lifts formerly dark keys and increases lit keys toward 255", all(f504.got12[k] > 0 for k in (0, 1, 2, 3, 8, 9, 10, 11)) and all(f504.got12[k] > prev12[k] for k in range(12)) and max(f504.got12) < 255, "got=%s prev=%s" % (f504.got12, prev12))
    tgt = next(r for r in recs if r.time_ms - sc.time_ms == 2000)
    valley2 = PATS["approval_valley"]
    rec.check(p + ": at change+2000ms target approval starts at t=0 valley (F5-F8 ~19/31/31/19), not full-bright", max(abs(a - b) for a, b in zip(tgt.got12, valley2)) <= 3 and tgt.got12[:4] == [0, 0, 0, 0] and tgt.got12[8:] == [0, 0, 0, 0], "got=%s exp=%s" % (tgt.got12, valley2))
    rec.check(p + ": target breathing starts from zero phase state (anim_t=0) and first post-end tick stays only F5-F8", tgt.machine_flags.get("anim_t") == 0 and next(r for r in recs if r.time_ms - sc.time_ms == 2008).got12[:4] == [0, 0, 0, 0] and next(r for r in recs if r.time_ms - sc.time_ms == 2008).got12[8:] == [0, 0, 0, 0])
    tl, recs = _from_idle(image, 6, 260)
    sc = recs[0]
    p = "v3 transition idle->error"
    full, fade, after = _check_transition(rec, p, recs, sc, tol=3, prev12=[0] * 12)
    tgt = next(r for r in recs if r.time_ms - sc.time_ms == 2000)
    rec.check(p + ": at +2000ms target error starts at t=0 phase A [F5=128,F7=204], overlay gone", tgt.machine_flags.get("trans_active") == 0 and tgt.machine_flags.get("eng_state") == 6 and tgt.got12 == PAT_ERR_A and tgt.machine_flags.get("anim_t") == 0, "got=%s flags=%s" % (tgt.got12, tgt.machine_flags))
    rec.check(p + ": after target start only F5-F8 nonzero", all(r.got12[:4] == [0, 0, 0, 0] and r.got12[8:] == [0, 0, 0, 0] for r in after))
    tl, entry = _mode_entry_state(image, 5)
    tl.ticks(160)
    prev_table = tl.machine.mask_table()
    prev12 = list(prev_table[2:14])
    tl.command(0)
    recs = tl.ticks(300)
    sc = recs[0]
    p = "v3 transition unread->idle(0)"
    full, fade, after = _check_transition(rec, p, recs, sc, tol=3, prev12=prev12)
    rec.check(p + ": target idle ends overlay with all 126 table bytes zero and stays dark", len(after) >= 40 and all(all(b == 0 for b in r.got_table) for r in after), "n=%d sample=%s" % (len(after), after[0].got12 if after else None))
    rec.check(p + ": target idle anim_t=0 at transition end", all(r.machine_flags.get("anim_t") == 0 for r in after))
def test_retarget(rec, image):
    tl = _timeline(image)
    tl.tick(True)
    tl.command(5)
    r0 = tl.ticks(70)
    prev = r0[-1]
    rec.eq("v3 retarget: before retarget overlay in full phase at elapsed 552ms", (prev.machine_flags.get("trans_active"), prev.machine_flags.get("trans_elapsed"), prev.machine_flags.get("eng_state")), (1, 552, 5))
    tl.command(2)
    recs = tl.ticks(300)
    sc = recs[0]
    p = "v3 retarget full-phase unread->approval"
    rec.eq(p + ": next tick restarts overlay at elapsed 0 for target 2 (anim_t=0)", (sc.time_ms - prev.time_ms, sc.phase, sc.desired_state, sc.machine_flags.get("eng_state"), sc.machine_flags.get("trans_active"), sc.machine_flags.get("trans_elapsed"), sc.machine_flags.get("anim_t")), (8, "state-change", 2, 2, 1, 0, 0))
    rec.check(p + ": retarget snapshot equals current visible full-phase frame (elapsed0 frame identical to previous tick)", sc.got_table == prev.got_table, "got=%s prev=%s" % (sc.got12, prev.got12))
    full, fade, after = _check_transition(rec, p, recs, sc, tol=3, prev12=list(prev.got_table[2:14]))
    tgt = next(r for r in recs if r.time_ms - sc.time_ms == 2000)
    rec.check(p + ": latest target approval enters at retarget+2000ms t=0 valley; error/old target never shown", max(abs(a - b) for a, b in zip(tgt.got12, PATS["approval_valley"])) <= 3 and tgt.got12[:4] == [0, 0, 0, 0] and tgt.got12[8:] == [0, 0, 0, 0] and tgt.machine_flags.get("eng_state") == 2, "got=%s flags=%s" % (tgt.got12, tgt.machine_flags))
    rec.check(p + ": state byte remains latest target 2", all(r.machine_flags.get("state") == 2 for r in recs))
    tl = _timeline(image)
    tl.tick(True)
    tl.command(2)
    r0 = tl.ticks(190)
    prev = r0[-1]
    rec.eq("v3 retarget: before retarget overlay in fade phase at elapsed 1512ms, all keys ~mid-fade", (prev.machine_flags.get("trans_active"), prev.machine_flags.get("trans_elapsed"), len(set(prev.got12))), (1, 1512, 1))
    tl.command(6)
    recs = tl.ticks(300)
    sc = recs[0]
    p = "v3 retarget fade-phase approval->error"
    rec.eq(p + ": next tick restarts overlay at elapsed 0 for target 6", (sc.time_ms - prev.time_ms, sc.phase, sc.desired_state, sc.machine_flags.get("eng_state"), sc.machine_flags.get("trans_active"), sc.machine_flags.get("trans_elapsed"), sc.machine_flags.get("anim_t")), (8, "state-change", 6, 6, 1, 0, 0))
    rec.check(p + ": retarget snapshot equals current visible fade frame (elapsed0 identical to previous tick)", sc.got_table == prev.got_table, "got=%s prev=%s" % (sc.got12, prev.got12))
    full, fade, after = _check_transition(rec, p, recs, sc, tol=3, prev12=list(prev.got_table[2:14]))
    rec.check(p + ": full ramp restarts from mid-fade snapshot (all keys equal and nondecreasing to 255 at +1000ms)", all(len(set(r.got12)) == 1 for r in full) and all(all(full[i + 1].got12[k] >= full[i].got12[k] for k in range(12)) for i in range(len(full) - 1)), "first=%s last=%s" % (full[0].got12, full[-1].got12))
    tgt = next(r for r in recs if r.time_ms - sc.time_ms == 2000)
    rec.check(p + ": latest target error enters at retarget+2000ms t=0 phase A exactly", tgt.machine_flags.get("trans_active") == 0 and tgt.machine_flags.get("eng_state") == 6 and tgt.got12 == PAT_ERR_A and tgt.machine_flags.get("anim_t") == 0, "got=%s flags=%s" % (tgt.got12, tgt.machine_flags))
def test_running_direct(rec, image):
    def setup_idle():
        tl = _timeline(image); tl.tick(True); return tl
    def setup_state(s):
        tl, entry = _mode_entry_state(image, s); tl.ticks(5); return tl
    def setup_unread():
        tl, entry = _mode_entry_state(image, 5); tl.ticks(160); return tl
    def setup_mid_full():
        tl = _timeline(image); tl.tick(True); tl.command(5); tl.ticks(70); return tl
    def setup_mid_fade():
        tl = _timeline(image); tl.tick(True); tl.command(5); tl.ticks(190); return tl
    setups = [("idle steady", setup_idle), ("state2 breathing", lambda: setup_state(2)),
              ("state6 error", lambda: setup_state(6)), ("unread steady", setup_unread),
              ("mid full-bright transition", setup_mid_full), ("mid fade transition", setup_mid_fade)]
    for label, fn in setups:
        tl = fn()
        prev_t = tl.records[-1].time_ms if tl.records else None
        prev_flags = tl.records[-1].machine_flags if tl.records else None
        tl.command(1)
        recs = tl.ticks(50)
        p = "v3 direct running from " + label
        first = recs[0]
        rec.check(p + ": next tick switches directly to state 1 with overlay cleared, anim_t=0", first.phase == "state-change" and first.desired_state == 1 and first.machine_flags.get("state") == 1 and first.machine_flags.get("eng_state") == 1 and first.machine_flags.get("trans_active") == 0 and first.machine_flags.get("anim_t") == 0, "flags=%s" % first.machine_flags)
        rec.check(p + ": first running frame is t=0 all dark (no full-bright or fade overlay)", all(b == 0 for b in first.got_table), "got=%s" % first.got12)
        if prev_t is not None:
            rec.eq(p + ": running state-change tick immediately follows the command tick", first.time_ms - prev_t, 8)
            if prev_flags and prev_flags.get("trans_active") == 1:
                rec.check(p + ": previous transition was active and is now cleared", first.machine_flags.get("trans_active") == 0 and first.machine_flags.get("trans_elapsed") == 0)
        _outcome_checks(rec, p, recs, 30)
        rec.check(p + ": running fill visibly starts from zero (F1/F2 progress, later channels remain dark)", any(r.got12[0] > 0 for r in recs[2:]) and recs[0].got12 == [0] * 12, "last=%s" % recs[-1].got12)
def test_running_long(rec, image):
    tl = _timeline(image)
    tl.tick(True)
    tl.command(1)
    recs = tl.ticks(900)
    p = "v3 running 900 ticks (window/weights unchanged)"
    _outcome_checks(rec, p, recs, 30)
    t0 = recs[0].time_ms
    rec.eq(p + ": first record is direct running state-change at t=16 (overlay inactive)", (t0, recs[0].phase, recs[0].machine_flags.get("trans_active"), recs[0].got12), (16, "state-change", 0, [0] * 12))
    first_leg = next(r for r in recs if r.machine_flags.get("run_mode") == 1)
    rec.eq(p + ": fill lasts 800ms real (720 anim ms / 0.9) before leg starts", first_leg.time_ms - t0, 800)
    firstpos = {i: next((r.time_ms for r in recs if r.got12[i] > 0), None) for i in range(4)}
    rec.check(p + ": F2/F3/F4 light-up starts every 200ms real (180 anim ms / 0.9, running weights 30/80/80/30)", firstpos[1] is not None and firstpos[2] - firstpos[1] == 200 and firstpos[3] - firstpos[2] == 200, "first_positive=%s" % firstpos)
    legseq = []
    for r in recs:
        v = r.machine_flags.get("run_leg")
        if not legseq or legseq[-1] != v:
            legseq.append(v)
    rec.check(p + ": leg sequence reaches first leg 0, reverse leg 1, forward leg 2", legseq[:3] == [0, 1, 2], "legseq=%s" % legseq)
    diffs = [r.max_diff for r in recs]
    l1s = [sum(abs(a - b) for a, b in zip(r.got12, r.exp12)) for r in recs]
    supp = [len(set(i for i, v in enumerate(r.got12) if v > 0) ^ set(i for i, v in enumerate(r.exp12) if v > 0)) for r in recs]
    cents = [abs(_centroid(r.got12) - _centroid(r.exp12)) for r in recs if _centroid(r.got12) is not None and _centroid(r.exp12) is not None]
    worst = max(recs, key=lambda r: r.max_diff)
    rec.check(p + ": per-frame channel error <= 30 counts", max(diffs) <= 30, "max=%d at t=%d got=%s exp=%s" % (worst.max_diff, worst.time_ms, worst.got12, worst.exp12))
    rec.check(p + ": mean per-frame max error <= 9 and mean L1 <= 18", statistics.mean(diffs) <= 9 and statistics.mean(l1s) <= 18, "mean_max=%.2f mean_L1=%.2f" % (statistics.mean(diffs), statistics.mean(l1s)))
    rec.check(p + ": per-frame L1 error <= 70", max(l1s) <= 70, "max_L1=%d" % max(l1s))
    rec.check(p + ": support XOR <= 1 key on every tick", max(supp) <= 1, "max_support_xor=%d" % max(supp))
    rec.check(p + ": centroid diff <= 0.25 key", max(cents) <= 0.25, "max_centroid=%.3f" % max(cents))
    rec.check(p + ": inhale peak on F2/F3 reaches 240..246 counts (running weights still 30/80/80/30)", 240 <= max(r.got12[1] for r in recs) <= 246 and 240 <= max(r.got12[2] for r in recs) <= 246, "F2max=%d F3max=%d" % (max(r.got12[1] for r in recs), max(r.got12[2] for r in recs)))
    def dark_runs(getter):
        runs = []
        start = None
        for i, r in enumerate(recs):
            dark = all(v == 0 for v in getter(r))
            if dark and start is None:
                start = i
            if not dark and start is not None:
                runs.append((start, i - 1, (start + i - 1) / 2.0))
                start = None
        return runs
    got_dark = [x for x in dark_runs(lambda r: r.got12) if x[0] >= 20 and x[1] - x[0] + 1 >= 3]
    exp_dark = [x for x in dark_runs(lambda r: r.exp12) if x[0] >= 20 and x[1] - x[0] + 1 >= 3]
    rec.check(p + ": at least two all-dark slide-out windows after start (right x=12 / left x=-4), each >=3 ticks", len(got_dark) >= 2, "got_dark=%s" % [(a, b) for a, b, _ in got_dark])
    rec.check(p + ": each machine all-dark window overlaps reference within 16 ticks", len(got_dark) >= 2 and all(any(abs(c - ec) <= 16.0 for _, _, ec in exp_dark) for _, _, c in got_dark), "got_centers=%s exp_centers=%s" % ([round(c, 1) for _, _, c in got_dark], [round(c, 1) for _, _, c in exp_dark]))
    rec.info(p + ": quantization summary", "maxdiff=%d mean_maxdiff=%.2f maxL1=%d meanL1=%.2f max_support_xor=%d max_centroid=%.3f max_steps=%d" % (max(diffs), statistics.mean(diffs), max(l1s), statistics.mean(l1s), max(supp), max(cents), max(r.steps for r in recs)))
def test_same_state_noop(rec, image):
    def run(mut):
        tl = _timeline(image)
        outs = []
        tl.tick(False)
        tl.command(5)
        tl.tick(True)  # mode entry state5 t=0
        for i in range(160):
            if mut and i in (5, 30, 80, 120):
                outs.append(tl.command(5, tracking=True))
            tl.tick(True)
        tl.command(6)
        for i in range(260):
            if mut and i in (2, 50, 120, 180):
                outs.append(tl.command(6, tracking=True))
            tl.tick(True)
        tl.command(1)
        for i in range(100):
            if mut and i in (1, 5, 30, 70):
                outs.append(tl.command(1, tracking=True))
            tl.tick(True)
        return tl, outs
    ctrl, _ = run(False)
    test, outs = run(True)
    p = "v3 same-state no-op"
    rec.eq(p + ": both runs have the same tick count", len(test.records), len(ctrl.records))
    def key(r):
        return (r.time_ms, r.phase, r.got_table, r.exp_table, tuple(sorted(r.machine_flags.items())), r.ref_anim_ms, r.ref_transition_elapsed, r.ref_state)
    mism = [i for i, (a, b) in enumerate(zip(ctrl.records, test.records)) if key(a) != key(b)]
    rec.check(p + ": frames/flags/clocks identical to control on all %d ticks while injecting redundant writes in unread rise, transition, and running" % len(ctrl.records), not mism, "mismatch ticks=%s" % mism[:12])
    rec.check(p + ": 12 redundant same-state 0x53 writes (state 5 during rise, 6 during overlay, 1 during running) return via 0x42F0 with zero XRAM writes", len(outs) == 12 and all(o.kind == "returned" and o.pc == 0x3F22 and not o.xram_writes for o in outs), "n=%d bad=%d" % (len(outs), sum(1 for o in outs if not (o.kind == "returned" and o.pc == 0x3F22 and not o.xram_writes))))
def test_mode12_gating(rec, image):
    L = V2Layout()
    engine_scope = set(range(L.mask_addr, L.mask_addr + L.mask_len)) | set(range(0x0C80, 0x0CE0))
    off_allow = {L.mode_active_addr, L.trans_active_addr}
    tl = _timeline(image)
    off = tl.ticks(3, mode12=False, tracking=True)
    p = "v3 mode12 off at power-on"
    rec.check(p + ": 0x08CF canary untouched while mode12 off", all(r.got_table == bytes([0xA5]) * 126 for r in off))
    rec.check(p + ": mode_active stays 0 and state byte stays 0", all(r.machine_flags.get("mode_active") == 0 and r.machine_flags.get("state") == 0 for r in off))
    rec.check(p + ": off ticks only write mode_active/trans_active zeros (0x0C81/0x0C85)", all(set(r.xram_writes) <= off_allow for r in off), "writes=%s" % [r.xram_writes for r in off])
    cmdoff = tl.command(5, tracking=True)
    rec.check(p + ": 0x53 while mode12 off only latches state byte 0x0C80", cmdoff.kind == "returned" and sorted(set(a for a, _ in cmdoff.xram_writes)) == [L.state_addr] and tl.machine.state_byte() == 5, "writes=%s state=%d" % (cmdoff.xram_writes, tl.machine.state_byte()))
    off2 = tl.tick(False, tracking=True)
    rec.check(p + ": changed state while off still does not write 0x08CF", off2.got_table == bytes([0xA5]) * 126 and off2.machine_flags.get("state") == 5 and off2.machine_flags.get("mode_active") == 0)
    on = tl.tick(True, tracking=True)
    p2 = "v3 mode12 entry with latched state5"
    rec.eq(p2 + ": entry tick is mode-enter, no overlay, anim_t=0", (on.phase, on.desired_state, on.machine_flags.get("mode_active"), on.machine_flags.get("eng_state"), on.machine_flags.get("trans_active"), on.machine_flags.get("anim_t")), ("mode-enter", 5, 1, 5, 0, 0))
    rec.check(p2 + ": entry tick immediately overwrites canary with unread t=0 dark frame (rise=0)", all(b == 0 for b in on.got_table), "got=%s" % on.got12)
    rec.check(p2 + ": entry tick writes within mask+engine scope only", set(on.xram_writes) <= engine_scope, "outside=%s" % sorted(set(on.xram_writes) - engine_scope))
    after = tl.ticks(14)
    _outcome_checks(rec, p2 + " rise", after, 3)
    rec.check(p2 + ": only F5-F8 nonzero during rise; F6 grows from 0, still below steady 204", all(r.got12[:4] == [0, 0, 0, 0] and r.got12[8:] == [0, 0, 0, 0] for r in after) and after[-1].got12[5] > 0 and after[-1].got12[5] < 204, "last=%s" % after[-1].got12)
    tl = _timeline(image)
    tl.tick(True)
    tl.command(2)
    r0 = tl.ticks(70)  # mid full-bright phase
    prev_table = tl.machine.mask_table()
    prev_elapsed = r0[-1].machine_flags.get("trans_elapsed")
    rec.check("v3 mode12 exit test setup: mid full-bright transition active", r0[-1].machine_flags.get("trans_active") == 1 and 0 < prev_elapsed < 1000, "elapsed=%s" % prev_elapsed)
    off = tl.ticks(3, mode12=False, tracking=True)
    p3 = "v3 mode12 exit during transition"
    rec.check(p3 + ": off ticks leave 0x08CF frozen at last visible table", all(r.got_table == prev_table for r in off))
    rec.check(p3 + ": off ticks cancel transition (trans_active=0) and mode_active=0", all(r.machine_flags.get("mode_active") == 0 and r.machine_flags.get("trans_active") == 0 for r in off))
    rec.check(p3 + ": off ticks write only mode_active/trans_active zeros", all(set(r.xram_writes) <= off_allow for r in off), "writes=%s" % [r.xram_writes for r in off])
    rec.check(p3 + ": state byte remains target 2 while off", all(r.machine_flags.get("state") == 2 for r in off))
    tl.machine.sim.xram[L.mask_addr:L.mask_addr + L.mask_len] = bytes([0x5A]) * L.mask_len  # simulated 0x36B0 reload
    on2 = tl.tick(True, tracking=True)
    p4 = "v3 mode12 re-entry after exit during transition"
    rec.eq(p4 + ": mode-enter direct state2 t=0; no overlay and anim_t=0", (on2.phase, on2.machine_flags.get("mode_active"), on2.machine_flags.get("eng_state"), on2.machine_flags.get("trans_active"), on2.machine_flags.get("trans_elapsed"), on2.machine_flags.get("anim_t")), ("mode-enter", 1, 2, 0, 0, 0))
    valley2 = PATS["approval_valley"]
    rec.check(p4 + ": entry tick overwrites reloaded 0x5A mask and renders approval t=0 valley directly (no full-bright/fade)", max(abs(a - b) for a, b in zip(on2.got12, valley2)) <= 3 and on2.got12[:4] == [0, 0, 0, 0] and on2.got12[8:] == [0, 0, 0, 0] and all(b != 0x5A for b in on2.got_table), "got=%s exp=%s" % (on2.got12, valley2))
    rec.check(p4 + ": re-entry writes within mask+engine scope", set(on2.xram_writes) <= engine_scope, "outside=%s" % sorted(set(on2.xram_writes) - engine_scope))
    after2 = tl.ticks(20)
    _outcome_checks(rec, p4 + " breathing resumed", after2, 6)
    rec.check(p4 + ": breathing resumes from t=0 (only F5-F8 nonzero)", all(r.got12[:4] == [0, 0, 0, 0] and r.got12[8:] == [0, 0, 0, 0] for r in after2))
def test_timebase_rules(rec, image):
    L = V2Layout()
    tl, entry = _mode_entry_state(image, 1)
    recs = tl.ticks(30)
    last = recs[-1]
    m = tl.machine
    before = bytes(m.sim.xram)
    anim_before = before[L.anim_t_lo_addr] | (before[L.anim_t_hi_addr] << 8)
    out = m.tick(last.time_ms, mode12=True, tracking=True)
    p = "v3 timebase delta=0"
    rec.eq(p + ": returns via 0x4412 with SP=0x86", (out.kind, out.pc, out.sp), ("returned", 0x3A0A, 0x86))
    wset = set(a for a, _ in out.xram_writes)
    rec.check(p + ": fast path only rewrites last_ms with unchanged values; no render/mask writes", wset <= {L.last_lo_addr, L.last_hi_addr}, "write_addrs=%s" % sorted(wset))
    rec.eq(p + ": XRAM byte-identical after delta=0 tick", bytes(m.sim.xram), before)
    rec.check(p + ": fast path fewer than 100 instructions", out.steps < 100, "steps=%d" % out.steps)
    rec.info(p + ": implementation note", "last_ms rewritten in place at 0x0C83/0x0C84 with unchanged values, then exits without render")
    out2 = m.tick(last.time_ms + 208, mode12=True, tracking=True)
    x = m.sim.xram
    anim_after = x[L.anim_t_lo_addr] | (x[L.anim_t_hi_addr] << 8)
    rec.eq(p + " +208ms stall: animation dv clamped to 90ms (100 real ms * 0.9)", x[L.dv_addr], 90)
    rec.eq(p + " +208ms stall: anim_t advances by exactly 90 virtual ms", (anim_after - anim_before) & 0xFFFF, 90)
    rec.eq(p + " +208ms stall: tick returns via 0x4412 with SP=0x86", (out2.kind, out2.pc, out2.sp), ("returned", 0x3A0A, 0x86))
    tl2 = _timeline(image)
    tl2.tick(True)
    tl2.command(5)
    sc = tl2.tick(True)  # state-change tick elapsed=0, overlay active
    m2 = tl2.machine
    out3 = m2.tick(sc.time_ms + 208, mode12=True, tracking=True)
    x2 = m2.sim.xram
    el = x2[L.trans_elapsed_lo_addr] | (x2[L.trans_elapsed_hi_addr] << 8)
    rec.eq(p + " +208ms stall during transition: transition elapsed advances full 208ms (not clamped, not 0.9x)", el, 208)
    rec.eq(p + " +208ms stall during transition: animation dv=0 and anim_t=0 (frozen during overlay)", (x2[L.dv_addr], x2[L.anim_t_lo_addr] | (x2[L.anim_t_hi_addr] << 8), x2[L.trans_active_addr]), (0, 0, 1))
    rec.eq(p + " +208ms stall during transition: tick returns via 0x4412 with SP=0x86", (out3.kind, out3.pc, out3.sp), ("returned", 0x3A0A, 0x86))
def test_xram_scope(rec, image):
    L = V2Layout()
    allowed = set(range(L.mask_addr, L.mask_addr + L.mask_len)) | set(range(0x0C80, 0x0CE0))
    forbidden = set(range(0x0C00, 0x0C80)) | {0x0AF8, 0x0AF9, 0x0AFA, 0x0AFB, 0x0AFC, 0x1100, 0x1101, 0x1102}
    for state in range(7):
        tl = _timeline(image)
        r0 = tl.tick(True, tracking=True)
        if state != 0:
            tl.command(state)
        rr = tl.ticks(8, tracking=True)
        allw = set()
        for r in [r0] + rr:
            allw.update(r.xram_writes)
        p = "v3 XRAM write scope state %d" % state
        bad = []
        if allw - allowed:
            bad.append("outside=%s" % sorted(allw - allowed))
        if allw & forbidden:
            bad.append("forbidden=%s" % sorted(allw & forbidden))
        if 0x0C80 in allw:
            bad.append("wrote state byte 0x0C80")
        rec.check(p + ": tick writes only mask 0x08CF-0x094C and engine scope 0x0C80-0x0CDF; never timers/report/v1 snapshot/state byte", not bad, "; ".join(bad))
        rec.check(p + ": tracked ticks wrote mask/engine variables", bool(allw & allowed), "write_count=%d" % len(allw))
def run_timeline_suite(image, label="v3-timeline"):
    rec = Recorder(label)
    test_poweron_idle(rec, image)
    test_weights_new_breath(rec, image)
    test_unread_rise(rec, image)
    test_error(rec, image)
    test_transitions(rec, image)
    test_retarget(rec, image)
    test_running_direct(rec, image)
    test_running_long(rec, image)
    test_same_state_noop(rec, image)
    test_mode12_gating(rec, image)
    test_timebase_rules(rec, image)
    test_xram_scope(rec, image)
    return rec
if __name__ == "__main__":
    import sys
    from pathlib import Path
    img = Path(sys.argv[1]).read_bytes()
    rec = run_timeline_suite(img, "v3-timeline")
    for r in rec.items:
        if r.status not in ("PASS", "INFO"):
            print(r.status, "|", r.name, "|", r.detail)
    print(rec.summary())
    raise SystemExit(1 if rec.failed else 0)
