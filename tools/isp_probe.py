#!/usr/bin/env python3
"""Minimal, non-destructive HID ISP probe for the MK9.

1. Save an MK9 0x0A state summary.
2. Send the 6-byte feature report 05 75 00 00 00 00 to the app's col03
   interface to switch to the SinoWealth ISP bootloader.
3. Enumerate the bootloader HID interfaces (expected 0603:1020/1021).
4. Send 05 5A 00 00 00 00 (CMD_REBOOT) to the bootloader and wait for the
   normal 17EF:61B6 keyboard to enumerate again.

This script never sends erase, write-page, or enable-firmware commands.
Any unexpected state is only logged; the user may need to replug the keyboard.
"""
from __future__ import annotations

import ctypes
import subprocess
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

LOG = ROOT / ".tmp" / "isp_probe.log"
SINOWISP = ROOT / ".tmp" / "sinowisp" / "sinowisp.exe"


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
    raise SystemExit("MK9 col03 (report 0x05) interface not found")


def send_feature(path: str, data: bytes, what: str) -> bool:
    handle, err = open_hid(path, GENERIC_READ | GENERIC_WRITE)
    if handle is None:
        log(f"{what}: open failed error={err}")
        return False
    try:
        ctypes.set_last_error(0)
        ok = bool(mk9_led.hid.HidD_SetFeature(handle, data, len(data)))
        log(f"{what}: HidD_SetFeature ok={ok} err={ctypes.get_last_error()} path={path}")
        return ok
    except Exception as exc:
        log(f"{what}: exception {exc!r}")
        return False
    finally:
        kernel32.CloseHandle(handle)


def find_bootloader(timeout: float = 10.0) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = []
        for vid, pid in ((0x0603, 0x1020), (0x0603, 0x1021)):
            try:
                found.extend(enumerate_hid(vid, pid))
            except Exception as exc:
                log(f"enumerate {vid:04X}:{pid:04X} error: {exc!r}")
        if found:
            return found
        time.sleep(0.5)
    return []


def find_app_present(timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if enumerate_hid(0x17EF, 0x61B6):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def main() -> int:
    log("=== ISP probe start ===")
    # Record current app-side 0x0A state read-only.
    try:
        led = mk9_led.open_led(write=False)
        try:
            state = mk9_led.read_led(led)
            log("pre-ISP 0x0A: " + state.hex(" "))
        finally:
            kernel32.CloseHandle(led)
    except Exception as exc:
        log(f"pre-ISP 0x0A read failed: {exc!r}")

    col03 = find_app_col03()
    log(f"col03 path: {col03}")
    if not send_feature(col03, bytes([0x05, 0x75, 0x00, 0x00, 0x00, 0x00]), "send ISP switch 0x75"):
        log("ISP switch command failed; stopping")
        return 1

    boot = find_bootloader(10.0)
    if not boot:
        log("bootloader 0603:1020/1021 did not appear within 10s")
        log("checking whether the Mk9 app came back on its own...")
        if find_app_present(4.0):
            log("MK9 app still present after 0x75 (command may be unsupported)")
        else:
            log("MK9 app not present; a replug may be required")
        return 2

    log(f"bootloader interfaces found: {len(boot)}")
    for dev in boot:
        caps = dev.get("caps", {})
        log(
            "boot iface "
            + dev["path"]
            + " | product=" + repr(dev.get("product"))
            + " | caps=" + repr(caps)
            + " | errors=" + repr({k: v for k, v in dev.items() if k.endswith("error")})
        )
    # Ask sinowisp for a descriptor dump of the bootloader (list is read-only).
    if SINOWISP.exists():
        try:
            cp = subprocess.run(
                [str(SINOWISP), "list", "--vendor_id", "0x0603"],
                capture_output=True, text=True, timeout=20,
            )
            log("sinowisp list 0603 rc=%s" % cp.returncode)
            for line in (cp.stdout or "").splitlines():
                log("  " + line[:500])
            if cp.stderr:
                log("  stderr: " + cp.stderr.strip()[:500])
        except Exception as exc:
            log(f"sinowisp list failed: {exc!r}")

    # Choose bootloader interface(s) with a feature report to send CMD_REBOOT.
    candidates = [d["path"] for d in boot if d.get("caps", {}).get("feature_report_bytes", 0) >= 6]
    if not candidates:
        candidates = [d["path"] for d in boot]
    log(f"reboot candidates: {len(candidates)}")
    reboot_sent = False
    for path in candidates:
        if send_feature(path, bytes([0x05, 0x5A, 0x00, 0x00, 0x00, 0x00]), "send CMD_REBOOT 0x5A"):
            reboot_sent = True
            break
    if not reboot_sent:
        log("could not send CMD_REBOOT; keyboard may stay in bootloader until replug")

    if find_app_present(8.0):
        log("MK9 app re-enumerated after reboot")
        time.sleep(0.5)
        try:
            led = mk9_led.open_led(write=False)
            try:
                after = mk9_led.read_led(led)
                log("post-ISP 0x0A: " + after.hex(" "))
            finally:
                kernel32.CloseHandle(led)
        except Exception as exc:
            log(f"post-ISP 0x0A read failed: {exc!r}")
        log("=== ISP probe end (app restored) ===")
        return 0

    log("MK9 app did not reappear within 8s; keyboard may need a physical replug")
    log("=== ISP probe end (needs replug) ===")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
