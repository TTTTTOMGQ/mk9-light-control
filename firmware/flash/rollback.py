#!/usr/bin/env python3
"""MK9 回滚脚本：用 backups/mk9_flash_full_32k.bin 恢复应用区 0x0000–0x6FFF。

防呆门槛（全部通过才允许 --execute）：
  1. 备份文件 32,768 字节，全片 SHA-256 == b43aef25…8b8f（写死）；
  2. 备份内 bootloader MD5 == f7e71254…880b，且开头为已知 prologue；
  3. 备份应用区通过 validate_app_image（28672 B、复位向量 02 41 C2、0x6FFB–0x6FFD 全 0）；
  4. 默认 dry-run，不打开 USB；--execute 需交互输入确认词 ROLLBACK；
  5. 进入 ISP 后先读当前应用区并保存快照/打印“恢复前 SHA-256”；若与备份逐字节一致则跳过擦写，
     只做使能并重启；否则 擦除 → 写 14 页 → 回读逐字节校验 → 校验 bootloader → 0x55 → 0x5A；
  6. 任何失败立即停止，不自动重试、不自动回滚、失败时不发 0x55/0x5A（除非输出另有说明）。
退出码同 flash_write.py：0 成功/预演完成；2 备份或镜像不合格；3 未确认取消；
  4 设备/协议/预检/写入失败；5 回读不一致；6 重启后主固件未重新枚举；7 未找到设备或未能进入 ISP。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cli_common
import flash_engine
import flashlib

DESCRIPTION = "MK9 回滚：从 32 KiB 原始备份校验并恢复应用区 0x0000–0x6FFF（不写 bootloader）。默认 dry-run（不打开 USB）。"
EPILOG = ("示例（只预演）: python rollback.py\n"
          "示例（真写）:   python rollback.py --execute\n"
          "示例（离线演练）: python rollback.py --simulate\n"
          "默认备份: backups/mk9_flash_full_32k.bin；真写前请读仓库根 README.md 与 RECOVERY_PLAN.md。")


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rollback.py",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    g = p.add_mutually_exclusive_group()
    g.add_argument("--execute", action="store_true",
                   help="真正执行：先要求输入确认词 ROLLBACK，之后才打开 USB 并恢复应用区")
    g.add_argument("--simulate", action="store_true",
                   help="离线演练：内存假 bootloader（初始应用区被改坏 1 字节）走完整恢复流程，不打开 USB；同样要求输入 ROLLBACK")
    p.add_argument("--backup", type=Path, default=flashlib.BACKUP_PATH,
                   help=f"32 KiB 原始全片备份（默认 {flashlib.BACKUP_PATH}）；内容必须命中写死的 SHA-256")
    p.add_argument("--snapshot-dir", type=Path, default=cli_common.DEFAULT_SNAPSHOT_DIR,
                   help=f"恢复前应用快照保存目录（默认 {cli_common.DEFAULT_SNAPSHOT_DIR}）")
    p.add_argument("--log", type=Path, default=None,
                   help="日志文件（默认 .tmp/firmware/flash/rollback_<时间>.log）")
    p.add_argument("--app-timeout", type=float, default=20.0,
                   help="重启后等待主固件 17EF:61B6 重新枚举的秒数（默认 20）")
    p.add_argument("--enter-timeout", type=float, default=12.0,
                   help="等待 bootloader 0603:1020/1021 的秒数（默认 12）")
    return p


def main(argv: "list[str] | None" = None, *, input_fn=input) -> int:
    cli_common.configure_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)
    log = cli_common.RunLog(args.log or cli_common.default_log_path("rollback"))
    transport = None
    try:
        mode = "执行（--execute）" if args.execute else ("离线演练（--simulate）" if args.simulate else "预演 dry-run（不打开 USB）")
        log.log("== MK9 回滚到原始备份（应用区 0x0000–0x6FFF）==")
        log.log(f"时间: {cli_common.stamp()}  模式: {mode}")

        # ---- 备份校验（纯离线，无论是否 --execute 都先做） ----
        try:
            backup_data, backup = flashlib.load_backup(args.backup)
        except flashlib.BackupError as exc:
            log.log(f"[备份不合格] {exc}")
            log.log("防呆生效：备份校验失败，拒绝继续。")
            return 2
        app_image = backup_data[:flashlib.APP_SIZE]
        try:
            app_plan = flashlib.build_write_plan(app_image, enter_timeout=args.enter_timeout, app_timeout=args.app_timeout)
        except flashlib.ImageError as exc:
            log.log(f"[备份应用区不合格] {exc}")
            return 2

        log.log("备份校验：")
        log.log(f"  文件: {backup.path}")
        log.log(f"  全片大小: {backup.size} 字节；SHA-256: {backup.sha256} == 基准 {flashlib.BACKUP_SHA256} ✓")
        log.log(f"  bootloader MD5: {backup.bootloader_md5} == 基准 {flashlib.BOOTLOADER_MD5} ✓（0x7000–0x7FFF，仅校验，不写）")
        log.log(f"  应用区大小: {backup.app_size} 字节；SHA-256: {backup.app_sha256}")
        log.log(f"  应用区复位向量: {app_image[0:3].hex(' ')} → LJMP 0x{backup.reset_target:04X}；0x6FFB–0x6FFD 全 0 ✓")
        log.log("恢复范围: 0x0000–0x6FFF（28,672 字节 = 14 页 × 2048 B）；0x7000–0x7FFF bootloader 不写")
        log.log("恢复前/后 SHA-256 说明：--execute 时“恢复前 SHA-256”= 进入 ISP 后实际读到的当前应用区（并保存快照）；")
        log.log("  “恢复后 SHA-256”= 写入后回读并逐字节校验通过的应用区哈希，应与上面备份应用区 SHA-256 完全相同。")
        log.log("防呆：若当前应用区已与备份逐字节一致，则跳过擦除/写入，只做 ENABLE+REBOOT 回到应用。")
        log.log("-" * 78)
        log.log("步骤：")
        for i, (name, detail) in enumerate(app_plan.steps, 1):
            log.log(f"  {i}. {name}")
            log.log(f"     {detail}")
        log.log("-" * 78)

        if not (args.execute or args.simulate):
            log.log("以上为预演（dry-run）：只校验了备份/镜像并打印计划，未打开任何 USB 设备、未发送任何报文。")
            log.log("真正恢复：追加 --execute 并输入确认词 ROLLBACK；离线演练：追加 --simulate。")
            log.log(f"日志: {log.path}")
            return 0

        # 确认必须发生在导入 isp_transport / 打开任何设备之前
        if not cli_common.typed_confirm(
            "ROLLBACK",
            f"即将通过 ISP 把备份 {backup.path} 的应用区（SHA-256 {backup.app_sha256}）写回 17EF:61B6 的 0x0000–0x6FFF，"
            "覆盖当前应用区；bootloader 0x7000–0x7FFF 不会被写。",
            input_fn=input_fn,
            log=log.log,
        ):
            return 3

        if args.simulate:
            import fake_isp

            fake = fake_isp.FakeIspBootloader.from_backup(dirty=True, in_isp=False, gate=False)
            fake.enter_isp()
            transport = fake
            fresh_from_app = True
            sleep_fn = lambda _s: None  # noqa: E731
            snapshot_dir = None
            log.log("[演练] 内存假设备：flash=备份但应用区第 0x100 字节被翻转（模拟需要回滚的已改动固件），从应用态切入 ISP；不打开 USB")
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
                app_image,
                log=log.log,
                sleep=sleep_fn,
                snapshot_dir=snapshot_dir,
                fresh_from_app=fresh_from_app,
                skip_if_pre_matches=app_image,
                stamp=("sim-" if args.simulate else "") + cli_common.stamp(),
            )
        except flashlib.VerifyMismatchError as exc:
            log.log(f"[失败] {exc}")
            log.log("未发送 0x55/0x5A；设备保持在 bootloader 会话（若为真机）。请勿断电，修复问题后重新运行 rollback.py --execute。")
            return 5
        except flashlib.FlashError as exc:
            log.log(f"[失败] {exc}")
            log.log("流程已中止：未自动重试、未自动回滚；若擦除已开始，未发送 0x55/0x5A（除非输出另有说明）。处理见 RECOVERY_PLAN.md。")
            return 4
        except KeyboardInterrupt:
            log.log("[中断] 用户中断。若擦除已开始，请勿断电；重新运行 rollback.py --execute（会自动接管已在 ISP 的设备）。")
            return 4
        except Exception as exc:  # noqa: BLE001
            log.log(f"[失败] 未预期异常：{exc!r}")
            log.log("流程已中止：未自动重试、未自动回滚；处理见 RECOVERY_PLAN.md。")
            return 4

        log.log("")
        log.log("== 回滚结果 ==")
        log.log(f"恢复前应用区 SHA-256: {result.pre_app_sha256 or '(未能/未在预检读取；见上方日志)'}")
        if result.pre_app_path:
            log.log(f"恢复前应用快照: {result.pre_app_path}")
        log.log(f"恢复后应用区 SHA-256: {result.readback_sha256}")
        log.log(f"备份应用区   SHA-256: {backup.app_sha256}")
        if result.skipped_write:
            log.log("本次判定当前应用区与备份逐字节一致 → 未擦除、未重写（只使能并重启）。")
        else:
            log.log(f"已写入页数: {result.pages_written}；回读逐字节校验通过；bootloader MD5 {result.bootloader_md5_after}")
        log.log(f"ENABLE 已发送: {result.enabled}；REBOOT 已发送: {result.reboot_sent}")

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

                if isp_transport.bootloader_present():
                    log.log("  只读枚举显示 0603:1020/1021 bootloader 仍在：可重新运行 rollback.py（自动接管已在 ISP 的设备）。")
                else:
                    log.log("  bootloader 与主固件都不在枚举中：主固件可能在 USB 初始化前跑飞；")
                    log.log("  停止软件尝试，按 RECOVERY_PLAN.md 的“必须停止并求外部编程器”流程处理。")
            return 6

        log.log(f"[成功] 主固件 17EF:61B6 已重新枚举（{'假设备' if args.simulate else '真机'}）。")
        if result.pre_app_sha256 and result.pre_app_sha256 != backup.app_sha256:
            log.log("恢复前后哈希不同，符合“覆盖回原始备份”的预期。")
        elif result.skipped_write:
            log.log("恢复前后哈希相同：当前应用区原本就与备份一致。")
        if args.simulate:
            log.log("[演练] 全程未打开 USB；结果为假 bootloader 的内存状态。")
        else:
            log.log("建议：运行 readback_verify.py <备份应用区镜像> --execute 独立复读一次，并确认键盘输入/灯效正常。")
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
