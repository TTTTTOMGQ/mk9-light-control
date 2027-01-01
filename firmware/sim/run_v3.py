from __future__ import annotations
import argparse
import hashlib
import json
import platform
import sys
import time
from pathlib import Path
SIM_DIR = Path(__file__).resolve().parent
ROOT = SIM_DIR.parent.parent
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))
from common import Recorder
from contract import sha256_bytes
from contract_v2 import analyze_candidate_v2, format_report_v2
from v2_dispatch_tests import run_dispatch_suite
from v2_machine import V2Layout
from v2_selftest import selftest_v2_contract
from v3_config import validate_config_file
from v3_selftest import selftest_v3_reference
from v3_timeline_tests import run_timeline_suite
BASELINE_DEFAULT = ROOT / 'backups' / 'mk9_flash_full_32k.bin'
MANIFEST_PATH = ROOT / 'firmware' / 'builder' / 'MANIFEST.json'
CONFIG_PATH = ROOT / 'firmware' / 'config' / 'lighting_config.json'
TMP_DIR = ROOT / '.tmp' / 'firmware' / 'sim'
REPORT_MD = SIM_DIR / 'REPORT_v3.md'
EXPECTED_BASELINE_SHA = 'b43aef255c01d414844471a3ff529a8c1fd572dc5486ecc347402f4d9bf88b8f'
FINAL_FULL_SHA256 = 'd79189d59f2745e4a3707364aa06c07cd7043f9bc85071417d4591bcb1a59224'
FINAL_APP_SHA256 = 'b9c8a388ec388e95b087df8d60bc8f0c66f1742b91efaa4d8765ff7bbd01c2dd'
FINAL_BLOB_SHA256 = '55f15ae18d4227bdc3cebf0c232ea2801801e4dd4db8ea4bfa5d683ee9e8d4e1'
FINAL_MANIFEST_SHA256 = '5a37bf38f26c68d16f613bf414907de17539561281091bb8ee650afb04bf310b'
FINAL_CONFIG_SHA256 = 'cf96fd4bcfbf0292d13bb8dc8134207d6b6f4c7b72fc6a53654c257ecd67443c'
EXPECTED_CONSTANTS = {'CFG_SPEED_NUM': 9, 'CFG_SPEED_DEN': 10, 'CFG_FILL_STEP': 180, 'CFG_FILL_TOTAL': 720, 'CFG_LEG_PERIOD16': 38400, 'CFG_LEG_STEPS': 150, 'CFG_INHALE_PEAK': 135, 'CFG_INHALE_TOTAL': 300, 'CFG_ERR_PHASE': 220, 'CFG_TRANS_FULL': 1000, 'CFG_TRANS_FADE': 1000, 'CFG_TRANS_END': 2000, 'CFG_UNREAD_RISE': 1000, 'CFG_PLAN_SCALE': 123, 'CFG_VALLEY_OFF': 38, 'CFG_VALLEY_SLOPE': 218, 'CFG_RUN_RIGHTMAX': 12, 'CFG_RUN_LEGSPAN': 16, 'CFG_RUN_OVERHANG': 4, 'CFG_GEN_BREATH_INT': 27, 'CFG_GEN_BREATH_ADD': 23, 'CFG_GEN_BREATH_MOD': 75, 'CFG_GEN_ANSWER_INT': 54, 'CFG_GEN_ANSWER_ADD': 46, 'CFG_GEN_ANSWER_MOD': 75}
TABLE_LAYOUT = [('W8_TBL', 24640, 4), ('WPEAK_TBL', 24644, 4), ('W5_TBL', 24648, 4), ('INHALE_TBL', 24652, 301), ('WAVE_TBL', 24953, 256), ('LEGEASE_TBL', 25209, 151), ('EASE_TBL', 25360, 125)]

def sha256_file(path):
    return sha256_bytes(Path(path).read_bytes())

def iso(ts):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts)) if ts else 'n/a'

def rel(path):
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except Exception:
        return str(path)

def _equiv_mtime(path):
    st = Path(path).stat()
    return (st.st_mtime_ns, st.st_size, sha256_file(path))

