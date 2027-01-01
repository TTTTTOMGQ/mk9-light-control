from __future__ import annotations
from dataclasses import dataclass, field
from mcs51 import MCS51, SimError

@dataclass
class V2Layout:
    state_addr: int = 3200
    mask_addr: int = 2255
    mask_len: int = 126
    f_key_base_index: int = 2
    ms_hi_addr: int = 2809
    ms_lo_addr: int = 2810
    sec_hi_addr: int = 2811
    sec_lo_addr: int = 2812
    mode12_byte: int = 34
    mode12_mask: int = 8
    dispatch_entry: int = 23040
    tick_entry: int = 23104
    dispatch_hook: int = 17116
    tick_hook: int = 14855
    pwm_func: int = 17426
    dispatch_ret: int = 16162
    tick_ret: int = 14858
    isp_entry: int = 31488
    mode_active_addr: int = 3201
    eng_state_addr: int = 3202
    last_lo_addr: int = 3203
    last_hi_addr: int = 3204
    trans_active_addr: int = 3205
    trans_fade_addr: int = 3206
    trans_elapsed_lo_addr: int = 3207
    trans_elapsed_hi_addr: int = 3208
    frac10_addr: int = 3209
    gen_pos_lo_addr: int = 3210
    gen_pos_hi_addr: int = 3211
    gen_rem_addr: int = 3212
    run_timer_lo_addr: int = 3213
    run_timer_hi_addr: int = 3214
    run_mode_addr: int = 3215
    run_leg_addr: int = 3216
    err_parity_addr: int = 3217
    err_ms_addr: int = 3218
    dv_addr: int = 3219
    anim_t_lo_addr: int = 3220
    anim_t_hi_addr: int = 3221
    snapshot_addr: int = 3224
    levels_addr: int = 3236
    ages_addr: int = 3248
    scratch_addr: int = 3272
    state_change_write_addrs: tuple = (3200,)
    sp_tick: int = 134
    sp_dispatch: int = 156
    extra_zero_addrs: tuple = ()

@dataclass
class StepOutcome:
    kind: str
    pc: int
    sp: int
    steps: int
    error: str = ''
    stub_hits: list = field(default_factory=list)
    xram_reads: list = field(default_factory=list)
    xram_writes: list = field(default_factory=list)
    sfr_writes: list = field(default_factory=list)
    iram_writes: list = field(default_factory=list)
    xram_before: bytes = b''
    xram_after: bytes = b''
    iram_before: bytes = b''
    iram_after: bytes = b''
    trace: list = field(default_factory=list)

    def changed_xram(self):
        return [a for a in range(len(self.xram_before)) if self.xram_before[a] != self.xram_after[a]]

