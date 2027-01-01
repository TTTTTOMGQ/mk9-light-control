from __future__ import annotations
import math
from dataclasses import dataclass, field
LOCKED = {'speed': 0.9, 'curve_semantic': 'inhale_peak', 'curve_index_0based': 1, 'endpointCount': 0, 'legDur': 2.4, 'breathPeriod': 2.4, 'answerFreq': 2.0, 'errorPhase': 220, 'basePeak': 100, 'planPeak': 48, 'valley': 15, 'running_weights': (0.3, 0.8, 0.8, 0.3), 'f5f8_weights': (0.5, 0.8, 0.8, 0.5), 'fillStepMs': 180.0, 'fillMs': 720.0, 'attackMs': 240.0, 'inhaleMs': 300.0, 'inhalePeakAtMs': 135.0, 'inhaleAmp': 1.2, 'transFullMs': 1000.0, 'transDarkMs': 1000.0, 'transTotalMs': 2000.0, 'unreadFadeInMs': 1000.0, 'key_count': 12, 'led_first_index': 2, 'f5f8_indices': (6, 7, 8, 9)}

def smooth_ease(p):
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    return p * p * (3.0 - 2.0 * p)

def inhale_factor(age):
    if age <= 0.0:
        return 0.0
    if age >= LOCKED['inhaleMs']:
        return 1.0
    if age < LOCKED['inhalePeakAtMs']:
        return LOCKED['inhaleAmp'] * smooth_ease(age / LOCKED['inhalePeakAtMs'])
    q = (age - LOCKED['inhalePeakAtMs']) / (LOCKED['inhaleMs'] - LOCKED['inhalePeakAtMs'])
    return 1.0 + (LOCKED['inhaleAmp'] - 1.0) * (1.0 - smooth_ease(q))

def breath_wave(t, cycle_ms):
    return 0.5 - 0.5 * math.cos(2.0 * math.pi * t / cycle_ms)

def weight_levels_to_8bit(levels, rounding='round'):
    out = []
    for lv in levels:
        v = max(0.0, min(1.0, float(lv))) * 255.0
        if rounding == 'floor':
            iv = int(math.floor(v))
        elif rounding == 'ceil':
            iv = int(math.ceil(v))
        else:
            iv = int(math.floor(v + 0.5))
        out.append(max(0, min(255, iv)))
    return out

def pattern_to_internal_table(vals12):
    table = bytearray(126)
    for i, v in enumerate(vals12):
        table[2 + i] = max(0, min(255, int(v)))
    return bytes(table)

def expected_steady_patterns():
    """Return reference steady 12-key 8-bit patterns for states 2..6."""
    w = LOCKED['f5f8_weights']
    base = LOCKED['basePeak'] / 100.0

    def f5f8(vals):
        lv = [0.0] * 12
        for k in range(4):
            lv[4 + k] = vals[k]
        return weight_levels_to_8bit(lv)
    peak = [base * x for x in w]
    valley = [base * (LOCKED['valley'] / 100.0) * x for x in w]
    plan_peak = [base * (LOCKED['planPeak'] / 100.0) * x for x in w]
    return {'approval_peak': f5f8(peak), 'approval_valley': f5f8(valley), 'plan_peak': f5f8(plan_peak), 'answer_peak': f5f8(peak), 'unread': f5f8(peak), 'error_a': f5f8([peak[0], 0.0, peak[2], 0.0]), 'error_b': f5f8([0.0, peak[1], 0.0, peak[3]])}

@dataclass
class ReferenceFrame:
    state: int
    real_ms: float
    anim_ms: float
    levels: list
    base_levels: list
    transition_elapsed: float = None
    transition_total: float = 0.0
    transition_phase: str = 'none'
    table8: list = field(default_factory=list)

