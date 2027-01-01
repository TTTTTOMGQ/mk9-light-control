from __future__ import annotations
import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
BUILDER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BUILDER_DIR.parents[1]
DEFAULT_SOURCE = PROJECT_ROOT / "backups" / "mk9_flash_full_32k.bin"
DEFAULT_OUT = PROJECT_ROOT / ".tmp" / "firmware" / "builder"
DEFAULT_MANIFEST = BUILDER_DIR / "MANIFEST.json"
ORIGINAL_SHA256 = "b43aef255c01d414844471a3ff529a8c1fd572dc5486ecc347402f4d9bf88b8f"
DIRECT_NAMES = {0x82: "DPL", 0x83: "DPH", 0xE0: "ACC", 0xF0: "B", 0xD0: "PSW", 0x81: "SP"}
BIT_SFR = {0xA8: "IE", 0xD0: "PSW", 0x88: "TCON", 0x98: "SCON", 0xB8: "IP", 0xC8: "T2CON"}
W = [0.30, 0.80, 0.80, 0.30]
F5W = [0.50, 0.80, 0.80, 0.50]
VALLEY = 0.15
PLAN_PEAK = 0.48
AMP = 1.20
PEAK_AT = 135
INHALE_TOTAL = 300
FILL_STEP = 180
FILL_TOTAL = 720
LEG_MS = 2400
class VerifyError(RuntimeError):
    pass
def s8(v):
    return v - 256 if v >= 128 else v
def dname(a):
    return DIRECT_NAMES.get(a, f"0x{a:02X}")
def bname(bit):
    if bit < 0x80:
        return f"0x{0x20 + (bit >> 3):02X}.{bit & 7}"
    base = bit & 0xF8
    return f"{BIT_SFR.get(base, f'0x{base:02X}')}.{bit & 7}"
def decode(rom, pc):
    """Linear decoder for the instruction subset used by the v2 engine."""
    op = rom[pc]
    b1 = rom[pc + 1] if pc + 1 < len(rom) else 0
    b2 = rom[pc + 2] if pc + 2 < len(rom) else 0
    def rel3():
        return (pc + 3 + s8(b2)) & 0xFFFF
    def rel2():
        return (pc + 2 + s8(b1)) & 0xFFFF
    if op == 0x00:
        return 1, "NOP", "NOP"
    if op == 0x02:
        return 3, "LJMP", f"LJMP 0x{(b1 << 8) | b2:04X}"
    if op == 0x03:
        return 1, "RR", "RR A"
    if op == 0x04:
        return 1, "INC", "INC A"
    if 0x08 <= op <= 0x0F:
        return 1, "INC", f"INC R{op & 7}"
    if op == 0x10:
        return 3, "JBC", f"JBC {bname(b1)}, 0x{rel3():04X}"
    if op == 0x12:
        return 3, "LCALL", f"LCALL 0x{(b1 << 8) | b2:04X}"
    if op == 0x13:
        return 1, "RRC", "RRC A"
    if op == 0x14:
        return 1, "DEC", "DEC A"
    if 0x18 <= op <= 0x1F:
        return 1, "DEC", f"DEC R{op & 7}"
    if op == 0x20:
        return 3, "JB", f"JB {bname(b1)}, 0x{rel3():04X}"
    if op == 0x22:
        return 1, "RET", "RET"
    if op == 0x23:
        return 1, "RL", "RL A"
    if op == 0x24:
        return 2, "ADD", f"ADD A, #0x{b1:02X}"
    if op == 0x25:
        return 2, "ADD", f"ADD A, {dname(b1)}"
    if op in (0x26, 0x27):
        return 1, "ADD", f"ADD A, @R{op & 1}"
    if 0x28 <= op <= 0x2F:
        return 1, "ADD", f"ADD A, R{op & 7}"
    if op == 0x30:
        return 3, "JNB", f"JNB {bname(b1)}, 0x{rel3():04X}"
    if op == 0x33:
        return 1, "RLC", "RLC A"
    if op == 0x34:
        return 2, "ADDC", f"ADDC A, #0x{b1:02X}"
    if op == 0x35:
        return 2, "ADDC", f"ADDC A, {dname(b1)}"
    if 0x38 <= op <= 0x3F:
        return 1, "ADDC", f"ADDC A, R{op & 7}"
    if op == 0x40:
        return 2, "JC", f"JC 0x{rel2():04X}"
    if op == 0x50:
        return 2, "JNC", f"JNC 0x{rel2():04X}"
    if op == 0x42:
        return 2, "ORL", f"ORL {dname(b1)}, A"
    if op == 0x44:
        return 2, "ORL", f"ORL A, #0x{b1:02X}"
    if op == 0x45:
        return 2, "ORL", f"ORL A, {dname(b1)}"
    if 0x48 <= op <= 0x4F:
        return 1, "ORL", f"ORL A, R{op & 7}"
    if op == 0x54:
        return 2, "ANL", f"ANL A, #0x{b1:02X}"
    if op == 0x55:
        return 2, "ANL", f"ANL A, {dname(b1)}"
    if 0x58 <= op <= 0x5F:
        return 1, "ANL", f"ANL A, R{op & 7}"
    if op == 0x60:
        return 2, "JZ", f"JZ 0x{rel2():04X}"
    if op == 0x64:
        return 2, "XRL", f"XRL A, #0x{b1:02X}"
    if op == 0x65:
        return 2, "XRL", f"XRL A, {dname(b1)}"
    if 0x68 <= op <= 0x6F:
        return 1, "XRL", f"XRL A, R{op & 7}"
    if op == 0x70:
        return 2, "JNZ", f"JNZ 0x{rel2():04X}"
    if op == 0x74:
        return 2, "MOV", f"MOV A, #0x{b1:02X}"
    if op == 0x75:
        return 3, "MOV", f"MOV {dname(b1)}, #0x{b2:02X}"
    if 0x78 <= op <= 0x7F:
        return 2, "MOV", f"MOV R{op & 7}, #0x{b1:02X}"
    if op == 0x80:
        return 2, "SJMP", f"SJMP 0x{rel2():04X}"
    if 0x88 <= op <= 0x8F:
        return 2, "MOV", f"MOV {dname(b1)}, R{op & 7}"
    if op == 0x90:
        return 3, "MOV", f"MOV DPTR, #0x{(b1 << 8) | b2:04X}"
    if op == 0x93:
        return 1, "MOVC", "MOVC A, @A+DPTR"
    if op == 0x94:
        return 2, "SUBB", f"SUBB A, #0x{b1:02X}"
    if op == 0x95:
        return 2, "SUBB", f"SUBB A, {dname(b1)}"
    if 0x98 <= op <= 0x9F:
        return 1, "SUBB", f"SUBB A, R{op & 7}"
    if op == 0xA3:
        return 1, "INC", "INC DPTR"
    if op == 0xA4:
        return 1, "MUL", "MUL AB"
    if 0xA8 <= op <= 0xAF:
        return 2, "MOV", f"MOV R{op & 7}, {dname(b1)}"
    if op == 0xB4:
        return 3, "CJNE", f"CJNE A, #0x{b1:02X}, 0x{rel3():04X}"
    if op == 0xB5:
        return 3, "CJNE", f"CJNE A, {dname(b1)}, 0x{rel3():04X}"
    if 0xB8 <= op <= 0xBF:
        return 3, "CJNE", f"CJNE R{op & 7}, #0x{b1:02X}, 0x{rel3():04X}"
    if op == 0xC0:
        return 2, "PUSH", f"PUSH {dname(b1)}"
    if op == 0xC2:
        return 2, "CLR", f"CLR {bname(b1)}"
    if op == 0xC3:
        return 1, "CLR", "CLR C"
    if op == 0xC4:
        return 1, "SWAP", "SWAP A"
    if op == 0xD0:
        return 2, "POP", f"POP {dname(b1)}"
    if op == 0xD2:
        return 2, "SETB", f"SETB {bname(b1)}"
    if op == 0xD3:
        return 1, "SETB", "SETB C"
    if 0xD8 <= op <= 0xDF:
        return 2, "DJNZ", f"DJNZ R{op & 7}, 0x{rel2():04X}"
    if op == 0xE0:
        return 1, "MOVX", "MOVX A, @DPTR"
    if op == 0xE4:
        return 1, "CLR", "CLR A"
    if op == 0xE5:
        return 2, "MOV", f"MOV A, {dname(b1)}"
    if 0xE8 <= op <= 0xEF:
        return 1, "MOV", f"MOV A, R{op & 7}"
    if op == 0xF0:
        return 1, "MOVX", "MOVX @DPTR, A"
    if op == 0xF5:
        return 2, "MOV", f"MOV {dname(b1)}, A"
    if 0xF8 <= op <= 0xFF:
        return 1, "MOV", f"MOV R{op & 7}, A"
    raise VerifyError(f"decoder: unknown opcode 0x{op:02X} at 0x{pc:04X}")