def check_manifest_v3(manifest, manifest_path, baseline_path, baseline, full_path, app_path, blob_path, config_path, rec):
    img = Path(full_path).read_bytes()
    app = Path(app_path).read_bytes()
    blob = Path(blob_path).read_bytes() if Path(blob_path).exists() else b''
    rec.check('MANIFEST schema is mk9-status-fw-v3', manifest.get('schema') == 'mk9-status-fw-v3', str(manifest.get('schema')))
    rec.check('MANIFEST version is 3', manifest.get('version') == 3, str(manifest.get('version')))
    rec.check('MANIFEST offline_only is true', manifest.get('offline_only') is True, str(manifest.get('offline_only')))
    src = manifest.get('source', {})
    rec.check('MANIFEST source path is baseline backup', str(src.get('path', '')).endswith('backups/mk9_flash_full_32k.bin'), str(src.get('path')))
    rec.check('MANIFEST source size = 32768', src.get('size') == 32768, str(src.get('size')))
    rec.check('MANIFEST source sha256 = published backup hash', src.get('sha256') == EXPECTED_BASELINE_SHA, str(src.get('sha256')))
    rec.eq('baseline file length', len(baseline), 32768)
    rec.eq('baseline file sha256', sha256_bytes(baseline), EXPECTED_BASELINE_SHA)
    mconf = manifest.get('config', {})
    rec.check('MANIFEST config path points to firmware/config/lighting_config.json', str(mconf.get('path', '')).endswith('firmware/config/lighting_config.json'), str(mconf.get('path')))
    rec.check('MANIFEST config sha256 matches actual config file', mconf.get('sha256') == sha256_file(config_path), '%s vs %s' % (mconf.get('sha256'), sha256_file(config_path)))
    rec.check('MANIFEST config light_up_curve is inhale_peak', mconf.get('light_up_curve') == 'inhale_peak', str(mconf.get('light_up_curve')))
    rec.check('MANIFEST config curve_index_0based = 1', mconf.get('curve_index_0based') == 1, str(mconf.get('curve_index_0based')))
    rec.check('MANIFEST config speed = 0.9', mconf.get('speed') == 0.9, str(mconf.get('speed')))
    rec.check('MANIFEST config endpointCount = 0', mconf.get('endpointCount') == 0, str(mconf.get('endpointCount')))
    consts = mconf.get('constants', {})
    bad_consts = {k: (consts.get(k), v) for k, v in EXPECTED_CONSTANTS.items() if consts.get(k) != v}
    rec.check('MANIFEST config constants match locked v3 fixed-point parameters (%d entries)' % len(EXPECTED_CONSTANTS), not bad_consts, str(bad_consts))
    rec.check('MANIFEST running weights_8bit = [77,204,204,77]', mconf.get('weights_8bit_running') == [77, 204, 204, 77], str(mconf.get('weights_8bit_running')))
    rec.check('MANIFEST running peak weights = [92,245,245,92]', mconf.get('peak_weights_8bit_running') == [92, 245, 245, 92], str(mconf.get('peak_weights_8bit_running')))
    rec.check('MANIFEST F5-F8 weights_8bit = [128,204,204,128]', mconf.get('f5_f8_weights_8bit') == [128, 204, 204, 128], str(mconf.get('f5_f8_weights_8bit')))
    variants = manifest.get('variants', {})
    rec.check('MANIFEST declares the single v3 variant', list(variants.keys()) == ['v3'], str(list(variants.keys())))
    v3 = variants.get('v3', {})
    files = v3.get('files', {})
    rec.check('MANIFEST v3 files has app and full', set(files.keys()) == {'app', 'full'}, str(sorted(files.keys())))
    for kind, data, path in (('full', img, full_path), ('app', app, app_path)):
        info = files.get(kind, {})
        rec.check('MANIFEST %s path matches artifact' % kind, Path(info.get('path', '')).name == Path(path).name, '%s vs %s' % (info.get('path'), path))
        rec.check('MANIFEST %s size = %d' % (kind, len(data)), info.get('size') == len(data), str(info.get('size')))
        rec.check('MANIFEST %s sha256 matches file' % kind, info.get('sha256') == sha256_bytes(data), '%s vs %s' % (info.get('sha256'), sha256_bytes(data)))
    rec.eq('full image size is 32768', len(img), 32768)
    rec.eq('app-only image size is 28672', len(app), 28672)
    rec.check('app-only == full[:0x7000]', app == img[:28672])
    rec.check('full bootloader 0x7000-0x7FFF == baseline bootloader', img[28672:32768] == baseline[28672:32768])
    hooks = manifest.get('hooks', {})
    cd = hooks.get('command_dispatch', {})
    ft = hooks.get('frame_tick', {})
    rec.check('hook command_dispatch offset = 0x42DE, patched 02 5A 00 00, target 0x5A00', (cd.get('offset'), str(cd.get('patched_hex', '')).upper(), cd.get('target')) == (17118, '02 5A 00 00', 23040), str(cd))
    rec.check('hook frame_tick offset = 0x3A07, patched 12 5A 40, target 0x5A40', (ft.get('offset'), str(ft.get('patched_hex', '')).upper(), ft.get('target')) == (14855, '12 5A 40', 23104), str(ft))
    rec.check('hook bytes on disk match manifest (full)', img[17118:17122] == bytes.fromhex('025A0000') and img[14855:14858] == bytes.fromhex('125A40'), img[17118:17122].hex(' ') + ' / ' + img[14855:14858].hex(' '))
    fl = manifest.get('flash', {})
    rec.check('flash.allowed_region = [0x5A00,0x63FF]', fl.get('allowed_region') == [23040, 25599], str(fl.get('allowed_region')))
    rec.check('flash.code_origin = 0x5A00, code_end = 0x6020 (exclusive), code_bytes = 1568', (fl.get('code_origin'), fl.get('code_end'), fl.get('code_bytes')) == (23040, 24608, 1568), str((fl.get('code_origin'), fl.get('code_end'), fl.get('code_bytes'))))
    gap = fl.get('gap_zero', [])
    rec.check('flash gap_zero inclusive [0x6020,0x603F] all zero in image', len(gap) == 2 and gap == [24608, 24639] and all((b == 0 for b in img[gap[0]:gap[1] + 1])), str(gap))
    rec.check('flash.tables_origin = 0x6040, tables_end = 0x638C, tables_bytes = 845', (fl.get('tables_origin'), fl.get('tables_end'), fl.get('tables_bytes')) == (24640, 25484, 845), str((fl.get('tables_origin'), fl.get('tables_end'), fl.get('tables_bytes'))))
    rec.check('flash.tables_end is inclusive last table byte (origin+bytes-1)', fl.get('tables_end') == fl.get('tables_origin', 0) + fl.get('tables_bytes', 0) - 1, '%s vs %s' % (fl.get('tables_end'), fl.get('tables_origin', 0) + fl.get('tables_bytes', 0) - 1))
    rec.check('flash.tail_zero inclusive [0x638D,0x63FF] all zero in image', fl.get('tail_zero') == [25485, 25599] and all((b == 0 for b in img[25485:25600])), str(fl.get('tail_zero')))
    rec.info('MANIFEST flash range convention', 'code_end and blob.end are exclusive; flash.tables_end, per-table end, gap_zero and tail_zero are inclusive last byte — numerically self-consistent, mixed convention in metadata')
    rec.check('status_ext_v3.bin size = 2445', len(blob) == 2445, str(len(blob)))
    rec.check('status_ext_v3.bin sha256 matches MANIFEST flash.blob.sha256', sha256_bytes(blob) == fl.get('blob', {}).get('sha256'), sha256_bytes(blob))
    rec.check('flash.blob origin/end/size = 0x5A00/0x638D/2445', (fl.get('blob', {}).get('origin'), fl.get('blob', {}).get('end'), fl.get('blob', {}).get('size')) == (23040, 25485, 2445), str(fl.get('blob')))
    rec.check('full image 0x5A00..0x638C equals status_ext_v3.bin', img[23040:23040 + len(blob)] == blob)
    rec.check('image 0x6400..0x67FF persistent area equals baseline', img[25600:26624] == baseline[25600:26624])
    rec.check('image 0x7000..0x7FFF bootloader equals baseline', img[28672:32768] == baseline[28672:32768])
    tabs = fl.get('tables', {})
    rec.check('tables dict contains 7 v3 tables W8/WPEAK/W5/INHALE/WAVE/LEGEASE/EASE', set(tabs.keys()) == {'W8_TBL', 'WPEAK_TBL', 'W5_TBL', 'INHALE_TBL', 'WAVE_TBL', 'LEGEASE_TBL', 'EASE_TBL'}, str(sorted(tabs.keys())))
    tab_ok = True
    detail_tab = []
    prev_end = int(fl.get('tables_origin', 0)) - 1
    for name, addr, size in TABLE_LAYOUT:
        ent = tabs.get(name, {})
        if (ent.get('addr'), ent.get('size'), ent.get('end')) != (addr, size, addr + size - 1) or addr != prev_end + 1:
            tab_ok = False
            detail_tab.append('%s=%s expected(addr=%s,size=%s,end=%s)' % (name, ent, addr, size, addr + size - 1))
        prev_end = addr + size - 1
        cfgent = mconf.get('tables', {}).get(name)
        if cfgent != ent:
            tab_ok = False
            detail_tab.append('config.tables[%s]!=flash.tables' % name)
    rec.check('7 tables contiguous from 0x6040..0x638C with inclusive ends and config.tables == flash.tables', tab_ok and prev_end == 25484, '; '.join(detail_tab))

    def tab(name):
        ent = tabs[name]
        return img[ent['addr']:ent['addr'] + ent['size']]
    w8, wp, w5 = (tab('W8_TBL'), tab('WPEAK_TBL'), tab('W5_TBL'))
    inhale, wave, legease, ease = (tab('INHALE_TBL'), tab('WAVE_TBL'), tab('LEGEASE_TBL'), tab('EASE_TBL'))
    rec.check('W8_TBL == [77,204,204,77] (running 30/80/80/30 unchanged)', list(w8) == [77, 204, 204, 77], list(w8))
    rec.check('WPEAK_TBL == [92,245,245,92]', list(wp) == [92, 245, 245, 92], list(wp))
    rec.check('W5_TBL == [128,204,204,128] (new F5-F8 50/80/80/50)', list(w5) == [128, 204, 204, 128], list(w5))
    rec.check('INHALE_TBL 301 bytes: starts 0, peaks 255, steady end 213', len(inhale) == 301 and inhale[0] == 0 and (max(inhale) == 255) and (inhale[-1] == 213), 'first=%s max=%s last=%s' % (inhale[0], max(inhale), inhale[-1]))
    rec.check('WAVE_TBL 256 bytes: starts 0, peaks 255', len(wave) == 256 and wave[0] == 0 and (max(wave) == 255), 'first=%s max=%s' % (wave[0], max(wave)))
    rec.check('LEGEASE_TBL 151 bytes: starts 0, nondecreasing, ends 255', len(legease) == 151 and legease[0] == 0 and (legease[-1] == 255) and all((legease[i] <= legease[i + 1] for i in range(len(legease) - 1))))
    rec.check('EASE_TBL 125 bytes (8ms steps): starts 0, nondecreasing, ends 255', len(ease) == 125 and ease[0] == 0 and (ease[-1] == 255) and all((ease[i] <= ease[i + 1] for i in range(len(ease) - 1))))
    xr = manifest.get('xram', {})
    L = V2Layout()
    xr_expect = {'state': 3200, 'mode_active': 3201, 'eng_state': 3202, 'trans_active': 3205, 'reserved_v2_trans_fade': 3206, 'frac10': 3209, 'gen_rem': 3212, 'run_mode': 3215, 'run_leg': 3216, 'err_parity': 3217, 'err_ms': 3218, 'dv': 3219, 'report_buffer': 4352, 'report_state_addr': 4354, 'mode12_bit_address': 19, 'unused_0C00_0C7F': True}
    bad_xr = {k: (xr.get(k), v) for k, v in xr_expect.items() if xr.get(k) != v}
    bad_xr.update({'led_table.start/size': (xr.get('led_table'), (2255, 126))} if (xr.get('led_table', {}).get('start'), xr.get('led_table', {}).get('size')) != (2255, 126) else {})
    rec.check('xram contract scalar fields match v3 layout', not bad_xr, str(bad_xr))

    def nested_eq(key, a, b, ea, eb):
        d = xr.get(key, {})
        return d.get(a) == ea and d.get(b) == eb
    rec.check('xram last_ms lo/hi = 0x0C83/0x0C84', nested_eq('last_ms', 'lo', 'hi', 3203, 3204))
    rec.check('xram trans_elapsed lo/hi = 0x0C87/0x0C88', nested_eq('trans_elapsed', 'lo', 'hi', 3207, 3208))
    rec.check('xram gen_pos lo/hi = 0x0C8A/0x0C8B', nested_eq('gen_pos', 'lo', 'hi', 3210, 3211))
    rec.check('xram run_timer lo/hi = 0x0C8D/0x0C8E', nested_eq('run_timer', 'lo', 'hi', 3213, 3214))
    rec.check('xram anim_t lo/hi = 0x0C94/0x0C95 (0x0C94/95)', nested_eq('anim_t', 'lo', 'hi', 3220, 3221))
    rec.check('xram reserved_spare = [0x0C96,0x0C97]', xr.get('reserved_spare') == [3222, 3223], str(xr.get('reserved_spare')))
    for key, start, size in (('snapshot', 3224, 12), ('levels', 3236, 12), ('ages', 3248, 24), ('scratch', 3272, 24), ('led_table', 2255, 126)):
        d = xr.get(key, {})
        rec.check('xram %s start=0x%04X size=%d end=0x%04X (inclusive)' % (key, start, size, start + size - 1), (d.get('start'), d.get('size'), d.get('end')) == (start, size, start + size - 1), str(d))
    syms = manifest.get('symbols', {})
    sym_expect = {'disp_start': 23040, 'disp_done': 23073, 'disp_end': 23076, 'tick_start': 23104, 'tick_off': 23107, 'tick_in_mode': 23119, 'tick_active': 23131, 'tick_nochange': 23151, 'tick_init': 23299, 'tick_state_change': 23326, 'tick_base_render': 23446, 'tick_trans_render': 23519, 'tick_write_table': 23642, 'advance_gen': 23681, 'render_breath': 23745, 'render_unread': 23839, 'render_error': 23962, 'render_running': 24051, 'rr_keys': 24427, 'code_end': 24608, 'TABLES_END': 25485, 'STUB_ISP': 22421, 'EP0_DONE': 17130, 'RET_05': 17136, 'TICK_NEXT': 17426, 'W8_TBL': 24640, 'WPEAK_TBL': 24644, 'W5_TBL': 24648, 'INHALE_TBL': 24652, 'WAVE_TBL': 24953, 'LEGEASE_TBL': 25209, 'EASE_TBL': 25360, 'XR_STATE': 3200, 'XR_MODE_ACTIVE': 3201, 'XR_ENG_STATE': 3202, 'XR_LAST_L': 3203, 'XR_LAST_H': 3204, 'XR_TRANS_ACTIVE': 3205, 'XR_TRANS_EL_L': 3207, 'XR_TRANS_EL_H': 3208, 'XR_FRAC10': 3209, 'XR_GEN_LO': 3210, 'XR_GEN_HI': 3211, 'XR_GEN_REM': 3212, 'XR_RUNT_L': 3213, 'XR_RUNT_H': 3214, 'XR_RUN_MODE': 3215, 'XR_RUN_LEG': 3216, 'XR_ERR_PARITY': 3217, 'XR_ERR_MS': 3218, 'XR_DV': 3219, 'XR_ANIM_L': 3220, 'XR_ANIM_H': 3221, 'XR_SNAP': 3224, 'XR_LEVELS': 3236, 'XR_AGES': 3248, 'XR_SCRATCH': 3272}
    bad_syms = {k: (syms.get(k), v) for k, v in sym_expect.items() if syms.get(k) != v}
    rec.check('MANIFEST symbols for entry points/XRAM/tables/code_end match final v3 layout', not bad_syms, str(bad_syms))
    bad_const_syms = {k: (syms.get(k), v) for k, v in EXPECTED_CONSTANTS.items() if syms.get(k) != v}
    rec.check('MANIFEST symbols CFG_* constants match locked v3 values', not bad_const_syms, str(bad_const_syms))
    tb = manifest.get('timebase', {})
    rec.check('timebase timer_hi/lo = 0x0AF9/0x0AFA, modulus 1000, tear-safe hi-lo-hi', (tb.get('timer_hi_addr'), tb.get('timer_lo_addr'), tb.get('timer_modulus_ms')) == (2809, 2810, 1000) and '0x0AF9(hi)' in str(tb.get('timer_read')), str({k: tb.get(k) for k in ('timer_hi_addr', 'timer_lo_addr', 'timer_modulus_ms', 'timer_read')}))
    rec.check('timebase animation_speed 0.9, delta clamp 100ms, frame hint 8ms, transition real/unclamped', tb.get('animation_speed') == 0.9 and tb.get('animation_delta_clamp_ms') == 100 and (tb.get('frame_period_hint_ms') == 8) and ('not scaled' in str(tb.get('transition_clock', ''))), str({k: tb.get(k) for k in ('animation_speed', 'animation_delta_clamp_ms', 'frame_period_hint_ms', 'transition_clock')}))
    sm = manifest.get('state_machine', {})
    rec.check('state_machine default_state = 0', sm.get('default_state') == 0, str(sm.get('default_state')))
    st = sm.get('states', {})
    rec.check('state_machine states 0..6 = idle/running/approval/plan/answer/unread(1000ms rise then hold)/error', st == {'0': 'idle(all off)', '1': 'running', '2': 'approval', '3': 'plan', '4': 'answer', '5': 'unread(1000ms rise then hold)', '6': 'error'}, str(st)[:300])
    tr = sm.get('transition_nonrunning', {})
    rec.check('state_machine transition_nonrunning describes 1000ms full + 1000ms fade + target t=0', '1000' in str(tr) and 'full' in str(tr) and ('fade' in str(tr)) and ('t=0' in str(tr)), str(tr)[:400])
    rec.check('MANIFEST not_verified list present (>=8 entries)', isinstance(manifest.get('not_verified'), list) and len(manifest.get('not_verified')) >= 8, str(len(manifest.get('not_verified', []))))
    return rec

