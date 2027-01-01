#!/usr/bin/env python3
"""Walk MK9 keys in physical order, lighting one key for one second each.

SAFETY: this script is a dry-run plan unless BOTH --write and --yes are given.
--check only validates the key order and never touches hardware.

With --write --yes it reads 0x0A once, enters Game Mode 12 once, then writes
the write-only 0x0B per-key mask for each selected key. It saves the 0x0A
report before writing and restores that 0x0A state on exit (even on error),
unless --keep-game is used. The previous 0x0B mask CANNOT be read back, so
cleanup writes a known default 8-key Game Mode mask; it is not the original
mask. Mode 12 and the 0x0A write persist in keyboard flash until restored.
"""
from __future__ import annotations

import argparse
import ctypes
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

import mk9_led
import mk9_keymap
from hid_probe import GENERIC_READ, GENERIC_WRITE, enumerate_hid, kernel32, open_hid

# One pass, physical order. The tall numpad + key belongs to the row of its
# LED slot (row 3 in the 6-row matrix), so it is listed after Num6.
ORDER = [
    "Esc", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
    "Delete", "Insert", "PageUp", "PageDown",
    "Grave", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "Minus", "Equal", "Backspace",
    "NumLock", "NumDivide", "NumMultiply", "NumSubtract",
    "Tab", "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P", "LBracket", "RBracket", "Backslash",
    "Num7", "Num8", "Num9",
    "CapsLock", "A", "S", "D", "F", "G", "H", "J", "K", "L", "Semicolon", "Quote", "Enter",
    "Num4", "Num5", "Num6", "NumAdd",
    "LShift", "Z", "X", "C", "V", "B", "N", "M", "Comma", "Period", "Slash", "RShift",
    "Up", "Num1", "Num2", "Num3",
    "LCtrl", "Win", "LAlt", "Space", "RAlt", "Fn", "RCtrl",
    "Left", "Down", "Right", "Num0", "NumDecimal", "NumEnter",
]
ORIGINAL_GAME_MASK_KEYS = ["W", "A", "S", "D", "Down", "Num1", "Right", "Num0"]
ROW_END_KEYS = {"PageDown", "NumSubtract", "Num9", "NumAdd", "Num3", "NumEnter"}


def find_path(marker: str) -> str:
    for dev in enumerate_hid(0x17EF, 0x61B6):
        if marker in dev["path"].lower():
            return dev["path"]
    raise SystemExit(f"MK9 interface {marker} not found")


def open_mask_handle() -> int:
    handle, err = open_hid(find_path("&col07#"), GENERIC_READ | GENERIC_WRITE)
    if handle is None:
        raise OSError(f"cannot open MK9 0x0B interface: error={err}")
    return handle


def write_mask_retry(handle: int, data: bytes, attempts: int = 3) -> None:
    if len(data) != mk9_keymap.MASK_LENGTH or data[0] != mk9_keymap.MASK_REPORT_ID:
        raise ValueError("bad 0x0B report")
    for attempt in range(1, attempts + 1):
        ctypes.set_last_error(0)
        if mk9_led.hid.HidD_SetFeature(handle, data, mk9_keymap.MASK_LENGTH):
            return
        err = ctypes.get_last_error()
        if attempt < attempts:
            time.sleep(0.35 * attempt)
    raise OSError(f"0x0B write failed after {attempts} attempts: error={err}")


