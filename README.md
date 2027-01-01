# mk9-light-control

English | [简体中文](README.zh-CN.md)

This project makes the F1–F12 lights of an MK9 keyboard follow the session states in DeepSeek Harness (DSH). DSH is a desktop app that can run several coding sessions at once; each session has a state shown in the list on the left. The project summarizes those states and shows them on the keyboard, so you can tell at a glance whether a session needs you without switching back to the DSH window. It consists of three parts: a firmware patch (v3) that draws the lights, a DSH plugin that collects the session state and sends it over USB, and tools to build, check, flash and recover the firmware. Normal use on Windows needs DSH 0.4.1-alpha.1; building or changing the firmware uses Python 3.12.

## How it works

The plugin installed in DSH reads the states in the left-hand session list, picks the most important one, turns it into a status code from 0 to 6, and hands it to `mk9_hid.exe` in the plugin folder, which sends it over USB to the keyboard. The firmware patch (v3) installed on the keyboard receives the status code and draws the matching F1–F12 lights. The plugin does not send individual animation frames and does not flash the firmware.

The original MK9 firmware has no support for this kind of status light, so v3 has to be installed first; after that, the plugin only needs to send status codes.

## Tools and tech stack

**Using the plugin**
- Windows 10/11 and DSH 0.4.1-alpha.1.
- The plugin folder includes `mk9_hid.exe`, a small helper compiled from Rust. It sends the status to the keyboard over the standard Windows USB HID interface (the USB interface used by keyboards and similar devices). Nothing else is needed at runtime: no Python, Node, .NET or Rust.