def _counts(suites):
    total = {}
    for s in suites:
        for k, v in s.counts().items():
            total[k] = total.get(k, 0) + v
    return total

def _flat(suites, statuses):
    out = []
    for s in suites:
        for r in s.items:
            if r.status in statuses:
                out.append((s.suite, r.name, r.status, r.detail))
    return out

def _info_details(suites, name_part):
    out = []
    for s in suites:
        for r in s.items:
            if name_part in r.name:
                out.append((r.status, r.name, r.detail))
    return out

def _find_detail(suites, name_substr):
    for s in suites:
        for r in s.items:
            if name_substr in r.name:
                return (r.status, r.name, r.detail)
    return (None, None, None)
MANIFEST_GROUPS = [('schema/source/baseline identity', ['MANIFEST schema', 'MANIFEST version', 'MANIFEST offline_only', 'MANIFEST source', 'baseline file']), ('config identity', ['MANIFEST config']), ('image files/sizes/hashes', ['MANIFEST declares', 'MANIFEST v3 files', 'MANIFEST full', 'MANIFEST app', 'full image size', 'app-only image size', 'app-only ==', 'full bootloader', 'status_ext_v3.bin', 'full image 0x5A00', 'image 0x6400', 'image 0x7000']), ('hooks/flash layout/tables', ['hook ', 'flash.', 'tables dict', '7 tables', 'W8_TBL', 'WPEAK_TBL', 'W5_TBL', 'INHALE_TBL', 'WAVE_TBL', 'LEGEASE_TBL', 'EASE_TBL', 'MANIFEST flash']), ('XRAM/symbols/timebase/state machine', ['xram', 'MANIFEST symbols', 'timebase', 'state_machine', 'MANIFEST not_verified'])]
STATIC_GROUPS = [('baseline/size', ['baseline', 'candidate is', 'bootloader unchanged']), ('diff window/hooks/new code', ['differences confined', '0x42DE', '0x3A07', 'new code', '0x5A40']), ('preserved regions', ['preserved:', 'persistent area'])]

