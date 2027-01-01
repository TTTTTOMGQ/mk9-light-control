#!/usr/bin/env python3
"""MK9 应用区写入脚本（0x0000–0x6FFF；拒绝写 bootloader 0x7000–0x7FFF）。

默认只做 dry-run 预演：校验输入、打印步骤/地址/字节数/确认提示，**不打开 USB**。
真正执行必须同时满足：显式 --execute + 交互输入确认词 FLASH。
--simulate 是离线演练：用内存里的假 bootloader 走完整写入/回读/重启流程，不打开 USB。

退出码：0 成功/预演完成；2 参数或镜像不合格；3 未确认取消；
        4 设备/协议/预检/写入失败（设备保持最近的安全状态，详见输出）；
        5 回读不一致；6 重启后主固件未重新枚举；7 未找到设备或未能进入 ISP。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cli_common
import flash_engine
import flashlib

DESCRIPTION = "MK9(SH68F903A) 应用区写入：只写 0x0000–0x6FFF，硬性拒绝 bootloader 0x7000–0x7FFF。默认 dry-run（不打开 USB）。"
EPILOG = ("示例（只预演）: python flash_write.py ..\\build\\mk9_app.bin\n"
          "示例（真写）:   python flash_write.py ..\\build\\mk9_app.bin --execute\n"
          "示例（离线演练）: python flash_write.py ..\\build\\mk9_app.bin --simulate\n"
          "真写前请读仓库根 README.md 与 RECOVERY_PLAN.md；本脚本不自动重试、不自动回滚。")


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="flash_write.py",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("image", type=Path, help="28672 字节（0x0000–0x6FFF）应用区镜像；32 KiB 全片镜像会被拒绝")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--execute", action="store_true",
                   help="真正执行：先要求输入确认词 FLASH，之后才打开 USB、进入 ISP、擦除/写入/回读/使能/重启")
    g.add_argument("--simulate", action="store_true",
                   help="离线演练：内存假 bootloader 走完整流程，不打开 USB；同样要求输入 FLASH")
    p.add_argument("--snapshot-dir", type=Path, default=cli_common.DEFAULT_SNAPSHOT_DIR,
                   help=f"写入前应用快照保存目录（默认 {cli_common.DEFAULT_SNAPSHOT_DIR}）")
    p.add_argument("--log", type=Path, default=None,
                   help="日志文件（默认 .tmp/firmware/flash/flash_write_<时间>.log）")
    p.add_argument("--app-timeout", type=float, default=20.0,
                   help="重启后等待主固件 17EF:61B6 重新枚举的秒数（默认 20）")
    p.add_argument("--enter-timeout", type=float, default=12.0,
                   help="发送 05 75 后等待 bootloader 0603:1020/1021 的秒数（默认 12）")
    return p


def main(argv: "list[str] | None" = None, *, input_fn=input) -> int:
    cli_common.configure_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)
    log = cli_common.RunLog(args.log or cli_common.default_log_path("flash_write"))
    transport = None
    try:
        mode = "执行（--execute）" if args.execute else ("离线演练（--simulate）" if args.simulate else "预演 dry-run（不打开 USB）")
        log.log("== MK9 应用区写入 ==")
        log.log(f"时间: {cli_common.stamp()}  模式: {mode}")
        try:
            raw = args.image.read_bytes()
        except OSError as exc:
            log.log(f"[错误] 读取镜像失败: {exc}")
            return 2
        try:
            plan = flashlib.build_write_plan(raw, enter_timeout=args.enter_timeout, app_timeout=args.app_timeout)
        except flashlib.BootloaderRefusedError as exc:
            log.log(f"[拒绝] {exc}")
            return 2
        except flashlib.ImageError as exc:
            log.log(f"[镜像不合格] {exc}")
            return 2
        cli_common.print_write_plan(log, plan, image_path=str(args.image), title="MK9 应用区写入", mode=mode)

        if not (args.execute or args.simulate):
            log.log("")
            log.log("以上为预演（dry-run）：只做了输入校验与计划打印，未打开任何 USB 设备、未发送任何报文。")
            log.log("实际写入：追加 --execute 并输入确认词 FLASH；离线演练：追加 --simulate（同样需 FLASH）。")
            log.log("真写失败时的处理见 RECOVERY_PLAN.md；写入前请再次确认已读仓库根 README.md 的安全说明。")
            log.log(f"日志: {log.path}")
            return 0

        # 确认必须发生在导入 isp_transport / 打开任何设备之前
        if not cli_common.typed_confirm(
            "FLASH",
            f"即将通过 ISP 擦除并重写 17EF:61B6 应用区 0x0000–0x6FFF（{plan.image.size} 字节，"
            f"SHA-256 {plan.image.sha256}）；0x7000–0x7FFF bootloader 不会被写。",
            input_fn=input_fn,
            log=log.log,
        ):
            return 3

        if args.simulate:
            import fake_isp

            fake = fake_isp.FakeIspBootloader.from_backup(dirty=False, in_isp=False, gate=False)
            fake.enter_isp()
            transport = fake
            fresh_from_app = True
            sleep_fn = lambda _s: None  # noqa: E731 - 演练不真实等待
            snapshot_dir = None
            log.log("[演练] 已创建内存假 bootloader（初始 flash = 原始备份，读门控关闭，从应用态切入 ISP）；不打开 USB")
        else:
            import isp_transport

            try:
                transport, fresh_from_app = isp_transport.open_session(
                    log=log.log, enter_timeout=args.enter_timeout
                )
            except flashlib.FlashError as exc:
                log.log(f"[失败] 无法进入/接管 ISP：{exc}")
                return 7
            except Exception as exc:  # noqa: BLE001
                log.log(f"[失败] 打开设备/枚举时发生未预期错误：{exc!r}")
                return 7
            sleep_fn = time.sleep
            snapshot_dir = args.snapshot_dir
            log.log(f"[会话] 设备类型: {'由应用 05 75 切入 ISP（fresh）' if fresh_from_app else '开始前已在 ISP（attach）'}")

        try:
            result = flash_engine.flash_app(
                transport,
                raw,
                log=log.log,
                sleep=sleep_fn,
                snapshot_dir=snapshot_dir,
                fresh_from_app=fresh_from_app,
                stamp=("sim-" if args.simulate else "") + cli_common.stamp(),
            )
        except flashlib.VerifyMismatchError as exc:
            log.log(f"[失败] {exc}")
            log.log("未发送 0x55/0x5A；设备保持在 bootloader 会话（若为真机）。请勿断电，运行 rollback.py --execute 恢复备份。")
            return 5
        except flashlib.FlashError as exc:
            log.log(f"[失败] {exc}")
            log.log("流程已中止：未自动重试、未自动回滚；若擦除已开始，未发送 0x55/0x5A（除非输出另有说明）。处理见 RECOVERY_PLAN.md。")
            return 4
        except KeyboardInterrupt:
            log.log("[中断] 用户中断；未自动重试/回滚。若擦除已开始，请勿断电，运行 rollback.py --execute 恢复。")
            return 4
        except Exception as exc:  # noqa: BLE001
            log.log(f"[失败] 未预期异常：{exc!r}")
            log.log("流程已中止：未自动重试、未自动回滚；处理见 RECOVERY_PLAN.md。")
            return 4

        log.log("")
        log.log("== 写入结果 ==")
        log.log(f"目标镜像 SHA-256: {result.image_sha256}（{result.image_size} 字节）")
        log.log(f"写入前应用 SHA-256: {result.pre_app_sha256}")
        if result.pre_app_path:
            log.log(f"写入前快照文件: {result.pre_app_path}")
        log.log(f"回读应用 SHA-256: {result.readback_sha256}（与目标一致）")
        log.log(f"bootloader MD5: {result.bootloader_md5_before or '(快照跳过，未在预检读取)'} → {result.bootloader_md5_after}（基准 {flashlib.BOOTLOADER_MD5}）")
        log.log(f"写入页数: {result.pages_written}；ENABLE 已发送: {result.enabled}；REBOOT 已发送: {result.reboot_sent}")

        # ---- 重启后的主固件重新枚举 ----
        if args.simulate:
            app_back = transport.wait_for_app(0.0)
        else:
            import isp_transport

            try:
                app_back = isp_transport.wait_for_app(args.app_timeout, log=log.log)
            except Exception as exc:  # noqa: BLE001
                log.log(f"[警告] 等待主固件枚举时出错：{exc!r}")
                app_back = False
        if not app_back:
            log.log(f"[失败] 重启后 {args.app_timeout:g}s 内 17EF:61B6 主固件没有重新枚举。")
            if args.simulate:
                log.log("[演练] 假设备未回到应用态。")
            else:
                import isp_transport

                still_boot = isp_transport.bootloader_present()
                if still_boot:
                    log.log("  只读枚举显示 0603:1020/1021 bootloader 仍在：0x5A 可能未生效/设备仍停在 ISP。")
                    log.log("  不要反复断电；可重新运行 readback_verify.py/rollback.py（会自动接管已在 ISP 的设备）。")
                else:
                    log.log("  bootloader 与主固件都不在枚举中：主固件可能在 USB 初始化前跑飞，软件 ISP 入口不再可用。")
                    log.log("  停止软件尝试，按 RECOVERY_PLAN.md 的“必须停止并求外部编程器”流程处理。")
            return 6

        log.log(f"[成功] 主固件 17EF:61B6 已重新枚举（{'假设备' if args.simulate else '真机'}）。")
        if args.simulate:
            log.log("[演练] 全程未打开 USB；结果为假 bootloader 的内存状态。")
        else:
            log.log("建议：独立运行 readback_verify.py <同一镜像> --execute 再读一次，确认掉电/重启后内容一致；")
            log.log("      首次上机请按 RECOVERY_PLAN.md 逐项确认键盘输入、灯效与 0x05 命令，再决定下一步。")
        log.log(f"日志: {log.path}")
        return 0
    finally:
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        log.close()


if __name__ == "__main__":
    raise SystemExit(main())