def write_led_retry(handle: int, data: bytes, attempts: int = 3) -> None:
    for attempt in range(1, attempts + 1):
        try:
            mk9_led.write_led(handle, data)
            return
        except OSError:
            if attempt == attempts:
                raise
            time.sleep(0.35 * attempt)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--countdown", type=float, default=6.0)
    parser.add_argument("--per-key", type=float, default=1.0)
    parser.add_argument("--row-pause", type=float, default=0.0)
    parser.add_argument("--limit", type=int, default=0, help="only the first N keys (0 = all)")
    parser.add_argument("--keep-game", action="store_true", help="stay in Game Mode 12 with the default 8-key mask at the end")
    parser.add_argument("--only", default="", help="comma-separated keys to scan instead of the full order")
    parser.add_argument("--apply-template", action="store_true", help="write the cached 0x0A mode-12 template after each mask")
    parser.add_argument("--write-gap", type=float, default=0.06, help="seconds between mask and template writes")
    parser.add_argument("--check", action="store_true", help="validate the order only, no hardware I/O")
    parser.add_argument("--write", action="store_true", help="actually write 0x0A/0x0B (requires --yes; default is dry-run)")
    parser.add_argument("--yes", action="store_true", help="confirm the hardware writes (no interactive prompt)")
    parser.add_argument("--log", type=Path)
    args = parser.parse_args()

    if sorted(ORDER) != sorted(mk9_keymap.KEY_TO_SLOT):
        missing = sorted(set(mk9_keymap.KEY_TO_SLOT) - set(ORDER))
        extra = sorted(set(ORDER) - set(mk9_keymap.KEY_TO_SLOT))
        raise SystemExit(f"ORDER mismatch: {len(ORDER)} entries; missing={missing} extra={extra}")
    keys = ORDER[: args.limit] if args.limit > 0 else list(ORDER)
    if args.only:
        keys = [mk9_keymap.canonical_key(part) for part in args.only.split(",") if part.strip()]
    if args.check:
        print(f"order OK: {len(ORDER)} keys, {len(set(ORDER))} unique")
        for i, name in enumerate(keys, 1):
            print(f"{i:3d}  {mk9_keymap.resolve_key(name):3d}  {name}")
        return 0

    if not args.write:
        print("DRY RUN: no hardware I/O. Plan:")
        print(f"  target: MK9 17EF:61B6, {len(keys)} key(s), {args.per_key:.2f}s each")
        print("  writes: 1x 0x0A mode-12 switch, then 1x 0x0B mask per key"
              + (" plus an extra 0x0A template write per key" if args.apply_template else ""))
        print("  cleanup: restore the captured 0x0A report; 0x0B gets the default 8-key mask")
        print("           (the original 0x0B mask is write-only and cannot be read or restored)")
        for i, name in enumerate(keys, 1):
            print(f"  {i:03d}  {mk9_keymap.resolve_key(name):3d}  {name}")
        print("Pass --write --yes to perform these writes.")
        return 0
    if not args.yes:
        print("Refusing to write keyboard flash: add --yes together with --write.", file=sys.stderr)
        return 2
    print("WARNING: writing 0x0A/0x0B modifies keyboard flash; the original 0x0B mask cannot be restored.", file=sys.stderr)

    log_file = None
    if args.log:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        log_file = args.log.open("a", encoding="utf-8")

    def log(message: str) -> None:
        line = f"{datetime.now().strftime('%H:%M:%S')} {message}"
        print(line, flush=True)
        if log_file:
            log_file.write(line + "\n")
            log_file.flush()

    mask_handle = open_mask_handle()
    led_handle = mk9_led.open_led(write=True)
    before = mk9_led.read_led(led_handle)
    saved = mk9_led.save_backup(before, "before_key_scan")
    log(f"saved 0x0A backup: {saved}")
    log(f"starting key scan: {len(keys)} keys, {args.per_key:.2f}s each (single 0x0A write)")
    try:
        for remaining in range(int(args.countdown), 0, -1):
            log(f"starting in {remaining}s")
            time.sleep(1.0)
        template = bytearray(before)
        template[1] = mk9_keymap.GAME_MODE
        write_led_retry(led_handle, bytes(template))
        time.sleep(0.25)
        for index, name in enumerate(keys, 1):
            started = time.monotonic()
            write_mask_retry(mask_handle, mk9_keymap.build_mask([name]))
            if args.apply_template:
                time.sleep(args.write_gap)
                write_led_retry(led_handle, bytes(template))
            log(f"[{index:02d}/{len(keys)}] {name} (slot {mk9_keymap.resolve_key(name)})")
            elapsed = time.monotonic() - started
            time.sleep(max(0.0, args.per_key - elapsed))
            if name in ROW_END_KEYS and args.row_pause > 0:
                log(f"row end pause {args.row_pause:.2f}s")
                time.sleep(args.row_pause)
    finally:
        try:
            if args.keep_game:
                write_mask_retry(mask_handle, mk9_keymap.build_mask(ORIGINAL_GAME_MASK_KEYS))
                log("left in Game Mode 12 with the default 8-key mask (did not restore previous lighting)")
            else:
                write_mask_retry(mask_handle, mk9_keymap.build_mask(ORIGINAL_GAME_MASK_KEYS))
                time.sleep(0.2)
                write_led_retry(led_handle, before)
                time.sleep(0.25)
                actual = mk9_led.read_led(led_handle)
                log("restored 0x0A: " + ("OK" if actual == before else f"MISMATCH actual={actual.hex(' ')}"))
        except Exception as exc:
            log(f"restore failed: {exc}")
        finally:
            kernel32.CloseHandle(led_handle)
            kernel32.CloseHandle(mask_handle)
            if log_file:
                log_file.close()
                log_file = None
    log("key scan done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