def _emit_grouped(rec, items, groups, label):
    """Collapse many leaf Pass/FAIL items into one check per group.
    Every leaf is still inspected: any FAIL makes the group FAIL with the
    failing leaves listed; non-decision INFO items are kept as one INFO.
    """
    remaining = list(items)
    for group, keys in groups:
        matched = [x for x in remaining if x.status in ('PASS', 'FAIL') and any((k.lower() in x.name.lower() for k in keys))]
        remaining = [x for x in remaining if x not in matched]
        bad = [x for x in matched if x.status == 'FAIL']
        rec.check('%s %s (%d leaves)' % (label, group, len(matched)), not bad and bool(matched), '; '.join(((x.name + ': ' + x.detail)[:160] for x in bad[:6])) if bad else '%d/%d passed' % (len(matched), len(matched)))
    others = [x for x in remaining if x.status in ('PASS', 'FAIL')]
    if others:
        bad = [x for x in others if x.status == 'FAIL']
        rec.check('%s other checks (%d leaves)' % (label, len(others)), not bad, '; '.join(((x.name + ': ' + x.detail)[:160] for x in bad[:6])) if bad else 'all passed')
    info = [x for x in remaining if x.status == 'INFO']
    if info:
        rec.info('%s info' % label, '; '.join(('%s: %s' % (x.name, x.detail[:120]) for x in info[:6])))

