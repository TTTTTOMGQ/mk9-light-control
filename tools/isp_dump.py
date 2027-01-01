#!/usr/bin/env python3
"""Read the MK9 flash through the HID ISP bootloader (does not write application flash).

The script enters ISP by sending 0x05/0x75 to the application interface, then
sends ENABLE_FIRMWARE 0x55 and INIT_READ(0x0000). 0x55 can update the
bootloader state at 0x6FFB; the script sends no erase or page-write command.
Each page is then read with GET_FEATURE(6) on the transfer collection, and
the keyboard is rebooted back to its main firmware in finally.

The default is 16 pages x 2048 bytes = 32768 bytes, written to
backups/mk9_flash_full_32k.bin. Without --yes, the script only prints its
plan and performs no hardware I/O. An existing output file is never
overwritten unless --overwrite is given. Every requested page must be read
with a valid 0x06/0x72 response header; a short or invalid read aborts with
a nonzero exit code and leaves any existing output untouched (a temporary
file is atomically renamed only after all pages are complete).
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import os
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

PAGE_SIZE = 2048
XFER_LEN = PAGE_SIZE + 2
MAX_PAGES = 32
LOG = ROOT / ".tmp" / "isp_dump.log"
EXPECTED_BASE_SHA256 = "b43aef255c01d414844471a3ff529a8c1fd572dc5486ecc347402f4d9bf88b8f"


def log(msg: str) -> None:
    line = f"{datetime.now().strftime('%H:%M:%S')} {msg}"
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
    h, err = open_hid(find_app_col03(), GENERIC_READ | GENERIC_WRITE)
    if h is None:
        raise RuntimeError(f"open app col03 failed: {err}")
    try:
        ctypes.set_last_error(0)
        data = bytes([0x05, 0x75, 0x00, 0x00, 0x00, 0x00])
        ok = bool(mk9_led.hid.HidD_SetFeature(h, data, len(data)))
        log(f"enter ISP: SetFeature ok={ok} err={ctypes.get_last_error()} (error is expected on disconnect)")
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


def wait_for_app(timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if enumerate_hid(0x17EF, 0x61B6):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def validate_page(data: bytes) -> bytes:
    """Validate a GET_FEATURE(6) page response: report id 0x06, status 0x72, 2048 data bytes."""
    if len(data) != XFER_LEN or data[0] != 0x06 or data[1] != 0x72:
        raise ValueError(f"unexpected read response: len={len(data)} head={data[:4].hex(' ')}")
    return data[2:2 + PAGE_SIZE]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pages", type=int, default=16, help="number of 2048-byte pages to read (default 16 = 32768 bytes)")
    parser.add_argument("--output", type=Path, default=ROOT / "backups" / "mk9_flash_full_32k.bin",
                        help="output path (default: backups/mk9_flash_full_32k.bin)")
    parser.add_argument("--overwrite", action="store_true", help="allow replacing an existing output file after a complete read")
    parser.add_argument("--yes", action="store_true", help="confirm entering ISP and sending 0x55; without it this is a dry run")
    args = parser.parse_args(argv)
    limit_pages = max(1, min(MAX_PAGES, args.pages))
    out_path = args.output.resolve() if args.output.is_absolute() else (Path.cwd() / args.output).resolve()
    if out_path.exists() and not args.overwrite:
        print(f"error: output already exists: {out_path}\nRefusing to overwrite it; move it or pass --overwrite.", file=sys.stderr)
        return 2
    print(f"ISP dump plan: enter ISP (0x75), send ENABLE_FIRMWARE 0x55, read {limit_pages} page(s) x {PAGE_SIZE} bytes = {limit_pages * PAGE_SIZE} bytes")
    print(f"  output: {out_path}")
    print("  0x55 may update the bootloader state at 0x6FFB; no erase or application-page write is sent; the keyboard is rebooted at the end.")
    if limit_pages != 16:
        print("  NOTE: this repository's builder expects 16 pages (32768 bytes) in backups/mk9_flash_full_32k.bin.")
    if not args.yes:
        print("Dry run only: no hardware I/O performed. Re-run with --yes to perform the dump.")
        return 0
    log("=== ISP DUMP start ===")
    if not enumerate_hid(0x17EF, 0x61B6):
        log("MK9 app not present; abort")
        return 1
    boot = enter_isp()
    if not boot:
        log("no bootloader appeared; abort")
        return 1
    cmd_path = next((d["path"] for d in boot if "&col02#" in d["path"].lower()), None)
    xfer_path = next((d["path"] for d in boot if "&col03#" in d["path"].lower()), None)
    log(f"boot interfaces: {len(boot)} cmd={cmd_path} xfer={xfer_path}")
    if not cmd_path or not xfer_path:
        log("missing cmd or xfer interface; abort")
        return 1

    pages: list[bytes] = []
    read_error: str | None = None
    cmd_h = None
    xfer_h = None
    try:
        cmd_h, cerr = open_hid(cmd_path, GENERIC_READ | GENERIC_WRITE)
        xerr = None
        if cmd_h is not None:
            xfer_h, xerr = open_hid(xfer_path, GENERIC_READ | GENERIC_WRITE)
        if cmd_h is None or xfer_h is None:
            log(f"open boot handles failed cmd={cerr} xfer={xerr}")
            read_error = "open boot handles failed"
        else:
            # sinowisp read_cycle starts with ENABLE_FIRMWARE (0x55), then INIT_READ
            # once for the starting address; each GET_FEATURE(6) returns the next page.
            ctypes.set_last_error(0)
            ok = bool(mk9_led.hid.HidD_SetFeature(cmd_h, bytes([0x05, 0x55, 0, 0, 0, 0]), 6))
            log(f"ENABLE_FIRMWARE 0x55: ok={ok} err={ctypes.get_last_error()}")
            time.sleep(0.05)
            # sinowisp protocol: INIT_READ once for the starting address, then
            # each GET_FEATURE(6) returns the next page and auto-increments.
            ctypes.set_last_error(0)
            ok = bool(mk9_led.hid.HidD_SetFeature(cmd_h, bytes([0x05, 0x52, 0x00, 0x00, 0x00, 0x00]), 6))
            log(f"INIT_READ(0x0000) once: ok={ok} err={ctypes.get_last_error()}")
            time.sleep(0.05)
            for page_index in range(limit_pages):
                addr = page_index * PAGE_SIZE
                page = None
                for attempt in (1, 2):
                    buf = (ctypes.c_ubyte * XFER_LEN)()
                    buf[0] = 0x06
                    ctypes.set_last_error(0)
                    got = bool(mk9_led.hid.HidD_GetFeature(xfer_h, buf, XFER_LEN))
                    get_err = ctypes.get_last_error()
                    data = bytes(buf)
                    log(f"page {page_index:02d} addr=0x{addr:04X}: attempt={attempt} get_ok={got}/{get_err} first8={data[:8].hex(' ')}")
                    if got:
                        try:
                            page = validate_page(data)
                            break
                        except ValueError as exc:
                            log(f"  invalid response: {exc}")
                    if attempt == 1:
                        time.sleep(0.25)
                if page is None:
                    read_error = f"incomplete dump at page {page_index} (addr 0x{addr:04X})"
                    log(f"  {read_error}; stopping")
                    break
                pages.append(page)
            expected_len = limit_pages * PAGE_SIZE
            if read_error is None and len(pages) != limit_pages:
                read_error = f"incomplete dump: got {len(pages)} of {limit_pages} pages"
            if read_error is None:
                blob = b"".join(pages)
                if len(blob) != expected_len:
                    read_error = f"incomplete dump: got {len(blob)} of {expected_len} bytes"
                else:
                    digest = hashlib.sha256(blob).hexdigest()
                    partial = out_path.with_name(out_path.name + f".partial-{os.getpid()}")
                    try:
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        partial.write_bytes(blob)
                        os.replace(partial, out_path)
                    except OSError as exc:
                        read_error = f"failed to write output: {exc!r}"
                        try:
                            partial.unlink()
                        except OSError:
                            pass
                    else:
                        log(f"dump saved: {out_path} len={len(blob)} sha256={digest}")
                        if len(blob) == 32768:
                            if digest == EXPECTED_BASE_SHA256:
                                log("sha256 MATCHES the base firmware expected by this repository's builder/rollback tools")
                            else:
                                log("NOTE: sha256 does NOT match the base firmware expected by this repository's v3 patch/rollback tools (b43aef25...8b8f)")
                        for i, page in enumerate(pages):
                            log(f"  summary page {i:02d} @0x{i*PAGE_SIZE:04X} nonzero={sum(1 for b in page if b)} unique={len(set(page))} head={page[:16].hex(' ')}")
    finally:
        if cmd_h is not None:
            try:
                ctypes.set_last_error(0)
                ok = bool(mk9_led.hid.HidD_SetFeature(cmd_h, bytes([0x05, 0x5A, 0, 0, 0, 0]), 6))
                log(f"REBOOT ok={ok} err={ctypes.get_last_error()} (disconnect expected)")
            except Exception as exc:
                log(f"REBOOT exception: {exc!r}")
        if cmd_h is not None:
            kernel32.CloseHandle(cmd_h)
        if xfer_h is not None:
            kernel32.CloseHandle(xfer_h)

    app_back = wait_for_app(15.0)
    if app_back:
        log("app re-enumerated after reboot")
        time.sleep(0.5)
        try:
            h = mk9_led.open_led(write=False)
            try:
                log("post 0x0A: " + mk9_led.read_led(h).hex(" "))
            finally:
                kernel32.CloseHandle(h)
        except Exception as exc:
            log(f"post 0x0A read failed: {exc!r}")
        if read_error is not None:
            log(f"ERROR: {read_error}; no output written")
            log("=== ISP DUMP end (incomplete) ===")
            return 4
        log("=== ISP DUMP end (app restored) ===")
        return 0
    log("app did not return after reboot; may need replug")
    if read_error is not None:
        log(f"ERROR: {read_error}; no output written")
    log("=== ISP DUMP end (needs replug) ===")
    return 4 if read_error is not None else 3

if __name__ == "__main__":
    raise SystemExit(main())