class Emu:
    __slots__ = ("rom", "iram", "xram", "a", "b", "dptr", "sp", "c", "r", "sfr_extra")
    def __init__(self, rom):
        self.rom = rom
        self.iram = bytearray(256)
        self.xram = bytearray(0x1200)
        self.a = 0
        self.b = 0
        self.dptr = 0
        self.sp = 0x86
        self.c = 0
        self.r = [0] * 8
        self.sfr_extra = {0x9B: 0x00, 0x97: 0x00}
    def direct_get(self, addr):
        if addr < 0x80:
            return self.iram[addr]
        if addr == 0x82:
            return self.dptr & 0xFF
        if addr == 0x83:
            return (self.dptr >> 8) & 0xFF
        if addr == 0xE0:
            return self.a
        if addr == 0xF0:
            return self.b
        if addr == 0x81:
            return self.sp
        if addr in self.sfr_extra:
            return self.sfr_extra[addr]
        raise VerifyError(f"emu: unsupported direct read 0x{addr:02X}")
    def direct_set(self, addr, val):
        val &= 0xFF
        if addr < 0x80:
            self.iram[addr] = val
            return
        if addr == 0x82:
            self.dptr = (self.dptr & 0xFF00) | val
        elif addr == 0x83:
            self.dptr = (self.dptr & 0x00FF) | (val << 8)
        elif addr == 0xE0:
            self.a = val
        elif addr == 0xF0:
            self.b = val
        elif addr == 0x81:
            self.sp = val
        elif addr in self.sfr_extra:
            self.sfr_extra[addr] = val
        else:
            raise VerifyError(f"emu: unsupported direct write 0x{addr:02X}")
    def bit_get(self, bit):
        if bit < 0x80:
            return (self.iram[0x20 + (bit >> 3)] >> (bit & 7)) & 1
        raise VerifyError("emu: SFR bit access unsupported")
    def bit_set(self, bit, val):
        if bit < 0x80:
            addr = 0x20 + (bit >> 3)
            mask = 1 << (bit & 7)
            self.iram[addr] = (self.iram[addr] | mask) if val else (self.iram[addr] & (~mask & 0xFF))
        else:
            raise VerifyError("emu: SFR bit access unsupported")
    def push(self, v):
        self.sp = (self.sp + 1) & 0xFF
        self.iram[self.sp] = v & 0xFF
    def pop(self):
        v = self.iram[self.sp]
        self.sp = (self.sp - 1) & 0xFF
        return v
    def run(self, pc, stops, max_steps=8_000_000):
        rom = self.rom
        xram = self.xram
        iram = self.iram
        r = self.r
        steps = 0
        while pc not in stops:
            steps += 1
            if steps > max_steps:
                raise VerifyError(f"emu: step limit at PC=0x{pc:04X}")
            op = rom[pc]
            b1 = rom[pc + 1]
            b2 = rom[pc + 2]
            if op == 0x00:
                pc += 1
            elif op == 0x02:
                pc = (b1 << 8) | b2
            elif op == 0x03:  # RR A
                c = self.a & 1
                self.a = (self.a >> 1) | (c << 7)
                self.c = c
                pc += 1
            elif op == 0x04:
                self.a = (self.a + 1) & 0xFF
                pc += 1
            elif 0x08 <= op <= 0x0F:
                n = op & 7
                r[n] = (r[n] + 1) & 0xFF
                pc += 1
            elif op in (0x10, 0x20, 0x30):
                bit = self.bit_get(b1)
                take = (bit == 1) if op == 0x20 else (bit == 0)
                if op == 0x10 and bit:
                    self.bit_set(b1, 0)
                pc = (pc + 3 + s8(b2)) & 0xFFFF if take else pc + 3
            elif op == 0x12:
                ret = (pc + 3) & 0xFFFF
                self.push(ret & 0xFF)
                self.push((ret >> 8) & 0xFF)
                pc = (b1 << 8) | b2
            elif op == 0x13:  # RRC A
                nc = self.a & 1
                self.a = (self.a >> 1) | (self.c << 7)
                self.c = nc
                pc += 1
            elif op == 0x14:
                self.a = (self.a - 1) & 0xFF
                pc += 1
            elif 0x18 <= op <= 0x1F:
                n = op & 7
                r[n] = (r[n] - 1) & 0xFF
                pc += 1
            elif op == 0x22:
                hi = self.pop()
                lo = self.pop()
                pc = (hi << 8) | lo
            elif op == 0x23:  # RL A
                c = (self.a >> 7) & 1
                self.a = ((self.a << 1) | c) & 0xFF
                self.c = c
                pc += 1
            elif op == 0x24:
                total = self.a + b1
                self.a = total & 0xFF
                self.c = 1 if total > 0xFF else 0
                pc += 2
            elif op == 0x25:
                total = self.a + self.direct_get(b1)
                self.a = total & 0xFF
                self.c = 1 if total > 0xFF else 0
                pc += 2
            elif 0x28 <= op <= 0x2F:
                total = self.a + r[op & 7]
                self.a = total & 0xFF
                self.c = 1 if total > 0xFF else 0
                pc += 1
            elif op == 0x33:  # RLC A
                nc = (self.a >> 7) & 1
                self.a = ((self.a << 1) | self.c) & 0xFF
                self.c = nc
                pc += 1
            elif op == 0x34:
                total = self.a + b1 + self.c
                self.a = total & 0xFF
                self.c = 1 if total > 0xFF else 0
                pc += 2
            elif op == 0x35:
                total = self.a + self.direct_get(b1) + self.c
                self.a = total & 0xFF
                self.c = 1 if total > 0xFF else 0
                pc += 2
            elif 0x38 <= op <= 0x3F:
                total = self.a + r[op & 7] + self.c
                self.a = total & 0xFF
                self.c = 1 if total > 0xFF else 0
                pc += 1
            elif op == 0x40:
                pc = (pc + 2 + s8(b1)) & 0xFFFF if self.c else pc + 2
            elif op == 0x50:
                pc = (pc + 2 + s8(b1)) & 0xFFFF if not self.c else pc + 2
            elif op == 0x42:
                self.direct_set(b1, self.direct_get(b1) | self.a)
                pc += 2
            elif op == 0x43:
                self.direct_set(b1, self.direct_get(b1) | b2)
                pc += 3
            elif op == 0x44:
                self.a |= b1
                pc += 2
            elif op == 0x45:
                self.a |= self.direct_get(b1)
                pc += 2
            elif 0x48 <= op <= 0x4F:
                self.a |= r[op & 7]
                pc += 1
            elif op == 0x53:
                self.direct_set(b1, self.direct_get(b1) & b2)
                pc += 3
            elif op == 0x54:
                self.a &= b1
                pc += 2
            elif op == 0x55:
                self.a &= self.direct_get(b1)
                pc += 2
            elif 0x58 <= op <= 0x5F:
                self.a &= r[op & 7]
                pc += 1
            elif op == 0x60:
                pc = (pc + 2 + s8(b1)) & 0xFFFF if self.a == 0 else pc + 2
            elif op == 0x64:
                self.a ^= b1
                pc += 2
            elif op == 0x65:
                self.a ^= self.direct_get(b1)
                pc += 2
            elif 0x68 <= op <= 0x6F:
                self.a ^= r[op & 7]
                pc += 1
            elif op == 0x70:
                pc = (pc + 2 + s8(b1)) & 0xFFFF if self.a != 0 else pc + 2
            elif op == 0x74:
                self.a = b1
                pc += 2
            elif op == 0x75:
                self.direct_set(b1, b2)
                pc += 3
            elif 0x78 <= op <= 0x7F:
                r[op & 7] = b1
                pc += 2
            elif op == 0x80:
                pc = (pc + 2 + s8(b1)) & 0xFFFF
            elif 0x88 <= op <= 0x8F:
                self.direct_set(b1, r[op & 7])
                pc += 2
            elif op == 0x90:
                self.dptr = (b1 << 8) | b2
                pc += 3
            elif op == 0x93:
                addr = (self.a + self.dptr) & 0xFFFF
                if addr >= len(rom):
                    raise VerifyError(f"emu: MOVC out of range 0x{addr:04X}")
                self.a = rom[addr]
                pc += 1
            elif op == 0x94:
                total = self.a - b1 - self.c
                self.c = 1 if total < 0 else 0
                self.a = total & 0xFF
                pc += 2
            elif op == 0x95:
                total = self.a - self.direct_get(b1) - self.c
                self.c = 1 if total < 0 else 0
                self.a = total & 0xFF
                pc += 2
            elif 0x98 <= op <= 0x9F:
                total = self.a - r[op & 7] - self.c
                self.c = 1 if total < 0 else 0
                self.a = total & 0xFF
                pc += 1
            elif op == 0xA3:
                self.dptr = (self.dptr + 1) & 0xFFFF
                pc += 1
            elif op == 0xA4:
                prod = self.a * self.b
                self.a = prod & 0xFF
                self.b = (prod >> 8) & 0xFF
                self.c = 0
                pc += 1
            elif 0xA8 <= op <= 0xAF:
                r[op & 7] = self.direct_get(b1)
                pc += 2
            elif op == 0xB4:
                if self.a != b1:
                    self.c = 1 if self.a < b1 else 0
                    pc = (pc + 3 + s8(b2)) & 0xFFFF
                else:
                    self.c = 0
                    pc += 3
            elif op == 0xB5:
                rhs = self.direct_get(b1)
                if self.a != rhs:
                    self.c = 1 if self.a < rhs else 0
                    pc = (pc + 3 + s8(b2)) & 0xFFFF
                else:
                    self.c = 0
                    pc += 3
            elif 0xB8 <= op <= 0xBF:
                lhs = r[op & 7]
                if lhs != b1:
                    self.c = 1 if lhs < b1 else 0
                    pc = (pc + 3 + s8(b2)) & 0xFFFF
                else:
                    self.c = 0
                    pc += 3
            elif op == 0xC0:
                self.push(self.direct_get(b1))
                pc += 2
            elif op == 0xC2:
                self.bit_set(b1, 0)
                pc += 2
            elif op == 0xC3:
                self.c = 0
                pc += 1
            elif op == 0xC4:
                self.a = ((self.a & 0x0F) << 4) | (self.a >> 4)
                pc += 1
            elif op == 0xD0:
                self.direct_set(b1, self.pop())
                pc += 2
            elif op == 0xD2:
                self.bit_set(b1, 1)
                pc += 2
            elif op == 0xD3:
                self.c = 1
                pc += 1
            elif 0xD8 <= op <= 0xDF:
                n = op & 7
                r[n] = (r[n] - 1) & 0xFF
                pc = (pc + 2 + s8(b1)) & 0xFFFF if r[n] != 0 else pc + 2
            elif op == 0xE0:
                if self.dptr >= len(xram):
                    raise VerifyError(f"emu: XRAM read out of range 0x{self.dptr:04X}")
                self.a = xram[self.dptr]
                pc += 1
            elif op == 0xE4:
                self.a = 0
                pc += 1
            elif op == 0xE5:
                self.a = self.direct_get(b1)
                pc += 2
            elif 0xE8 <= op <= 0xEF:
                self.a = r[op & 7]
                pc += 1
            elif op == 0xF0:
                if self.dptr >= len(xram):
                    raise VerifyError(f"emu: XRAM write out of range 0x{self.dptr:04X}")
                xram[self.dptr] = self.a
                pc += 1
            elif op == 0xF5:
                self.direct_set(b1, self.a)
                pc += 2
            elif 0xF8 <= op <= 0xFF:
                r[op & 7] = self.a
                pc += 1
            else:
                raise VerifyError(f"emu: unsupported opcode 0x{op:02X} at 0x{pc:04X}")
        return pc