def build_report_v3(suites, manifest, file_records, generated_ts):
    total = _counts(suites)
    failed = _flat(suites, {'FAIL'})
    overall = 'PASS' if not failed else 'FAIL'
    L = []
    L.append('# MK9 状态灯固件 v3：离线仿真与行为验证报告')
    L.append('')
    L.append('- 生成时间（本地）：%s' % iso(generated_ts))
    L.append('- 生成命令：python firmware/sim/run_v3.py')
    L.append('- Python：%s；平台：%s' % (platform.python_version(), platform.platform()))
    L.append('- 运行性质：纯离线软件测试。没有打开 USB/HID、没有进入 ISP、没有擦除/刷写、没有向键盘发送任何数据；仅在软件 8051 解释器中执行镜像机器码。')
    L.append('- 权威行为来源：mockups/mk9-f-row-status-demo.html（SHA-256 73f6388aa0375df34e7cca59dbe88abf18322833be156e5f6ed6653980148aec）与 v3 锁定配置。')
    L.append('')
    L.append('## 结论')
    L.append('')
    L.append('- 绑定最终产物：full SHA-256 **%s**；app SHA-256 **%s**' % (FINAL_FULL_SHA256, FINAL_APP_SHA256))
    L.append('- 总体结果：**%s**；全部套件计数：PASS=%d, FAIL=%d, WARN=%d, INFO=%d, PENDING=%d' % (overall, total.get('PASS', 0), total.get('FAIL', 0), total.get('WARN', 0), total.get('INFO', 0), total.get('PENDING', 0)))
    L.append('- 判定口径：FAIL 为 0 即通过；INFO 为量化/元数据提示，不判失败。机器码测试跑在 full 镜像上；app-only 镜像由静态检查确认与 full 的 0x0000–0x6FFF 完全一致，并各自核对 SHA-256、差异范围与保留区。')
    L.append('')
    L.append('## 最终文件（hash / size / mtime）')
    L.append('')
    L.append('| 角色 | 文件 | 字节 | SHA-256 | mtime（本地 / epoch） |')
    L.append('| --- | --- | ---: | --- | --- |')
    for label, path, size, sha, mtime in file_records:
        L.append('| %s | %s | %d | %s | %s / %.0f |' % (label, rel(path), size, sha, iso(mtime), mtime))
    L.append('')
    L.append('## 锁定配置核对（v3-config 套件）')
    L.append('')
    L.append('配置 firmware/config/lighting_config.json，SHA-256 %s（与 MANIFEST.config.sha256 一致）。分组校验覆盖全部锁定字段：' % FINAL_CONFIG_SHA256)
    L.append('')
    L.append('- 速度 0.9、inhale_peak 曲线（1.20×/135ms/300ms）、运行权重 30/80/80/30、F5-F8 权重 50/80/80/50、呼吸/过渡/未读/出错时序与地址映射均与锁定值一致；逐步明细见 v3-config 套件及配置本身。')
    L.append('')
    L.append('## 测试套件汇总')
    L.append('')
    L.append('| 套件 | PASS | FAIL | WARN | INFO | PENDING |')
    L.append('| --- | ---: | ---: | ---: | ---: | ---: |')
    for s in suites:
        c = s.counts()
        L.append('| %s | %d | %d | %d | %d | %d |' % (s.suite, c.get('PASS', 0), c.get('FAIL', 0), c.get('WARN', 0), c.get('INFO', 0), c.get('PENDING', 0)))
    L.append('')
    L.append('完整逐项清单在 .tmp/firmware/sim/latest_v3_report.json；逐行日志在 latest_v3_run.log。')
    L.append('')
    L.append('## 量化统计（机器码 vs v3 HTML 连续浮点参考）')
    L.append('')
    for status, name, detail in _info_details(suites, 'quantization'):
        L.append('- [%s] %s：%s' % (status, name, detail))
    L.append('- 参考模型 v3_reference.py 独立实现 HTML 公式；固件使用 8-bit 权重/曲线表与 8ms 步长，过渡/unread 容差 0–3 LSB，running 沿用固定点实现容差 ≤30 LSB。')
    L.append('')
    L.append('## 覆盖范围与关键证据')
    L.append('')
    L.append('- 覆盖：F5-F8 新权重与未读渐亮、非进行中 1000+1000ms 过渡与边界、切进行中直接 t=0、过渡中重切、同状态 no-op、mode12 门控/重进、时基回绕与长停顿、栈/IRAM/SFR/XRAM 写域、静态契约/配置/manifest 一致性、artifact hash 稳定性。')
    L.append('- 逐 tick 明细与量化统计保存在 .tmp/firmware/sim/latest_v3_report.json 与 latest_v3_run.log；原始 HISTORICAL 报告仅作历史参照。')
    L.append('')
    L.append('## 说明')
    L.append('')
    L.append('- 详细量化统计、历史提示与未验证项由套件 INFO 输出和历史报告保留；本报告只列汇总与判定结果。')
    L.append('')
    L.append('## 失败项')
    L.append('')
    if failed:
        for suite, name, status, detail in failed:
            L.append('- [%s] %s：%s' % (suite, name, detail[:600]))
    else:
        L.append('无。')
    L.append('')
    L.append('## 警告与提示项（不判失败）')
    L.append('')
    advis = _flat(suites, {'WARN', 'INFO', 'PENDING'})
    if advis:
        for suite, name, status, detail in advis:
            L.append('- [%s][%s] %s：%s' % (status, suite, name, detail[:500]))
    else:
        L.append('无。')
    L.append('')
    L.append('## 运行范围')
    L.append('')
    L.append('- 纯离线：只读固件/配置/清单文件，不访问 USB/HID/ISP/flash；只写 REPORT_v3.md（除非 --no-write）与 .tmp/firmware/sim/。')
    L.append('- 未覆盖：真实 HID/EP0 时序、0x4412 的 PWM 实现、外设中断抢占、72s 以上长时间回绕；详见历史报告与 tests。')
    L.append('')
    return '\n'.join(L)

