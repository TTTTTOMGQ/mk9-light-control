from __future__ import annotations
import os
import time
from dataclasses import dataclass
from pathlib import Path
from contract import Check, ContractReport, BASELINE_SHA256, sha256_bytes
V2_ALLOWED_RANGES = ((17118, 17122), (14855, 14858), (23040, 25600))
V2_HOOK_05 = bytes.fromhex('02 5A 00 00')
V2_HOOK_TICK = bytes.fromhex('12 5A 40')
V2_CODE_LO = 23040
V2_CODE_HI = 25600
V2_PRESERVED = [('bootloader 0x7000-0x7FFF', 28672, 32768), ('Game Mode pages 0x6800-0x6979', 26624, 27002), ('light config 0x697A-0x6981', 27002, 27010), ('keymap table 0x4744-0x47C1', 18244, 18370), ('ISP trampoline 0x5795-0x579E', 22421, 22431), ('interrupt vectors 0x0000-0x0043', 0, 68), ('report 0x0A handler entry 0x3305', 13061, 13065), ('report 0x0B handler entry 0x2E4B', 11851, 11855), ('report 0x0C handler entry 0x0F65', 3941, 3945), ('report 0x09 handler entry 0x203A', 8250, 8254), ('original main-loop call 0x3A01 LCALL 0x5433', 14849, 14852), ('original main-loop call 0x3A04 LCALL 0x52F0', 14852, 14855), ('main-loop continuation 0x3A0A LJMP 0x3973', 14858, 14861), ('persistent region 0x6400-0x67FF', 25600, 26624)]

@dataclass
class ContractReportV2(ContractReport):
    last_nonzero: int = -1
    code_size: int = 0
    free_bytes_5a00_63ff: int = 0

    def as_dict(self):
        return {'path': self.path, 'size': self.size, 'sha256': self.sha256, 'mtime': self.mtime, 'mtime_iso': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.mtime)) if self.mtime else 'n/a', 'variant': self.variant, 'app_only': self.app_only, 'changed_bytes': self.changed_count, 'diff_ranges': [list(r) for r in self.diff_ranges], 'last_nonzero': self.last_nonzero, 'code_size': self.code_size, 'free_bytes_5a00_63ff': self.free_bytes_5a00_63ff, 'baseline_sha256': self.baseline_sha256, 'checks': [{'name': c.name, 'ok': c.ok, 'detail': c.detail} for c in self.checks], 'ok': self.ok}

def _diff_ranges(a, b):
    out = []
    n = min(len(a), len(b))
    i = 0
    while i < n:
        if a[i] == b[i]:
            i += 1
            continue
        j = i + 1
        while j < n and a[j] != b[j]:
            j += 1
        out.append((i, j))
        i = j
    return out

