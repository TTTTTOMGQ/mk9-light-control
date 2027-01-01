#!/usr/bin/env python3
"""MK9 应用区回读校验：通过 ISP 读取 0x0000–0x6FFF 并与目标镜像逐字节比较。

默认 dry-run 预演（不打开 USB）。真正读取必须显式 --execute；--simulate 用内存假设备演练。
只读语义：正常不会擦除/写入应用区；唯一可能的 flash 写是 ENABLE_FIRMWARE(0x55) 把 0x6FFB 置
0x02 以打开读门控（健康设备该字节本来就是 0x02）：仅当本次从可启动应用切进 ISP 时才会发；
若设备开始前已在 ISP 且读门控未开，则拒绝发送 0x55（避免使能未知固件）并提示改用 rollback。
校验一致后会发 0x55 + 0x5A 回到应用；不一致时按“是否能确认设备原本可启动”决定是否重启。

退出码：0 回读一致；2 参数/镜像不合格；4 协议/设备/读门控问题；5 回读不一致；6 重启后未回到应用；7 无法进入/接管 ISP。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cli_common
import flash_engine
import flashlib

DESCRIPTION = "MK9 应用区回读校验：读取 0x0000–0x6FFF，与目标 28672 字节镜像逐字节比较。默认 dry-run（不打开 USB）。"
EPILOG = ("示例（只预演）: python readback_verify.py ..\\build\\mk9_app.bin\n"
          "示例（真读）:   python readback_verify.py ..\\build\\mk9_app.bin --execute\n"
          "示例（离线演练）: python readback_verify.py ..\\build\\mk9_app.bin --simulate")


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="readback_verify.py",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("image", type=Path, help="目标镜像：28672 字节（0x0000–0x6FFF）应用区镜像")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--execute", action="store_true", help="真正打开 USB 读取并比较（只读；见模块说明里的 0x55 条件）")
    g.add_argument("--simulate", action="store_true", help="离线演练：用内存假设备（初始 flash=备份，且改坏 1 字节以制造差异）读取并比较；不打开 USB")
    p.add_argument("--output", type=Path, default=None,
                   help="回读应用区 dump 保存路径（默认 .tmp/firmware/flash/readback_<时间>.bin）")
    p.add_argument("--log", type=Path, default=None,
                   help="日志文件（默认 .tmp/firmware/flash/readback_verify_<时间>.log）")
    p.add_argument("--app-timeout", type=float, default=20.0, help="校验一致后等待主固件重新枚举的秒数（默认 20）")
    p.add_argument("--enter-timeout", type=float, default=12.0, help="等待 bootloader 出现的秒数（默认 12）")
    return p


def main(argv: "list[str] | None" = None, *, input_fn=input) -> int:
    cli_common.configure_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)
    log = cli_common.RunLog(args.log or cli_common.default_log_path("readback_verify"))
    transport = None
    try:
        mode = "执行（--execute）" if args.execute else ("离线演练（--simulate）" if args.simulate else "预演 dry-run（不打开 USB）")
        log.log("== MK9 应用区回读校验 ==")
        log.log(f"时间: {cli_common.stamp()}  模式: {mode}")
        try:
            raw = args.image.read_bytes()
        except OSError as exc:
            log.log(f"[错误] 读取镜像失败: {exc}")
            return 2
        try:
            info = flashlib.validate_app_image(raw, label=str(args.image))
        except flashlib.BootloaderRefusedError as exc:
            log.log(f"[拒绝] {exc}")
            return 2
        except flashlib.ImageError as exc:
            log.log(f"[镜像不合格] {exc}")
            return 2

        default_out = cli_common.TMP_DIR / (
            ("readback_sim_" if args.simulate else "readback_") + cli_common.stamp() + ".bin"
        )
        out_path = args.output or default_out

        log.log("=" * 78)
        log.log("MK9 应用区回读校验")
        log.log(f"模式: {mode}")
        log.log(f"目标镜像: {args.image}  大小 {info.size} B  SHA-256 {info.sha256}")
        log.log(f"读取范围: 0x0000–0x6FFF（28,672 B，14 页 × 2048 B）；同时读 0x7000–0x7FFF 校验 bootloader MD5")
        log.log(f"回读 dump 输出: {out_path}")
        log.log("步骤：")
        log.log("  1. 打开/接管 ISP：若 0603:1020/1021 已在枚举则接管；否则向 17EF:61B6 的 mi_01&col03 发 05 75，等待 bootloader")
        log.log("  2. INIT_READ(0x52, 0x0000) → 16×GET_FEATURE(report 0x06, 2050 B)，状态字节必须为 0x72；拆出应用区与 bootloader")
        log.log("  3. 若读到的只是 0x7000 bootloader 页（读门控 0x21 未开）：本次由可启动应用进入 ISP 时发 0x55 打开读门控并重读；")
        log.log("     若开始前设备已在 ISP 则不发 0x55（避免使能未知固件），直接报错并建议 rollback.py")
        log.log("  4. 校验 bootloader MD5 == " + flashlib.BOOTLOADER_MD5)
        log.log("  5. 应用区与目标镜像逐字节比较 28,672 B；dump 存盘")
        log.log("  6. 收尾：一致 → 0x55 + 0x5A 回到应用；不一致且原本可启动 → 0x5A 回到应用；")
        log.log("          不一致且本来已在 ISP → 不发 0x55/0x5A，保留 bootloader 会话")
        log.log("-" * 78)

        if not (args.execute or args.simulate):
            log.log("以上为预演（dry-run）：只做了输入校验与计划打印，未打开任何 USB 设备、未发送任何报文。")
            log.log("真正读取：追加 --execute；离线演练：追加 --simulate。")
            log.log(f"日志: {log.path}")
            return 0

        if args.simulate:
            import fake_isp

            fake = fake_isp.FakeIspBootloader.from_backup(dirty=True, in_isp=False, gate=False)
            fake.enter_isp()
            transport = fake
            fresh_from_app = True
            sleep_fn = lambda _s: None  # noqa: E731
            out_path = args.output or (cli_common.TMP_DIR / ("readback_sim_" + cli_common.stamp() + ".bin"))
            log.log("[演练] 内存假设备：flash=备份但应用区第 0x100 字节被翻转（模拟与原始镜像不一致），从应用态切入 ISP")
        else:
            import isp_transport

            log.log("[会话] 即将打开 USB 读取（只读；不发送擦除/写入应用区的命令）")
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
            log.log(f"[会话] 设备类型: {'由应用 05 75 切入 ISP（fresh）' if fresh_from_app else '开始前已在 ISP（attach）'}")

        try:
            result = flash_engine.read_and_verify(
                transport, raw, log=log.log, sleep=sleep_fn, fresh_from_app=fresh_from_app
            )
        except flashlib.ReadGatingError as exc:
            log.log(f"[失败] {exc}")
            return 4
        except flashlib.FlashError as exc:
            log.log(f"[失败] {exc}")
            return 4
        except KeyboardInterrupt:
            log.log("[中断] 用户中断。若设备在 ISP 中，可重新运行本脚本或 rollback.py。")
            return 4
        except Exception as exc:  # noqa: BLE001
            log.log(f"[失败] 未预期异常：{exc!r}")
            return 4

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(result.readback)
            log.log(f"回读应用区 dump 已保存: {out_path}（{len(result.readback)} B，SHA-256 {result.readback_sha256}）")
        except OSError as exc:
            log.log(f"[警告] dump 保存失败: {exc}")

        log.log("")
        log.log("== 回读结果 ==")
        log.log(f"回读 SHA-256: {result.readback_sha256}")
        log.log(f"目标 SHA-256: {result.target_sha256}")
        log.log(f"bootloader MD5: {result.bootloader_md5}（基准 {flashlib.BOOTLOADER_MD5}）")
        log.log(f"是否发送过 0x55: {result.sent_enable}；是否已发送 0x5A 重启: {result.reboot_sent}；读门控曾未开: {result.gate_was_off}")

        if result.matched:
            log.log(f"[一致] 应用区 {len(result.readback)}/{len(raw)} 字节逐字节相同。")
        else:
            cli_common.print_mismatch_summary(log, result)

        if result.reboot_sent:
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
                log.log(f"[失败] 发送 0x5A 后 {args.app_timeout:g}s 内 17EF:61B6 没有重新枚举。")
                if not args.simulate:
                    import isp_transport

                    if isp_transport.bootloader_present():
                        log.log("  只读枚举仍能看到 0603:1020/1021：设备还在 bootloader；可重跑 rollback.py。")
                    else:
                        log.log("  bootloader 与主固件都不可见：主固件可能未通过 USB 初始化；不要反复上电，见 RECOVERY_PLAN.md。")
                return 6
            log.log(f"[完成] 主固件 17EF:61B6 已重新枚举（{'假设备' if args.simulate else '真机'}）。")
        else:
            log.log("[停留] 未发送 0x5A：设备保持 bootloader 会话；请运行 rollback.py --execute 恢复备份（不要断电）。")

        if args.simulate:
            log.log("[演练] 全程未打开 USB；差异是假设备故意注入的。")
        log.log(f"日志: {log.path}")
        return 0 if result.matched else 5
    finally:
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        log.close()


if __name__ == "__main__":
    raise SystemExit(main())
