#!/usr/bin/env python3
"""三个命令行脚本共用的小工具：运行日志、确认词、默认路径（不触设备）。"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import flashlib

PROJECT_ROOT = flashlib.PROJECT_ROOT
TMP_DIR = PROJECT_ROOT / ".tmp" / "firmware" / "flash"
DEFAULT_SNAPSHOT_DIR = TMP_DIR
DEFAULT_BACKUP_DIR = TMP_DIR


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def default_log_path(name: str) -> Path:
    return TMP_DIR / f"{name}_{stamp()}.log"


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


class RunLog:
    """同时打印到 stdout 并累积写入 .tmp/firmware/flash/ 下的日志文件。"""

    def __init__(self, path: Path | None = None, *, echo: bool = True) -> None:
        self.path = Path(path) if path is not None else None
        self.echo = echo
        self.lines: list[str] = []
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, message: str = "") -> None:
        self.lines.append(message)
        if self.echo:
            print(message, flush=True)

    def close(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(self.lines) + "\n")


def typed_confirm(word: str, prompt: str, *, input_fn=input, log=print) -> bool:
    """需要逐字输入确认词；EOF/非交互/任何其他输入都视为取消。"""
    log("")
    log(f"确认提示：{prompt}")
    try:
        answer = input_fn(f"请输入 {word} 以继续（其他任何输入 / 直接回车 / 无输入 = 取消）: ")
    except (EOFError, KeyboardInterrupt):
        log("未读到确认输入（非交互、EOF 或已中断）→ 已取消；未打开任何 USB 设备、未发送任何报文。")
        return False
    if answer.strip() != word:
        log(f"输入不是 {word} → 已取消；未打开任何 USB 设备、未发送任何报文。")
        return False
    log(f"已确认 {word}。")
    return True


def print_write_plan(runlog: RunLog, plan: flashlib.WritePlan, *, image_path: str, title: str, mode: str) -> None:
    log = runlog.log
    info = plan.image
    log("=" * 78)
    log(title)
    log(f"模式: {mode}")
    log(f"镜像: {image_path}")
    log(f"  大小: {info.size} 字节 (0x0000–0x6FFF)；SHA-256: {info.sha256}")
    log(f"  复位向量: {info.reset_vector.hex(' ')} → LJMP 0x{info.reset_target:04X}")
    log(f"  0x6FFB–0x6FFD: {plan.write_buffer[0x6FFB:0x6FFE].hex(' ')}（ISP 形态，写入前由校验保证为全 0）")
    log(
        f"写入范围: 0x{plan.write_start:04X}–0x{plan.write_end - 1:04X}"
        f"（{plan.write_end - plan.write_start} 字节 = {plan.page_count} 页 × {plan.page_size} B）"
    )
    log("写入页地址: " + ", ".join(f"0x{a:04X}" for a in plan.page_addresses))
    log(
        f"写入缓冲重定位: 0x6FFC–0x6FFD ← {plan.write_buffer[0x6FFC]:02X} {plan.write_buffer[0x6FFD]:02X}"
        "（复位目标）；0x6FFB 写入 0x00，全部校验通过后才由 ENABLE_FIRMWARE(0x55) 置 0x02"
    )
    log("红线: 只对 0x0000–0x6FFF 发写地址；0x7000–0x7FFF bootloader 永不写入、永不擦除（工具内硬断言）")
    log("-" * 78)
    log("步骤：")
    for i, (name, detail) in enumerate(plan.steps, 1):
        log(f"  {i}. {name}")
        log(f"     {detail}")
    log("-" * 78)


def print_mismatch_summary(runlog: RunLog, result) -> None:
    log = runlog.log
    log(
        f"回读不一致：{result.mismatch_count} 字节不同（前 {len(result.mismatches)} 处）："
    )
    for m in result.mismatches:
        log(f"  @0x{m.offset:04X} 期望 0x{m.expected:02X} 实际 0x{m.actual:02X}")
