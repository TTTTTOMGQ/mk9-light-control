#!/usr/bin/env python3
"""MK9(SH68F903A) 应用区刷写的离线公共库。

只做常量、镜像校验、协议报文构造、写计划与读回比较；本模块**不**导入
ctypes/hid、不打开任何设备、不 sleep、不发任何 HID 报文。所有触设备的代码
在 isp_transport.py，且只在显式 --execute 路径里惰性导入。

协议依据（2026-12-30 核对 sinowisp master 源码）：
  - platform_spec.rs: sh68f903 -> firmware_size 32768-4096=0x7000,
    bootloader_size 4096, page_size 2048
  - isp_device.rs : REPORT_ID_CMD=0x05, REPORT_ID_XFER=0x06,
    CMD_ENABLE_FIRMWARE=0x55, CMD_INIT_READ=0x52, CMD_INIT_WRITE=0x57,
    CMD_ERASE=0x45, CMD_REBOOT=0x5A, XFER_READ_PAGE=0x72, XFER_WRITE_PAGE=0x77
  - flasher.rs    : write_cycle = erase -> (2s settle) -> init_write(0) -> 每页
    write_page -> init_read(0) + 读回 verify -> enable_firmware -> reboot(2s)
  - testing/src/lib.rs (FakeBootloader): 擦除后 0x0000=02 00 70(跳 0x7000)；
    写页跳过地址 0，地址 1/2 重定向到 0x6FFC/0x6FFD；0x6FFB..0x6FFD 读回为 0；
    读地址 0 恒为 0x02，地址 1/2 读自物理 0x6FFC/0x6FFD；enable(0x55) 把
    0x6FFB 置 0x02
  - 本机 bootloader 反汇编（.tmp/disasm_mk9/bank_7_7000_7FFF.asm）：
    0x7017 读 0x6FFB，==0x02 才 LJMP 0x6FFB（启动应用）；0x73AD 起的 0x55
    处理写 0x02 到 0x6FFB 并置 0x21=1 打开应用区读取；0x7382 起的擦除处理
    擦 0x0000–0x6FFF、写 0x0000=02 00 70、置 0x21=1（不写 0x6FFB）。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

# --------------------------------------------------------------------------
# 平台 / 分区（SH68F903A，32 KiB flash）
# --------------------------------------------------------------------------
APP_START = 0x0000
APP_SIZE = 0x7000              # 28 KiB 应用区：0x0000–0x6FFF
APP_END = APP_START + APP_SIZE  # 0x7000（不含）
BOOTLOADER_START = 0x7000
BOOTLOADER_SIZE = 0x1000       # 4 KiB bootloader：0x7000–0x7FFF
FLASH_SIZE = APP_SIZE + BOOTLOADER_SIZE  # 32 KiB
PAGE_SIZE = 2048               # sinowisp platform_spec DEFAULT_PAGE_SIZE
APP_PAGES = APP_SIZE // PAGE_SIZE        # 14
BOOTLOADER_PAGES = BOOTLOADER_SIZE // PAGE_SIZE  # 2
TOTAL_FLASH_PAGES = APP_PAGES + BOOTLOADER_PAGES  # 16

# --------------------------------------------------------------------------
# USB 设备标识
# --------------------------------------------------------------------------
APP_VID = 0x17EF               # Lenovo MK9 应用态
APP_PID = 0x61B6
APP_COL03_MARKER = "mi_01&col03#"   # report 0x05 的 Feature 集合（进入 ISP 用）
ISP_VID = 0x0603               # SinoWealth ISP bootloader
ISP_PIDS = (0x1020, 0x1021)
ISP_CMD_COL = "col02#"         # 命令 report 0x05，6 字节
ISP_XFER_COL = "col03#"        # 传输 report 0x06，2050 字节
ISP_CMD_REPORT_BYTES = 6
ISP_XFER_REPORT_BYTES = PAGE_SIZE + 2   # 2048 + report id 0x06 + 状态字节
XFER_REPORT_BYTES = ISP_XFER_REPORT_BYTES  # 别名（与 sinowisp 测试代码命名一致）

# --------------------------------------------------------------------------
# 协议常量
# --------------------------------------------------------------------------
REPORT_ID_CMD = 0x05
REPORT_ID_XFER = 0x06
CMD_ENABLE_FIRMWARE = 0x55
CMD_INIT_READ = 0x52
CMD_INIT_WRITE = 0x57
CMD_ERASE = 0x45
CMD_REBOOT = 0x5A
XFER_READ_PAGE = 0x72
XFER_WRITE_PAGE = 0x77
CMD_REPORT_LEN = 6
ENTER_ISP_REPORT = bytes([REPORT_ID_CMD, 0x75, 0x00, 0x00, 0x00, 0x00])
SETTLE_AFTER_ERASE_S = 2.0      # sinowisp flasher.rs SETTLE_DELAY
SETTLE_AFTER_REBOOT_S = 2.0
SETTLE_AFTER_ENABLE_S = 0.05

# --------------------------------------------------------------------------
# 已知基准（来自 backups/mk9_flash_full_32k.bin 与 .meta.json，只读核对）
# --------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKUP_PATH = PROJECT_ROOT / "backups" / "mk9_flash_full_32k.bin"
BACKUP_SHA256 = "b43aef255c01d414844471a3ff529a8c1fd572dc5486ecc347402f4d9bf88b8f"
BACKUP_APP_SHA256 = "6c7c65ecdeb328c108fdeb05d91184e597c3851e694c48f30abe3e6c34ea0f45"
BACKUP_APP_MD5 = "5b7925ab84b7d2ae83d47e32af46c93d"
BOOTLOADER_MD5 = "f7e71254659953fd1d139b815fd9880b"
BOOTLOADER_SHA256 = "11ddffd1660fc3e30928b9d244e0ce3a574313346e1b1efb6d7182d1339842ca"
BOOTLOADER_PROLOGUE = bytes.fromhex("c2 af 75 81 70 e4")
EXPECTED_RESET_VECTOR = bytes([0x02, 0x41, 0xC2])  # 复位向量 LJMP 0x41C2
RESET_TARGET = 0x41C2
# bootloader 重定位区：0x6FFB 由 0x55 写 0x02；0x6FFC–0x6FFD 由页 0 的 byte1–2 写入
RELOCATED_VECTOR_OFFSET = APP_SIZE - 5     # 0x6FFB
RELOCATED_TARGET_OFFSET = APP_SIZE - 4     # 0x6FFC, 0x6FFD
RELOCATED_REGION = slice(RELOCATED_VECTOR_OFFSET, APP_SIZE - 2)  # 0x6FFB..0x6FFE（不含）
IMAGE_RESERVED_BYTES = b"\x00\x00\x00"   # 干净应用区镜像在这 3 字节必须为 0


# --------------------------------------------------------------------------
# 异常
# --------------------------------------------------------------------------
class FlashError(Exception):
    """所有本工具自定义错误的基类。"""


class ImageError(FlashError):
    """输入镜像不合格。"""


class BootloaderRefusedError(ImageError):
    """输入试图包含 bootloader 区，硬性拒绝。"""


class RangeRefusedError(FlashError):
    """写地址越过应用区边界（拒绝触碰 0x7000–0x7FFF）。"""


class ProtocolError(FlashError):
    """设备返回的报文不符合协议。"""


class ReadGatingError(FlashError):
    """读回仍指向 bootloader 区（0x21 读门控未打开），无法校验。"""


class BootloaderMismatchError(FlashError):
    """读到的 bootloader MD5 与基准不符。"""


class BackupError(FlashError):
    """备份文件校验失败。"""


class VerifyMismatchError(FlashError):
    """回读内容与目标镜像不一致。"""

    def __init__(self, message: str, *, total_bytes: int, mismatch_count: int,
                 mismatches: "list[Mismatch] | tuple[Mismatch, ...]" = ()) -> None:
        super().__init__(message)
        self.total_bytes = total_bytes
        self.mismatch_count = mismatch_count
        self.mismatches = tuple(mismatches)


# --------------------------------------------------------------------------
# 哈希 / 镜像校验
# --------------------------------------------------------------------------
def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


@dataclass(frozen=True)
class ImageInfo:
    size: int
    sha256: str
    reset_vector: bytes
    reset_target: int
    page_count: int


def validate_app_image(data: bytes, *, label: str = "镜像") -> ImageInfo:
    """校验 28672 字节应用区镜像（ISP 形态）。任何不符合都拒绝。"""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ImageError(f"{label}: 需要 bytes，收到 {type(data).__name__}")
    data = bytes(data)
    if len(data) == FLASH_SIZE:
        raise BootloaderRefusedError(
            f"{label} 是 {len(data)} 字节（0x{len(data):X}）的全片镜像，包含 0x7000–0x7FFF "
            "bootloader；本工具只接受 28672 字节应用区镜像，硬性拒绝写 bootloader。"
            "请先取 image[:0x7000]（仅应用区）再传入。"
        )
    if len(data) != APP_SIZE:
        raise ImageError(
            f"{label} 大小 {len(data)} 字节（0x{len(data):X}）不符合预期：必须正好 "
            f"{APP_SIZE} 字节（0x0000–0x6FFF）。"
        )
    if data[0:3] != EXPECTED_RESET_VECTOR:
        raise ImageError(
            f"{label} 的复位向量 {data[0:3].hex(' ')} 不是预期的 "
            f"{EXPECTED_RESET_VECTOR.hex(' ')}（LJMP 0x{RESET_TARGET:04X}）；"
            "这不是本机 MK9 的固件形态，拒绝写入。"
        )
    if data[RELOCATED_REGION] != IMAGE_RESERVED_BYTES:
        raise ImageError(
            f"{label} 的 0x6FFB–0x6FFD 为 {data[RELOCATED_REGION].hex(' ')}，不是全 0。"
            "该 3 字节由 bootloader 管理（0x6FFB=0x02 使能标志、0x6FFC–0x6FFD=重启目标），"
            "输入必须是 ISP 形态（这 3 字节为 0）的应用区镜像，否则拒绝写入。"
        )
    return ImageInfo(
        size=len(data),
        sha256=sha256_hex(data),
        reset_vector=data[0:3],
        reset_target=int.from_bytes(data[1:3], "big"),
        page_count=len(data) // PAGE_SIZE,
    )


def prepare_write_buffer(image: bytes) -> bytes:
    """把 ISP 形态镜像转成实际写入 14 页的缓冲。

    sinowisp flasher.rs write_cycle：把 image[1..3]（复位目标）复制到
    image[FW-4..FW-2] = 0x6FFC–0x6FFD；写入后 0x6FFB 保持 0，最后 0x55 才置 0x02。
    这里显式做同样变换并校验不变量。
    """
    info = validate_app_image(image)
    buf = bytearray(image)
    buf[RELOCATED_VECTOR_OFFSET] = 0x00
    buf[RELOCATED_TARGET_OFFSET:RELOCATED_TARGET_OFFSET + 2] = image[1:3]
    if buf[0] != 0x02:
        raise ImageError("内部错误：写入缓冲的 0x0000 不是 0x02")
    if bytes(buf[RELOCATED_VECTOR_OFFSET:RELOCATED_VECTOR_OFFSET + 3]) != bytes([0x00]) + image[1:3]:
        raise ImageError("内部错误：0x6FFB–0x6FFD 重定位字节不对")
    if len(buf) != APP_SIZE or info.page_count != APP_PAGES:
        raise ImageError("内部错误：写入缓冲长度/页数不对")
    return bytes(buf)


# --------------------------------------------------------------------------
# 地址边界 / 报文
# --------------------------------------------------------------------------
def guard_write_range(start: int, length: int) -> None:
    """硬边界：任何写范围必须完全落在 0x0000–0x6FFF 内。"""
    if length <= 0 or start < APP_START or start + length > APP_END:
        end = start + max(length, 0) - 1
        raise RangeRefusedError(
            f"拒绝写范围 0x{start:04X}–0x{end:04X}（{length} 字节）：应用区硬边界为 "
            "0x0000–0x6FFF；0x7000–0x7FFF 是 bootloader，本工具不会写、也拒绝生成这样的地址。"
        )


def guard_read_range(start: int, length: int) -> None:
    if start < 0 or length <= 0 or start + length > FLASH_SIZE or length % PAGE_SIZE:
        raise RangeRefusedError(
            f"拒绝读范围 0x{start:04X}（{length} 字节）：只支持页对齐、落在 0x0000–0x7FFF 内的读取。"
        )


def cmd_report(cmd: int, addr: int = 0) -> bytes:
    """命令 report 0x05：05 cmd lo hi 00 00（6 字节，HidD_SetFeature 含 report ID）。"""
    if not 0 <= cmd <= 0xFF:
        raise ValueError(f"命令字越界: 0x{cmd:X}")
    if not 0 <= addr <= 0xFFFF:
        raise ValueError(f"地址越界: 0x{addr:X}")
    return bytes([REPORT_ID_CMD, cmd, addr & 0xFF, (addr >> 8) & 0xFF, 0x00, 0x00])


def write_page_report(page: bytes) -> bytes:
    """传输 report 0x06 写页：[0x06, 0x77] + 2048 字节页数据 = 2050 字节。"""
    if len(page) != PAGE_SIZE:
        raise ValueError(f"写页数据必须正好 {PAGE_SIZE} 字节，收到 {len(page)}")
    return bytes([REPORT_ID_XFER, XFER_WRITE_PAGE]) + bytes(page)


def parse_read_page(raw: bytes) -> bytes:
    """解析 GET_FEATURE(report 0x06) 的 2050 字节返回：raw[1]=0x72，raw[2:]=2048B 页。"""
    raw = bytes(raw)
    if len(raw) != ISP_XFER_REPORT_BYTES:
        raise ProtocolError(
            f"GET_FEATURE(report 0x06) 返回 {len(raw)} 字节，预期 {ISP_XFER_REPORT_BYTES}"
        )
    if raw[0] != REPORT_ID_XFER:
        raise ProtocolError(f"读回报文首字节 0x{raw[0]:02X} 不是 report 0x06")
    if raw[1] != XFER_READ_PAGE:
        raise ProtocolError(
            f"读回状态字节 0x{raw[1]:02X} 不是 0x{XFER_READ_PAGE:02X}（读失败/读写类型不匹配）"
        )
    return raw[2:]


def looks_like_bootloader_page0(data: bytes) -> bool:
    """读到的内容是否只是 0x7000 的 bootloader 首页（0x21 读门控没打开的特征）。"""
    return len(data) >= len(BOOTLOADER_PROLOGUE) and bytes(data[: len(BOOTLOADER_PROLOGUE)]) == BOOTLOADER_PROLOGUE


def split_pages(data: bytes) -> "list[bytes]":
    if len(data) % PAGE_SIZE:
        raise ValueError(f"数据长度 {len(data)} 不是 {PAGE_SIZE} 的整数倍")
    return [bytes(data[i:i + PAGE_SIZE]) for i in range(0, len(data), PAGE_SIZE)]


def expected_readback(image: bytes) -> bytes:
    """ISP 回读视图 == ISP 形态目标镜像本身（0x0000=02、1–2=0x6FFC–0x6FFD、0x6FFB–0x6FFD 恒 0）。"""
    validate_app_image(image)
    return bytes(image)


# --------------------------------------------------------------------------
# 逐字节比较
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Mismatch:
    offset: int
    expected: int
    actual: int


def find_mismatches(expected: bytes, actual: bytes, *, limit: int = 8) -> "tuple[int, list[Mismatch]]":
    """返回 (总差异字节数, 前 limit 个差异)。长度不同时把多出的部分按缺失计。"""
    n = min(len(expected), len(actual))
    out: list[Mismatch] = []
    count = abs(len(expected) - len(actual))
    for i in range(n):
        if expected[i] != actual[i]:
            count += 1
            if len(out) < limit:
                out.append(Mismatch(i, expected[i], actual[i]))
    return count, out


def check_readback(expected: bytes, actual: bytes) -> None:
    """与目标镜像逐字节比较；不一致抛 VerifyMismatchError（带首个差异与总数）。"""
    count, sample = find_mismatches(expected, actual, limit=8)
    if count == 0 and len(expected) == len(actual):
        return
    detail = "；".join(
        f"@0x{m.offset:04X} 期望 0x{m.expected:02X} 实际 0x{m.actual:02X}" for m in sample
    )
    raise VerifyMismatchError(
        f"回读与目标镜像不一致：{count} 字节不同（期望 {len(expected)} B，实际 {len(actual)} B）；"
        f"前 {len(sample)} 处: {detail}",
        total_bytes=len(expected),
        mismatch_count=count,
        mismatches=sample,
    )


# --------------------------------------------------------------------------
# 备份 / bootloader 校验
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class BackupInfo:
    path: str
    size: int
    sha256: str
    app_size: int
    app_sha256: str
    bootloader_md5: str
    bootloader_sha256: str
    reset_target: int


def verify_backup_bytes(data: bytes, *, label: str = "备份") -> BackupInfo:
    """校验 32 KiB 原始备份：全片 SHA-256、bootloader MD5、应用区形态，全部命中才返回。"""
    data = bytes(data)
    if len(data) != FLASH_SIZE:
        raise BackupError(f"{label}: 大小 {len(data)} 字节，预期 {FLASH_SIZE} 字节（32 KiB 全片）")
    digest = sha256_hex(data)
    if digest != BACKUP_SHA256:
        raise BackupError(
            f"{label}: SHA-256 {digest} 与基准 {BACKUP_SHA256} 不符，拒绝使用该备份"
        )
    app = data[:APP_SIZE]
    boot = data[BOOTLOADER_START:]
    if md5_hex(boot) != BOOTLOADER_MD5:
        raise BackupError(
            f"{label}: bootloader MD5 {md5_hex(boot)} 与基准 {BOOTLOADER_MD5} 不符"
        )
    if not boot.startswith(BOOTLOADER_PROLOGUE):
        raise BackupError(f"{label}: bootloader 开头不是已知的 {BOOTLOADER_PROLOGUE.hex(' ')}")
    try:
        info = validate_app_image(app, label=f"{label} 的应用区")
    except ImageError as exc:
        raise BackupError(str(exc)) from exc
    return BackupInfo(
        path=str(label),
        size=len(data),
        sha256=digest,
        app_size=len(app),
        app_sha256=info.sha256,
        bootloader_md5=md5_hex(boot),
        bootloader_sha256=sha256_hex(boot),
        reset_target=info.reset_target,
    )


def load_backup(path: "str | Path | None" = None) -> "tuple[bytes, BackupInfo]":
    """读取并校验备份文件（默认 backups/mk9_flash_full_32k.bin）。"""
    p = Path(path) if path is not None else BACKUP_PATH
    try:
        data = p.read_bytes()
    except OSError as exc:
        raise BackupError(f"无法读取备份文件 {p}: {exc}") from exc
    return data, verify_backup_bytes(data, label=str(p))


def verify_bootloader(boot: bytes) -> str:
    """校验从设备读到的 4096 字节 bootloader；返回 MD5，不符抛 BootloaderMismatchError。"""
    boot = bytes(boot)
    if len(boot) != BOOTLOADER_SIZE:
        raise BootloaderMismatchError(
            f"bootloader 读数 {len(boot)} 字节，预期 {BOOTLOADER_SIZE} 字节"
        )
    if not boot.startswith(BOOTLOADER_PROLOGUE):
        raise BootloaderMismatchError(
            f"bootloader 开头 {boot[:6].hex(' ')} 不是已知的 {BOOTLOADER_PROLOGUE.hex(' ')}"
        )
    digest = md5_hex(boot)
    if digest != BOOTLOADER_MD5:
        raise BootloaderMismatchError(
            f"bootloader MD5 {digest} 与基准 {BOOTLOADER_MD5} 不符；设备不是预期状态，停止操作"
        )
    return digest


def bootloader_from_backup(data: bytes) -> bytes:
    data = bytes(data)
    if len(data) != FLASH_SIZE:
        raise ValueError("需要 32 KiB 全片备份")
    return data[BOOTLOADER_START:]


# --------------------------------------------------------------------------
# 预演计划（dry-run 展示用，纯数据）
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class WritePlan:
    image: ImageInfo
    write_start: int
    write_end: int          # 不含
    page_size: int
    page_count: int
    page_addresses: "tuple[int, ...]"
    write_buffer: bytes
    steps: "tuple[tuple[str, str], ...]"


def build_write_plan(image: bytes, *, enter_timeout: float = 12.0, app_timeout: float = 20.0) -> WritePlan:
    info = validate_app_image(image)
    buf = prepare_write_buffer(image)
    pages = split_pages(buf)
    addrs = tuple(i * PAGE_SIZE for i in range(len(pages)))
    if addrs[-1] + PAGE_SIZE != APP_END:
        raise RangeRefusedError("内部错误：写计划最后一页没有正好停在 0x7000")
    steps = (
        (
            "进入 ISP（不写 flash）",
            "若 0603:1020/1021 的 bootloader 已在枚举则直接接管；否则打开 17EF:61B6 的 "
            f"{APP_COL03_MARKER}（report 0x05），发送 {ENTER_ISP_REPORT.hex(' ')}"
            "（HidD_SetFeature 返回失败/err 31 属预期的断连），最多等 "
            f"{enter_timeout:g}s 直到 bootloader 的 col02（report 0x05，6 B）与 col03"
            "（report 0x06，2050 B）出现；核对 feature 报告长度不符即中止。",
        ),
        (
            "预检读取（不写 flash）",
            "仅当本次是从应用态切进 ISP（fresh）时：ENABLE_FIRMWARE(0x55) → INIT_READ(0x52,0x0000) "
            "→ 16×GET_FEATURE(report 0x06, 2050 B) 读 0x0000–0x7FFF：应用区存为写入前快照；"
            f"bootloader（0x7000–0x7FFF）MD5 必须为 {BOOTLOADER_MD5}，不符则中止、不擦除。"
            "若开始前设备已在 ISP：不发送 0x55，先尝试直接读；读回仍是 0x7000 bootloader 区"
            "（读门控未开）则跳过写入前快照，bootloader 校验放到擦除之后。",
        ),
        (
            "擦除应用区",
            f"ERASE(0x05 45 00 00 00 00)，等待 {SETTLE_AFTER_ERASE_S:g}s。erase 只擦 0x0000–0x6FFF，"
            "bootloader 不在擦除范围内；成功后设备应用区为空、0x0000=02 00 70（跳 bootloader）。",
        ),
        (
            "写入 0x0000–0x6FFF",
            "INIT_WRITE(0x05 57 00 00 00 00) → 14×SET_FEATURE(report 0x06)：每帧 [0x06, 0x77] + "
            "2048 B 页数据，共 28,672 B，页地址 " + ", ".join(f"0x{a:04X}" for a in addrs) + "。"
            f"写入缓冲 0x6FFC–0x6FFD ← {buf[0x6FFC]:02X} {buf[0x6FFD]:02X}（复位目标，由 bootloader 把"
            "页 0 的 byte1–2 重定向到此）；0x6FFB 留 0（使能标志最后才置位）。"
            "所有写地址经 guard_write_range 断言 ≤0x6FFF，不会生成任何 ≥0x7000 的写地址。",
        ),
        (
            "回读校验（比较通过前不发 0x55）",
            "INIT_READ(0x52,0x0000) → 16×GET_FEATURE 读 0x0000–0x7FFF：应用区 28,672 B 与目标镜像"
            "逐字节比较（0x0000=0x02、0x0001–0x0002 读自 0x6FFC–0x6FFD、0x6FFB–0x6FFD 恒 0），"
            f"并再次校验 bootloader MD5={BOOTLOADER_MD5}。任何不一致/超时/读门控未开 → 立即停止，"
            "不发送 0x55/0x5A，设备留在 bootloader 会话。",
        ),
        (
            "使能并重启",
            "仅在回读一致后：ENABLE_FIRMWARE(0x55)（0x6FFB←0x02）→ REBOOT(0x5A)；等待 "
            f"≤{app_timeout:g}s 看 17EF:61B6 主固件重新枚举。不自动重试、不自动回滚；"
            "重启失败时先用只读枚举判断设备是停在 bootloader 还是完全消失（见 RECOVERY_PLAN.md）。",
        ),
    )
    return WritePlan(
        image=info,
        write_start=APP_START,
        write_end=APP_END,
        page_size=PAGE_SIZE,
        page_count=len(pages),
        page_addresses=addrs,
        write_buffer=buf,
        steps=steps,
    )
