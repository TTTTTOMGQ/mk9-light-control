from __future__ import annotations
import json
from pathlib import Path
from common import Recorder
HTML_SHA = '73f6388aa0375df34e7cca59dbe88abf18322833be156e5f6ed6653980148aec'
GROUPS = [('top-level timing/curve', [('schema', 'schema', 'mk9-lighting-config-v3'), ('version', 'version', 3), ('speed', 'speed', 0.9), ('light_up_curve', 'light_up_curve', 'inhale_peak'), ('curve_index_0based', 'curve_index_0based', 1), ('endpointCount', 'endpointCount', 0), ('legDur', 'legDur', 2.4), ('breathPeriod', 'breathPeriod', 2.4), ('answerFreq', 'answerFreq', 2.0), ('errorPhase', 'errorPhase', 220), ('basePeak', 'basePeak', 100), ('planPeak', 'planPeak', 48), ('valley', 'valley', 15)]), ('running', [('running.weights', 'running.weights', [0.3, 0.8, 0.8, 0.3]), ('running.weights_8bit', 'running.weights_8bit', [77, 204, 204, 77]), ('running.fill_step_ms', 'running.fill_step_ms', 180), ('running.fill_total_ms', 'running.fill_total_ms', 720), ('running.leg_dur_ms', 'running.leg_dur_ms', 2400), ('running.endpoint_count', 'running.endpoint_count', 0), ('running.overhang', 'running.overhang', 4), ('running.right_max', 'running.right_max', 12), ('running.left_min', 'running.left_min', -4), ('running.leg_span', 'running.leg_span', 16), ('running.fill_curve', 'running.fill_curve', 'inhale_peak'), ('running.leg_ease', 'running.leg_ease', '(1 - cos(pi*u)) / 2')]), ('inhale_peak', [('inhale_peak.peak_amp', 'inhale_peak.peak_amp', 1.2), ('inhale_peak.peak_at_ms', 'inhale_peak.peak_at_ms', 135), ('inhale_peak.total_ms', 'inhale_peak.total_ms', 300), ('inhale_peak.steady_after_ms', 'inhale_peak.steady_after_ms', 300)]), ('F5-F8 fixed weights', [('f5_f8_weights', 'f5_f8_weights', [0.5, 0.8, 0.8, 0.5]), ('f5_f8_weights_8bit', 'f5_f8_weights_8bit', [128, 204, 204, 128])]), ('breathing', [('breathing.weights', 'breathing.weights', [0.5, 0.8, 0.8, 0.5]), ('breathing.approval_period_ms', 'breathing.approval_period_ms', 2400), ('breathing.plan_period_ms', 'breathing.plan_period_ms', 2400), ('breathing.answer_period_ms', 'breathing.answer_period_ms', 1200), ('breathing.answer_freq', 'breathing.answer_freq', 2), ('breathing.valley_pct', 'breathing.valley_pct', 15), ('breathing.plan_peak_pct', 'breathing.plan_peak_pct', 48), ('breathing.base_peak_pct', 'breathing.base_peak_pct', 100)]), ('error', [('error.phase_ms', 'error.phase_ms', 220), ('error.weights', 'error.weights', [0.5, 0.8, 0.8, 0.5]), ('error.phase_a_levels_8bit', 'error.phase_a_levels_8bit', {'F5': 128, 'F7': 204}), ('error.phase_b_levels_8bit', 'error.phase_b_levels_8bit', {'F6': 204, 'F8': 128}), ('error.no_dark_gap', 'error.no_dark_gap', True)]), ('unread', [('unread.weights', 'unread.weights', [0.5, 0.8, 0.8, 0.5]), ('unread.weights_8bit', 'unread.weights_8bit', [128, 204, 204, 128]), ('unread.breathing', 'unread.breathing', False), ('unread.fade_in_ms', 'unread.fade_in_ms', 1000)]), ('transition timing', [('transition.full_bright_ms', 'transition.full_bright_ms', 1000), ('transition.fade_to_dark_ms', 'transition.fade_to_dark_ms', 1000), ('transition.total_ms', 'transition.total_ms', 2000), ('transition.speed_scaled', 'transition.speed_scaled', False)]), ('mapping', [('mapping.F1_F12_internal_led_indices', 'mapping.F1_F12_internal_led_indices', [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]), ('mapping.F5_F8_internal_led_indices', 'mapping.F5_F8_internal_led_indices', [6, 7, 8, 9]), ('mapping.led_table_start', 'mapping.led_table_start', 2255), ('mapping.led_table_size', 'mapping.led_table_size', 126), ('mapping.level_range', 'mapping.level_range', [0, 255])]), ('transport fields', [('transport.state_range', 'transport.state_range', [0, 6]), ('transport.power_on_default_state', 'transport.power_on_default_state', 0)]), ('priority', [('priority.highest_first_state_ids', 'priority.highest_first_state_ids', [4, 2, 3, 6, 5, 1, 0]), ('priority.highest_first_names_zh', 'priority.highest_first_names_zh', ['等待回答', '等待审批', '计划待审', '运行出错', '未读完成', '进行中', '空闲']), ('priority.owner', 'priority.owner', 'host'), ('priority.firmware_does_not_aggregate', 'priority.firmware_does_not_aggregate', True)]), ('firmware addresses', [('firmware.allowed_flash_region', 'firmware.allowed_flash_region', [23040, 25599]), ('firmware.code_origin', 'firmware.code_origin', 23040), ('firmware.tables_origin', 'firmware.tables_origin', 24640), ('firmware.tables_end', 'firmware.tables_end', 25484), ('firmware.blob_end_exclusive', 'firmware.blob_end_exclusive', 25485)])]