**Building and flashing firmware**
- Python 3.12 (standard library only). `patch_firmware.py` builds the v3 image from your own 32 KiB backup; `gen_tables.py` generates the lighting-level tables; `asm8051.py` is the project's small 8051 assembler that turns the patch code into machine code the SH68F903A controller can run. No external 8051 toolchains such as SDCC or as31 are needed.
- The `firmware/flash/` scripts use the Windows USB HID interface to put the keyboard into its built-in programming/recovery mode (ISP), write the firmware area, read it back to check, and roll back if needed. `fake_isp.py` simulates the bootloader (the keyboard's protected startup code) so the same flow can be rehearsed without hardware.
- `tools/` contains `isp_dump.py` for reading the 32 KiB backup, plus scripts for querying HID reports and testing lighting. Some of those scripts change keyboard settings or enter ISP, so read a script before running it.

**Verification, development and preview**
- `verify_firmware.py` turns the generated firmware back into 8051 instructions to check it, and runs them in a simulator on the PC. `firmware/sim/` is a separate offline test suite that uses an 8051 interpreter and reference model to check status commands, transitions and animation timing.
- Node.js v24.22.3 (built-in modules only) runs the plugin tests and regenerates the plugin UI script loaded in DSH. Rust 1.101.0 is only needed to rebuild `mk9_hid.exe`; normal use does not need it.
- The lighting preview is one HTML file; open it in a browser.

## Hardware and flashing

- Supported keyboard: MK9 (USB device ID `17EF:61B6`), SH68F903A controller, 32 KiB flash (the memory that holds the firmware). Building or rolling back requires your own factory backup with SHA-256 (a file fingerprint) `b43aef255c01d414844471a3ff529a8c1fd572dc5486ecc347402f4d9bf88b8f`.
- This repository does not include the factory firmware or a backup. Real flashing rewrites the keyboard's firmware area (the application area above the bootloader): run `firmware/flash/flash_write.py --execute` and type `FLASH` to confirm; preview the plan first with `--simulate` or the default dry run. Only the 28,672-byte `*_app.bin` is accepted, not a 32 KiB full dump. A bad write can leave the keyboard unable to start.
- If the patched firmware fails before USB starts, the keyboard's built-in recovery mode (ISP) may not be reachable; an external programmer (a hardware tool that reads and writes flash directly) may be needed. Read [firmware/flash/RECOVERY_PLAN.md](firmware/flash/RECOVERY_PLAN.md) before flashing.

## Quick start

**Preview the lights:** open [`mockups/mk9-f-row-status-demo.html`](mockups/mk9-f-row-status-demo.html) in a browser; no hardware is touched.

**Use the DSH plugin (keyboard already on v3):** in DSH, use **Plugins → Add plugin** to add [`dsh-plugin/`](dsh-plugin/), and enable it. If the plugin UI does not appear after installation, restart DSH. If the keyboard still has original firmware, do the build and flash steps first.

**Build and check v3:** these commands read the backup, build the firmware and check it. Run them from the repository root with Python 3.12:

```powershell
python tools/isp_dump.py --yes
(Get-FileHash backups\mk9_flash_full_32k.bin -Algorithm SHA256).Hash.ToLower()
python firmware/builder/patch_firmware.py
python firmware/builder/verify_firmware.py
python -B firmware/sim/run_v3.py --no-write
```

`isp_dump.py` reads your 32 KiB backup through ISP without erasing or writing flash. Compare the printed hash with the expected value under [Hardware and flashing](#hardware-and-flashing); `patch_firmware.py` refuses to continue on a mismatch.

**Flash a real keyboard:** read [Hardware and flashing](#hardware-and-flashing) and the [recovery plan](firmware/flash/RECOVERY_PLAN.md) before running anything with `--execute`.

## DSH status-light plugin

The plugin combines the states of the sessions shown in the left-hand list into one status code from 0 to 6. When several sessions need attention, the highest-priority state wins: waiting for answer (4) > waiting for approval (2) > plan review (3) > error (6) > unread (5) > running (1) > idle (0). Only sessions shown in the left-hand list are counted; the table below maps each status code to its light pattern.

The status lights work only in the keyboard's Game Mode 12 lighting mode. Before sending a status, the helper checks the current lighting mode; if it is not Game Mode 12, it switches to 12, reads it back to confirm, and only then sends the status. That change is saved in the keyboard and can replace the lighting mode you selected. If there is no state to send, the lighting mode is not changed.

The plugin writes run logs to `%LOCALAPPDATA%\mk9-status-light\plugin.log`; when a log file grows to 2 MiB it is replaced with a new file, keeping up to five files. Logs contain session IDs and state values, not titles, chat content or credentials; remove sensitive details before sharing. Disabling or unloading the plugin returns the keyboard to state 0 (idle) by default; if DSH crashes, that reset is not sent.

## Status-light behavior

| State | DSH meaning | F1–F12 light pattern |
| ---: | --- | --- |
| 0 | idle | All off (power-on default) |
| 1 | running | F1–F4 fill, then a four-key window travels across F1–F12 |
| 2 | waiting for approval | F5–F8 breathe at the base rate |
| 3 | plan review | F5–F8 breathe at a lower peak |
| 4 | waiting for answer | F5–F8 breathe at twice the base rate |
| 5 | unread | F5–F8 fade in for about 1 s, then hold |
| 6 | error | F5/F7 and F6/F8 alternate every 220 ms |

In Game Mode 12, moving to a non-running state plays one second of full brightness and then a one-second fade to dark, in real time; entering running starts immediately. Rewriting the same state does nothing. The status code is kept only in keyboard RAM (working memory); normal status updates do not write the keyboard's flash memory. The only time the plugin writes flash is when it saves the Game Mode 12 setting.

## Verification and limitations

Offline checks pass: `verify_firmware.py` 16/16 checks, `run_v3.py` 707 checks, flash tests 37, Node plugin tests 21, and Rust helper tests 14. Tests use simulated devices and do not touch a real keyboard.

Current v3 fixes slow status updates: a status used to take about 5 seconds, and now takes about 27 ms (about 6 ms in the plugin log). The fixed firmware was flashed and read back; the bootloader was unchanged.

Hardware testing used one MK9, one Windows machine and DSH 0.4.1-alpha.1. Long-running animations, reconnect cycles, other firmware or DSH versions, and brightness/dimming appearance remain unverified. The bundled `mk9_hid.exe` is not digitally signed; verify its SHA-256 or rebuild it with `dsh-plugin/build-helper-rust.ps1`.

## License

Original code and docs are MIT-licensed; see [LICENSE](LICENSE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [`licenses/`](licenses/).