class HtmlReferenceModel:
    """Stateful transcription of the latest HTML render loop for locked config."""

    def __init__(self):
        self.speed = LOCKED['speed']
        self.state = 0
        self.real_ms = 0.0
        self.anim_ms = 0.0
        self.run_since = [None] * 12
        self.transition = None
        self.last_visible = [0.0] * 12
        self.last_base = [0.0] * 12
        self.frame_count = 0
        self.render()

    def _running(self, t):
        W = LOCKED['running_weights']
        active_w = [0.0] * 12
        if t < LOCKED['fillMs']:
            fill_n = min(4, 1 + int(math.floor(t / LOCKED['fillStepMs'])))
            for i in range(12):
                if i < fill_n:
                    active_w[i] = W[i]
                    if self.run_since[i] is None:
                        self.run_since[i] = i * LOCKED['fillStepMs']
                elif self.run_since[i] is not None:
                    self.run_since[i] = None
        else:
            leg_ms = LOCKED['legDur'] * 1000.0
            leg_u = (t - LOCKED['fillMs']) / leg_ms
            leg_index = int(math.floor(leg_u))
            leg_prog = leg_u - leg_index
            ease = 0.5 * (1.0 - math.cos(math.pi * leg_prog))
            overhang = 4 - LOCKED['endpointCount']
            right_max = 8 + overhang
            leg_span = 8 + 2 * overhang
            if leg_index == 0:
                x = right_max * ease
            elif leg_index % 2 == 1:
                x = right_max - leg_span * ease
            else:
                x = -overhang + leg_span * ease
            k0 = int(math.floor(x))
            frac = x - k0
            for i in range(4):
                idx_a = k0 + i
                idx_b = k0 + 1 + i
                if 0 <= idx_a < 12:
                    active_w[idx_a] += (1.0 - frac) * W[i]
                if 0 <= idx_b < 12:
                    active_w[idx_b] += frac * W[i]
            for i in range(12):
                if active_w[i] > 1e-07:
                    if self.run_since[i] is None:
                        self.run_since[i] = t
                elif self.run_since[i] is not None:
                    self.run_since[i] = None
        levels = [0.0] * 12
        base = LOCKED['basePeak'] / 100.0
        for i in range(12):
            age = 0.0 if self.run_since[i] is None else t - self.run_since[i]
            light_f = inhale_factor(age) if age > 0.0 else 0.0
            levels[i] = max(0.0, min(1.0, base * active_w[i] * light_f))
        return levels

    def base_levels(self, t):
        st = self.state
        w = LOCKED['f5f8_weights']
        base = LOCKED['basePeak'] / 100.0
        valley = LOCKED['valley'] / 100.0
        lv = [0.0] * 12
        if st == 0:
            return lv
        if st == 1:
            return self._running(t)
        if st in (2, 3, 4):
            if st == 2:
                cycle = LOCKED['breathPeriod'] * 1000.0
                peak = base
            elif st == 3:
                cycle = LOCKED['breathPeriod'] * 1000.0
                peak = base * LOCKED['planPeak'] / 100.0
            else:
                cycle = LOCKED['breathPeriod'] * 1000.0 / LOCKED['answerFreq']
                peak = base
            wave = breath_wave(t, cycle)
            level = peak * (valley + (1.0 - valley) * wave)
            for k in range(4):
                lv[4 + k] = level * w[k]
            return lv
        if st == 5:
            rise = smooth_ease(t / LOCKED['unreadFadeInMs']) if t < LOCKED['unreadFadeInMs'] else 1.0
            for k in range(4):
                lv[4 + k] = base * w[k] * rise
            return lv
        if st == 6:
            phase = int(math.floor(t / LOCKED['errorPhase']))
            keys = (4, 6) if phase % 2 == 0 else (5, 7)
            for k in keys:
                lv[k] = base * w[k - 4]
            return lv
        return lv

    def render(self):
        if self.transition is not None:
            tr = self.transition
            elapsed = tr['elapsed']
            if elapsed < LOCKED['transFullMs']:
                full_t = smooth_ease(elapsed / LOCKED['transFullMs'])
                levels = [tr['snapshot'][k] + (1.0 - tr['snapshot'][k]) * full_t for k in range(12)]
                self.last_base = [0.0] * 12
                self.last_visible = list(levels)
                self.frame_count += 1
                return ReferenceFrame(self.state, self.real_ms, self.anim_ms, levels, self.last_base, elapsed, LOCKED['transTotalMs'], 'full', weight_levels_to_8bit(levels))
            fade_elapsed = elapsed - LOCKED['transFullMs']
            if fade_elapsed < LOCKED['transDarkMs']:
                fade_t = 1.0 - smooth_ease(fade_elapsed / LOCKED['transDarkMs'])
                levels = [fade_t] * 12
                self.last_base = [0.0] * 12
                self.last_visible = list(levels)
                self.frame_count += 1
                return ReferenceFrame(self.state, self.real_ms, self.anim_ms, levels, self.last_base, elapsed, LOCKED['transTotalMs'], 'fade', weight_levels_to_8bit(levels))
            self.transition = None
            self.anim_ms = 0.0
        base_levels = self.base_levels(self.anim_ms)
        self.last_base = base_levels
        self.last_visible = list(base_levels)
        self.frame_count += 1
        return ReferenceFrame(self.state, self.real_ms, self.anim_ms, base_levels, base_levels, None, 0.0, 'none', weight_levels_to_8bit(base_levels))

    def request_state(self, next_state):
        """Apply a 0x53 state write (firmware contract: same state = pure no-op)."""
        if not isinstance(next_state, int) or next_state < 0 or next_state > 6:
            return False
        if next_state == self.state:
            return False
        if next_state == 1:
            self.transition = None
            self.state = 1
            self.anim_ms = 0.0
            self.run_since = [None] * 12
            self.render()
            return True
        snapshot = list(self.last_visible)
        self.state = next_state
        self.anim_ms = 0.0
        self.run_since = [None] * 12
        self.transition = {'snapshot': snapshot, 'elapsed': 0.0}
        self.render()
        return True

    def advance(self, dt_real_ms):
        if dt_real_ms <= 0.0:
            return self.render()
        self.real_ms += dt_real_ms
        if self.transition is not None:
            self.transition['elapsed'] += dt_real_ms
        else:
            self.anim_ms += dt_real_ms * self.speed
        return self.render()

    def advance_steps(self, total_real_ms, step_real_ms=1.0):
        n = int(round(total_real_ms / step_real_ms))
        fr = self.render()
        for _ in range(n):
            fr = self.advance(step_real_ms)
        return fr

    def set_state_immediate(self, state, anim_ms=0.0):
        """Mode12 entry / test helper: no overlay, reset animation to t=0."""
        self.state = state
        self.anim_ms = float(anim_ms)
        self.real_ms = self.anim_ms / self.speed
        self.run_since = [None] * 12
        self.transition = None
        self.last_visible = [0.0] * 12
        return self.render()

    def advance_anim(self, dt_anim_ms, step_anim_ms=1.0):
        n = int(round(dt_anim_ms / step_anim_ms))
        fr = self.render()
        for _ in range(n):
            fr = self.advance(step_anim_ms / self.speed)
        return fr