def _get(obj, path):
    cur = obj
    for part in path.split('.'):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return ('__MISSING__', None)
    return (True, cur)

def _eq(got, want):
    if isinstance(want, float) and isinstance(got, (int, float)) and (not isinstance(got, bool)):
        return abs(float(got) - want) <= 1e-09 * max(1.0, abs(want))
    if isinstance(want, list) and isinstance(got, (list, tuple)):
        return len(got) == len(want) and all((_eq(a, b) for a, b in zip(got, want)))
    if isinstance(want, dict) and isinstance(got, dict):
        return set(got.keys()) == set(want.keys()) and all((_eq(got[k], want[k]) for k in want))
    return got == want

def _text(cfg, path):
    ok, val = _get(cfg, path)
    return str(val) if ok is True else ''

def validate_v3_config(cfg, rec=None):
    rec = rec or Recorder('v3-config')
    if not isinstance(cfg, dict):
        rec.fail('config root is a JSON object', type(cfg).__name__)
        return rec
    for group, fields in GROUPS:
        bad = []
        for label, path, expected in fields:
            ok, got = _get(cfg, path)
            if ok is not True or not _eq(got, expected):
                bad.append('%s: got %r expected %r' % (label, got, expected))
        rec.check('config %s fields match locked v3 values (%d fields)' % (group, len(fields)), not bad, '; '.join(bad[:8]))
    src = str(cfg.get('source', ''))
    rec.check('config source records latest HTML SHA-256', HTML_SHA in src, src[:200])
    bad = []
    for path, needles in (('curve_note', ['data-curve=1', 'continuous']), ('f5_f8_note', ['F5-F8', '50%', 'RUNNING_WEIGHTS', '0.30'])):
        missing = [n for n in needles if n not in _text(cfg, path)]
        if missing:
            bad.append('%s missing %s' % (path, missing))
    rec.check('config curve/weight notes match locked semantics', not bad, '; '.join(bad))
    bad = []
    for path, needles in (('transition.applies_to', ['non-running', '0,2,3,4,5,6']), ('transition.running_target', ['state 1', 'direct', 'no full-bright']), ('transition.same_state_write', ['pure no-op']), ('transition.retarget_rule', ['last change wins', 'currently visible', 'elapsed resets to 0']), ('unread.fade_in_clock', ['animTime', '0.9', 'smoothEase'])):
        missing = [n for n in needles if n not in _text(cfg, path)]
        if missing:
            bad.append('%s missing %s' % (path, missing))
    rec.check('config transition/unread notes match locked semantics', not bad, '; '.join(bad))
    states = cfg.get('states', [])
    names = [s.get('name') for s in states if isinstance(s, dict)]
    ids = [s.get('id') for s in states if isinstance(s, dict)]
    rec.check('config states ids 0..6 and names in order', ids == list(range(7)) and names == ['空闲', '进行中', '等待审批', '计划待审', '等待回答', '未读完成', '运行出错'], 'ids=%s names=%s' % (ids, names))
    same_state = _text(cfg, 'transport.same_state')
    invalid_state = _text(cfg, 'transport.invalid_state')
    legacy_isp = _text(cfg, 'transport.legacy_isp')
    bad = []
    if 'including 1' not in same_state and 'applies to all states including 1' not in same_state:
        bad.append('same_state must include state 1')
    if '>6' not in invalid_state or 'ignored' not in invalid_state:
        bad.append('invalid_state must document >6 ignored')
    if '0x5795' not in legacy_isp or '0x7B00' not in legacy_isp:
        bad.append('legacy_isp must note 0x5795/0x7B00')
    rec.check('config transport notes cover same-state state 1, >6 ignored and legacy ISP', not bad, '; '.join(bad))
    tb = _text(cfg, 'firmware.tick_timebase')
    gating = _text(cfg, 'firmware.gating')
    bad = []
    if not all((x in tb for x in ('0x0AF9(hi)', '0x0AFA(lo)', '0.9x'))):
        bad.append('tick_timebase missing 0x0AF9(hi)/0x0AFA(lo)/0.9x')
    if 'Game Mode 12' not in gating or '0x22.3' not in gating:
        bad.append('gating missing Game Mode 12 / 0x22.3')
    rec.check('config firmware notes cover timer byte order, 0.9x and Game Mode 12 gating', not bad, '; '.join(bad))
    return rec

def load_config(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))

def validate_config_file(path):
    p = Path(path)
    rec = Recorder('v3-config')
    if not p.exists():
        rec.add('v3 config file exists', 'FAIL', str(p))
        return (None, rec)
    rec.check('v3 config file exists', True, str(p))
    try:
        cfg = load_config(p)
    except Exception as exc:
        rec.fail('v3 config JSON parses', str(exc))
        return (None, rec)
    rec.check('v3 config JSON parses', True, '%d top-level keys' % len(cfg))
    validate_v3_config(cfg, rec)
    return (cfg, rec)
if __name__ == '__main__':
    import sys
    root = Path(__file__).resolve().parent.parent.parent
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else root / 'firmware' / 'config' / 'lighting_config.json'
    cfg, rec = validate_config_file(path)
    for r in rec.items:
        print('%-7s %s | %s' % (r.status, r.name, r.detail))
    print(rec.summary())
    raise SystemExit(0 if not rec.failed else 1)
