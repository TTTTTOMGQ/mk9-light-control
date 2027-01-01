#!/usr/bin/env python3
"""Experimental per-key lighting probes for the Lenovo MK9 (17EF:61B6).

The sibling SinoWealth 258a:013b firmware uses lighting mode 12 (Game Mode)
plus report 0x0B (127 bytes) as a per-key on/off mask. This script tests the
same idea on the MK9. Report 0x0B is write-only, so after a mask write the
only feedback is what the keyboard shows.

Mode 12 is used by the DSH plugin (auto-switch before status writes); 0x0B is a write-only per-key mask. These probes were used during investigation; treat mode 12/0x0B as device-specific behavior and test carefully.
"""
from __future__ import annotations

import argparse
import ctypes
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

import mk9_led  # noqa: E402
from hid_probe import enumerate_hid, kernel32, open_hid, GENERIC_READ, GENERIC_WRITE  # noqa: E402

MASK_REPORT_ID = 0x0B
MASK_REPORT_LEN = 127
GAME_MODE = 12
GAME_ON_VALUE = 0x07


def find_interface(marker: str) -> str:
    for dev in enumerate_hid(0x17EF, 0x61B6):
        if marker in dev["path"].lower():
            return dev["path"]
    raise SystemExit(f"MK9 interface {marker} not found")


def open_mask_interface() -> int:
    handle, err = open_hid(find_interface("&col07#"), GENERIC_READ | GENERIC_WRITE)
    if handle is None:
        raise OSError(f"cannot open MK9 0x0B interface (error={err})")
    return handle


def set_feature_mask(handle: int, data: bytes) -> None:
    if len(data) != MASK_REPORT_LEN or data[0] != MASK_REPORT_ID:
        raise ValueError("0x0B report must be 127 bytes starting with 0x0B")
    if not mk9_led.hid.HidD_SetFeature(handle, data, MASK_REPORT_LEN):
        raise OSError(f"HidD_SetFeature(0x0B) failed: error={ctypes.get_last_error()}")


def cmd_mode12(args: argparse.Namespace) -> int:
    handle = mk9_led.open_led(write=True)
    try:
        before = mk9_led.read_led(handle)
        new = bytearray(before)
        new[1] = GAME_MODE
        print(f"current: {before.hex(' ')}")
        print(f"planned: {bytes(new).hex(' ')}")
        print(f"changes: mode: {before[1]}->{GAME_MODE}")
        if not args.yes:
            print("dry-run only; pass --yes to write (persists to flash)")
            return 0
        actual = mk9_led.apply_and_verify(handle, before, bytes(new))
        print(f"decoded: {mk9_led.decode(actual)}")
        if actual != bytes(new):
            print("mode 12 was not accepted unchanged; restoring previous state")
            restored = mk9_led.apply_and_verify(handle, actual, before)
            print("restored:", restored == before)
            return 1
    finally:
        kernel32.CloseHandle(handle)
    return 0


def build_mask(page: int, slots: list[int], value: int) -> bytes:
    if not 0 <= page <= 255:
        raise SystemExit("page must be 0..255")
    if not 0 <= value <= 255:
        raise SystemExit("value must be 0..255")
    for slot in slots:
        if not 1 <= slot < MASK_REPORT_LEN:
            raise SystemExit(f"slot must be 1..{MASK_REPORT_LEN - 1}, got {slot}")
    buf = bytearray(MASK_REPORT_LEN)
    buf[0] = MASK_REPORT_ID
    buf[1] = page
    for slot in slots:
        buf[slot] = value
    return bytes(buf)


def cmd_mask(args: argparse.Namespace) -> int:
    slots = sorted({int(x.strip(), 0) for x in args.on.split(",") if x.strip()})
    data = build_mask(args.page, slots, args.value)
    print(f"report: {data[0]:02x} page={data[1]:02x} value=0x{args.value:02x} slots={slots}")
    print("hex:", data.hex(" "))
    if not args.yes:
        print("dry-run only; pass --yes to write the write-only 0x0B report")
        return 0
    handle = open_mask_interface()
    try:
        set_feature_mask(handle, data)
    finally:
        kernel32.CloseHandle(handle)
    time.sleep(args.wait)
    print("0x0B written (write-only, no read-back possible)")
    return 0


def cmd_read04(args: argparse.Namespace) -> int:
    handle = mk9_led.open_led(write=False)
    try:
        data = mk9_led.read_led(handle)
    finally:
        kernel32.CloseHandle(handle)
    print(data.hex(" "))
    print(mk9_led.decode(data))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("mode12", help="switch 0x0A lighting mode to 12 and verify read-back")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_mode12)

    p = sub.add_parser("mask", help="write a 0x0B per-key mask (needs Game Mode to take effect)")
    p.add_argument("--on", required=True, help="comma-separated byte positions to set (1..126)")
    p.add_argument("--page", type=int, default=1, help="byte 1 value (sibling firmware uses 1)")
    p.add_argument("--value", type=lambda s: int(s, 0), default=GAME_ON_VALUE, help="value to write at each slot (default 0x07)")
    p.add_argument("--wait", type=float, default=0.3, help="seconds to wait after the write")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_mask)

    p = sub.add_parser("status", help="read current 0x0A status")
    p.set_defaults(func=cmd_read04)

    args = parser.parse_args()
    try:
        return args.func(args)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