def main(argv=None):
    ap = argparse.ArgumentParser(description='Offline v3 MK9 firmware verification pipeline (no hardware access).')
    ap.add_argument('--baseline', default=str(BASELINE_DEFAULT))
    ap.add_argument('--manifest', default=str(MANIFEST_PATH))
    ap.add_argument('--config', default=str(CONFIG_PATH))
    ap.add_argument('--report', default=str(REPORT_MD))
    ap.add_argument('--no-write', action='store_true')
    args = ap.parse_args(argv)
    ts = time.time()
    baseline_path = Path(args.baseline).resolve()
    baseline = baseline_path.read_bytes()
    manifest_path = Path(args.manifest).resolve()
    config_path = Path(args.config).resolve()
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    v3 = manifest.get('variants', {}).get('v3', {}).get('files', {})
    full_path = (ROOT / v3['full']['path']).resolve()
    app_path = (ROOT / v3['app']['path']).resolve()
    blob_path = (ROOT / manifest['flash']['blob']['file']).resolve()
    watch = [full_path, app_path, blob_path, manifest_path, config_path]
    before = {p: _equiv_mtime(p) for p in watch}
    suites = []
    bind = Recorder('binding-final-v3')
    bind.eq('v3 full image sha256 equals bound final hash', sha256_file(full_path), FINAL_FULL_SHA256)
    bind.eq('v3 app image sha256 equals bound final hash', sha256_file(app_path), FINAL_APP_SHA256)
    bind.eq('status_ext_v3.bin sha256 equals bound final hash', sha256_file(blob_path), FINAL_BLOB_SHA256)
    bind.eq('MANIFEST.json sha256 equals bound final hash', sha256_file(manifest_path), FINAL_MANIFEST_SHA256)
    bind.eq('lighting_config.json sha256 equals bound final hash', sha256_file(config_path), FINAL_CONFIG_SHA256)
    suites.append(bind)
    suites.append(selftest_v3_reference())
    suites.append(selftest_v2_contract(str(baseline_path)))
    cfg, cfg_rec = validate_config_file(config_path)
    suites.append(cfg_rec)
    raw_m = Recorder('manifest-v3-raw')
    check_manifest_v3(manifest, manifest_path, baseline_path, baseline, full_path, app_path, blob_path, config_path, raw_m)
    mrec = Recorder('manifest-v3')
    _emit_grouped(mrec, raw_m.items, MANIFEST_GROUPS, 'manifest')
    suites.append(mrec)
    for kind, path in (('app', app_path), ('full', full_path)):
        rep = analyze_candidate_v2(baseline, Path(path).read_bytes(), str(path), mtime=Path(path).stat().st_mtime)
        raw_sr = Recorder('static_v3[%s]-raw' % kind)
        for c in rep.checks:
            raw_sr.add(c.name, 'PASS' if c.ok else 'FAIL', c.detail)
        sr = Recorder('static_v3[%s]' % kind)
        _emit_grouped(sr, raw_sr.items, STATIC_GROUPS, 'static_v3[%s]' % kind)
        suites.append(sr)
    full_bytes = full_path.read_bytes()
    suites.append(run_dispatch_suite(full_bytes, 'v3-dispatch'))
    suites.append(run_timeline_suite(full_bytes, 'v3-timeline'))
    strec = Recorder('artifact-stability')
    after = {p: _equiv_mtime(p) for p in watch}
    changed = [rel(p) for p in watch if before[p] != after[p]]
    strec.check('artifact/manifest/config files unchanged (sha256+mtime_ns) during the test run', not changed, 'changed=%s' % changed)
    suites.append(strec)
    failed = [(s.suite, r) for s in suites for r in s.items if r.status == 'FAIL']
    overall_ok = not failed
    file_records = []

    def add_file(label, p):
        p = Path(p)
        if p.exists():
            st = p.stat()
            file_records.append((label, p, st.st_size, sha256_file(p), st.st_mtime))
    add_file('backup', baseline_path)
    add_file('final v3 full image', full_path)
    add_file('final v3 app-only image', app_path)
    add_file('assembled v3 blob 0x5A00-0x638C', blob_path)
    add_file('MANIFEST v3', manifest_path)
    add_file('lighting config v3', config_path)
    add_file('builder validation v3', ROOT / '.tmp' / 'firmware' / 'builder' / 'validation_report_v3.txt')
    add_file('builder selfcheck v3', ROOT / '.tmp' / 'firmware' / 'builder' / 'selfcheck_report_v3.txt')
    payload = {'generated_at': iso(ts), 'generated_epoch': ts, 'python': platform.python_version(), 'platform': platform.platform(), 'bound_hashes': {'full': FINAL_FULL_SHA256, 'app': FINAL_APP_SHA256, 'blob': FINAL_BLOB_SHA256, 'manifest': FINAL_MANIFEST_SHA256, 'config': FINAL_CONFIG_SHA256}, 'files': [{'label': label, 'path': str(p), 'size': size, 'sha256': sha, 'mtime': mt, 'mtime_iso': iso(mt)} for label, p, size, sha, mt in file_records], 'suites': [{'suite': s.suite, 'counts': s.counts(), 'items': [r.as_dict() for r in s.items]} for s in suites], 'overall': {'pass': overall_ok, 'counts': _counts(suites)}}
    report_md = build_report_v3(suites, manifest, file_records, ts)
    log_lines = []
    log_lines.append('generated: %s | Python %s | %s' % (iso(ts), platform.python_version(), platform.platform()))
    log_lines.append('bound v3 full sha256: %s' % FINAL_FULL_SHA256)
    for s in suites:
        log_lines.append('')
        log_lines.append('== %s | %s ==' % (s.suite, s.summary()))
        for r in s.items:
            log_lines.append('%-7s | %s | %s' % (r.status, r.name, r.detail))
    log_text = '\n'.join(log_lines) + '\n'
    if not args.no_write:
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime('%Y%m%d_%H%M%S', time.localtime(ts))
        (TMP_DIR / 'latest_v3_report.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        (TMP_DIR / ('v3_report_' + stamp + '.json')).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        (TMP_DIR / 'latest_v3_run.log').write_text(log_text, encoding='utf-8')
        (TMP_DIR / ('v3_run_' + stamp + '.log')).write_text(log_text, encoding='utf-8')
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(report_md + '\n', encoding='utf-8', newline='\n')
    total = _counts(suites)
    print('offline MK9 v3 firmware verification: ' + ('PASS' if overall_ok else 'FAIL'))
    print('bound v3 full sha256: %s' % FINAL_FULL_SHA256)
    print('totals: ' + ', '.join(('%s=%d' % (k, total.get(k, 0)) for k in ('PASS', 'FAIL', 'WARN', 'INFO', 'PENDING'))))
    for s in suites:
        print('  ' + s.summary())
    if failed:
        print('failures:')
        for suite, r in failed[:80]:
            print('  [%s] %s | %s' % (suite, r.name, r.detail[:300]))
        if len(failed) > 80:
            print('  ... and %d more' % (len(failed) - 80))
    if not args.no_write:
        print('reports: %s | %s | %s' % (Path(args.report), TMP_DIR / 'latest_v3_report.json', TMP_DIR / 'latest_v3_run.log'))
    return 0 if overall_ok else 1
if __name__ == '__main__':
    sys.exit(main())
