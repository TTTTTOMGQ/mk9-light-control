#!/usr/bin/env python3
"""Experiment-grade LED control for Lenovo MK9 wired keyboard (17EF:61B6).

The MK9 shares the five vendor feature reports used by SinoWealth K606-class firmware.
Report 0x0A (42 bytes) holds LED settings and is applied immediately + stored in flash.

Safety defaults:
  * status / backup are read-only.
  * write-same / set require --yes; set defaults to a dry-run without it.
  * every real write auto-saves the current report to backups/ first and verifies the read-back.
  * only report 0x0A is ever written; the command/keymap reports are not touched.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

from hid_probe import (  # noqa: E402
    GENERIC_READ, GENERIC_WRITE, enumerate_hid, hid, open_hid, read_feature_report,
)

REPORT_ID = 0x0A
REPORT_LEN = 42
PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKUP_DIR = PROJECT_ROOT / "backups"
LED_INTERFACE_MARKER = "&col06#"

# Byte offsets in the 42-byte report (byte 0 is the report id).
FIELD_OFFSETS = {"mode": 1, "speed": 3, "brightness": 4}
# Limits calibrated against the user manual, Fn-key monitoring and write tests on 2026-12-30:
#   brightness: 0/25/50/75/100% -> 0..4 (0 = off)
#   speed: 5 levels, 1 = fastest .. 5 = slowest (Fn+Right decrements the stored value)
#   mode: 11 effects, 1-based (mode 1 = steady full backlight, verified visually)
FIELD_RANGES = {"mode": (1, 11), "speed": (1, 5), "brightness": (0, 4)}

# Manual order from the user-supplied MK9 instruction sheet. Mode 1 (steady), mode 4 and
# mode 5 (changed to a different effect) were observed on the real unit; the rest of the
# names follow the manual order and have not all been individually verified by eye.
MODES = {
    1: ("常亮", "steady"),
    2: ("呼吸", "breathing"),
    3: ("踏雪无痕", "ripple"),
    4: ("流光溢彩", "flowing-color"),
    5: ("川流不息", "flowing"),
    6: ("繁星点点", "stars"),
    7: ("穿插对跑", "chase"),
    8: ("瀑布", "waterfall"),
    9: ("扩散", "diffusion"),
    10: ("竖排跑马", "marquee"),
    11: ("旋转风车", "windmill"),
}


def resolve_mode(value: str) -> int:
    text = str(value).strip().lower()
    for mid, (cn, en) in MODES.items():
        if text in (str(mid), cn, en):
            return mid
    try:
        number = int(text, 0)
    except ValueError as exc:
        raise SystemExit(f"unknown mode {value!r}; run 'modes' to list valid names") from exc
    if number not in MODES:
        raise SystemExit(f"mode must be 1..11, got {number}")
    return number

hid.HidD_SetFeature.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
hid.HidD_SetFeature.restype = ctypes.c_bool


def find_led_path() -> str:
    devices = enumerate_hid(0x17EF, 0x61B6)
    for dev in devices:
        if LED_INTERFACE_MARKER in dev["path"].lower():
            return dev["path"]
    raise SystemExit("MK9 LED interface (col06) not found")


def open_led(write: bool = False) -> int:
    access = GENERIC_READ | (GENERIC_WRITE if write else 0)
    handle, err = open_hid(find_led_path(), access)
    if handle is None:
        raise OSError(f"cannot open MK9 LED interface (access=0x{access:08X}, error={err})")
    return handle


def read_led(handle: int) -> bytes:
    read = read_feature_report(handle, REPORT_ID, REPORT_LEN)
    if not read["ok"]:
        raise OSError(f"HidD_GetFeature(report 0x0A) failed: error={read.get('error')}")
    data = bytes.fromhex(read["hex"])
    if len(data) != REPORT_LEN or data[0] != REPORT_ID:
        raise OSError(f"unexpected report shape: len={len(data)} first={data[:1].hex()}")
    return data


def write_led(handle: int, data: bytes) -> None:
    if len(data) != REPORT_LEN or data[0] != REPORT_ID:
        raise ValueError("LED report must be 42 bytes starting with 0x0A")
    buf = (ctypes.c_ubyte * REPORT_LEN).from_buffer_copy(data)
    ok = hid.HidD_SetFeature(handle, buf, REPORT_LEN)
    if not ok:
        raise OSError(f"HidD_SetFeature(report 0x0A) failed: error={ctypes.get_last_error()}")


def decode(data: bytes) -> dict[str, Any]:
    return {
        "report_id": data[0],
        "mode": data[1],
        "mode_name": MODES.get(data[1], ("未知", "unknown"))[0],
        "byte2": data[2],
        "speed": data[3],
        "brightness": data[4],
        "unknown_9": data[9],
        "unknown_14": data[14],
        "hex": data.hex(" "),
    }


def save_backup(data: bytes, label: str = "auto") -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = BACKUP_DIR / f"led_{label}_{stamp}.bin"
    n = 1
    while path.exists():
        n += 1
        path = BACKUP_DIR / f"led_{label}_{stamp}_{n}.bin"
    path.write_bytes(data)
    return path


def apply_and_verify(handle: int, original: bytes, new: bytes) -> bytes:
    backup = save_backup(original)
    print(f"backup: {backup} ({original.hex(' ')})")
    write_led(handle, new)
    time.sleep(0.25)
    actual = read_led(handle)
    if actual != new:
        print("read-back mismatch after write")
        print(f"  sent: {new.hex(' ')}")
        print(f"  read: {actual.hex(' ')}")
    else:
        print("read-back OK")
    return actual


def cmd_status(args: argparse.Namespace) -> int:
    handle = open_led(write=False)
    try:
        data = read_led(handle)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    info = decode(data)
    if args.json:
        print(json.dumps(info, ensure_ascii=False))
    else:
        print(info["hex"])
        print(
            f"mode={info['mode']}({info['mode_name']}) speed={info['speed']} "
            f"brightness={info['brightness']} byte2={info['byte2']} "
            f"unk9=0x{info['unknown_9']:02X} unk14=0x{info['unknown_14']:02X}"
        )
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    handle = open_led(write=False)
    try:
        data = read_led(handle)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    path = Path(args.output) if args.output else save_backup(data, label="manual")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    print(f"saved {path}: {data.hex(' ')}")
    return 0


def cmd_write_same(args: argparse.Namespace) -> int:
    handle = open_led(write=True)
    try:
        before = read_led(handle)
        if not args.yes:
            print("dry-run: would write the current report unchanged:")
            print(before.hex(" "))
            print("pass --yes to actually write")
            return 0
        actual = apply_and_verify(handle, before, before)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return 0 if actual == before else 1


def cmd_modes(args: argparse.Namespace) -> int:
    print("id  name (manual)     alias")
    for mid, (cn, en) in MODES.items():
        print(f"{mid:>2}  {cn:<14}  {en}")
    print("\nMode names follow the MK9 manual order; mode 1 (steady) and the dynamic")
    print("mode 4/5 changes were observed on the real keyboard. Brightness: 0..4 (0=off).")
    print("Speed: 1 (fastest) .. 5 (slowest).")
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    requested = {
        "mode": resolve_mode(args.mode) if args.mode is not None else None,
        "speed": args.speed,
        "brightness": args.brightness,
    }
    if all(v is None for v in requested.values()):
        raise SystemExit("nothing to set: pass at least one of --mode/--speed/--brightness")
    handle = open_led(write=True)
    try:
        before = read_led(handle)
        new = bytearray(before)
        for name, value in requested.items():
            if value is None:
                continue
            lo, hi = FIELD_RANGES[name]
            if not lo <= value <= hi:
                raise SystemExit(f"{name}={value} outside current experimental range {lo}..{hi}")
            new[FIELD_OFFSETS[name]] = value
        new_bytes = bytes(new)
        changes = ", ".join(
            f"{k}: {before[FIELD_OFFSETS[k]]}->{requested[k]}"
            for k in requested if requested[k] is not None
        )
        print(f"current: {before.hex(' ')}")
        print(f"planned: {new_bytes.hex(' ')}")
        print(f"changes: {changes}" if changes else "changes: none")
        if new_bytes == before:
            print("no change needed")
            return 0
        if not args.yes:
            print("dry-run only; pass --yes to write (persists to keyboard flash)")
            return 0
        actual = apply_and_verify(handle, before, new_bytes)
        if actual != new_bytes:
            print(f"decoded actual: {json.dumps(decode(actual), ensure_ascii=False)}")
            return 1
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    data = Path(args.file).read_bytes()
    if len(data) != REPORT_LEN or data[0] != REPORT_ID:
        raise SystemExit("backup file is not a 42-byte report 0x0A")
    handle = open_led(write=True)
    try:
        before = read_led(handle)
        print(f"current: {before.hex(' ')}")
        print(f"backup : {data.hex(' ')}")
        if not args.yes:
            print("dry-run only; pass --yes to write the backup back")
            return 0
        actual = apply_and_verify(handle, before, data)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return 0 if actual == data else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", help="read current LED report (read-only)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("backup", help="save current LED report to a file (read-only)")
    p.add_argument("--output", help="target file (default: backups/led_manual_<timestamp>.bin)")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("write-same", help="write the current report back unchanged and verify")
    p.add_argument("--yes", action="store_true", help="actually write")
    p.set_defaults(func=cmd_write_same)

    p = sub.add_parser("modes", help="list effect ids and names")
    p.set_defaults(func=cmd_modes)

    p = sub.add_parser("set", help="change mode/speed/brightness")
    p.add_argument("--mode", help="mode id 1..11, Chinese name, or alias (see 'modes')")
    p.add_argument("--speed", type=int, help="1 (fastest) .. 5 (slowest)")
    p.add_argument("--brightness", type=int, help="0 (off) .. 4 (brightest)")
    p.add_argument("--yes", action="store_true", help="actually write (persists to flash)")
    p.set_defaults(func=cmd_set)

    p = sub.add_parser("restore", help="restore a previously saved report")
    p.add_argument("file")
    p.add_argument("--yes", action="store_true", help="actually write")
    p.set_defaults(func=cmd_restore)

    args = parser.parse_args()
    try:
        return args.func(args)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

