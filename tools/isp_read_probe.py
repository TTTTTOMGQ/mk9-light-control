#!/usr/bin/env python3
"""Non-destructive ISP read probe for the MK9.

Enters ISP (05 75), issues INIT_READ(0) (05 52 00 00 00 00), fetches the
2048-byte page via HID feature report 6, logs it, then sends REBOOT (05 5A).
Does NOT call enable_firmware, erase, or write_page.
"""
from __future__ import annotations

import ctypes
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

import mk9_led
from hid_probe import GENERIC_READ, GENERIC_WRITE, enumerate_hid, kernel32, open_hid

LOG = ROOT / ".tmp" / "isp_read_probe.log"
PAGE_SIZE = 2048
XFER_LEN = PAGE_SIZE + 2


def log(message: str) -> None:
    line = f"{datetime.now().strftime('%H:%M:%S')} {message}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def find_app_col03() -> str:
    for dev in enumerate_hid(0x17EF, 0x61B6):
        if "mi_01&col03#" in dev["path"].lower():
            return dev["path"]
    raise RuntimeError("MK9 app col03 interface not found")


def enter_isp() -> list[dict]:
    path = find_app_col03()
    h, err = open_hid(path, GENERIC_READ | GENERIC_WRITE)
    if h is None:
        raise RuntimeError(f"open app col03 failed: {err}")
    try:
        ctypes.set_last_error(0)
        data = bytes([0x05, 0x75, 0x00, 0x00, 0x00, 0x00])
        ok = bool(mk9_led.hid.HidD_SetFeature(h, data, len(data)))
        log(f"enter ISP: SetFeature ok={ok} err={ctypes.get_last_error()} (disconnect/error is expected)")
    finally:
        kernel32.CloseHandle(h)
    deadline = time.time() + 12.0
    while time.time() < deadline:
        for vid, pid in ((0x0603, 0x1020), (0x0603, 0x1021)):
            devs = enumerate_hid(vid, pid)
            if devs:
                return devs
        time.sleep(0.4)
    return []


def send_cmd(handle: int, payload: bytes) -> tuple[bool, int]:
    ctypes.set_last_error(0)
    ok = bool(mk9_led.hid.HidD_SetFeature(handle, payload, len(payload)))
    return ok, ctypes.get_last_error()


def wait_for_app(timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if enumerate_hid(0x17EF, 0x61B6):
            return True
        time.sleep(0.5)
    return False


def main() -> int:
    log("=== ISP READ probe start ===")
    # verify app up first
    if not enumerate_hid(0x17EF, 0x61B6):
        log("MK9 app not present before probe; abort")
        return 1
    boot = enter_isp()
    if not boot:
        log("no bootloader after enter ISP; abort")
        return 1
    cmd_path = next((d["path"] for d in boot if "&col02#" in d["path"].lower()), None)
    xfer_path = next((d["path"] for d in boot if "&col03#" in d["path"].lower()), None)
    log(f"bootloader: {len(boot)} interfaces; cmd={cmd_path}; xfer={xfer_path}")
    if not cmd_path or not xfer_path:
        log("missing bootloader command/xfer interface")
        return 1
    cmd_h, cerr = open_hid(cmd_path, GENERIC_READ | GENERIC_WRITE)
    xfer_h, xerr = open_hid(xfer_path, GENERIC_READ | GENERIC_WRITE)
    if cmd_h is None or xfer_h is None:
        log(f"open boot handles failed cmd={cerr} xfer={xerr}")
        return 1
    try:
        ok, err = send_cmd(cmd_h, bytes([0x05, 0x52, 0x00, 0x00, 0x00, 0x00]))
        log(f"INIT_READ(0x0000): ok={ok} err={err}")
        time.sleep(0.15)
        buf = (ctypes.c_ubyte * XFER_LEN)()
        buf[0] = 0x06
        ctypes.set_last_error(0)
        got = bool(mk9_led.hid.HidD_GetFeature(xfer_h, buf, XFER_LEN))
        gerr = ctypes.get_last_error()
        raw = bytes(buf)
        log(f"GET_FEATURE(0x06) ok={got} err={gerr} first16={raw[:16].hex(' ')}")
        if got:
            page = raw[2:2 + PAGE_SIZE]
            out = ROOT / ".tmp" / "isp_page0.bin"
            out.write_bytes(page)
            log(f"page0: len={len(page)} nonzero={sum(1 for b in page if b)} unique={len(set(page))} first64={page[:64].hex(' ')}")
            log(f"page0 saved to {out}")
    finally:
        # Always attempt REBOOT, never erase/write.
        try:
            ok, err = send_cmd(cmd_h, bytes([0x05, 0x5A, 0x00, 0x00, 0x00, 0x00]))
            log(f"REBOOT: ok={ok} err={err} (error/disconnect expected)")
        except Exception as exc:
            log(f"REBOOT exception: {exc!r}")
        kernel32.CloseHandle(cmd_h)
        kernel32.CloseHandle(xfer_h)
    if wait_for_app(15.0):
        log("app re-enumerated after reboot")
        time.sleep(0.5)
        try:
            h = mk9_led.open_led(write=False)
            try:
                state = mk9_led.read_led(h)
                log("post 0x0A: " + state.hex(" "))
            finally:
                kernel32.CloseHandle(h)
        except Exception as exc:
            log(f"post 0x0A read failed: {exc!r}")
        log("=== ISP READ probe end ===")
        return 0
    log("app did not return; may need replug")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
