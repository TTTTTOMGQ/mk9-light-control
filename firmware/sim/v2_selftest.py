from __future__ import annotations
import os
from pathlib import Path
from common import Recorder
from contract_v2 import analyze_candidate_v2
def _synth_v2(base):
    c = bytearray(base)
    c[0x42DE:0x42E2] = bytes.fromhex("02 5A 00 00")
    c[0x3A07:0x3A0A] = bytes.fromhex("12 5A 40")
    c[0x5A00:0x5A08] = bytes([0x02, 0x5A, 0x00, 0x22, 0x75, 0x81, 0x40, 0x02])
    c[0x5A40:0x5A48] = bytes([0xC3, 0xE4, 0xF5, 0x90, 0x90, 0x0C, 0x80, 0xE0])
    c[0x63FE:0x6400] = bytes([0x12, 0x34])
    return bytes(c)
def _failed_detail(r):
    return "; ".join(x.name + ": " + x.detail for x in r.failed())[:300]
def _rejects(base, candidate, needle):
    r = analyze_candidate_v2(base, bytes(candidate), "<mutation>")
    hit = any(needle.lower() in (x.name + " " + x.detail).lower() for x in r.failed())
    return (not r.ok) and hit, r
def selftest_v2_contract(baseline_path):
    rec = Recorder("v2-contract-selftest")
    if not baseline_path or not os.path.exists(baseline_path):
        rec.fail("baseline backup exists", str(baseline_path))
        return rec
    base = Path(baseline_path).read_bytes()
    if len(base) != 0x8000:
        rec.fail("baseline is 32768 bytes", "len=%d" % len(base))
        return rec
    c = _synth_v2(base)
    r = analyze_candidate_v2(base, c, "<synthetic-v2>")
    rec.check("accepts synthetic v2 overlay image (last_nonzero 0x63FF, code_size 0xA00)",
              r.ok and r.variant == "v2" and r.last_nonzero == 0x63FF and r.code_size == 0xA00,
              _failed_detail(r) if not r.ok else "ok")
    r = analyze_candidate_v2(base, c[:0x7000], "<synthetic-v2-app>")
    rec.check("accepts synthetic v2 app-only image", r.ok and r.app_only, _failed_detail(r) if not r.ok else "ok")
    r = analyze_candidate_v2(base, base, "<baseline-as-v2>")
    rec.check("rejects unmodified baseline as v2", not r.ok, _failed_detail(r))
    preserved = [
        ("bootloader", 0x7FF0, "bootloader"),
        ("Game Mode page", 0x6800, "Game Mode"),
        ("config", 0x697A, "config"),
        ("keymap", 0x4744, "keymap"),
        ("trampoline", 0x5795, "trampoline"),
    ]
    bad = []
    for label, off, needle in preserved:
        m = bytearray(c); m[off] ^= 1
        ok, _ = _rejects(base, m, needle)
        if not ok:
            bad.append(label)
    rec.check("rejects mutations in bootloader / Game Mode page / config / keymap / trampoline", not bad, "not rejected: %s" % bad)
    bad = []
    for label, off in (("main-loop byte 0x3A02", 0x3A02), ("persistent boundary 0x6400", 0x6400)):
        m = bytearray(c); m[off] ^= 1
        ok, _ = _rejects(base, m, "confined")
        if not ok:
            bad.append(label)
    rec.check("rejects mutations outside the allowed window (0x3A02, 0x6400)", not bad, "not rejected: %s" % bad)
    m = bytearray(c); m[0x63FF] ^= 1
    r = analyze_candidate_v2(base, bytes(m), "<63FF-ok>")
    rec.check("allows code/table changes through 0x63FF", r.ok, _failed_detail(r) if not r.ok else "ok")
    bad = []
    m = bytearray(c); m[0x42DE:0x42E2] = bytes.fromhex("02 5B 00 00")
    ok, _ = _rejects(base, m, "0x42DE")
    if not ok: bad.append("wrong 0x42DE hook")
    m = bytearray(c); m[0x3A07:0x3A0A] = bytes.fromhex("12 44 12")
    ok, _ = _rejects(base, m, "0x3A07")
    if not ok: bad.append("missing 0x3A07 tick hook")
    rec.check("rejects wrong 0x42DE hook and missing 0x3A07 tick hook", not bad, "not rejected: %s" % bad)
    bad = []
    for label, candidate in (("truncated", c[:0x7FFF]), ("oversized", c + b"\x00")):
        r = analyze_candidate_v2(base, candidate, "<" + label + ">")
        if r.ok: bad.append(label)
    rec.check("rejects truncated and oversized images", not bad, "not rejected: %s" % bad)
    m = bytearray(c); m[0x5A00:0x5A02] = bytes.fromhex("12 5A")
    r = analyze_candidate_v2(base, bytes(m), "<short-code>")
    rec.check("accepts any content inside 0x5A00-0x63FF as long as hooks exist", r.ok, _failed_detail(r) if not r.ok else "ok")
    return rec
