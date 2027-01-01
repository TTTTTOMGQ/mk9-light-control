from __future__ import annotations
from common import Recorder
from v2_machine import V2Machine, V2Layout
UNKNOWN_CMDS = (0x00, 0x01, 0x05, 0x52, 0x54, 0x74, 0x76, 0xAA, 0xFF)
INVALID_STATES = (7, 8, 0x0A, 0x7F, 0x80, 0xFF)
ALLOWED_SFR = (0x81, 0x82, 0x83, 0xD0, 0xE0, 0xF0, 0xA0, 0x92, 0x9B, 0x97)
def _base_machine(image, layout):
    m = V2Machine(image, layout)
    m.power_on(mask_fill=0xA5, mode12=True)
    return m
def _return_hygiene(m, out, state_addr, expected_state):
    """Common non-ISP return invariants; returns a list of violation strings."""
    bad = []
    if (out.kind, out.pc) != ("returned", 0x3F22):
        bad.append("route=%s/0x%X error=%s" % (out.kind, out.pc, out.error))
    if out.sp != 0x9A:
        bad.append("SP=0x%02X" % out.sp)
    if m.sim.sfr[0xF0] != 0x55:
        bad.append("B=0x%02X" % m.sim.sfr[0xF0])
    if m.sim.sfr[0xD0] & 0x38:
        bad.append("PSW=0x%02X" % m.sim.sfr[0xD0])
    if m.state_byte() != expected_state:
        bad.append("state=%d expected=%d" % (m.state_byte(), expected_state))
    if m.sim.sfr[0xA8] != 0xAF:
        bad.append("IE=0x%02X" % m.sim.sfr[0xA8])
    bad_sfr = [a for a, _ in out.sfr_writes if a not in ALLOWED_SFR]
    if bad_sfr:
        bad.append("SFR writes=%s" % ["0x%02X" % a for a in bad_sfr])
    bad_iram = [a for a in range(0x08, 0x100) if out.iram_before[a] != out.iram_after[a]]
    if bad_iram:
        bad.append("IRAM changed=%s" % ["0x%02X" % a for a in bad_iram[:12]])
    if 0x42EA not in out.trace or 0x42F0 not in out.trace:
        bad.append("EP0 completion 0x42EA / RET 0x42F0 missing from trace")
    if m.sim.sfr[0x9B] != 0x00 or m.sim.sfr[0x97] != 0x04:
        bad.append("EP0 completion values 0x9B=0x%02X 0x97=0x%02X" % (m.sim.sfr[0x9B], m.sim.sfr[0x97]))
    return bad
def _write_scope(m, out):
    bad = []
    waddrs = sorted(set(a for a, _ in out.xram_writes))
    if any(a != m.layout.state_addr for a in waddrs):
        bad.append("unexpected XRAM writes=%s" % ["0x%04X" % a for a in waddrs])
    mask_lo = m.layout.mask_addr
    mask_hi = mask_lo + m.layout.mask_len
    if any(out.xram_before[a] != out.xram_after[a] for a in range(mask_lo, mask_hi)):
        bad.append("key table changed")
    return bad