class V2Machine:

    def __init__(self, image, layout=None, max_steps=400000):
        self.image = bytes(image)
        self.layout = layout or V2Layout()
        self.max_steps = max_steps
        self.sim = None
        self.real_time_ms = 0.0

    def power_on(self, mask_fill=165, mode12=True):
        L = self.layout
        sim = MCS51(self.image)
        sim.xram[:] = bytes(65536)
        sim.iram[:] = bytes(256)
        if mask_fill:
            sim.xram[L.mask_addr:L.mask_addr + L.mask_len] = bytes([mask_fill]) * L.mask_len
        sim.xram[L.state_addr] = 0
        for a in L.extra_zero_addrs:
            sim.xram[a] = 0
        self.sim = sim
        self._set_mode12(mode12)
        self._set_time_ms(0)
        self.real_time_ms = 0.0
        return self

    def _set_mode12(self, flag):
        L = self.layout
        b = self.sim.iram[L.mode12_byte]
        if flag:
            b |= L.mode12_mask
        else:
            b &= ~L.mode12_mask & 255
        self.sim.iram[L.mode12_byte] = b

    def _set_time_ms(self, real_ms):
        L = self.layout
        t = int(real_ms)
        ms = t % 1000
        sec = t // 1000 & 65535
        self.sim.xram[L.ms_hi_addr] = ms >> 8 & 255
        self.sim.xram[L.ms_lo_addr] = ms & 255
        self.sim.xram[L.sec_hi_addr] = sec >> 8 & 255
        self.sim.xram[L.sec_lo_addr] = sec & 255

    def _prep_call(self, sp, ret_addr, entry, acc=0, dptr=0, mode12=None):
        sim = self.sim
        sim.sfr = bytearray(256)
        sim.sfr[129] = sp & 255
        sim.sfr[224] = acc & 255
        sim.sfr[208] = bin(acc & 255).count('1') & 1
        sim.sfr[240] = 85
        sim.sfr[168] = 175
        sim.sfr[160] = 0
        sim.sfr[131] = dptr >> 8 & 255
        sim.sfr[130] = dptr & 255
        if ret_addr is not None:
            sim.iram[sp - 1 & 255] = ret_addr & 255
            sim.iram[sp & 255] = ret_addr >> 8 & 255
        sim.pc = entry
        sim.cur_pc = entry
        sim.reset_logs()
        sim.tracking = True
        if mode12 is not None:
            self._set_mode12(mode12)

    def _run(self, stop_pcs, stub_rets=(), tracking=True):
        sim = self.sim
        sim.tracking = tracking
        if not tracking:
            sim.reset_logs()
            sim.tracking = False
        error = ''
        try:
            reason, pc = sim.run(stop_pcs=stop_pcs, stub_rets=stub_rets, max_steps=self.max_steps)
        except SimError as exc:
            reason, pc, error = ('error', sim.pc, str(exc))
        return (reason, pc, error)

    def dispatch(self, cmd, state=0, via_hook=True, tracking=True):
        """Issue one 0x05 report through the real dispatcher.  Returns StepOutcome."""
        L = self.layout
        sim = self.sim
        sim.xram[4352] = 5
        sim.xram[4353] = cmd & 255
        sim.xram[4354] = state & 255
        if via_hook:
            self._prep_call(L.sp_dispatch, L.dispatch_ret, L.dispatch_hook, acc=5, dptr=4352)
        else:
            self._prep_call(L.sp_dispatch, L.dispatch_ret, L.dispatch_entry, acc=cmd, dptr=4353)
        x0 = bytes(sim.xram)
        i0 = bytes(sim.iram)
        reason, pc, error = self._run({L.dispatch_ret, L.isp_entry}, stub_rets=(), tracking=tracking)
        if reason == 'stop' and pc == L.isp_entry:
            kind = 'isp'
        elif reason == 'stop' and pc == L.dispatch_ret:
            kind = 'returned'
        else:
            kind = reason
        return StepOutcome(kind, pc, sim.sfr[129], sim.steps, error, list(sim.stub_hits), [a for a, _ in sim.xram_reads], [(a, v) for a, v, _ in sim.xram_writes], [(a, v) for a, v, _ in sim.sfr_writes], [(a, v) for a, v, _ in sim.iram_writes], x0, bytes(sim.xram), i0, bytes(sim.iram), list(sim.trace))

    def command(self, state, tracking=False, via_hook=True):
        """Convenience: 0x05/0x53 command; keeps persistent XRAM/IRAM state."""
        return self.dispatch(83, state, via_hook=via_hook, tracking=tracking)

    def tick(self, real_ms, mode12=True, tracking=False):
        """Run one main-loop tick at absolute real time real_ms (ms)."""
        L = self.layout
        sim = self.sim
        x0 = bytes(sim.xram)
        i0 = bytes(sim.iram)
        self._set_time_ms(real_ms)
        self._set_mode12(mode12)
        self._prep_call(L.sp_tick, None, L.tick_hook, acc=0, dptr=0)
        self._set_mode12(mode12)
        self._set_time_ms(real_ms)
        reason, pc, error = self._run({L.tick_ret}, stub_rets={L.pwm_func}, tracking=tracking)
        if reason == 'stop' and pc == L.tick_ret:
            kind = 'returned' if L.pwm_func in sim.stub_hits else 'returned_without_4412'
        else:
            kind = reason
        self.real_time_ms = float(real_ms)
        return StepOutcome(kind, pc, sim.sfr[129], sim.steps, error, list(sim.stub_hits), [a for a, _ in sim.xram_reads], [(a, v) for a, v, _ in sim.xram_writes], [(a, v) for a, v, _ in sim.sfr_writes], [(a, v) for a, v, _ in sim.iram_writes], x0, bytes(sim.xram), i0, bytes(sim.iram), list(sim.trace))

    def mask_table(self):
        L = self.layout
        return bytes(self.sim.xram[L.mask_addr:L.mask_addr + L.mask_len])

    def f_row(self):
        L = self.layout
        t = self.mask_table()
        return list(t[L.f_key_base_index:L.f_key_base_index + 12])

    def state_byte(self):
        return self.sim.xram[self.layout.state_addr]

def compare_frames(got12, ref12, tol=0):
    """Return (max_abs_diff, mismatches) between two 12-entry tables."""
    diffs = [abs(int(a) - int(b)) for a, b in zip(got12, ref12)]
    return (max(diffs) if diffs else 0, [(i, int(got12[i]), int(ref12[i])) for i in range(min(len(got12), len(ref12))) if abs(int(got12[i]) - int(ref12[i])) > tol])
