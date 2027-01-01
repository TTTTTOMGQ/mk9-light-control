#!/usr/bin/env python3
"""patch_firmware.py - build and validate MK9 status-light firmware v3 images.

v3 is a single variant aligned to the locked config and HTML preview (F5-F8 50/80/80/50, 1000ms real full-bright + 1000ms real fade-to-dark for non-running targets, running direct, unread 1000ms rise).
Both hooks are always patched:
  0x42DE-0x42E1 : 24 8B 70 0E -> 02 5A 00 00  (LJMP 0x5A00, 0x05 dispatcher)
  0x3A07-0x3A09 : 12 44 12    -> 12 5A 40     (LCALL 0x5A40, engine tick)

Products (in .tmp/firmware/builder by default):
  mk9_status_v3_app.bin   28,672 B (0x0000-0x6FFF)
  mk9_status_v3_full.bin  32,768 B (0x0000-0x7FFF, bootloader byte-identical)

The build is fail-closed and fully offline (pure byte manipulation; no USB,
HID, ISP, flashing or keyboard access).  Allowed changed bytes:
  0x42DE-0x42E1, 0x3A07-0x3A09 and 0x5A00-0x63FF (code + zero gap + tables + zero tail).
Everything else - bootloader, Game Mode pages, lighting config, key tables,
ISP trampoline, 0x3A01/0x3A04 calls, other report handlers - must be identical.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

# keep the deliverable tree free of __pycache__ when importing local modules
sys.dont_write_bytecode = True

BUILDER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BUILDER_DIR.parents[1]
CONFIG_PATH = PROJECT_ROOT / "firmware" / "config" / "lighting_config.json"
ASM_PATH = BUILDER_DIR / "asm" / "status_ext.asm"
DEFAULT_SOURCE = PROJECT_ROOT / "backups" / "mk9_flash_full_32k.bin"
DEFAULT_OUT_DIR = PROJECT_ROOT / ".tmp" / "firmware" / "builder"
DEFAULT_MANIFEST = BUILDER_DIR / "MANIFEST.json"

sys.path.insert(0, str(BUILDER_DIR))
import asm8051  # noqa: E402
import gen_tables  # noqa: E402

ORIGINAL_SIZE = 0x8000
APP_SIZE = 0x7000
ORIGINAL_SHA256 = "b43aef255c01d414844471a3ff529a8c1fd572dc5486ecc347402f4d9bf88b8f"
VERSION = "v3"

CODE_ORIGIN = 0x5A00
TABLES_ORIGIN = gen_tables.TABLE_ORIGIN   # 0x6040 in v3 (code grows past 0x6000)
CODE_LIMIT = TABLES_ORIGIN   # code must end by the table origin
FLASH_LIMIT = 0x6400         # 0x6400+ persistent data: forbidden
ALLOWED_RANGES = [(0x42DE, 0x42E1), (0x3A07, 0x3A09), (0x5A00, 0x63FF)]

COMMAND_HOOK = (0x42DE, 0x42E1, bytes.fromhex("24 8B 70 0E"), bytes.fromhex("02 5A 00 00"))
TICK_HOOK = (0x3A07, 0x3A09, bytes.fromhex("12 44 12"), bytes.fromhex("12 5A 40"))
ISP_TRAMPOLINE_BYTES = bytes.fromhex("C2 AF 75 F0 A5 74 5A 02 7B 00")
CALL_3A01 = bytes.fromhex("12 54 33")   # LCALL 0x5433 (kept)
CALL_3A04 = bytes.fromhex("12 52 F0")   # LCALL 0x52F0 (kept)

PROTECTED_REGIONS = [
    ("bootloader_0x7000_0x7FFF", 0x7000, 0x8000),
    ("game_mode_pages_0x6800_0x6979", 0x6800, 0x697A),
    ("light_config_0x697A_0x6981", 0x697A, 0x6982),
    ("keymap_tables_0x6A00_0x6DC7", 0x6A00, 0x6DC8),
    ("isp_trampoline_0x5795_0x579E", 0x5795, 0x579F),
    ("mode12_stub_0x48B0_0x48BC", 0x48B0, 0x48BD),
    ("other_report_dispatch_0x425C_0x42BF", 0x425C, 0x42C0),
    ("tick_prev_calls_0x3A01_0x3A06", 0x3A01, 0x3A07),
]

STAGE_APP = "mk9_status_v3_app.bin"
STAGE_FULL = "mk9_status_v3_full.bin"
BLOB_FILE = "status_ext_v3.bin"
MAP_FILE = "status_ext_v3.map.json"
LISTING_FILE = "assembly_listing_v3.txt"
DIFF_FILE = "diff_report_v3.txt"
REPORT_TXT = "validation_report_v3.txt"
REPORT_JSON = "validation_report_v3.json"


class BuildError(RuntimeError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise BuildError(msg)


def diff_ranges(a: bytes, b: bytes) -> list[dict]:
    ranges, start = [], None
    for i in range(len(a)):
        if a[i] != b[i]:
            if start is None:
                start = i
        elif start is not None:
            ranges.append({"start": start, "end": i - 1, "size": i - start})
            start = None
    if start is not None:
        ranges.append({"start": start, "end": len(a) - 1, "size": len(a) - start})
    return ranges


def fmt_ranges(ranges: list[dict]) -> str:
    return ", ".join(f"0x{r['start']:04X}-0x{r['end']:04X} ({r['size']})" for r in ranges) or "(none)"


def build_xram_contract() -> dict:
    return {
        "state": 0x0C80,
        "mode_active": 0x0C81,
        "eng_state": 0x0C82,
        "last_ms": {"lo": 0x0C83, "hi": 0x0C84},
        "trans_active": 0x0C85,
        "reserved_v2_trans_fade": 0x0C86,
        "trans_elapsed": {"lo": 0x0C87, "hi": 0x0C88, "meaning": "transition elapsed real ms, 0..CFG_TRANS_END (2000)"},
        "frac10": 0x0C89,
        "gen_pos": {"lo": 0x0C8A, "hi": 0x0C8B},
        "gen_rem": 0x0C8C,
        "run_timer": {"lo": 0x0C8D, "hi": 0x0C8E},
        "run_mode": 0x0C8F,
        "run_leg": 0x0C90,
        "err_parity": 0x0C91,
        "err_ms": 0x0C92,
        "dv": 0x0C93,
        "anim_t": {"lo": 0x0C94, "hi": 0x0C95, "meaning": "running anim_t (16-bit virtual ms wraps) OR state-5 unread rise timer (0..1000 saturating); reset at state change/init/transition start"},
        "reserved_spare": [0x0C96, 0x0C97],
        "snapshot": {"start": 0x0C98, "end": 0x0CA3, "size": 12, "meaning": "12-key visible levels captured at transition start/retarget"},
        "levels": {"start": 0x0CA4, "end": 0x0CAF, "size": 12, "meaning": "last visible F1..F12 levels; snapshot source"},
        "ages": {"start": 0x0CB0, "end": 0x0CC7, "size": 24, "meaning": "12 x 16-bit little-endian activeSince+1 timestamps (0xFFFF inactive), running only"},
        "scratch": {"start": 0x0CC8, "end": 0x0CDF, "size": 24, "meaning": "leg window active-weight scratch, 21 bytes used"},
        "unused_0C00_0C7F": True,
        "led_table": {"start": 0x08CF, "end": 0x094C, "size": 126},
        "report_buffer": 0x1100,
        "report_state_addr": 0x1102,
        "mode12_bit_address": 0x13,
        "mode12_bit": "0x22.3",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build/validate MK9 status-light firmware v3 images (offline only)")
    ap.add_argument("--source", default=str(DEFAULT_SOURCE), help="original 32 KB backup (read-only)")
    ap.add_argument("--config", default=str(CONFIG_PATH), help="locked lighting_config.json")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="directory for generated images and reports")
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST),
                    help="MANIFEST.json output path (pass '' to skip)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    source_path = Path(args.source).resolve()
    config_path = Path(args.config).resolve()
    out_dir = Path(args.out_dir).resolve()
    report_lines: list[str] = []

    def log(msg: str) -> None:
        report_lines.append(msg)
        if not args.quiet:
            print(msg)

    try:
        log("MK9 status-light firmware v3 - patch & validation report")
        log("=" * 62)
        log(f"source      : {source_path}")
        log(f"config      : {config_path}")
        log(f"assembler   : {Path(asm8051.__file__).name}")
        log(f"asm source  : {ASM_PATH}")

        # ---- 1. immutable source checks -------------------------------
        source = source_path.read_bytes()
        log(f"source size : {len(source)} bytes")
        log(f"source sha256: {sha256(source)}")
        require(len(source) == ORIGINAL_SIZE, f"source must be {ORIGINAL_SIZE} bytes, got {len(source)}")
        require(sha256(source) == ORIGINAL_SHA256,
                "source SHA-256 does not match the known original backup; refusing to patch")
        log("[PASS] source identity: size 32768 and SHA-256 b43aef25...8b8f")

        for name, (off, last, orig, patched) in (("command_dispatch", COMMAND_HOOK), ("frame_tick", TICK_HOOK)):
            got = source[off:last + 1]
            require(got == orig, f"original bytes at 0x{off:04X}-0x{last:04X} are {got.hex(' ')} "
                                 f"(expected {orig.hex(' ')}): backup does not match the analysis")
        log("[PASS] original hook bytes: 0x42DE=24 8B 70 0E, 0x3A07=12 44 12")
        require(source[0x5795:0x579F] == ISP_TRAMPOLINE_BYTES,
                "0x5795 ISP trampoline bytes differ from expected C2 AF 75 F0 A5 74 5A 02 7B 00")
        log("[PASS] 0x5795 ISP trampoline matches the expected 10 bytes")
        require(source[0x3A01:0x3A07] == CALL_3A01 + CALL_3A04,
                "0x3A01/0x3A04 original calls differ from expected 12 54 33 12 52 F0")
        log("[PASS] 0x3A01 LCALL 0x5433 and 0x3A04 LCALL 0x52F0 are the expected original bytes")
        require(all(b == 0 for b in source[0x5A00:0x6400]),
                "0x5A00-0x63FF is not all zero in the backup; refusing to place new code/tables there")
        log("[PASS] 0x5A00-0x63FF is blank (all 0x00) in the backup")

        # ---- 2. config -> tables.inc ----------------------------------
        tables_out = BUILDER_DIR / "asm" / "tables.inc"
        tinfo = gen_tables.generate(config_path, tables_out)
        log(f"[PASS] config sha256={tinfo['config_sha256']} (light_up_curve=inhale_peak, curve_index_0based=1)")
        log(f"       tables generated: 0x{tinfo['origin']:04X}..0x{tinfo['end'] - 1:04X} ({tinfo['size']} bytes)")
        for tname, t in tinfo["tables"].items():
            log(f"       {tname:12s} 0x{t['addr']:04X}..0x{t['end']:04X} ({t['size']}B)")

        # ---- 3. assemble ---------------------------------------------
        asm_text = ASM_PATH.read_text(encoding="utf-8")
        result = asm8051.assemble(asm_text, ASM_PATH.parent)
        blob = result["blob"]
        symbols = result["symbols"]
        origin = result["origin"]
        require(origin == CODE_ORIGIN, f"assembled origin 0x{origin:04X} != 0x{CODE_ORIGIN:04X}")
        require(symbols.get("disp_start") == 0x5A00, "symbol disp_start must be 0x5A00")
        require(symbols.get("tick_start") == 0x5A40, "symbol tick_start must be 0x5A40")
        require(symbols.get("disp_end", 0) <= symbols.get("tick_start", 0), "dispatcher overlaps tick")
        require(symbols.get("code_end", 0) <= CODE_LIMIT,
                f"code ends at 0x{symbols.get('code_end', 0):04X}, beyond table origin 0x{CODE_LIMIT:04X}")
        require(symbols.get("W8_TBL") == tinfo["tables"]["W8_TBL"]["addr"], "W8_TBL address != generated table address")
        require(symbols.get("TABLES_END") == tinfo["end"], "TABLES_END != generated tables end")
        require(result["end"] == tinfo["end"], f"assembled end 0x{result['end']:04X} != tables end 0x{tinfo['end']:04X}")
        require(tinfo["end"] <= FLASH_LIMIT, f"tables end 0x{tinfo['end']:04X} beyond 0x{FLASH_LIMIT:04X}")
        code_end = symbols["code_end"]
        gap_off = code_end - origin
        tables_off = TABLES_ORIGIN - origin
        require(all(b == 0 for b in blob[gap_off:tables_off]),
                "assembler gap between code_end and table origin is not zero")
        for needed in ("disp_start", "disp_not_isp", "disp_done", "disp_end", "tick_start", "tick_off",
                       "tick_in_mode", "tick_init", "tick_state_change", "tick_base_render",
                       "tick_trans_render", "tick_write_table", "advance_gen", "render_breath",
                       "render_unread", "render_error", "render_running", "rr_leg", "rr_leg_build",
                       "rr_keys"):
            require(needed in symbols, f"missing expected symbol: {needed}")
        log(f"[PASS] assembled {ASM_PATH.name}: 0x{origin:04X}..0x{result['end'] - 1:04X} "
            f"({len(blob)} bytes) sha256={result['sha256']}")
        log(f"       dispatcher 0x{symbols['disp_start']:04X}-0x{symbols['disp_end'] - 1:04X}; "
            f"tick 0x{symbols['tick_start']:04X}; code_end 0x{code_end:04X}; "
            f"tables 0x{TABLES_ORIGIN:04X}-0x{tinfo['end'] - 1:04X}")

        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / BLOB_FILE).write_bytes(blob)
        (out_dir / MAP_FILE).write_text(json.dumps({
            "source": ASM_PATH.name,
            "origin": origin,
            "end": result["end"],
            "size": len(blob),
            "sha256": result["sha256"],
            "orgs": result["orgs"],
            "symbols": symbols,
            "listing": result["listing"],
        }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (out_dir / LISTING_FILE).write_text(asm8051.write_listing(result), encoding="utf-8")

        # ---- 4. build image ------------------------------------------
        img = bytearray(source)
        for hook_name, (off, last, orig, patched) in (("command_dispatch", COMMAND_HOOK), ("frame_tick", TICK_HOOK)):
            img[off:last + 1] = patched
            log(f"hook {hook_name}: 0x{off:04X}-0x{last:04X} {orig.hex(' ')} -> {patched.hex(' ')}")
        img[origin:origin + len(blob)] = blob
        full = bytes(img)
        app = full[:APP_SIZE]
        require(len(full) == 0x8000 and len(app) == 0x7000, "output image sizes wrong")
        require(full[APP_SIZE:] == source[APP_SIZE:], "bootloader changed")
        require(app == full[:APP_SIZE], "app-only image is not the 0x0000-0x6FFF prefix of the full image")
        require(full[tinfo["end"]:FLASH_LIMIT] == source[tinfo["end"]:FLASH_LIMIT],
                "0x63C5-0x63FF tail after tables changed")
        require(full[origin:origin + len(blob)] == blob, "assembled blob not placed correctly at 0x5A00")

        # allowed-diff validation
        allowed = bytearray(len(source))
        for start, end in ALLOWED_RANGES:
            allowed[start:end + 1] = b"\x01" * (end - start + 1)
        violations = [i for i in range(len(source)) if full[i] != source[i] and not allowed[i]]
        require(not violations, f"{len(violations)} byte(s) changed outside allowed ranges, first at 0x{violations[0]:04X}"
                if violations else "diff validation failed")
        log(f"[PASS] diff confined to allowed ranges: 0x42DE-0x42E1, 0x3A07-0x3A09, 0x5A00-0x63FF")
        for name, start, end in PROTECTED_REGIONS:
            require(full[start:end] == source[start:end], f"protected region {name} changed")
        log(f"[PASS] protected regions unchanged ({len(PROTECTED_REGIONS)}): bootloader, Game Mode pages, "
            "light config, keymap tables, ISP trampoline, mode12 stub, other report dispatch, 0x3A01/0x3A04 calls")
        require(full[0x42DE:0x42E2] == bytes.fromhex("02 5A 00 00"), "command hook not patched")
        require(full[0x3A07:0x3A0A] == bytes.fromhex("12 5A 40"), "tick hook not patched")

        ranges = diff_ranges(full, source)
        diff_count = sum(r["size"] for r in ranges)
        log(f"diff: {diff_count} bytes in {len(ranges)} range(s): {fmt_ranges(ranges)}")

        app_name, full_name = STAGE_APP, STAGE_FULL
        (out_dir / app_name).write_bytes(app)
        (out_dir / full_name).write_bytes(full)
        app_sha, full_sha = sha256(app), sha256(full)
        log(f"app-only : {out_dir / app_name} ({len(app)} bytes) sha256={app_sha}")
        log(f"full     : {out_dir / full_name} ({len(full)} bytes) sha256={full_sha}")

        diff_report_lines = ["MK9 status-light firmware v3 - diff report", "=" * 46,
                             f"source: {source_path.name} sha256={ORIGINAL_SHA256}", "",
                             f"variant v3: {diff_count} byte(s) differ in {len(ranges)} range(s)"]
        for r in ranges:
            s, e = r["start"], r["end"]
            if r["size"] <= 16:
                diff_report_lines.append(
                    f"  0x{s:04X}-0x{e:04X} ({r['size']}): {source[s:e + 1].hex(' ')} -> {full[s:e + 1].hex(' ')}")
            else:
                diff_report_lines.append(f"  0x{s:04X}-0x{e:04X} ({r['size']}): new code/tables range")
        diff_report_lines.append("")
        (out_dir / DIFF_FILE).write_text("\n".join(diff_report_lines), encoding="utf-8")

        # ---- 5. backup unchanged after build --------------------------
        after = source_path.read_bytes()
        require(after == source and sha256(after) == ORIGINAL_SHA256, "source backup changed during the build!")
        log("[PASS] source backup unchanged after build (re-read, SHA-256 identical)")

        # ---- 6. reports ----------------------------------------------
        report_lines += ["", "RESULT: PASS"]
        (out_dir / REPORT_TXT).write_text("\n".join(report_lines) + "\n", encoding="utf-8")
        (out_dir / REPORT_JSON).write_text(json.dumps({
            "result": "PASS",
            "source": {"path": "backups/mk9_flash_full_32k.bin", "size": len(source), "sha256": ORIGINAL_SHA256},
            "config": {"path": "firmware/config/lighting_config.json", "sha256": tinfo["config_sha256"]},
            "assembler": "firmware/builder/asm8051.py",
            "asm_source": "firmware/builder/asm/status_ext.asm",
            "blob": {"origin": origin, "end": result["end"], "size": len(blob), "sha256": result["sha256"]},
            "code_end": code_end,
            "tables": tinfo["tables"],
            "files": {"app": {"name": app_name, "size": len(app), "sha256": app_sha},
                      "full": {"name": full_name, "size": len(full), "sha256": full_sha}},
            "diff": {"count": diff_count, "ranges": ranges},
            "protected_regions": [{"name": n, "start": s, "end": e - 1} for n, s, e in PROTECTED_REGIONS],
        }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        # ---- 7. manifest ---------------------------------------------
        if args.manifest:
            manifest_path = Path(args.manifest).resolve()
            manifest = {
                "schema": "mk9-status-fw-v3",
                "name": "MK9 status-light firmware v3 (locked config: F5-F8 50/80/80/50, 1000ms full-bright + 1000ms fade, unread 1000ms rise, running direct)",
                "version": 3,
                "offline_only": True,
                "source": {"path": "backups/mk9_flash_full_32k.bin", "size": len(source), "sha256": ORIGINAL_SHA256},
                "config": {
                    "path": "firmware/config/lighting_config.json",
                    "sha256": tinfo["config_sha256"],
                    "light_up_curve": "inhale_peak",
                    "curve_index_0based": 1,
                    "speed": 0.9,
                    "endpointCount": 0,
                    "constants": tinfo["constants"],
                    "weights_8bit_running": tinfo["weights_8bit"],
                    "peak_weights_8bit_running": tinfo["peak_weights_8bit"],
                    "f5_f8_weights_8bit": tinfo["f5_f8_weights_8bit"],
                    "tables": tinfo["tables"],
                },
                "toolchain": {
                    "assembler": "firmware/builder/asm8051.py",
                    "assembler_kind": "custom minimal two-pass MCS-51 assembler (restricted instruction subset + INCLUDE)",
                    "assembler_sha256": sha256((BUILDER_DIR / "asm8051.py").read_bytes()),
                    "gen_tables": "firmware/builder/gen_tables.py",
                    "gen_tables_sha256": sha256((BUILDER_DIR / "gen_tables.py").read_bytes()),
                    "tables_inc": "firmware/builder/asm/tables.inc",
                    "tables_inc_sha256": sha256(tables_out.read_bytes()),
                    "asm_source": "firmware/builder/asm/status_ext.asm",
                    "asm_source_sha256": sha256(ASM_PATH.read_bytes()),
                    "patch_script": "firmware/builder/patch_firmware.py",
                    "patch_script_sha256": sha256(Path(__file__).read_bytes()),
                    "python": "Python 3.12+ (standard library only)",
                    "sdcc": "not used; built with the repository's minimal asm8051.py assembler",
                },
                "address_note": "all addresses/offsets in this manifest are integer byte offsets; bit addresses are noted explicitly",
                "ep0_completion": {
                    "entry": 0x42EA,
                    "sequence": "ANL 0x9B,#0xF0; ORL 0x97,#0x04; RET at 0x42F0",
                    "applies_to": "all 0x05 report paths except 0x75 ISP: 0x53 valid/invalid states and unknown subcommands",
                    "reason": "original 0x05 unknown-subcommand path returned without arming EP0 status completion; Windows HidD_SetFeature waited about 5 seconds for timeout",
                },
                "hooks": {
                    "command_dispatch": {
                        "offset": COMMAND_HOOK[0], "size": 4,
                        "original_hex": COMMAND_HOOK[2].hex(" ").upper(),
                        "patched_hex": COMMAND_HOOK[3].hex(" ").upper(),
                        "instruction": "LJMP 0x5A00", "target": symbols["disp_start"],
                    },
                    "frame_tick": {
                        "offset": TICK_HOOK[0], "size": 3,
                        "original_hex": TICK_HOOK[2].hex(" ").upper(),
                        "patched_hex": TICK_HOOK[3].hex(" ").upper(),
                        "instruction": "LCALL 0x5A40", "target": symbols["tick_start"],
                    },
                },
                "flash": {
                    "allowed_region": [0x5A00, 0x63FF],
                    "code_origin": origin,
                    "code_end": code_end,
                    "code_bytes": code_end - origin,
                    "gap_zero": [code_end, TABLES_ORIGIN - 1],
                    "tables_origin": TABLES_ORIGIN,
                    "tables_end": tinfo["end"] - 1,
                    "tables_bytes": tinfo["size"],
                    "tail_zero": [tinfo["end"], 0x63FF],
                    "blob": {"origin": origin, "end": tinfo["end"], "size": len(blob), "sha256": result["sha256"],
                             "file": f".tmp/firmware/builder/{BLOB_FILE}"},
                    "tables": tinfo["tables"],
                },
                "symbols": symbols,
                "xram": build_xram_contract(),
                "timebase": {
                    "timer_hi_addr": 0x0AF9,
                    "timer_lo_addr": 0x0AFA,
                    "timer_modulus_ms": 1000,
                    "timer_read": "tear-safe 0x0AF9(hi)->0x0AFA(lo)->0x0AF9(hi)",
                    "delta": "delta_real = (now - last) mod 1000 ms; stored last_ms",
                    "animation_speed": 0.9,
                    "animation_accumulator": "XR_FRAC10: each real ms adds 9 tenths; virtual ms (dv) when >=10",
                    "animation_delta_clamp_ms": 100,
                    "transition_clock": "real delta ms, not scaled, not clamped; elapsed 0..2000; state animation, frac10 and dv stay frozen at 0 during transition",
                    "frame_period_hint_ms": 8,
                    "frame_note": "0x3A07 block is gated by 0x28.2 which Timer2 sets every 8 ticks; engine uses measured delta so any tick spacing works; events quantized to tick (~8 ms in stock firmware)",
                },
                "state_machine": {
                    "states": {"0": "idle(all off)", "1": "running", "2": "approval", "3": "plan", "4": "answer", "5": "unread(1000ms rise then hold)", "6": "error"},
                    "default_state": 0,
                    "command": "0x05 report: [0x05, 0x53, state, 0,0,0]; dispatcher at 0x5A00, A=report[1]; state read from XRAM 0x1102",
                    "state_accept": "only 0..6; >6 ignored; only written when different from XRAM state byte; same value is pure no-op for every state incl. 1 (no transition, no animation restart)",
                    "isp": "0x75: ADD A,#0x8B (A=0,C=1); LJMP 0x5795; DPTR stays 0x1101",
                    "return_path": "all non-0x75 0x05 paths LJMP 0x42EA (original EP0 completion: ANL 0x9B,#0xF0; ORL 0x97,#0x04), then fall through RET at 0x42F0; stack untouched",
                    "mode_gate": "only 0x22.3=1 (Game Mode 12) writes 0x08CF; if 0x22.3=0 tick clears mode_active and trans_active, writes no LED table bytes, returns LJMP 0x4412",
                    "mode12_entry": "first tick with 0x22.3=1 and mode_active==0: mode_active=1; eng_state=state (clamped 0..6); no transition; timers/ages/transition/frac reset; render current state at t=0 (state 5 unread starts at 0 and rises)",
                    "state_change": "valid state != eng_state; if new state==1: clear transition, reset timers/ages/anim/frac/dv, eng_state=1, render running directly at t=0 (no full-bright/fade); else (0,2,3,4,5,6): snapshot=levels[12], trans_active=1, trans_elapsed=0, eng_state=new, reset timers/ages/anim/frac/dv, render transition at elapsed=0 (shows snapshot)",
                    "transition_nonrunning": {
                        "full_bright": "0 <= elapsed < 1000 real ms: E = EASE_TBL[elapsed >> 3] (8ms table step, value round(255*smoothEase(elapsed/1000))); levels[k] = snapshot[k] + round((255 - snapshot[k]) * E / 256); all 12 keys move toward 100%",
                        "fade_to_dark": "1000 <= elapsed < 2000 real ms: fadeElapsed=elapsed-1000; E=EASE_TBL[fadeElapsed >> 3]; levels[k] = 255 - E for all 12 keys",
                        "end": "elapsed >= 2000: trans_active=0; target state rendered at t=0 on that tick with dv=0 (state 5 starts rising from 0, state 6 starts phase A, states 2/3/4 start at valley, idle stays dark)",
                        "freeze": "during transition old/target state animation timers do not advance; frac10 and dv stay 0; target animTime stays 0",
                        "retarget": "new non-running state during transition: snapshot=current visible levels (whatever transition currently shows), elapsed=0, target=new, timers/anim reset; full-bright restarts from that snapshot",
                        "running_target_anytime": "new state=1 during transition or from any state: trans_active=0, reset timers/ages/anim/frac, eng_state=1, render running t=0 directly (no full-bright/fade)",
                    },
                    "render_cadence": "tick renders on state change/init, or (no transition and dv>0), or (transition active and real delta>0); during transition dv=0 and animation timers are not advanced; delta=0 ticks only update last_ms",
                    "led_output": "on every render: clear 126B 0x08CF..0x094C; write levels[0..11] to 0x08D1..0x08DC (F1..F12 = internal indices 2..13)",
                    "state0": "idle: all 126 table bytes 0 in mode 12; no Game Mode snapshot restore",
                    "running": "state 1: anim_t (16-bit virtual ms) += dv each tick; fill run_timer(ms) 0..719: fillN=1+[t>=180]+[t>=360]+[t>=540], active keys F1..Fmin(4,fillN) use WPEAK=[92,245,245,92]; leg run_timer in 1/16 ms units 0..38399: E=LEGEASE_TBL[timer>>8] interpolated with low byte, x_fp per leg (0: rightMax*E; 1: rightMax*256-legSpan*E; 2: legSpan*E-overhang*256), k0=floor(x), frac=x-k0, scratch slots k0+i+4 accumulate floor((256-frac)*WPEAK[i]/256) and floor(frac*WPEAK[i]/256); 12 keys: aw=scratch[4+i]; if aw==0: activeSince=0xFFFF, level=0; else if inactive: activeSince=(fill ? i*180 : anim_t), stored=activeSince+1; age=(anim_t-(stored-1)) mod 65536 clamped to 300; level=round(WPEAK[i]*INHALE_N[age]/256); no ambient breathing factor (inhale_peak only)",
                    "breath": "states 2/3/4: gen_pos Q8.8 phase advanced via CFG_GEN_* steps over period 2400ms(2/3)/1200ms(4); wave=WAVE_TBL[pos>>8]; inner=38+round(218*wave/256); state3 applies round(inner*123/256); F5..F8 = round(inner*W5[k]/256) with W5=[128,204,204,128] (50/80/80/50)",
                    "unread": "state 5: t=XR_ANIM virtual ms += dv, clamped to 1000; if t<1000: E=EASE_TBL[t >> 3]; F5..F8=round(W5[k]*E/256); else F5..F8=W5=[128,204,204,128] constant; no breathing/flashing; same-state write does not restart the rise",
                    "error": "state 6: err_ms += dv mod 220 toggles err_parity; parity0: F5=W5[0]=128,F7=W5[2]=204; parity1: F6=W5[1]=204,F8=W5[3]=128; no dark gap",
                    "quantization": "level products rounded 8-bit fixed point (a*b+128)>>8; W8=round(255*running_weights)=[77,204,204,77]; WPEAK=round(255*w_running*1.2)=[92,245,245,92]; W5=round(255*f5_f8_weights)=[128,204,204,128]; INHALE_N=round(255*factor/1.2); EASE_TBL=125 entries at 8ms steps (round(255*smoothEase(elapsed/1000))); transition/unread index uses >>3 (up to 8ms phase quantization)",
                },
                "variants": {
                    "v3": {
                        "description": "single v3 engine aligned to the locked config and HTML preview; both hooks patched",
                        "hooks_patched": ["command_dispatch", "frame_tick"],
                        "files": {
                            "app": {"path": f".tmp/firmware/builder/{app_name}", "size": len(app), "sha256": app_sha},
                            "full": {"path": f".tmp/firmware/builder/{full_name}", "size": len(full), "sha256": full_sha},
                        },
                        "diff": {"count": diff_count, "ranges": ranges},
                    }
                },
                "reports": {
                    "validation_txt": ".tmp/firmware/builder/validation_report_v3.txt",
                    "validation_json": ".tmp/firmware/builder/validation_report_v3.json",
                    "diff_txt": ".tmp/firmware/builder/diff_report_v3.txt",
                    "assembly_listing": ".tmp/firmware/builder/assembly_listing_v3.txt",
                    "assembly_map": ".tmp/firmware/builder/status_ext_v3.map.json",
                    "selfcheck_txt": ".tmp/firmware/builder/selfcheck_report_v3.txt",
                    "disassembly_ref": ".tmp/firmware/builder/validation_disasm_ref_v3.txt",
                },
                "not_verified": [
                    "This manifest records the offline build and static/simulation validation only. It does not assert on-keyboard results; see README.md and DEVELOPMENT_LOG.md for the limited hardware validation performed during development.",
                    "USB EP0 completion now uses the original 0x42EA sequence; the offline build validates the code path only, while real USB timing is reported separately outside this manifest (see README.md and DEVELOPMENT_LOG.md).",
                    "Exact hardware PWM/0x4412 interaction and real-time CPU cost are untested offline.",
                    "Timing is quantized to the main-loop tick (~8 ms in stock firmware); transition/unread EASE table uses 8ms steps (elapsed>>3 / t>>3), up to 8ms phase quantization.",
                    "Running vs continuous float model max difference up to ~25 LSB during the inhale rising edge of an entering edge key (8ms tick + 8-bit activation quantization); steady/peak within a few LSB.",
                    "If a non-running state change is detected mid-transition, the current visible levels are re-snapshotted and the 1000+1000ms transition restarts (last change wins).",
                    "State changes while mode12 is off only latch the state byte; on re-entry the engine renders the current state from t=0 without a transition; leaving mode12 cancels any transition.",
                    "XRAM 0x0C00-0x0CFF availability relies on the static DPTR-immediate scan and reset clear; no computed pointer is formally proven absent.",
                    "Animation virtual delta is clamped to 100 ms per tick on long stalls; transition elapsed uses the full mod-1000 real delta.",
                    "The HTML preview is interactive and replays running when the same running button is clicked; firmware treats same-state writes (including state 1) as a pure no-op.",
                    "Non-running targets always run the 1000ms full-bright phase even if the old visible picture was already dark (no skip).",
                ],
            }

            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
            log("")
            log(f"manifest written: {manifest_path}")

        if not args.quiet:
            print("")
            print("RESULT: PASS")
            print(f"out-dir: {out_dir}")
        return 0
    except (BuildError, gen_tables.ConfigError, asm8051.AsmError) as exc:
        fail_lines = report_lines + ["", f"RESULT: FAIL - {exc}"]
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / REPORT_TXT).write_text("\n".join(fail_lines) + "\n", encoding="utf-8")
            (out_dir / REPORT_JSON).write_text(json.dumps({"result": "FAIL", "error": str(exc)}, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
        print("\n".join(fail_lines), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