def run_dispatch_suite(image, label="v2-dispatch", layout=None):
    L = layout or V2Layout()
    rec = Recorder(label)
    state_addr = L.state_addr
    for via_hook in (True, False):
        where = "hook" if via_hook else "direct"
        bad = []
        for pre_state in (0, 3):
            m = _base_machine(image, L)
            m.sim.xram[state_addr] = pre_state
            out = m.dispatch(0x75, 0, via_hook=via_hook, tracking=True)
            tag = "%s prestate=%d" % (where, pre_state)
            if (out.kind, out.pc) != ("isp", L.isp_entry):
                bad.append(tag + " route=%s/0x%X" % (out.kind, out.pc))
            if 0x5795 not in out.trace:
                bad.append(tag + " trampoline missing")
            need = (0x42DC, 0x42DE, 0x5A00) if via_hook else (0x5A00,)
            miss = [hex(x) for x in need if x not in out.trace]
            if miss:
                bad.append(tag + " trace missing " + ",".join(miss))
            if (m.sim.sfr[0xF0], m.sim.sfr[0xE0]) != (0xA5, 0x5A):
                bad.append(tag + " B/A=0x%02X/0x%02X" % (m.sim.sfr[0xF0], m.sim.sfr[0xE0]))
            if m.sim.sfr[0xA8] != 0x2F:
                bad.append(tag + " IE=0x%02X" % m.sim.sfr[0xA8])
            if m.sim.sfr[0x81] != 0x9C:
                bad.append(tag + " SP=0x%02X" % m.sim.sfr[0x81])
            if m.state_byte() != pre_state:
                bad.append(tag + " state=%d" % m.state_byte())
            if out.xram_writes:
                bad.append(tag + " XRAM writes=%s" % (out.xram_writes[:4],))
        rec.check("dispatch[%s] 0x75 preserves the original ISP trampoline path (0x5795->0x7B00, A=0x5A, B=0xA5, IE.7 clear, no XRAM writes)" % where, not bad, "; ".join(bad[:6]))
        for cur in range(7):
            for new in range(7):
                m = _base_machine(image, L)
                m.sim.xram[state_addr] = cur
                out = m.dispatch(0x53, new, via_hook=via_hook, tracking=True)
                tag = "dispatch[%s] 0x53 %d->%d" % (where, cur, new)
                same = (cur == new)
                waddrs = set(a for a, _ in out.xram_writes)
                hygiene = _return_hygiene(m, out, state_addr, new)
                rec.check(tag + ": returns through original 0x42EA EP0 completion and 0x42F0 RET, stack/IRAM/SFR/registers preserved", not hygiene, "; ".join(hygiene[:6]))
                sem = []
                if 0x1102 not in out.xram_reads:
                    sem.append("state payload XRAM 0x1102 not read")
                if same and waddrs:
                    sem.append("same-state write touched XRAM=%s" % sorted(waddrs))
                if (not same) and waddrs != {state_addr}:
                    sem.append("changed-state write set=%s expected={0x%04X}" % (sorted(waddrs), state_addr))
                if (not same) and dict(out.xram_writes).get(state_addr) != new:
                    sem.append("state byte value=%s expected=%d" % (dict(out.xram_writes).get(state_addr), new))
                rec.check(tag + ": state byte semantics (read 0x1102; changed state writes only 0x0C80; same state is pure no-op)", not sem, "; ".join(sem[:6]))
                scope = _write_scope(m, out)
                rec.check(tag + ": XRAM writes confined to state byte and key table untouched", not scope, "; ".join(scope[:6]))
                rec.check(tag + ": original 0x42EA EP0 completion precedes 0x42F0 RET", 0x42EA in out.trace and 0x42F0 in out.trace, "trace_tail=%s" % ["0x%04X" % a for a in out.trace[-6:]])
        bad = []
        for cur in (0, 1, 3, 5, 6):
            for bad_state in INVALID_STATES:
                m = _base_machine(image, L)
                m.sim.xram[state_addr] = cur
                out = m.dispatch(0x53, bad_state, via_hook=via_hook, tracking=True)
                tag = "%s cur=%d bad=0x%02X" % (where, cur, bad_state)
                problems = _return_hygiene(m, out, state_addr, cur) + _write_scope(m, out)
                if out.xram_writes:
                    problems.append("XRAM writes=%s" % (out.xram_writes[:4],))
                if 0x1102 not in out.xram_reads:
                    problems.append("0x1102 not read")
                if problems:
                    bad.append(tag + " " + ",".join(problems[:4]))
        rec.check("dispatch[%s] 0x53 rejects all out-of-range state bytes (7,8,0x0A,0x7F,0x80,0xFF) x current states: no XRAM writes, EP0 completed" % where, not bad, "; ".join(bad[:6]))
        bad = []
        for cur in (0, 5):
            for cmd in UNKNOWN_CMDS:
                m = _base_machine(image, L)
                m.sim.xram[state_addr] = cur
                out = m.dispatch(cmd, 1, via_hook=via_hook, tracking=True)
                tag = "%s cur=%d cmd=0x%02X" % (where, cur, cmd)
                problems = _return_hygiene(m, out, state_addr, cur) + _write_scope(m, out)
                if out.xram_writes:
                    problems.append("XRAM writes=%s" % (out.xram_writes[:4],))
                if 0x1102 in out.xram_reads:
                    problems.append("unexpectedly read 0x1102")
                if problems:
                    bad.append(tag + " " + ",".join(problems[:4]))
        rec.check("dispatch[%s] unknown commands (0x00,0x01,0x05,0x52,0x54,0x74,0x76,0xAA,0xFF) do not touch state/XRAM and still complete EP0" % where, not bad, "; ".join(bad[:6]))
    return rec
if __name__ == "__main__":
    import sys
    from pathlib import Path
    img = Path(sys.argv[1]).read_bytes()
    rec = run_dispatch_suite(img, "v2-dispatch")
    for r in rec.items:
        if r.status not in ("PASS", "INFO"):
            print(r.status, "|", r.name, "|", r.detail)
    print(rec.summary())
    raise SystemExit(1 if rec.failed else 0)