def sha256(b):
    return hashlib.sha256(b).hexdigest()
def smooth_ease(p):
    if p <= 0:
        return 0.0
    if p >= 1:
        return 1.0
    return p * p * (3.0 - 2.0 * p)
def inhale_factor(age):
    if age <= 0:
        return 0.0
    if age >= INHALE_TOTAL:
        return 1.0
    if age < PEAK_AT:
        return AMP * smooth_ease(age / PEAK_AT)
    q = (age - PEAK_AT) / (INHALE_TOTAL - PEAK_AT)
    return 1.0 + (AMP - 1.0) * (1.0 - smooth_ease(q))
class ModelRunning:
    """Independent float model of the 'inhale_peak' running animation, stepped per tick."""
    def __init__(self):
        self.t = 0
        self.fill_timer = 0
        self.leg_t16 = 0
        self.mode = 0
        self.leg = 0
        self.since = [None] * 12
        self.levels = [0.0] * 12
    def tick(self, dv):
        self.t += dv
        if self.mode == 0:
            self.fill_timer += dv
            if self.fill_timer >= FILL_TOTAL:
                ex = self.fill_timer - FILL_TOTAL
                self.leg_t16 = ex * 16
                self.mode = 1
                self.leg = 0
        else:
            self.leg_t16 += dv * 16
            while self.leg_t16 >= LEG_MS * 16:
                self.leg_t16 -= LEG_MS * 16
                self.leg = 1 if self.leg == 0 else (2 if self.leg == 1 else 1)
        aw = [0.0] * 12
        if self.mode == 0:
            fill_n = min(4, 1 + self.fill_timer // FILL_STEP)
            for i in range(12):
                if i < fill_n:
                    aw[i] = W[i]
                    if self.since[i] is None:
                        self.since[i] = i * FILL_STEP
                else:
                    self.since[i] = None
        else:
            u = self.leg_t16 / float(LEG_MS * 16)
            ease = 0.5 * (1.0 - math.cos(math.pi * u))
            if self.leg == 0:
                x = 14 * 0 - 0 + 12 * ease
            elif self.leg == 1:
                x = 12 - 16 * ease
            else:
                x = -4 + 16 * ease
            k0 = math.floor(x)
            frac = x - k0
            for i in range(4):
                a = k0 + i
                b = k0 + 1 + i
                if 0 <= a < 12:
                    aw[a] += (1.0 - frac) * W[i]
                if 0 <= b < 12:
                    aw[b] += frac * W[i]
            for i in range(12):
                if aw[i] > 1e-7:
                    if self.since[i] is None:
                        self.since[i] = self.t
                else:
                    self.since[i] = None
        levels = []
        for i in range(12):
            if aw[i] <= 0 or self.since[i] is None:
                levels.append(0.0)
                continue
            age = self.t - self.since[i]
            lf = inhale_factor(age) if age > 0 else 0.0
            levels.append(max(0.0, min(1.0, aw[i] * lf)))
        self.levels = levels
        return levels
def ideal_breath_levels(state, t):
    if state == 2:
        period, scale = 2400.0, 1.0
    elif state == 3:
        period, scale = 2400.0, PLAN_PEAK
    else:
        period, scale = 1200.0, 1.0
    wave = 0.5 - 0.5 * math.cos(2.0 * math.pi * t / period)
    inner = scale * (VALLEY + (1.0 - VALLEY) * wave)
    lv = [0.0] * 12
    for k in range(4):
        lv[4 + k] = inner * F5W[k]
    return lv
def ideal_error_levels(t):
    parity = int(t // 220) % 2
    lv = [0.0] * 12
    if parity == 0:
        lv[4] = F5W[0]
        lv[6] = F5W[2]
    else:
        lv[5] = F5W[1]
        lv[7] = F5W[3]
    return lv
class Checks:
    def __init__(self):
        self.lines = []
        self.results = []
    def check(self, name, cond, detail=""):
        status = "PASS" if cond else "FAIL"
        self.lines.append(f"[{status}] {name}" + (f" - {detail}" if detail else ""))
        self.results.append({"name": name, "pass": bool(cond), "detail": detail})
        if not cond:
            raise VerifyError(f"check failed: {name} {detail}")
    def note(self, text=""):
        self.lines.append(text)
def main(argv=None):
    ap = argparse.ArgumentParser(description="Independent offline self-check of MK9 firmware v3 machine code")
    ap.add_argument("--source", default=str(DEFAULT_SOURCE))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--config", default=str(PROJECT_ROOT / "firmware" / "config" / "lighting_config.json"))
    ap.add_argument("--report", default=str(DEFAULT_OUT / "selfcheck_report_v3.txt"))
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir)
    source = Path(args.source).read_bytes()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    c = Checks()
    try:
        full = (out_dir / "mk9_status_v3_full.bin").read_bytes()
        app = (out_dir / "mk9_status_v3_app.bin").read_bytes()
        blob = (out_dir / "status_ext_v3.bin").read_bytes()
        amap = json.loads((out_dir / "status_ext_v3.map.json").read_text(encoding="utf-8"))
        sym = amap["symbols"]
        origin = amap["origin"]
        code_end = sym["code_end"]
        tables_origin = manifest["flash"]["tables_origin"]
        tables_end = manifest["flash"]["tables_end"] + 1
        bad = []
        def want(label, cond):
            if not cond:
                bad.append(label)
        want("source backup SHA-256", sha256(source) == ORIGINAL_SHA256)
        want("full 32768 B / app 28672 B", len(full) == 0x8000 and len(app) == 0x7000)
        want("app == full[:0x7000]", app == full[:0x7000])
        want("full/app hashes match MANIFEST.variants.v3", manifest["variants"]["v3"]["files"]["full"]["sha256"] == sha256(full) and manifest["variants"]["v3"]["files"]["app"]["sha256"] == sha256(app))
        want("blob hash matches MANIFEST", manifest["flash"]["blob"]["sha256"] == sha256(blob))
        want("blob equals image at origin", full[origin:origin + len(blob)] == blob)
        want("MANIFEST config sha matches config file", manifest["config"]["sha256"] == sha256(Path(args.config).read_bytes()))
        want("MANIFEST hook targets and code_end match map symbols", manifest["hooks"]["frame_tick"]["target"] == sym["tick_start"] and manifest["hooks"]["command_dispatch"]["target"] == sym["disp_start"] and manifest["flash"]["code_end"] == code_end)
        want("MANIFEST v3 semantic fields present", manifest["state_machine"]["unread"].find("EASE_TBL") >= 0 and manifest["state_machine"]["error"].find("W5") >= 0 and manifest["state_machine"]["transition_nonrunning"]["full_bright"].find("1000") >= 0)
        c.check("static: image sizes, hashes, blob and MANIFEST/config identity", not bad, "; ".join(bad))
        bad = []
        want("code origin 0x5A00 / code_end <= tables / tables in range", origin == 0x5A00 and code_end <= tables_origin and tables_origin == 0x6040 and tables_end <= 0x6400)
        allowed = bytearray(0x8000)
        for s, e in ((0x42DE, 0x42E1), (0x3A07, 0x3A09), (0x5A00, 0x63FF)):
            allowed[s:e + 1] = b"\x01" * (e - s + 1)
        outside = [i for i in range(0x8000) if full[i] != source[i] and not allowed[i]]
        want("no byte changed outside 0x42DE-0x42E1, 0x3A07-0x3A09, 0x5A00-0x63FF (%d violations)" % len(outside), not outside)
        want("bootloader 0x7000-0x7FFF identical", full[0x7000:] == source[0x7000:])
        want("Game Mode pages / light config / keymap identical", full[0x6800:0x697A] == source[0x6800:0x697A] and full[0x697A:0x6982] == source[0x697A:0x6982] and full[0x6A00:0x6DC8] == source[0x6A00:0x6DC8])
        want("ISP trampoline and 0x3A01/0x3A04 calls identical", full[0x5795:0x579F] == source[0x5795:0x579F] and full[0x3A01:0x3A07] == bytes.fromhex("12 54 33 12 52 F0"))
        want("hooks: 0x42DE=02 5A 00 00 and 0x3A07=12 5A 40", full[0x42DE:0x42E2] == bytes.fromhex("02 5A 00 00") and full[0x3A07:0x3A0A] == bytes.fromhex("12 5A 40"))
        want("gap and tail zero", all(b == 0 for b in blob[code_end - origin:tables_origin - origin]) and all(b == 0 for b in full[tables_end:0x6400]))
        c.check("static: allowed-byte window, preserved regions, hooks, gap/tail", not bad, "; ".join(bad))
        pc = origin
        decoded = {}
        while pc < code_end:
            ln, mnem, text = decode(full, pc)
            decoded[pc] = (ln, mnem, full[pc:pc + ln])
            pc += ln
        c.check("linear decode lands exactly on code_end", pc == code_end, f"0x{pc:04X}")
        mismatch = []
        n_instr = 0
        for ent in amap["listing"]:
            if not ent["bytes"] or ent["addr"] >= code_end:
                continue
            addr = ent["addr"]
            raw = bytes.fromhex(ent["bytes"])
            n_instr += 1
            if addr not in decoded:
                mismatch.append(f"0x{addr:04X}: not a boundary")
                continue
            ln, mnem, dbytes = decoded[addr]
            op = ent["text"].split()[0]
            if dbytes != raw or mnem != op:
                mismatch.append(f"0x{addr:04X}: asm {op} {raw.hex()} vs dec {mnem} {dbytes.hex()}")
        c.check(f"all {n_instr} assembled instructions match independent decode", not mismatch, "; ".join(mismatch[:5]))
        def new_emu(mode12=False, state=0, now_ms=0):
            e = Emu(full)
            if mode12:
                e.iram[0x22] |= 0x08
            e.xram[0x0C80] = state
            set_timer(e, now_ms)
            return e
        def set_timer(e, ms):
            ms %= 1000
            e.xram[0x0AF9] = (ms >> 8) & 0xFF
            e.xram[0x0AFA] = ms & 0xFF
        def dispatch(e, cmd, state=0):
            """Run the real path 0x42D8 -> 0x42DE hook -> 0x5A00 -> 0x42EA EP0 completion -> 0x42F0 RET."""
            e.xram[0x1100:0x1106] = bytes([0x05, cmd, state & 0xFF, 0x00, 0x00, 0x00])
            sp0 = e.sp
            e.push(0x22)
            e.push(0x3F)
            e.dptr = 0x1100
            stop = e.run(0x42D8, {0x3F22, 0x5795})
            if stop == 0x3F22:
                sp_after = e.sp
                e.sp = sp0
                return stop, sp_after == sp0
            e.sp = sp0
            return stop, True
        def call_tick(e, now_ms):
            set_timer(e, now_ms)
            sp0 = e.sp
            stop = e.run(0x3A07, {0x4412})
            if stop != 0x4412:
                raise VerifyError(f"tick did not end at 0x4412 (got 0x{stop:04X})")
            ok = (e.sp == ((sp0 + 2) & 0xFF) and e.iram[(sp0 + 1) & 0xFF] == 0x0A and e.iram[(sp0 + 2) & 0xFF] == 0x3A)
            e.sp = sp0
            return ok
        def led(e):
            return bytes(e.xram[0x08CF:0x08CF + 126])
        def levels(e):
            return list(e.xram[0x08D1:0x08DD])
        def zeros_except(vals):
            out = [0] * 126
            for i, v in enumerate(vals):
                out[2 + i] = v
            return bytes(out)
        def maxdiff(a, b):
            return max(abs(x - y) for x, y in zip(a, b))
        e = new_emu(mode12=True, state=0)
        before = bytes(e.xram)
        e.a = 0x42
        stop, spok = dispatch(e, 0x75)
        changed = [i for i in range(len(e.xram)) if e.xram[i] != before[i] and not (0x1100 <= i <= 0x1105)]
        c.check("cmd 0x75 stops at 0x5795 (ISP), A=0, C=1, DPTR=0x1101, no XRAM writes, stack balanced",
                stop == 0x5795 and e.a == 0 and e.c == 1 and e.dptr == 0x1101 and not changed and spok,
                f"stop=0x{stop:04X} A=0x{e.a:02X} C={e.c} DPTR=0x{e.dptr:04X} changed={changed}")
        bad = []
        for st, prior in ((0, 0), (1, 0), (6, 0), (2, 5), (5, 0), (3, 1), (4, 6), (4, 4)):
            e = new_emu(mode12=True, state=prior)
            e.xram[0x0C81] = 0x5A
            e.xram[0x0C89] = 0x07
            before = bytes(e.xram)
            stop, spok = dispatch(e, 0x53, st)
            changed = [i for i in range(len(e.xram)) if e.xram[i] != before[i] and not (0x1100 <= i <= 0x1105)]
            allowed_changed = [] if st == prior else [0x0C80]
            if not (stop == 0x3F22 and e.xram[0x0C80] == st and spok and changed == allowed_changed):
                bad.append(f"{prior}->{st}: stop=0x{stop:04X} state={e.xram[0x0C80]} spok={spok} changed={changed}")
        c.check("cmd 0x53 valid states 0..6: only 0x0C80 changes on a change, same-state is a pure no-op, stack balanced", not bad, "; ".join(bad))
        bad = []
        for bad_state in (7, 8, 0x7F, 0xFF):
            e = new_emu(mode12=True, state=3)
            before = bytes(e.xram)
            stop, spok = dispatch(e, 0x53, bad_state)
            changed = [i for i in range(len(e.xram)) if e.xram[i] != before[i] and not (0x1100 <= i <= 0x1105)]
            if not (stop == 0x3F22 and e.xram[0x0C80] == 3 and not changed and spok):
                bad.append(f"state=0x{bad_state:02X} stop=0x{stop:04X} changed={changed}")
        c.check("cmd 0x53 state >6 is ignored (state stays 3, no XRAM writes)", not bad, "; ".join(bad))
        bad = []
        for cmd in (0x00, 0x01, 0x52, 0x54, 0x74, 0x76, 0xFF):
            e = new_emu(mode12=True, state=2)
            before = bytes(e.xram)
            stop, spok = dispatch(e, cmd, 1)
            changed = [i for i in range(len(e.xram)) if e.xram[i] != before[i] and not (0x1100 <= i <= 0x1105)]
            if not (stop == 0x3F22 and not changed and e.xram[0x0C80] == 2 and spok):
                bad.append(f"cmd=0x{cmd:02X} stop=0x{stop:04X} state={e.xram[0x0C80]} changed={changed}")
        c.check("unknown 0x05 commands finish at 0x3F22 with no XRAM writes and unchanged state", not bad, "; ".join(bad))
        bad = []
        for cmd, label, state0, state_after in ((0x53, "0x53", 2, 1), (0x52, "unknown 0x52", 2, 2)):
            e = new_emu(mode12=True, state=state0)
            e.sfr_extra[0x9B] = 0x5A
            e.sfr_extra[0x97] = 0x01
            stop, spok = dispatch(e, cmd, 1)
            if not (stop == 0x3F22 and spok and e.xram[0x0C80] == state_after and e.sfr_extra[0x9B] == 0x50 and e.sfr_extra[0x97] == 0x05):
                bad.append(f"{label}: stop=0x{stop:04X} state={e.xram[0x0C80]} 0x9B=0x{e.sfr_extra[0x9B]:02X} 0x97=0x{e.sfr_extra[0x97]:02X} spok={spok}")
        c.check("cmd 0x53 and unknown 0x05 runs original 0x42EA EP0 completion (0x9B high nibble kept, 0x97 bit2 set) then RET", not bad, "; ".join(bad))
        e = new_emu(mode12=True, state=0, now_ms=0)
        e.xram[0x08CF:0x08CF + 126] = bytes([0xA5]) * 126
        first_ok = call_tick(e, 0)
        idle_ok = first_ok and e.xram[0x0C81] == 1 and e.xram[0x0C82] == 0 and e.xram[0x0C85] == 0 and led(e) == bytes(126)
        call_tick(e, 8); call_tick(e, 16)
        idle_ok = idle_ok and led(e) == bytes(126) and e.xram[0x0C85] == 0
        e2 = new_emu(mode12=False, state=2, now_ms=0)
        sentinel = bytes(((i * 13 + 7) & 0xFF) for i in range(126))
        e2.xram[0x08CF:0x08CF + 126] = sentinel
        for t in (0, 8, 16):
            call_tick(e2, t)
        off_ok = led(e2) == sentinel and e2.xram[0x0C81] == 0
        e2.iram[0x22] |= 0x08
        ok = call_tick(e2, 24)
        exp2 = [0, 0, 0, 0, 19, 30, 30, 19, 0, 0, 0, 0]
        enter_ok = ok and e2.xram[0x0C81] == 1 and e2.xram[0x0C82] == 2 and e2.xram[0x0C85] == 0 and led(e2) == zeros_except(exp2)
        c.check("mode12: power-on idle clears 126B table, idle stays dark, mode12 off writes nothing and entering renders state2 t=0", idle_ok and off_ok and enter_ok,
                f"idle={idle_ok} off={off_ok} enter={enter_ok} levels={levels(e2)}")
        def _dv(frac, real_ms=8):
            total = frac + real_ms * 9
            return total // 10, total % 10
        e = new_emu(mode12=True, state=5, now_ms=0)
        e.xram[0x08CF:0x08CF + 126] = bytes([0x5A]) * 126
        ok = call_tick(e, 0)
        hold5 = [0, 0, 0, 0, 128, 204, 204, 128, 0, 0, 0, 0]
        bad = []
        if not (ok and led(e) == bytes(126)):
            bad.append("first tick not dark")
        frac, t = 0, 0
        worst = 0
        hold5_vals = (128, 204, 204, 128)
        for k in range(1, 150):
            dv, frac = _dv(frac); t += dv
            call_tick(e, 8 * k)
            got = levels(e)
            if t < 1000:
                rise = smooth_ease(t / 1000.0)
                exp = [0, 0, 0, 0] + [int(math.floor(hold5_vals[i] * rise + 0.5)) for i in range(4)] + [0, 0, 0, 0]
                d = maxdiff(exp, got); worst = max(worst, d)
                if d > 4:
                    bad.append(f"rise t={t} got={got} exp={exp} d={d}"); break
            elif got != hold5:
                bad.append(f"hold t={t} got={got}"); break
        for k in range(150, 156):
            call_tick(e, 8 * k)
        if led(e) != zeros_except(hold5):
            bad.append("hold changed after 150 ticks")
        c.check("state 5 unread: first tick dark, smoothEase(t/1000) rise with tol 4 LSB, steady [128,204,204,128] and no breathing", not bad,
                "; ".join(bad) if bad else f"maxdiff={worst} LSB")
        e = new_emu(mode12=True, state=6, now_ms=0)
        call_tick(e, 0)
        frac, t = 0, 0
        worst = 0
        okall = True
        for k in range(1, 190):
            dv, frac = _dv(frac); t += dv
            call_tick(e, 8 * k)
            exp = [int(math.floor(255.0 * v + 0.5)) for v in ideal_error_levels(t)]
            got = levels(e)
            worst = max(worst, maxdiff(exp, got))
            if got != exp:
                okall = False
        c.check("state 6 error alternation matches parity=floor(t/220)%%2 for 1.5s; F5/F7<->F6/F8, no dark gap", okall, f"maxdiff={worst}")
        bad = []
        for st, start_ms, ticks, tol in ((2, 0, 700, 6), (3, 0, 700, 6), (4, 996, 500, 6)):
            e = new_emu(mode12=True, state=st, now_ms=start_ms)
            call_tick(e, start_ms)
            frac, t = 0, 0
            worst = 0
            fail = None
            for k in range(1, ticks):
                dv, frac = _dv(frac); t += dv
                call_tick(e, start_ms + 8 * k)
                expf = ideal_breath_levels(st, t)
                exp = [int(math.floor(255.0 * v + 0.5)) for v in expf]
                got = levels(e)
                d = maxdiff(exp, got); worst = max(worst, d)
                if any(got[i] != 0 for i in range(12) if i < 4 or i > 7):
                    fail = f"tick {k} non F5-F8 lit: {got}"; break
                if d > tol:
                    fail = f"tick {k} t={t}: got={got} ideal={exp} maxdiff={d}"; break
            if fail:
                bad.append(f"state {st}: {fail}")
        c.check("states 2/3/4 breathing match the float model over 5600/5600/4000 ms real (tol 6 LSB, only F5-F8 lit)", not bad, "; ".join(bad))
        e = new_emu(mode12=True, state=1, now_ms=0)
        call_tick(e, 0)
        model = ModelRunning()
        frac, t = 0, 0
        worst = 0
        worst_k = 0
        fail = None
        for k in range(1, 1001):
            dv, frac = _dv(frac); t += dv
            call_tick(e, 8 * k)
            m = model.tick(dv)
            exp = [int(math.floor(255.0 * v + 0.5)) for v in m]
            got = levels(e)
            d = maxdiff(exp, got)
            if d > worst:
                worst = d; worst_k = k
            if d > 28:
                fail = f"tick {k} t={t}: got={got} ideal={exp} maxdiff={d}"; break
        c.check("state 1 running matches float model over ~8s real (fill F1-F4, inhale peaks, 4-key crossfade, 4 legs, endpoints x=12/-4, wrap; tol 28 LSB)", fail is None, fail or f"maxdiff={worst} LSB at tick {worst_k}")
        def e8_at(ms):
            return int(math.floor(255.0 * smooth_ease((ms >> 3) * 8 / 1000.0) + 0.5))
        def trans_expected(el, snap):
            if el < 1000:
                e8 = e8_at(el)
                return [s + int(math.floor((255 - s) * e8 / 256.0 + 0.5)) for s in snap]
            e8 = e8_at(el - 1000)
            return [255 - e8] * 12
        e = new_emu(mode12=True, state=5, now_ms=0)
        call_tick(e, 0)
        frac, t = 0, 0
        for k in range(1, 142):
            dv, frac = _dv(frac); t += dv
            call_tick(e, 8 * k)
        hold5_levels = [0, 0, 0, 0, 128, 204, 204, 128, 0, 0, 0, 0]
        pre_ok = levels(e) == hold5_levels and t >= 1000
        T0 = 8 * 141
        dispatch(e, 0x53, 2)
        call_tick(e, T0 + 8)
        start_ok = (e.xram[0x0C82] == 2 and e.xram[0x0C85] == 1 and e.xram[0x0C87] == 0 and e.xram[0x0C88] == 0 and e.xram[0x0C93] == 0 and e.xram[0x0C89] == 0 and e.xram[0x0C94] == 0 and e.xram[0x0C95] == 0 and e.xram[0x0C8A] == 0 and e.xram[0x0C8B] == 0 and list(e.xram[0x0C98:0x0CA4]) == hold5_levels and levels(e) == hold5_levels)
        fail = None
        worst = 0
        for k in range(1, 251):
            call_tick(e, T0 + 8 + 8 * k)
            el = 8 * k
            got = levels(e)
            if el < 2000:
                if e.xram[0x0C85] != 1:
                    fail = f"transition cleared early at el={el}"; break
                if e.xram[0x0C8A] != 0 or e.xram[0x0C8B] != 0 or e.xram[0x0C94] != 0 or e.xram[0x0C95] != 0 or e.xram[0x0C93] != 0 or e.xram[0x0C89] != 0:
                    fail = f"animation not frozen at el={el}"; break
                exp = trans_expected(el, hold5_levels)
                d = maxdiff(exp, got); worst = max(worst, d)
                if d > 2:
                    fail = f"el={el} got={got} exp={exp} d={d}"; break
                if el == 1000 and got != [255] * 12:
                    fail = f"at elapsed=1000 expected all-255, got {got}"; break
            else:
                if e.xram[0x0C85] != 0 or e.xram[0x0C82] != 2:
                    fail = f"at el={el} trans_active={e.xram[0x0C85]} eng={e.xram[0x0C82]}"; break
                exp = [0, 0, 0, 0, 19, 30, 30, 19, 0, 0, 0, 0]
                if got != exp:
                    fail = f"target t=0 at el={el} got={got} exp={exp}"; break
                if e.xram[0x0C8A] != 0 or e.xram[0x0C8B] != 0 or e.xram[0x0C93] != 0 or e.xram[0x0C89] != 0:
                    fail = f"target timers not 0 at end el={el}"; break
        call_tick(e, T0 + 8 + 8 * 251)
        pg = e.xram[0x0C8A] | (e.xram[0x0C8B] << 8)
        resume_ok = pg > 0 and e.xram[0x0C93] in (7, 8)
        c.check("state5->state2 transition: starts at elapsed 0 from snapshot, 1000ms real full-bright + 1000ms real fade (tol 2 LSB), animation frozen, at 2000ms target t=0, next tick resumes at 0.9x",
                pre_ok and start_ok and fail is None and resume_ok,
                "; ".join(x for x in [("" if pre_ok else "pre levels not held"), ("" if start_ok else "bad transition start flags"), (fail or ""), ("" if resume_ok else f"resume gen_pos={pg} dv={e.xram[0x0C93]}")] if x) or f"maxdiff={worst} LSB")
        e = new_emu(mode12=True, state=2, now_ms=0)
        call_tick(e, 0)
        first_init = e.xram[0x0C83] == 0 and e.xram[0x0C84] == 0
        exp_frac = [2, 4, 6, 8, 0, 2]
        exp_dv = [7, 7, 7, 7, 8, 7]
        got_frac, got_dv = [], []
        for k in range(1, 7):
            call_tick(e, 8 * k)
            got_frac.append(e.xram[0x0C89]); got_dv.append(e.xram[0x0C93])
        frac_ok = got_frac == exp_frac and got_dv == exp_dv
        e = new_emu(mode12=True, state=2, now_ms=996)
        call_tick(e, 996)
        call_tick(e, 4)
        wrap_ok = e.xram[0x0C83] == 4 and e.xram[0x0C84] == 0 and e.xram[0x0C93] == 7 and e.xram[0x0C89] == 2
        c.check("timebase: first tick stores last_ms=0, 6x8ms frames give dv=[7,7,7,7,8,7]/frac=[2,4,6,8,0,2], 996->4 wrap gives delta 8ms",
                first_init and frac_ok and wrap_ok, f"init={first_init} dv={got_dv} frac={got_frac} wrap={wrap_ok}")
        fails = [r for r in c.results if not r["pass"]]
        c.note("")
        c.note(f"RESULT: {'PASS' if not fails else 'FAIL'} ({len(c.results) - len(fails)}/{len(c.results)} checks)")
    except VerifyError as exc:
        c.note("")
        c.note(f"RESULT: FAIL - {exc}")
    text = "\n".join(c.lines) + "\n"
    Path(args.report).write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if not any("RESULT: FAIL" in ln for ln in c.lines) else 1
if __name__ == "__main__":
    raise SystemExit(main())
