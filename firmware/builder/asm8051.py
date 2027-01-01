#!/usr/bin/env python3
"""asm8051.py - minimal two-pass MCS-51 (8051) assembler for mk9_status_v1.

This is a deliberately small, dependency-free assembler covering exactly the
instruction forms used by asm/status_ext.asm (plus a few close relatives).
It is NOT a general-purpose 8051 assembler.  It exists because no SDCC /
sdas8051 / as31 was found on the build machine and the SourceForge SDCC
download was blocked (HTTP 429).

Supported directives:
    ORG <expr>            set location counter (multiple ORGs allowed)
    NAME EQU <expr>       define constant (also: NAME = <expr>)
    DB <expr>[, ...]      emit bytes
    DW <expr>[, ...]      emit big-endian words
Labels: "name:" at the start of a line (also allowed before an instruction).
Numbers: 0x.. or decimal.  Expressions: + - * / // % ( ), symbols.

Supported instruction forms (operands in canonical order):
    NOP / RET
    CLR A | CLR C | CLR bit        SETB C | SETB bit
    INC A | INC DPTR | INC Rn | INC direct
    DEC A | DEC Rn | DEC direct
    ADD A, #imm | ADD A, Rn | ADD A, @Ri | ADD A, direct
    MOV DPTR, #imm16
    MOV A, #imm | MOV A, Rn | MOV A, direct | MOV A, @Ri
    MOV Rn, #imm | MOV Rn, A | MOV Rn, direct
    MOV direct, A | MOV direct, #imm | MOV direct, Rn | MOV direct, direct
    MOV @Ri, A | MOV @Ri, #imm | MOV @Ri, direct
    MOVX A, @DPTR | MOVX @DPTR, A
    LJMP addr16 | LCALL addr16
    SJMP rel | JZ rel | JNZ rel | JC rel | JNC rel
    JB bit, rel | JNB bit, rel | JBC bit, rel
    CJNE A, #imm, rel | CJNE A, direct, rel | CJNE Rn, #imm, rel | CJNE @Ri, #imm, rel
    DJNZ Rn, rel | DJNZ direct, rel
    PUSH direct | POP direct
Direct registers: DPL (0x82), DPH (0x83), ACC (0xE0), B (0xF0), PSW (0xD0), SP (0x81).
Bits: "0x22.3" (RAM 0x20-0x2F or bit-addressable SFR 0x80-0xF8, multiple of 8)
or a symbol/expression whose value is the bit address (0x22.3 -> 0x13).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

SFR_DIRECT = {"DPL": 0x82, "DPH": 0x83, "ACC": 0xE0, "B": 0xF0, "PSW": 0xD0, "SP": 0x81}
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
LABEL_PREFIX_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$")
EQU_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s+EQU\s+(.+)$", re.IGNORECASE)
ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$")


class AsmError(Exception):
    pass


def _err(line, msg):
    return AsmError(f"line {line}: {msg}")


def split_operands(text: str) -> list[str]:
    out, cur, depth = [], "", 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def parse_source(text: str) -> list[dict]:
    stmts = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        m = EQU_RE.match(line) or ASSIGN_RE.match(line)
        if m:
            stmts.append({"line": lineno, "labels": [], "op": "EQU",
                          "args": [m.group(1), m.group(2).strip()], "raw": raw.rstrip()})
            continue
        labels = []
        while True:
            m = LABEL_PREFIX_RE.match(line)
            if not m:
                break
            labels.append(m.group(1))
            line = m.group(2).strip()
        if not line:
            if labels:
                stmts.append({"line": lineno, "labels": labels, "op": None,
                              "args": [], "raw": raw.rstrip()})
            continue
        parts = line.split(None, 1)
        op = parts[0].upper()
        rest = parts[1] if len(parts) > 1 else ""
        stmts.append({"line": lineno, "labels": labels, "op": op,
                      "args": split_operands(rest), "raw": raw.rstrip()})
    return stmts


def eval_expr(expr: str, symbols: dict, strict: bool, line: int) -> int:
    e = expr.strip()
    if not e:
        raise _err(line, "empty expression")
    if not re.fullmatch(r"[0-9A-Za-z_+\-*/()%&|<>\s]+", e):
        raise _err(line, f"unsupported character in expression: {expr!r}")

    def repl(m):
        name = m.group(0)
        if IDENT_RE.match(name):
            if name in symbols:
                return str(symbols[name])
            if name.upper() in symbols:
                return str(symbols[name.upper()])
            if strict:
                raise _err(line, f"undefined symbol: {name}")
            return "0"
        return name

    # the lookbehind keeps the "x1102" tail of hex literals like 0x1102 intact
    resolved = re.sub(r"(?<![0-9A-Za-z_])[A-Za-z_][A-Za-z0-9_]*", repl, e)
    try:
        value = eval(resolved, {"__builtins__": {}}, {})  # noqa: S307 - sanitised above
    except AsmError:
        raise
    except Exception as exc:  # division by zero etc.
        raise _err(line, f"bad expression {expr!r}: {exc}") from None
    if not isinstance(value, int):
        raise _err(line, f"expression is not an integer: {expr!r}")
    return value


def _regnum(tok: str):
    m = re.fullmatch(r"R([0-7])", tok.strip().upper())
    return int(m.group(1)) if m else None


def _is_ri(tok: str):
    m = re.fullmatch(r"@R([01])", tok.strip().upper())
    return int(m.group(1)) if m else None


def parse_direct(tok: str, symbols: dict, strict: bool, line: int) -> int:
    t = tok.strip()
    if t.upper() in SFR_DIRECT:
        return SFR_DIRECT[t.upper()]
    v = eval_expr(t, symbols, strict, line)
    if strict and not 0 <= v <= 0xFF:
        raise _err(line, f"direct address out of range: {tok!r}")
    return v & 0xFF


def parse_bit(tok: str, symbols: dict, strict: bool, line: int) -> int:
    t = tok.strip()
    m = re.fullmatch(r"(0x[0-9A-Fa-f]+|\d+)\.([0-7])", t)
    if m:
        byte, bit = int(m.group(1), 0), int(m.group(2))
        if 0x20 <= byte <= 0x2F:
            return (byte - 0x20) * 8 + bit
        if 0x80 <= byte <= 0xF8 and byte % 8 == 0:
            return byte + bit
        raise _err(line, f"byte 0x{byte:02X} is not bit-addressable")
    v = eval_expr(t, symbols, strict, line)
    if strict and not 0 <= v <= 0xFF:
        raise _err(line, f"bit address out of range: {tok!r}")
    return v & 0xFF


def encode(op: str, args: list[str], pc: int, symbols: dict, strict: bool, line: int) -> bytes:
    def imm(tok, bits):
        if not tok.startswith("#"):
            raise _err(line, f"expected #immediate, got {tok!r}")
        v = eval_expr(tok[1:], symbols, strict, line)
        hi = (1 << bits) - 1
        if strict and not 0 <= v <= hi:
            raise _err(line, f"immediate out of range ({bits} bits): {tok!r} = {v}")
        return v & hi

    def addr16(tok):
        v = eval_expr(tok, symbols, strict, line)
        if strict and not 0 <= v <= 0xFFFF:
            raise _err(line, f"address out of range: {tok!r}")
        return v & 0xFFFF

    def rel(tok, size):
        target = eval_expr(tok, symbols, strict, line)
        r = target - (pc + size)
        if strict and not -128 <= r <= 127:
            raise _err(line, f"relative jump out of range ({r}) to {tok!r}")
        return r & 0xFF

    if op == "NOP":
        return b"\x00"
    if op == "RET":
        return b"\x22"
    if op == "CLR":
        if len(args) != 1:
            raise _err(line, "CLR needs one operand")
        if args[0].upper() == "A":
            return b"\xE4"
        if args[0].upper() == "C":
            return b"\xC3"
        return bytes([0xC2, parse_bit(args[0], symbols, strict, line)])
    if op == "SETB":
        if len(args) != 1:
            raise _err(line, "SETB needs one operand")
        if args[0].upper() == "C":
            return b"\xD3"
        return bytes([0xD2, parse_bit(args[0], symbols, strict, line)])
    if op == "INC":
        if len(args) != 1:
            raise _err(line, "INC needs one operand")
        a = args[0]
        if a.upper() == "A":
            return b"\x04"
        if a.upper() == "DPTR":
            return b"\xA3"
        n = _regnum(a)
        if n is not None:
            return bytes([0x08 + n])
        return bytes([0x05, parse_direct(a, symbols, strict, line)])
    if op == "DEC":
        if len(args) != 1:
            raise _err(line, "DEC needs one operand")
        a = args[0]
        if a.upper() == "A":
            return b"\x14"
        n = _regnum(a)
        if n is not None:
            return bytes([0x18 + n])
        return bytes([0x15, parse_direct(a, symbols, strict, line)])
    alu_forms = {
        "ADD":  (0x24, 0x25, 0x28, 0x26),
        "ADDC": (0x34, 0x35, 0x38, 0x36),
        "SUBB": (0x94, 0x95, 0x98, 0x96),
        "ORL":  (0x44, 0x45, 0x48, 0x46),
        "ANL":  (0x54, 0x55, 0x58, 0x56),
        "XRL":  (0x64, 0x65, 0x68, 0x66),
    }
    if op in alu_forms:
        if len(args) != 2 or args[0].upper() != "A":
            raise _err(line, f"{op} must be '{op} A, src'")
        imm_opc, dir_opc, reg_opc, ri_opc = alu_forms[op]
        src = args[1]
        if src.startswith("#"):
            return bytes([imm_opc, imm(src, 8)])
        n = _regnum(src)
        if n is not None:
            return bytes([reg_opc + n])
        ri = _is_ri(src)
        if ri is not None:
            return bytes([ri_opc + ri])
        return bytes([dir_opc, parse_direct(src, symbols, strict, line)])
    if op in ("ORL", "ANL", "XRL"):
        raise _err(line, f"{op} only supports A as destination")
    simple_acc = {"RL": 0x23, "RLC": 0x33, "RR": 0x03, "RRC": 0x13, "SWAP": 0xC4}
    if op in simple_acc:
        if len(args) != 1 or args[0].upper() != "A":
            raise _err(line, f"{op} only supports A")
        return bytes([simple_acc[op]])
    if op == "MUL":
        if len(args) != 1 or args[0].upper() != "AB":
            raise _err(line, "only MUL AB is supported")
        return b"\xA4"
    if op == "MOVC":
        if len(args) == 2 and args[0].upper() == "A":
            if args[1].upper() == "@A+DPTR":
                return b"\x93"
            if args[1].upper() == "@A+PC":
                return b"\x83"
        raise _err(line, "MOVC supports A,@A+DPTR or A,@A+PC")
    if op == "MOV":
        if len(args) != 2:
            raise _err(line, "MOV needs two operands")
        dst, src = args
        du, su = dst.upper(), src.upper()
        if du == "DPTR":
            if not src.startswith("#"):
                raise _err(line, "MOV DPTR only supports #imm16")
            return bytes([0x90, (imm(src, 16) >> 8) & 0xFF, imm(src, 16) & 0xFF])
        if du == "A":
            if src.startswith("#"):
                return bytes([0x74, imm(src, 8)])
            n = _regnum(src)
            if n is not None:
                return bytes([0xE8 + n])
            ri = _is_ri(src)
            if ri is not None:
                return bytes([0xE6 + ri])
            if su == "@DPTR":
                raise _err(line, "use MOVX for @DPTR")
            return bytes([0xE5, parse_direct(src, symbols, strict, line)])
        ri = _is_ri(dst)
        if ri is not None:
            if su == "A":
                return bytes([0xF6 + ri])
            if src.startswith("#"):
                return bytes([0x76 + ri, imm(src, 8)])
            return bytes([0xA6 + ri, parse_direct(src, symbols, strict, line)])
        n = _regnum(dst)
        if n is not None:
            if src.startswith("#"):
                return bytes([0x78 + n, imm(src, 8)])
            if su == "A":
                return bytes([0xF8 + n])
            return bytes([0xA8 + n, parse_direct(src, symbols, strict, line)])
        # destination is a direct address
        d = parse_direct(dst, symbols, strict, line)
        if su == "A":
            return bytes([0xF5, d])
        if src.startswith("#"):
            return bytes([0x75, d, imm(src, 8)])
        n = _regnum(src)
        if n is not None:
            return bytes([0x88 + n, d])
        ri = _is_ri(src)
        if ri is not None:
            return bytes([0x86 + ri, d])
        s = parse_direct(src, symbols, strict, line)
        return bytes([0x85, s, d])
    if op == "MOVX":
        if len(args) != 2:
            raise _err(line, "MOVX needs two operands")
        a, b = args[0].upper(), args[1].upper()
        if a == "A" and b == "@DPTR":
            return b"\xE0"
        if a == "@DPTR" and b == "A":
            return b"\xF0"
        raise _err(line, "only MOVX A,@DPTR and MOVX @DPTR,A are supported")
    if op in ("LJMP", "LCALL"):
        if len(args) != 1:
            raise _err(line, f"{op} needs one address")
        t = addr16(args[0])
        return bytes([0x02 if op == "LJMP" else 0x12, (t >> 8) & 0xFF, t & 0xFF])
    simple_rel = {"SJMP": 0x80, "JZ": 0x60, "JNZ": 0x70, "JC": 0x40, "JNC": 0x50}
    if op in simple_rel:
        if len(args) != 1:
            raise _err(line, f"{op} needs one target")
        return bytes([simple_rel[op], rel(args[0], 2)])
    if op in ("JB", "JNB", "JBC"):
        if len(args) != 2:
            raise _err(line, f"{op} needs bit, target")
        opc = {"JB": 0x20, "JNB": 0x30, "JBC": 0x10}[op]
        bit = parse_bit(args[0], symbols, strict, line)
        return bytes([opc, bit, rel(args[1], 3)])
    if op == "CJNE":
        if len(args) != 3:
            raise _err(line, "CJNE needs three operands")
        lhs, rhs, target = args
        if lhs.upper() == "A":
            if rhs.startswith("#"):
                return bytes([0xB4, imm(rhs, 8), rel(target, 3)])
            return bytes([0xB5, parse_direct(rhs, symbols, strict, line), rel(target, 3)])
        n = _regnum(lhs)
        if n is not None:
            return bytes([0xB8 + n, imm(rhs, 8), rel(target, 3)])
        ri = _is_ri(lhs)
        if ri is not None:
            return bytes([0xB6 + ri, imm(rhs, 8), rel(target, 3)])
        raise _err(line, f"unsupported CJNE operands: {args}")
    if op == "DJNZ":
        if len(args) != 2:
            raise _err(line, "DJNZ needs operand, target")
        lhs, target = args
        n = _regnum(lhs)
        if n is not None:
            return bytes([0xD8 + n, rel(target, 2)])
        return bytes([0xD5, parse_direct(lhs, symbols, strict, line), rel(target, 3)])
    if op in ("PUSH", "POP"):
        if len(args) != 1:
            raise _err(line, f"{op} needs one direct operand")
        return bytes([0xC0 if op == "PUSH" else 0xD0,
                      parse_direct(args[0], symbols, strict, line)])
    raise _err(line, f"unsupported instruction: {op}")


def preprocess_includes(text: str, base_dir, depth: int = 0) -> str:
    """Expand INCLUDE "file" lines relative to base_dir (recursively)."""
    if depth > 8:
        raise AsmError("INCLUDE nesting too deep")
    out = []
    base_dir = Path(base_dir)
    for raw in text.splitlines():
        m = re.match(r'^\s*INCLUDE\s+"([^"]+)"\s*(?:;.*)?$', raw, re.IGNORECASE)
        if m:
            inc = (base_dir / m.group(1)).resolve()
            if not inc.is_file():
                raise AsmError(f"INCLUDE file not found: {inc}")
            out.append(f"; ---- begin include {m.group(1)} ----")
            out.extend(preprocess_includes(inc.read_text(encoding="utf-8"), inc.parent, depth + 1).splitlines())
            out.append(f"; ---- end include {m.group(1)} ----")
        else:
            out.append(raw)
    return "\n".join(out)


def assemble(text: str, base_dir=None) -> dict:
    if base_dir is not None:
        text = preprocess_includes(text, base_dir)
    stmts = parse_source(text)
    symbols: dict[str, int] = {}
    orgs = []
    pc = 0

    # pass 1: sizes and symbols
    for st in stmts:
        line = st["line"]
        for lab in st["labels"]:
            if lab in symbols:
                raise _err(line, f"duplicate label/constant: {lab}")
            symbols[lab] = pc
        op = st["op"]
        if op is None:
            continue
        if op == "EQU":
            name, expr = st["args"]
            if name in symbols:
                raise _err(line, f"duplicate constant: {name}")
            symbols[name] = eval_expr(expr, symbols, True, line)
        elif op == "ORG":
            if len(st["args"]) != 1:
                raise _err(line, "ORG needs one address")
            pc = eval_expr(st["args"][0], symbols, True, line)
            orgs.append(pc)
        elif op == "DB":
            pc += len(st["args"])
        elif op == "DW":
            pc += 2 * len(st["args"])
        else:
            pc += len(encode(op, st["args"], pc, symbols, False, line))

    # pass 2: emit
    mem: dict[int, int] = {}
    listing = []
    pc = 0
    for st in stmts:
        line = st["line"]
        for lab in st["labels"]:
            if symbols.get(lab) != pc:
                raise _err(line, f"label moved between passes: {lab}")
            listing.append({"addr": pc, "bytes": "", "text": f"{lab}:"})
        op = st["op"]
        if op is None:
            continue
        if op == "EQU":
            continue
        if op == "ORG":
            pc = eval_expr(st["args"][0], symbols, True, line)
            continue
        if op == "DB":
            for tok in st["args"]:
                v = eval_expr(tok, symbols, True, line)
                if not 0 <= v <= 0xFF:
                    raise _err(line, f"DB value out of range: {tok}")
                mem[pc] = v & 0xFF
                pc += 1
            listing.append({"addr": pc - len(st["args"]), "bytes": "",
                            "text": "DB " + ", ".join(st["args"])})
            continue
        if op == "DW":
            start = pc
            for tok in st["args"]:
                v = eval_expr(tok, symbols, True, line)
                if not 0 <= v <= 0xFFFF:
                    raise _err(line, f"DW value out of range: {tok}")
                mem[pc] = (v >> 8) & 0xFF
                mem[pc + 1] = v & 0xFF
                pc += 2
            listing.append({"addr": start, "bytes": "",
                            "text": "DW " + ", ".join(st["args"])})
            continue
        raw = encode(op, st["args"], pc, symbols, True, line)
        for i, b in enumerate(raw):
            if pc + i in mem:
                raise _err(line, f"address 0x{pc + i:04X} written twice")
            mem[pc + i] = b
        listing.append({"addr": pc, "bytes": raw.hex(" ").upper(),
                        "text": op + (" " + ", ".join(st["args"]) if st["args"] else "")})
        pc += len(raw)

    if not mem:
        raise AsmError("no code emitted")
    origin, end = min(mem), max(mem) + 1
    blob = bytes(mem.get(a, 0) for a in range(origin, end))
    return {
        "origin": origin,
        "end": end,
        "blob": blob,
        "sha256": hashlib.sha256(blob).hexdigest(),
        "symbols": dict(sorted(symbols.items())),
        "orgs": sorted(set(orgs)),
        "listing": listing,
    }


def write_listing(result: dict) -> str:
    lines = [f"; origin 0x{result['origin']:04X}, end 0x{result['end']:04X}, "
             f"{len(result['blob'])} bytes, sha256 {result['sha256']}"]
    for ent in result["listing"]:
        addr = ent["addr"]
        if ent["bytes"]:
            lines.append(f"{addr:04X}: {ent['bytes']:<14s} {ent['text']}")
        else:
            lines.append(f"{addr:04X}: {'':<14s} {ent['text']}")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Minimal MCS-51 assembler for mk9_status_v1/v2")
    ap.add_argument("source", help="assembly source (.asm)")
    ap.add_argument("-o", "--output", help="raw binary output (default: <source>.bin)")
    ap.add_argument("--map", help="write JSON map/listing here")
    ap.add_argument("--listing", help="write human-readable listing here")
    args = ap.parse_args(argv)
    src = Path(args.source)
    text = src.read_text(encoding="utf-8")
    try:
        result = assemble(text, src.parent)
    except AsmError as exc:
        print(f"assembly failed: {exc}", file=sys.stderr)
        return 1
    out = Path(args.output) if args.output else src.with_suffix(".bin")
    out.write_bytes(result["blob"])
    if args.map:
        Path(args.map).write_text(json.dumps({
            "source": src.name,
            "origin": result["origin"],
            "end": result["end"],
            "size": len(result["blob"]),
            "sha256": result["sha256"],
            "orgs": result["orgs"],
            "symbols": result["symbols"],
            "listing": result["listing"],
        }, indent=2) + "\n", encoding="utf-8")
    if args.listing:
        Path(args.listing).write_text(write_listing(result), encoding="utf-8")
    print(f"assembled {src.name}: 0x{result['origin']:04X}..0x{result['end'] - 1:04X} "
          f"({len(result['blob'])} bytes) sha256={result['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
