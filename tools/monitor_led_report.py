#!/usr/bin/env python3
"""Watch the MK9 LED settings feature report (0x0A, 42 bytes) while Fn keys are pressed.

Read-only: only HidD_GetFeature is used. Prints every change with a timestamp and byte diff.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hid_probe import enumerate_hid, open_hid, read_feature_report, GENERIC_READ  # noqa: E402

REPORT_ID = 0x0A
REPORT_LEN = 42


def find_led_path() -> str:
    devices = enumerate_hid(0x17EF, 0x61B6)
    for dev in devices:
        if "&col06#" in dev["path"].lower():
            return dev["path"]
    raise SystemExit("MK9 col06 (LED settings) interface not found")


def read_state(handle: int) -> bytes:
    read = read_feature_report(handle, REPORT_ID, REPORT_LEN)
    if not read["ok"]:
        raise OSError(f"GetFeature failed: error={read.get('error')}")
    return bytes.fromhex(read["hex"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=float, default=120.0)
    parser.add_argument("--interval", type=float, default=0.15)
    parser.add_argument("--log", type=Path)
    args = parser.parse_args()

    path = find_led_path()
    handle, err = open_hid(path, GENERIC_READ)
    if handle is None:
        print(f"cannot open LED interface: error={err}", flush=True)
        return 1
    log_file = args.log.open("a", encoding="utf-8") if args.log else None

    def emit(line: str) -> None:
        print(line, flush=True)
        if log_file:
            log_file.write(line + "\n")
            log_file.flush()

    try:
        last = read_state(handle)
        emit(f"{time.strftime('%H:%M:%S')} baseline {last.hex(' ')}")
        start = time.time()
        while time.time() - start < args.duration:
            time.sleep(args.interval)
            try:
                current = read_state(handle)
            except OSError as exc:
                emit(f"{time.strftime('%H:%M:%S')} read error: {exc}")
                continue
            if current != last:
                diffs = [
                    f"{i}:{last[i]:02x}->{current[i]:02x}"
                    for i in range(len(current))
                    if current[i] != last[i]
                ]
                emit(f"{time.strftime('%H:%M:%S')} {current.hex(' ')} | {', '.join(diffs)}")
                last = current
        emit(f"{time.strftime('%H:%M:%S')} monitor end")
    finally:
        if log_file:
            log_file.close()
        from hid_probe import kernel32
        kernel32.CloseHandle(handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())

