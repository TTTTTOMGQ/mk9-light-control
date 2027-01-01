from __future__ import annotations
class SimError(Exception):
    """Raised for an undefined opcode or a simulator contract violation."""
CY = 0x80
AC = 0x40
OV = 0x04
PSW_ADDR = 0xD0
ACC_ADDR = 0xE0
B_ADDR = 0xF0
SP_ADDR = 0x81
DPL_ADDR = 0x82
DPH_ADDR = 0x83
P2_ADDR = 0xA0
IE_ADDR = 0xA8
class MCS51:
    def __init__(self, code=b""):
        if len(code) > 0x10000:
            raise ValueError("code image larger than 64K")
        self.code = bytearray(0x10000)
        self.code[:len(code)] = code
        self.iram = bytearray(256)
        self.xram = bytearray(0x10000)
        self.sfr = bytearray(256)
        self.sfr[SP_ADDR] = 0x07
        self.pc = 0
        self.tracking = False
        self.cur_pc = 0
        self.steps = 0
        self.trace = []
        self.stub_hits = []
        self.xram_reads = []
        self.xram_writes = []
        self.sfr_writes = []
        self.iram_writes = []
        self.max_trace = 20000
    def reset_logs(self):
        self.steps = 0
        self.trace = []
        self.stub_hits = []
        self.xram_reads = []
        self.xram_writes = []
        self.sfr_writes = []
        self.iram_writes = []
    def _log_iram(self, addr, val):
        if self.tracking:
            self.iram_writes.append((addr, val & 0xFF, self.cur_pc))
    def _log_sfr(self, addr, val):
        if self.tracking:
            self.sfr_writes.append((addr, val & 0xFF, self.cur_pc))
    def _log_xram_read(self, addr):
        if self.tracking:
            self.xram_reads.append((addr & 0xFFFF, self.cur_pc))
    @property
    def acc(self):
        return self.sfr[ACC_ADDR]
    @property
    def psw(self):
        return self.sfr[PSW_ADDR]
    @property
    def b(self):
        return self.sfr[B_ADDR]
    @property
    def sp(self):
        return self.sfr[SP_ADDR]
    @sp.setter
    def sp(self, value):
        self.sfr[SP_ADDR] = value & 0xFF
    @property
    def dptr(self):
        return (self.sfr[DPH_ADDR] << 8) | self.sfr[DPL_ADDR]
    @dptr.setter
    def dptr(self, value):
        value &= 0xFFFF
        self.sfr[DPH_ADDR] = (value >> 8) & 0xFF
        self.sfr[DPL_ADDR] = value & 0xFF
    def _update_parity(self):
        p = bin(self.sfr[ACC_ADDR]).count("1") & 1
        self.sfr[PSW_ADDR] = (self.sfr[PSW_ADDR] & 0xFE) | p
    def set_acc(self, value, log=True):
        value &= 0xFF
        self.sfr[ACC_ADDR] = value
        self._update_parity()
        if log and self.tracking:
            self.sfr_writes.append((ACC_ADDR, value, self.cur_pc))
    def cy(self):
        return 1 if (self.sfr[PSW_ADDR] & CY) else 0
    def set_cy(self, value):
        if value:
            self.sfr[PSW_ADDR] |= CY
        else:
            self.sfr[PSW_ADDR] &= ~CY & 0xFF
    def _set_psw_flags(self, clear_mask, set_mask):
        self.sfr[PSW_ADDR] = (self.sfr[PSW_ADDR] & ~clear_mask & 0xFF) | set_mask
    def _reg_addr(self, r):
        return (self.sfr[PSW_ADDR] & 0x18) + (r & 7)
    def _reg(self, r):
        return self.iram[self._reg_addr(r)]
    def _set_reg(self, r, value):
        addr = self._reg_addr(r)
        self.iram[addr] = value & 0xFF
        self._log_iram(addr, value)
    def _ri_addr(self, i):
        return self._reg(i)
    def _direct_read(self, addr):
        addr &= 0xFF
        if addr < 0x80:
            return self.iram[addr]
        return self.sfr[addr]
    def _direct_write(self, addr, value, log=True):
        addr &= 0xFF
        value &= 0xFF
        if addr < 0x80:
            self.iram[addr] = value
            if log:
                self._log_iram(addr, value)
        elif addr == ACC_ADDR:
            self.set_acc(value, log)
        else:
            self.sfr[addr] = value
            if log:
                self._log_sfr(addr, value)
    def _iram_write(self, addr, value):
        addr &= 0xFF
        value &= 0xFF
        self.iram[addr] = value
        self._log_iram(addr, value)
    def _get_bit(self, bit):
        bit &= 0xFF
        if bit < 0x80:
            return (self.iram[0x20 + (bit >> 3)] >> (bit & 7)) & 1
        base = bit & 0xF8
        return (self.sfr[base] >> (bit & 7)) & 1
    def _set_bit(self, bit, value):
        bit &= 0xFF
        value &= 1
        if bit < 0x80:
            addr = 0x20 + (bit >> 3)
            mask = 1 << (bit & 7)
            new = (self.iram[addr] & ~mask & 0xFF) | (value << (bit & 7))
            self.iram[addr] = new
            self._log_iram(addr, new)
        else:
            base = bit & 0xF8
            mask = 1 << (bit & 7)
            new = (self.sfr[base] & ~mask & 0xFF) | (value << (bit & 7))
            self.sfr[base] = new
            self._log_sfr(base, new)
            if base == ACC_ADDR:
                self._update_parity()
    def push(self, value):
        sp = (self.sfr[SP_ADDR] + 1) & 0xFF
        self.sfr[SP_ADDR] = sp
        self._log_sfr(SP_ADDR, sp)
        self.iram[sp] = value & 0xFF
        self._log_iram(sp, value)
    def pop(self):
        sp = self.sfr[SP_ADDR]
        value = self.iram[sp]
        self.sfr[SP_ADDR] = (sp - 1) & 0xFF
        self._log_sfr(SP_ADDR, self.sfr[SP_ADDR])
        return value
    def _push16(self, addr):
        self.push(addr & 0xFF)
        self.push((addr >> 8) & 0xFF)
    def _pop16(self):
        hi = self.pop()
        lo = self.pop()
        return ((hi << 8) | lo) & 0xFFFF
    def read_xram(self, addr):
        addr &= 0xFFFF
        self._log_xram_read(addr)
        return self.xram[addr]
    def write_xram(self, addr, value):
        addr &= 0xFFFF
        value &= 0xFF
        self.xram[addr] = value
        if self.tracking:
            self.xram_writes.append((addr, value, self.cur_pc))
    def _fetch(self):
        value = self.code[self.pc]
        self.pc = (self.pc + 1) & 0xFFFF
        return value
    def _rel_target(self):
        off = self._fetch()
        if off >= 0x80:
            off -= 0x100
        return (self.pc + off) & 0xFFFF
    def _do_add(self, b, use_carry):
        a = self.acc
        c = self.cy() if use_carry else 0
        total = a + b + c
        res = total & 0xFF
        cy = 1 if total > 0xFF else 0
        ac = 1 if ((a & 0x0F) + (b & 0x0F) + c) > 0x0F else 0
        ov = 1 if ((a ^ res) & (b ^ res) & 0x80) else 0
        self._set_psw_flags(CY | AC | OV, (CY if cy else 0) | (AC if ac else 0) | (OV if ov else 0))
        self.set_acc(res)
    def _do_subb(self, b):
        a = self.acc
        borrow = self.cy()
        total = a - b - borrow
        res = total & 0xFF
        cy = 1 if total < 0 else 0
        ac = 1 if (a & 0x0F) < ((b & 0x0F) + borrow) else 0
        ov = 1 if ((a ^ b) & (a ^ res) & 0x80) else 0
        self._set_psw_flags(CY | AC | OV, (CY if cy else 0) | (AC if ac else 0) | (OV if ov else 0))
        self.set_acc(res)
    def _do_da(self):
        orig = self.acc
        cy = self.cy()
        ac = bool(self.sfr[PSW_ADDR] & AC)
        a = orig
        if (orig & 0x0F) > 9 or ac:
            a += 0x06
        if orig > 0x99 or cy:
            a += 0x60
            cy = 1
        else:
            cy = 0
        self.set_acc(a & 0xFF)
        self.set_cy(cy)
    def _exec(self, op):
        if op == 0x00:
            return
        if (op & 0x1F) == 0x01:  # AJMP addr11
            imm = self._fetch()
            self.pc = ((self.pc & 0xF800) | ((op & 0xE0) << 3) | imm) & 0xFFFF
            return
        if (op & 0x1F) == 0x11:  # ACALL addr11
            imm = self._fetch()
            target = ((self.pc & 0xF800) | ((op & 0xE0) << 3) | imm) & 0xFFFF
            self._push16(self.pc)
            self.pc = target
            return
        if op == 0x02:
            hi = self._fetch()
            lo = self._fetch()
            self.pc = (hi << 8) | lo
            return
        if op == 0x12:
            hi = self._fetch()
            lo = self._fetch()
            target = (hi << 8) | lo
            self._push16(self.pc)
            self.pc = target
            return
        if op == 0x22 or op == 0x32:  # RET / RETI
            self.pc = self._pop16()
            return
        if op == 0x03:  # RR A
            a = self.acc
            self.set_acc(((a >> 1) | ((a & 1) << 7)) & 0xFF)
            return
        if op == 0x23:  # RL A
            a = self.acc
            self.set_acc(((a << 1) | (a >> 7)) & 0xFF)
            return
        if op == 0x13:  # RRC A
            a = self.acc
            c = self.cy()
            self.set_cy(a & 1)
            self.set_acc(((a >> 1) | (c << 7)) & 0xFF)
            return
        if op == 0x33:  # RLC A
            a = self.acc
            c = self.cy()
            self.set_cy((a >> 7) & 1)
            self.set_acc(((a << 1) | c) & 0xFF)
            return
        if op == 0x04:
            self.set_acc(self.acc + 1)
            return
        if op == 0x14:
            self.set_acc(self.acc - 1)
            return
        if op == 0x05 or op == 0x15:
            addr = self._fetch()
            val = self._direct_read(addr)
            self._direct_write(addr, (val + 1) if op == 0x05 else (val - 1))
            return
        if op in (0x06, 0x07, 0x16, 0x17):
            addr = self._ri_addr(op & 1)
            val = self.iram[addr]
            self._iram_write(addr, (val + 1) if op in (0x06, 0x07) else (val - 1))
            return
        if 0x08 <= op <= 0x0F:
            self._set_reg(op & 7, (self._reg(op & 7) + 1) & 0xFF)
            return
        if 0x18 <= op <= 0x1F:
            self._set_reg(op & 7, (self._reg(op & 7) - 1) & 0xFF)
            return
        if op == 0xA3:  # INC DPTR
            self.dptr = (self.dptr + 1) & 0xFFFF
            self._log_sfr(DPH_ADDR, self.sfr[DPH_ADDR])
            self._log_sfr(DPL_ADDR, self.sfr[DPL_ADDR])
            return
        if 0x24 <= op <= 0x2F:
            if op == 0x24:
                b = self._fetch()
            elif op == 0x25:
                b = self._direct_read(self._fetch())
            elif op in (0x26, 0x27):
                b = self.iram[self._ri_addr(op & 1)]
            else:
                b = self._reg(op & 7)
            self._do_add(b, False)
            return
        if 0x34 <= op <= 0x3F:
            if op == 0x34:
                b = self._fetch()
            elif op == 0x35:
                b = self._direct_read(self._fetch())
            elif op in (0x36, 0x37):
                b = self.iram[self._ri_addr(op & 1)]
            else:
                b = self._reg(op & 7)
            self._do_add(b, True)
            return
        if 0x94 <= op <= 0x9F:
            if op == 0x94:
                b = self._fetch()
            elif op == 0x95:
                b = self._direct_read(self._fetch())
            elif op in (0x96, 0x97):
                b = self.iram[self._ri_addr(op & 1)]
            else:
                b = self._reg(op & 7)
            self._do_subb(b)
            return
        if 0x44 <= op <= 0x4F:
            if op == 0x44:
                b = self._fetch()
            elif op == 0x45:
                b = self._direct_read(self._fetch())
            elif op in (0x46, 0x47):
                b = self.iram[self._ri_addr(op & 1)]
            else:
                b = self._reg(op & 7)
            self.set_acc(self.acc | b)
            return
        if 0x54 <= op <= 0x5F:
            if op == 0x54:
                b = self._fetch()
            elif op == 0x55:
                b = self._direct_read(self._fetch())
            elif op in (0x56, 0x57):
                b = self.iram[self._ri_addr(op & 1)]
            else:
                b = self._reg(op & 7)
            self.set_acc(self.acc & b)
            return
        if 0x64 <= op <= 0x6F:
            if op == 0x64:
                b = self._fetch()
            elif op == 0x65:
                b = self._direct_read(self._fetch())
            elif op in (0x66, 0x67):
                b = self.iram[self._ri_addr(op & 1)]
            else:
                b = self._reg(op & 7)
            self.set_acc(self.acc ^ b)
            return
        if op in (0x42, 0x43, 0x52, 0x53, 0x62, 0x63):
            addr = self._fetch()
            val = self._direct_read(addr)
            if op & 0x01:
                operand = self._fetch()
            else:
                operand = self.acc
            if (op & 0xF0) == 0x40:
                val |= operand
            elif (op & 0xF0) == 0x50:
                val &= operand
            else:
                val ^= operand
            self._direct_write(addr, val)
            return
        if op == 0x40:
            target = self._rel_target()
            if self.cy():
                self.pc = target
            return
        if op == 0x50:
            target = self._rel_target()
            if not self.cy():
                self.pc = target
            return
        if op == 0x60:
            target = self._rel_target()
            if self.acc == 0:
                self.pc = target
            return
        if op == 0x70:
            target = self._rel_target()
            if self.acc != 0:
                self.pc = target
            return
        if op == 0x80:
            self.pc = self._rel_target()
            return
        if op == 0x73:
            self.pc = (self.acc + self.dptr) & 0xFFFF
            return
        if op in (0x10, 0x20, 0x30):
            bit = self._fetch()
            target = self._rel_target()
            val = self._get_bit(bit)
            take = False
            if op == 0x10:  # JBC
                if val:
                    self._set_bit(bit, 0)
                    take = True
            elif op == 0x20:  # JB
                take = bool(val)
            else:  # JNB
                take = not val
            if take:
                self.pc = target
            return
        if op == 0x74:
            self.set_acc(self._fetch())
            return
        if op == 0x75:
            addr = self._fetch()
            imm = self._fetch()
            self._direct_write(addr, imm)
            return
        if op in (0x76, 0x77):
            imm = self._fetch()
            self._iram_write(self._ri_addr(op & 1), imm)
            return
        if 0x78 <= op <= 0x7F:
            self._set_reg(op & 7, self._fetch())
            return
        if op == 0x85:  # MOV direct, direct (encoding: src, dst)
            src = self._fetch()
            dst = self._fetch()
            self._direct_write(dst, self._direct_read(src))
            return
        if op in (0x86, 0x87):
            dst = self._fetch()
            self._direct_write(dst, self.iram[self._ri_addr(op & 1)])
            return
        if 0x88 <= op <= 0x8F:
            dst = self._fetch()
            self._direct_write(dst, self._reg(op & 7))
            return
        if op == 0x90:
            hi = self._fetch()
            lo = self._fetch()
            self.sfr[DPH_ADDR] = hi
            self.sfr[DPL_ADDR] = lo
            self._log_sfr(DPH_ADDR, hi)
            self._log_sfr(DPL_ADDR, lo)
            return
        if op in (0xA6, 0xA7):
            src = self._fetch()
            self._iram_write(self._ri_addr(op & 1), self._direct_read(src))
            return
        if 0xA8 <= op <= 0xAF:
            src = self._fetch()
            self._set_reg(op & 7, self._direct_read(src))
            return
        if op == 0xE5:
            self.set_acc(self._direct_read(self._fetch()))
            return
        if op in (0xE6, 0xE7):
            self.set_acc(self.iram[self._ri_addr(op & 1)])
            return
        if 0xE8 <= op <= 0xEF:
            self.set_acc(self._reg(op & 7))
            return
        if op == 0xF5:
            addr = self._fetch()
            self._direct_write(addr, self.acc)
            return
        if op in (0xF6, 0xF7):
            self._iram_write(self._ri_addr(op & 1), self.acc)
            return
        if 0xF8 <= op <= 0xFF:
            self._set_reg(op & 7, self.acc)
            return
        if op == 0xE0:
            self.set_acc(self.read_xram(self.dptr))
            return
        if op in (0xE2, 0xE3):
            addr = ((self.sfr[P2_ADDR] << 8) | self._ri_addr(op & 1)) & 0xFFFF
            self.set_acc(self.read_xram(addr))
            return
        if op == 0xF0:
            self.write_xram(self.dptr, self.acc)
            return
        if op in (0xF2, 0xF3):
            addr = ((self.sfr[P2_ADDR] << 8) | self._ri_addr(op & 1)) & 0xFFFF
            self.write_xram(addr, self.acc)
            return
        if op == 0x83:
            self.set_acc(self.code[(self.acc + self.pc) & 0xFFFF])
            return
        if op == 0x93:
            self.set_acc(self.code[(self.acc + self.dptr) & 0xFFFF])
            return
        if op == 0xC5:
            addr = self._fetch()
            old = self._direct_read(addr)
            self._direct_write(addr, self.acc)
            self.set_acc(old)
            return
        if op in (0xC6, 0xC7):
            addr = self._ri_addr(op & 1)
            old = self.iram[addr]
            self._iram_write(addr, self.acc)
            self.set_acc(old)
            return
        if 0xC8 <= op <= 0xCF:
            r = op & 7
            old = self._reg(r)
            self._set_reg(r, self.acc)
            self.set_acc(old)
            return
        if op in (0xD6, 0xD7):
            addr = self._ri_addr(op & 1)
            old = self.iram[addr]
            self._iram_write(addr, (old & 0xF0) | (self.acc & 0x0F))
            self.set_acc((self.acc & 0xF0) | (old & 0x0F))
            return
        if op == 0xC0:
            self.push(self._direct_read(self._fetch()))
            return
        if op == 0xD0:
            self._direct_write(self._fetch(), self.pop())
            return
        if op in (0xC2, 0xD2, 0xB2):
            bit = self._fetch()
            if op == 0xC2:
                self._set_bit(bit, 0)
            elif op == 0xD2:
                self._set_bit(bit, 1)
            else:
                self._set_bit(bit, 1 - self._get_bit(bit))
            return
        if op == 0xC3:
            self.set_cy(0)
            return
        if op == 0xD3:
            self.set_cy(1)
            return
        if op == 0xB3:
            self.set_cy(1 - self.cy())
            return
        if op == 0xA2:
            bit = self._fetch()
            self.set_cy(self._get_bit(bit))
            return
        if op == 0x92:
            bit = self._fetch()
            self._set_bit(bit, self.cy())
            return
        if op in (0x72, 0xA0, 0x82, 0xB0):
            bit = self._fetch()
            val = self._get_bit(bit)
            if op in (0xA0, 0xB0):
                val = 1 - val
            if op in (0x72, 0xA0):
                self.set_cy(self.cy() | val)
            else:
                self.set_cy(self.cy() & val)
            return
        if op == 0xE4:
            self.set_acc(0)
            return
        if op == 0xF4:
            self.set_acc(~self.acc & 0xFF)
            return
        if op == 0xC4:
            a = self.acc
            self.set_acc(((a << 4) | (a >> 4)) & 0xFF)
            return
        if op == 0xA4:  # MUL AB
            product = self.acc * self.b
            self._set_psw_flags(CY | OV, OV if (product >> 8) else 0)
            self.set_acc(product & 0xFF)
            self.sfr[B_ADDR] = (product >> 8) & 0xFF
            self._log_sfr(B_ADDR, self.sfr[B_ADDR])
            return
        if op == 0x84:  # DIV AB
            a = self.acc
            b = self.b
            if b == 0:
                self._set_psw_flags(CY | OV, OV)
            else:
                self._set_psw_flags(CY | OV, 0)
                self.sfr[B_ADDR] = a % b
                self._log_sfr(B_ADDR, self.sfr[B_ADDR])
                self.set_acc(a // b)
            return
        if op == 0xD4:
            self._do_da()
            return
        if op == 0xB4:
            imm = self._fetch()
            target = self._rel_target()
            a = self.acc
            self.set_cy(1 if a < imm else 0)
            if a != imm:
                self.pc = target
            return
        if op == 0xB5:
            direct = self._fetch()
            target = self._rel_target()
            a = self.acc
            b = self._direct_read(direct)
            self.set_cy(1 if a < b else 0)
            if a != b:
                self.pc = target
            return
        if op in (0xB6, 0xB7):
            imm = self._fetch()
            target = self._rel_target()
            a = self.iram[self._ri_addr(op & 1)]
            self.set_cy(1 if a < imm else 0)
            if a != imm:
                self.pc = target
            return
        if 0xB8 <= op <= 0xBF:
            imm = self._fetch()
            target = self._rel_target()
            a = self._reg(op & 7)
            self.set_cy(1 if a < imm else 0)
            if a != imm:
                self.pc = target
            return
        if op == 0xD5:
            direct = self._fetch()
            target = self._rel_target()
            val = (self._direct_read(direct) - 1) & 0xFF
            self._direct_write(direct, val)
            if val != 0:
                self.pc = target
            return
        if 0xD8 <= op <= 0xDF:
            r = op & 7
            target = self._rel_target()
            val = (self._reg(r) - 1) & 0xFF
            self._set_reg(r, val)
            if val != 0:
                self.pc = target
            return
        raise SimError("unimplemented/undefined opcode 0x%02X at 0x%04X" % (op, self.cur_pc))
    def step(self):
        self.cur_pc = self.pc
        if self.tracking and len(self.trace) < self.max_trace:
            self.trace.append(self.pc)
        op = self.code[self.pc]
        self.pc = (self.pc + 1) & 0xFFFF
        self._exec(op)
        self.steps += 1
    def run(self, stop_pcs=(), stub_rets=(), max_steps=20000):
        """Execute until PC hits stop_pcs or max_steps.
        stub_rets: PCs whose real body is not executed; instead each is
        treated as an immediate RET (used to stub 0x4412, whose internal
        PWM conversion logic is out of scope). Hits are recorded in stub_hits.
        Returns (reason, pc); reason is stop, step_limit or error.
        """
        stop = set(stop_pcs)
        stubs = set(stub_rets)
        while True:
            if self.pc in stop:
                return "stop", self.pc
            if self.pc in stubs:
                self.cur_pc = self.pc
                self.stub_hits.append(self.pc)
                self.pc = self._pop16()
                self.steps += 1
                continue
            if self.steps >= max_steps:
                return "step_limit", self.pc
            self.step()
        return "error", self.pc
