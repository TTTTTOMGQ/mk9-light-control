from __future__ import annotations
from dataclasses import dataclass, field
from v3_reference import HtmlReferenceModel, pattern_to_internal_table
from v2_machine import V2Machine, V2Layout, compare_frames

@dataclass
class TickRecord:
    index: int
    time_ms: int
    mode12: bool
    phase: str
    desired_state: int
    outcome_kind: str
    outcome_error: str
    steps: int
    stub_hits: list
    got_table: bytes
    exp_table: bytes
    got12: list
    exp12: list
    max_diff: int
    mismatches: list
    machine_flags: dict = field(default_factory=dict)
    sp_after: int = 0
    xram_writes: list = field(default_factory=list)
    ref_state: int = 0
    ref_anim_ms: float = 0.0
    ref_transition_elapsed: float = None

class V2Timeline:
    """Drive ticks every tick_ms real milliseconds (default 8 ms).
    Alignment follows the builder contract:
      * a 0x53 state byte change is detected by the next tick; that tick sets
        transition elapsed=0, animation t=0 and renders immediately;
      * subsequent ticks advance transition elapsed by delta_real and the
        state animation clock by 0.9 * delta;
      * mode12 entry (mode_active 0 -> 1) resets the engine and renders the
        current state at t=0 with no transition;
      * mode12 off ticks do not write 0x08CF.
    """

    def __init__(self, image, layout=None, tick_ms=8, mask_fill=165, ref_class=None):
        self.L = layout or V2Layout()
        self.machine = V2Machine(image, self.L)
        self.machine.power_on(mask_fill=mask_fill, mode12=False)
        self.ref = (ref_class or HtmlReferenceModel)()
        self.ref_mode_active = False
        self.tick_ms = tick_ms
        self.next_time_ms = tick_ms
        self.records = []
        self.mask_fill = mask_fill
        self.mode12 = False

    def command(self, state, via_hook=True, tracking=False):
        return self.machine.command(state, tracking=tracking, via_hook=via_hook)

    def _flags(self):
        x = self.machine.sim.xram
        L = self.L
        return {'state': x[L.state_addr], 'mode_active': x[L.mode_active_addr], 'eng_state': x[L.eng_state_addr], 'trans_active': x[L.trans_active_addr], 'trans_fade': x[L.trans_fade_addr], 'trans_elapsed': x[L.trans_elapsed_lo_addr] | x[L.trans_elapsed_hi_addr] << 8, 'frac10': x[L.frac10_addr], 'dv': x[L.dv_addr], 'run_mode': x[L.run_mode_addr], 'run_leg': x[L.run_leg_addr], 'run_timer': x[L.run_timer_lo_addr] | x[L.run_timer_hi_addr] << 8, 'err_parity': x[L.err_parity_addr], 'err_ms': x[L.err_ms_addr], 'anim_t': x[L.anim_t_lo_addr] | x[L.anim_t_hi_addr] << 8}

    def tick(self, mode12=True, tracking=False):
        t = self.next_time_ms
        self.next_time_ms += self.tick_ms
        desired = self.machine.state_byte()
        if mode12:
            if not self.ref_mode_active:
                self.ref.set_state_immediate(desired)
                self.ref_mode_active = True
                phase = 'mode-enter'
            elif desired != self.ref.state:
                self.ref.request_state(desired)
                phase = 'state-change'
            else:
                self.ref.advance(self.tick_ms)
                phase = 'advance'
        else:
            self.ref_mode_active = False
            phase = 'mode-off'
        out = self.machine.tick(t, mode12=mode12, tracking=tracking)
        got_table = self.machine.mask_table()
        if mode12:
            exp_table = pattern_to_internal_table(self.ref.render().table8)
            got12 = list(got_table[2:14])
            exp12 = list(exp_table[2:14])
            md, mism = compare_frames(got12, exp12, tol=0)
        else:
            exp_table = bytes([self.mask_fill]) * len(got_table)
            got12 = []
            exp12 = []
            md, mism = (0, [])
        rec = TickRecord(index=len(self.records), time_ms=t, mode12=mode12, phase=phase, desired_state=desired, outcome_kind=out.kind, outcome_error=out.error, steps=out.steps, stub_hits=list(out.stub_hits), got_table=got_table, exp_table=exp_table, got12=got12, exp12=exp12, max_diff=md, mismatches=mism, machine_flags=self._flags(), ref_state=self.ref.state, ref_anim_ms=self.ref.anim_ms, ref_transition_elapsed=None if self.ref.transition is None else self.ref.transition['elapsed'], sp_after=out.sp, xram_writes=sorted(set((a for a, _ in out.xram_writes))))
        self.records.append(rec)
        return rec

    def ticks(self, n, mode12=True, tracking=False):
        return [self.tick(mode12=mode12, tracking=tracking) for _ in range(n)]

    def frames(self):
        return self.records

    def max_diff_segment(self, start, end=None):
        seg = self.records[start:end]
        if not seg:
            return (0, None)
        best = max(seg, key=lambda r: r.max_diff)
        return (best.max_diff, best)

    def flag(self, name):
        return self.records[-1].machine_flags.get(name) if self.records else None

def dump_record(rec, limit=160):
    s = 't=%4d %-12s desired=%d kind=%-8s steps=%-5d diff=%-3d flags=%s' % (rec.time_ms, rec.phase, rec.desired_state, rec.outcome_kind, rec.steps, rec.max_diff, {k: rec.machine_flags.get(k) for k in ('mode_active', 'eng_state', 'trans_active', 'trans_fade', 'trans_elapsed', 'run_mode', 'run_leg', 'err_parity')})
    s += ' got=%s exp=%s' % (rec.got12, rec.exp12)
    return s[:limit + 120]