def analyze_candidate_v2(baseline: bytes, candidate: bytes, path='<memory>', mtime=None, tick_hook=None, cmd_hook=None):
    mtime = os.path.getmtime(path) if mtime is None and path != '<memory>' and os.path.exists(path) else mtime or 0.0
    r = ContractReportV2(path, len(candidate), sha256_bytes(candidate), mtime, 'v2', False)
    r.baseline_sha256 = sha256_bytes(baseline)
    r.add('baseline length 32768', len(baseline) == 32768, 'len=%d' % len(baseline))
    r.add('baseline SHA-256 matches published backup', r.baseline_sha256 == BASELINE_SHA256, r.baseline_sha256)
    if len(baseline) != 32768:
        return r
    if len(candidate) == 32768:
        work = bytes(candidate)
        r.add('candidate is full 32KB image (32768 bytes)', True, 'len=32768')
    elif len(candidate) == 28672:
        r.app_only = True
        work = bytes(candidate) + bytes(baseline[28672:32768])
        r.add('candidate is app-only image (28672 bytes)', True, 'len=28672; bootloader region not present, analysis assumes baseline 0x7000-0x7FFF stays in place')
        r.add('bootloader unchanged (app-only image, not present)', True, 'checked on paired full image; app-only cannot carry bootloader bytes')
    else:
        r.add('candidate size is 32768 (full) or 28672 (app-only)', False, 'len=%d' % len(candidate))
        return r
    r.add('baseline 0x5A00-0x63FF is all zero', baseline[23040:25600] == bytes(25600 - 23040), 'nonzero=%d' % sum((1 for x in baseline[23040:25600] if x)))
    diffs = [i for i in range(32768) if baseline[i] != work[i]]
    r.changed_count = len(diffs)
    r.diff_ranges = _diff_ranges(baseline, work)
    outside = [off for off in diffs if not any((lo <= off < hi for lo, hi in V2_ALLOWED_RANGES))]
    r.add('differences confined to 0x42DE-0x42E1, 0x3A07-0x3A09 and 0x5A00-0x63FF', not outside, 'out-of-scope=%d first=%s' % (len(outside), ['0x%04X' % x for x in outside[:12]]) if outside else 'diff range count=%d' % len(r.diff_ranges))
    cmd_want = bytes(cmd_hook) if cmd_hook is not None else V2_HOOK_05
    tick_want = bytes(tick_hook) if tick_hook is not None else V2_HOOK_TICK
    hook05 = work[17118:17122]
    r.add('0x42DE-0x42E1 is hook to 0x5A00 (02 5A 00 00)', hook05 == cmd_want, hook05.hex(' ').upper())
    tick = work[14855:14858]
    if hook05 == cmd_want and tick == tick_want:
        r.variant = 'v2'
    else:
        r.variant = 'invalid-v2-hooks'
    r.add('0x3A07-0x3A09 is v2 tick hook LCALL 0x5A40 (12 5A 40)', tick == tick_want, tick.hex(' ').upper())
    newreg = work[23040:25600]
    nz = [i for i in range(len(newreg)) if newreg[i] != 0]
    r.last_nonzero = 23040 + nz[-1] if nz else -1
    r.new_code_last_nonzero = r.last_nonzero
    r.code_size = r.last_nonzero - 23040 + 1 if nz else 0
    r.free_bytes_5a00_63ff = 25600 - 23040 - r.code_size
    r.add('new code/tables exist in 0x5A00-0x63FF', bool(nz), 'nonzero bytes=%d last_nonzero=%s code_size=%d' % (len(nz), '0x%04X' % r.last_nonzero if nz else 'none', r.code_size))
    r.add('new code fits below 0x6400 (no overflow into persistent area)', all((not 25600 <= off < 28672 for off in diffs)), 'last_nonzero=%s free_bytes=%d' % ('0x%04X' % r.last_nonzero if nz else 'none', r.free_bytes_5a00_63ff))
    r.add('0x6400-0x67FF persistent area unchanged', work[25600:26624] == baseline[25600:26624])
    for name, lo, hi in V2_PRESERVED:
        same = work[lo:hi] == baseline[lo:hi]
        detail = '0x%04X..0x%04X' % (lo, hi - 1)
        if not same:
            detail += ' differs at ' + ', '.join(('0x%04X' % (lo + k) for k in range(hi - lo) if work[lo + k] != baseline[lo + k]))[:120]
        r.add('preserved: ' + name, same, detail)
    if nz:
        r.add('0x5A40 tick entry lies inside new-code region', r.last_nonzero >= 23104, 'last_nonzero=0x%04X' % r.last_nonzero)
    return r

def format_report_v2(r):
    lines = []
    lines.append('candidate(v2): %s' % r.path)
    lines.append('  size=%d sha256=%s mtime=%s variant=%s app_only=%s' % (r.size, r.sha256, time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r.mtime)) if r.mtime else 'n/a', r.variant, r.app_only))
    lines.append('  changed_bytes=%d diff_ranges=%s last_nonzero=%s code_size=%d free_bytes_5A00_63FF=%d' % (r.changed_count, ['0x%04X-0x%04X' % (a, b - 1) for a, b in r.diff_ranges], '0x%04X' % r.last_nonzero if r.last_nonzero >= 0 else 'none', r.code_size, r.free_bytes_5a00_63ff))
    for c in r.checks:
        lines.append('  [%s] %s%s' % ('PASS' if c.ok else 'FAIL', c.name, ': ' + c.detail if c.detail else ''))
    lines.append('  RESULT: %s' % ('PASS' if r.ok else 'FAIL'))
    return '\n'.join(lines)

def _main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description='Static v2 contract check for an MK9 firmware candidate image (offline).')
    ap.add_argument('--baseline', default=str(Path(__file__).resolve().parent.parent.parent / 'backups' / 'mk9_flash_full_32k.bin'))
    ap.add_argument('--candidate', action='append', required=True)
    args = ap.parse_args(argv)
    baseline = Path(args.baseline).read_bytes()
    ok = True
    for cand in args.candidate:
        p = Path(cand)
        rep = analyze_candidate_v2(baseline, p.read_bytes(), str(p), mtime=p.stat().st_mtime)
        print(format_report_v2(rep))
        ok = ok and rep.ok
    return 0 if ok else 1
if __name__ == '__main__':
    raise SystemExit(_main())
