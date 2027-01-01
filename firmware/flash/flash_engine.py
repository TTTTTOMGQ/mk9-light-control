#!/usr/bin/env python3
"""MK9 应用区刷写引擎：协议时序、回读校验与失败中止语义（不直接触 USB）。

只依赖一个 satisfy IspTransport 协议的对象：
    send_feature_report(data: bytes) -> None      # 对应 Windows HidD_SetFeature（含 report ID）
    get_feature_report(report_id: int, length: int) -> bytes  # 对应 HidD_GetFeature

真实的 Windows 实现在 isp_transport.py；离线测试/演练用 fake_isp.py。
本模块不导入 ctypes/hid，不打开设备。所有时序参照 sinowisp master：
  src/isp_device.rs, src/flasher.rs, testing/src/lib.rs（见 flashlib.py 顶部说明）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol

import flashlib
from flashlib import (
    APP_END,
    APP_PAGES,
    APP_SIZE,
    APP_START,
    BOOTLOADER_SIZE,
    BOOTLOADER_START,
    CMD_ENABLE_FIRMWARE,
    CMD_ERASE,
    CMD_INIT_READ,
    CMD_INIT_WRITE,
    CMD_REBOOT,
    FLASH_SIZE,
    PAGE_SIZE,
    REPORT_ID_CMD,
    REPORT_ID_XFER,
    SETTLE_AFTER_ENABLE_S,
    SETTLE_AFTER_ERASE_S,
    SETTLE_AFTER_REBOOT_S,
    TOTAL_FLASH_PAGES,
    ISP_XFER_REPORT_BYTES as XFER_REPORT_BYTES,
)

Logger = Callable[[str], None]


class IspTransport(Protocol):
    def send_feature_report(self, data: bytes) -> None: ...
    def get_feature_report(self, report_id: int, length: int) -> bytes: ...


@dataclass
class FlashResult:
    image_sha256: str
    image_size: int
    pre_app_sha256: "str | None"
    pre_app_path: "str | None"
    bootloader_md5_before: "str | None"
    bootloader_md5_after: str
    readback_sha256: str
    pages_written: int
    enabled: bool
    reboot_sent: bool
    skipped_write: bool = False


@dataclass
class ReadbackResult:
    readback: bytes
    readback_sha256: str
    target_sha256: str
    matched: bool
    mismatch_count: int
    mismatches: "tuple[flashlib.Mismatch, ...]"
    bootloader_md5: str
    sent_enable: bool
    reboot_sent: bool
    gate_was_off: bool


class IspProtocol:
    """把 sinowisp 的协议原语映射到 transport；负责延时与命令记账。"""

    def __init__(self, transport: IspTransport, *, log: Logger, sleep: Callable[[float], None] = time.sleep):
        self.transport = transport
        self.log = log
        self.sleep = sleep
        self.enable_sent = False
        self.erase_sent = False
        self.reboot_sent = False

    # --- 发送 ---
    def _send(self, data: bytes) -> None:
        if data[0] == REPORT_ID_CMD and len(data) != flashlib.CMD_REPORT_LEN:
            raise flashlib.ProtocolError("内部错误：命令报文长度不是 6")
        self.transport.send_feature_report(data)

    def cmd(self, command: int, addr: int = 0) -> None:
        self._send(flashlib.cmd_report(command, addr))

    def enable_firmware(self) -> None:
        """0x55：写 0x02 到 0x6FFB 并打开应用区读门控（本机 bootloader 0x21=1）。"""
        self.cmd(CMD_ENABLE_FIRMWARE)
        self.enable_sent = True
        self.sleep(SETTLE_AFTER_ENABLE_S)

    def init_read(self, addr: int) -> None:
        self.cmd(CMD_INIT_READ, addr)

    def init_write(self, addr: int) -> None:
        if addr < APP_START or addr >= APP_END:
            raise flashlib.RangeRefusedError(
                f"拒绝 INIT_WRITE 地址 0x{addr:04X}：写指针只允许落在应用区 0x0000–0x6FFF，"
                "0x7000–0x7FFF bootloader 不可写。"
            )
        self.cmd(CMD_INIT_WRITE, addr)

    def erase(self) -> None:
        self.cmd(CMD_ERASE)
        self.erase_sent = True
        self.sleep(SETTLE_AFTER_ERASE_S)

    def reboot(self) -> None:
        """0x5A：设备会立刻断开，HidD_SetFeature 报错（err 31）属预期。"""
        try:
            self.cmd(CMD_REBOOT)
        except Exception as exc:  # noqa: BLE001 - 断开类错误一律记录后继续
            self.log(f"  REBOOT 发送返回错误（设备断开，属预期）: {exc}")
        self.reboot_sent = True
        self.sleep(SETTLE_AFTER_REBOOT_S)

    # --- 读 ---
    def read_flash(self, *, label: str) -> bytes:
        """INIT_READ(0x0000) + 16×GET_FEATURE(report 0x06)，返回 0x0000–0x7FFF 共 32 KiB。"""
        self.log(f"  INIT_READ(0x0000) → {TOTAL_FLASH_PAGES}×GET_FEATURE(report 0x06, {XFER_REPORT_BYTES} B) [{label}]")
        self.init_read(0)
        out = bytearray()
        for i in range(TOTAL_FLASH_PAGES):
            raw = self.transport.get_feature_report(REPORT_ID_XFER, XFER_REPORT_BYTES)
            page = flashlib.parse_read_page(raw)
            out += page
            self.log(
                f"    读页 {i + 1:02d}/{TOTAL_FLASH_PAGES} @0x{i * PAGE_SIZE:04X}–0x{i * PAGE_SIZE + PAGE_SIZE - 1:04X}"
                f" 状态字节=0x{raw[1]:02X} 首4字节={page[:4].hex(' ')}"
            )
        data = bytes(out)
        if len(data) != FLASH_SIZE:
            raise flashlib.ProtocolError("内部错误：读回长度不是 32 KiB")
        return data

    # --- 写 ---
    def write_pages(self, pages: "list[bytes]") -> None:
        """INIT_WRITE(0x0000) 后按顺序发送每页 SET_FEATURE(report 0x06)。"""
        if len(pages) != APP_PAGES:
            raise flashlib.ProtocolError(f"内部错误：写入页数 {len(pages)} 不是 {APP_PAGES}")
        self.init_write(APP_START)
        for i, page in enumerate(pages):
            addr = i * PAGE_SIZE
            flashlib.guard_write_range(addr, PAGE_SIZE)
            self.log(
                f"    写页 {i + 1:02d}/{len(pages)} @0x{addr:04X}–0x{addr + PAGE_SIZE - 1:04X}"
                f"（{PAGE_SIZE} B，report 0x06/0x77）"
            )
            self._send(flashlib.write_page_report(page))


def _split_flash(data: bytes) -> "tuple[bytes, bytes]":
    if len(data) != FLASH_SIZE:
        raise flashlib.ProtocolError("内部错误：32 KiB 读数长度不对")
    return data[:APP_SIZE], data[BOOTLOADER_START:]


def flash_app(
    transport: IspTransport,
    image: bytes,
    *,
    log: Logger = print,
    sleep: Callable[[float], None] = time.sleep,
    snapshot_dir: "Path | str | None" = None,
    fresh_from_app: bool = True,
    skip_if_pre_matches: "bytes | None" = None,
    stamp: "str | None" = None,
) -> FlashResult:
    """执行完整写入流程：预检 → 擦除 → 写 14 页 → 回读校验 → 校验 bootloader → 使能 → 重启。

    安全语义：
      - 任何一步抛异常都立即停止，绝不自动重试、不自动回滚；
      - 回读校验通过前绝不发送 0x55（ENABLE_FIRMWARE）或 0x5A（REBOOT）；
      - 所有写入地址由 guard_write_range 硬断言 < 0x7000；
      - 设备在开始前已处于 ISP（fresh_from_app=False）时，不发送 0x55、不强行改 0x6FFB。
    """
    image = bytes(image)
    info = flashlib.validate_app_image(image)
    log(f"目标镜像: {info.size} 字节，SHA-256 {info.sha256}，复位向量 {info.reset_vector.hex(' ')} → 0x{info.reset_target:04X}")
    stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    proto = IspProtocol(transport, log=log, sleep=sleep)

    pre_app: "bytes | None" = None
    pre_path: "str | None" = None
    bl_before: "bytes | None" = None
    md5_before: "str | None" = None
    snap_dir = Path(snapshot_dir) if snapshot_dir is not None else None

    # ------------------------------------------------------------------
    # 1. 预检：读取当前 flash（不写）
    # ------------------------------------------------------------------
    log("[1/6] 预检：读取当前 flash（尚未擦除，不发送擦除/写入命令）")
    if fresh_from_app:
        log(
            "  本次由应用态 17EF:61B6 进入 ISP：应用可启动 ⇒ 0x6FFB 已是 0x02；此处 0x55 只打开读门控，"
            "不会把未知/半成品固件置为可启动"
        )
        proto.enable_firmware()
        cur = proto.read_flash(label="当前 flash")
        pre_app, bl_before = _split_flash(cur)
        md5_before = flashlib.verify_bootloader(bl_before)
        log(f"  bootloader MD5 {md5_before} 与基准一致（0x7000–0x7FFF）")
    else:
        log("  设备在开始前已处于 ISP（0603:1020/1021）：不发送 0x55；先尝试直接读取应用区")
        cur = proto.read_flash(label="当前 flash（探测）")
        if flashlib.looks_like_bootloader_page0(cur):
            log("  读数仍是 0x7000 的 bootloader 页（读门控 0x21 未开）→ 跳过写入前快照，bootloader 校验放到擦除之后")
        else:
            pre_app, bl_before = _split_flash(cur)
            md5_before = flashlib.verify_bootloader(bl_before)
            log(f"  外设可直接读取：保留写入前快照；bootloader MD5 {md5_before} 与基准一致")

    pre_app_sha: "str | None" = None
    if pre_app is not None:
        pre_app_sha = flashlib.sha256_hex(pre_app)
        log(f"  写入前应用区 SHA-256: {pre_app_sha}")
        if pre_app_sha == flashlib.BACKUP_APP_SHA256:
            log("  （与原始备份的应用区逐字节一致）")
        if snap_dir is not None:
            snap_dir.mkdir(parents=True, exist_ok=True)
            p = snap_dir / f"pre_app_{stamp}.bin"
            p.write_bytes(pre_app)
            pre_path = str(p)
            log(f"  写入前应用快照已保存: {p}（{len(pre_app)} B）")

    # --- 回滚脚本的“已一致则跳过”分支（绝不擦写） ---
    if skip_if_pre_matches is not None and pre_app is not None and pre_app == bytes(skip_if_pre_matches):
        log("当前应用区与目标（备份应用区）逐字节一致 → 跳过擦除/写入/回读校验，只做使能并重启回应用")
        if not proto.enable_sent:
            proto.enable_firmware()
        bl_after: "bytes | None" = bl_before
        if bl_after is None:
            cur2 = proto.read_flash(label="bootloader")
            _, bl_after = _split_flash(cur2)
        md5_after = flashlib.verify_bootloader(bl_after)
        proto.reboot()
        return FlashResult(
            image_sha256=info.sha256,
            image_size=info.size,
            pre_app_sha256=pre_app_sha,
            pre_app_path=pre_path,
            bootloader_md5_before=md5_before,
            bootloader_md5_after=md5_after,
            readback_sha256=pre_app_sha or "",
            pages_written=0,
            enabled=True,
            reboot_sent=True,
            skipped_write=True,
        )

    # ------------------------------------------------------------------
    # 2. 擦除
    # ------------------------------------------------------------------
    log(f"[2/6] ERASE(0x05 45 00 00 00 00)：擦除 0x0000–0x6FFF（bootloader 不在范围内），等待 {SETTLE_AFTER_ERASE_S:g}s")
    proto.erase()
    log("  擦除命令已返回；此后除本脚本外的任何中断/断电都可能留下不完整应用（见 RECOVERY_PLAN.md）")

    # ------------------------------------------------------------------
    # 3. 写入 14 页
    # ------------------------------------------------------------------
    buf = flashlib.prepare_write_buffer(image)
    pages = flashlib.split_pages(buf)
    log(
        "[3/6] INIT_WRITE(0x0000) → 14×SET_FEATURE(report 0x06)：[0x06, 0x77] + 2048 B 页数据，"
        "范围 0x0000–0x6FFF（0x6FFC–0x6FFD ← 复位目标；0x6FFB 留 0 待使能）"
    )
    proto.write_pages(pages)

    # ------------------------------------------------------------------
    # 4. 回读校验（不发送 0x55）
    # ------------------------------------------------------------------
    log("[4/6] 回读校验：INIT_READ(0x0000) → 16×GET_FEATURE；应用区与目标镜像逐字节比较（此步前不发送 0x55）")
    rb_all = proto.read_flash(label="回读")
    rb_app, rb_boot = _split_flash(rb_all)
    if flashlib.looks_like_bootloader_page0(rb_app):
        raise flashlib.ReadGatingError(
            "回读数据仍是 0x7000 的 bootloader 页（读门控未打开），无法校验应用区；"
            "已停止：未发送 0x55/0x5A，设备保持在 bootloader 会话中，可运行 rollback.py 重试恢复。"
        )
    rb_sha = flashlib.sha256_hex(rb_app)
    log(f"  回读应用区 SHA-256: {rb_sha}")
    try:
        flashlib.check_readback(image, rb_app)
    except flashlib.VerifyMismatchError as exc:
        log(f"  [回读不一致] {exc}")
        log("  已停止：未发送 0x55/0x5A；设备留在 bootloader 会话中。请勿断电，直接运行 rollback.py --execute 恢复备份。")
        raise
    log(f"  回读一致：{len(rb_app)}/{len(image)} 字节相同")

    # ------------------------------------------------------------------
    # 5. 再次确认 bootloader 未变
    # ------------------------------------------------------------------
    log("[5/6] 再次校验 bootloader（0x7000–0x7FFF）")
    md5_after = flashlib.verify_bootloader(rb_boot)
    if bl_before is not None and rb_boot != bl_before:
        raise flashlib.BootloaderMismatchError("bootloader 在写入前后内容不同；停止，不使能。")
    log(f"  bootloader MD5 {md5_after} 与基准一致（写入过程未触碰 0x7000–0x7FFF）")

    # ------------------------------------------------------------------
    # 6. 使能 + 重启（仅在校验全部通过后）
    # ------------------------------------------------------------------
    log("[6/6] 校验全部通过：ENABLE_FIRMWARE(0x55)（0x6FFB←0x02）→ REBOOT(0x5A)")
    proto.enable_firmware()
    proto.reboot()

    return FlashResult(
        image_sha256=info.sha256,
        image_size=info.size,
        pre_app_sha256=pre_app_sha,
        pre_app_path=pre_path,
        bootloader_md5_before=md5_before,
        bootloader_md5_after=md5_after,
        readback_sha256=rb_sha,
        pages_written=len(pages),
        enabled=True,
        reboot_sent=True,
        skipped_write=False,
    )


def read_and_verify(
    transport: IspTransport,
    image: bytes,
    *,
    log: Logger = print,
    sleep: Callable[[float], None] = time.sleep,
    fresh_from_app: bool = False,
) -> ReadbackResult:
    """回读校验流程（只读为主）。

    - 先不发 0x55 直接读；读到的若是 0x7000 bootloader 页（读门控 0x21 未开）：
        * 本次由可启动应用进入 ISP（fresh_from_app=True）→ 0x6FFB 本来就是 0x02，
          发送 0x55 只打开读门控，安全；重读。
        * 设备本来已在 ISP（fresh_from_app=False）→ 可能有 0x6FFB=0 的半成品；
          拒绝发送 0x55（不把未知固件置为可启动），报 ReadGatingError，建议 rollback。
    - 比较一致：0x55 + 0x5A 回到应用。
    - 比较不一致：fresh 路径（可启动应用）发 0x5A 回应用；已-在-ISP 路径保留 bootloader 会话，
      不发 0x55/0x5A。
    """
    image = bytes(image)
    info = flashlib.validate_app_image(image)
    proto = IspProtocol(transport, log=log, sleep=sleep)

    log("[1/4] 直接读取 flash（先不发送 0x55）")
    cur = proto.read_flash(label="读取")
    gate_off = flashlib.looks_like_bootloader_page0(cur)
    sent_enable = False
    if gate_off:
        if not fresh_from_app:
            raise flashlib.ReadGatingError(
                "设备在开始前已在 ISP，且直接读取到的是 0x7000 bootloader 页（读门控 0x21 未开、"
                "0x6FFB 可能为 0）。为避免发送 0x55 把未知/半成品应用置为可启动，本次不做任何修改。"
                "请直接运行 rollback.py --execute 恢复备份。"
            )
        log("  读到 bootloader 页 → 发送 ENABLE_FIRMWARE(0x55) 打开读门控（可启动应用 ⇒ 0x6FFB 已是 0x02，幂等）")
        proto.enable_firmware()
        sent_enable = True
        cur = proto.read_flash(label="读取（0x55 之后）")
        if flashlib.looks_like_bootloader_page0(cur):
            raise flashlib.ProtocolError("发送 0x55 后仍只读到 bootloader 页，无法读取应用区")
    else:
        log("  应用区可直接读取（读门控已开），未发送 0x55")

    app, boot = _split_flash(cur)
    md5 = flashlib.verify_bootloader(boot)
    log(f"  bootloader MD5 {md5} 与基准一致")

    app_sha = flashlib.sha256_hex(app)
    count, sample = flashlib.find_mismatches(image, app, limit=8)
    matched = count == 0 and len(app) == len(image)
    log(f"[2/4] 回读应用区 SHA-256: {app_sha}")
    log(f"      目标镜像     SHA-256: {info.sha256}")
    if matched:
        log(f"      逐字节比较: 一致（{len(image)}/{len(image)} 字节）")
    else:
        log(f"      逐字节比较: 不一致（{count} 字节不同，前 {len(sample)} 处）：")
        for m in sample:
            log(f"        @0x{m.offset:04X} 期望 0x{m.expected:02X} 实际 0x{m.actual:02X}")

    reboot_sent = False
    log("[3/4] 收尾")
    if matched:
        log("  回读一致 → ENABLE_FIRMWARE(0x55) 确保 0x6FFB=0x02，再 REBOOT(0x5A) 返回应用")
        if not proto.enable_sent:
            proto.enable_firmware()
        sent_enable = True
        proto.reboot()
        reboot_sent = True
    elif fresh_from_app:
        log("  回读不一致，但设备原本由可启动应用进入 ISP，本次没有擦写 → 发 REBOOT(0x5A) 返回应用")
        if not proto.enable_sent:
            proto.enable_firmware()
        sent_enable = True
        proto.reboot()
        reboot_sent = True
    else:
        log("  回读不一致且设备本来已在 ISP → 不发送 0x55/0x5A，保持 bootloader 会话；请运行 rollback.py --execute")

    return ReadbackResult(
        readback=app,
        readback_sha256=app_sha,
        target_sha256=info.sha256,
        matched=matched,
        mismatch_count=count,
        mismatches=tuple(sample),
        bootloader_md5=md5,
        sent_enable=sent_enable,
        reboot_sent=reboot_sent,
        gate_was_off=gate_off,
    )
