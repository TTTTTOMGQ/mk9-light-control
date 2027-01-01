#!/usr/bin/env python3
"""离线假 bootloader / 假 HID 传输层：给单元测试和 --simulate 演练用。

绝不导入 ctypes、hid.dll 或打开任何设备，也绝不联网。行为模型来自：
  * sinowisp testing/src/lib.rs 的 FakeBootloader（命令字、擦除、页写入重定向、
    读回屏蔽规则、0x55 写 0x6FFB=0x02）；
  * 本机 bootloader 反汇编（.tmp/disasm_mk9/bank_7_7000_7FFF.asm）补充：
    - 0x21 读门控：刚进 ISP 时为 0，读请求一律落在 0x7000 bootloader 页；
      ENABLE_FIRMWARE(0x55) 与 ERASE(0x45) 后置 1（所以 sinowisp write_cycle
      在 erase 之后、0x55 之前的回读能读到应用区）；
    - 擦除把 0x0000–0x6FFF 清 0，再写 0x0000=02 00 70（LJMP 0x7000），不写 0x6FFB；
    - 复位时只有 0x6FFB==0x02 才 LJMP 0x6FFB → LJMP (0x6FFC:0x6FFD)。
"""
from __future__ import annotations

import flashlib


class FakeViolation(AssertionError):
    """假设备收到的报文不符合协议（测试应失败）。"""


class FakeIspBootloader:
    """实现 flash_engine.IspTransport 的假 bootloader，同时记录全部命令/页操作。"""

    def __init__(self, flash: bytes, *, in_isp: bool = True, gate: bool = False,
                 gate_on_erase: bool = True) -> None:
        if len(flash) != flashlib.FLASH_SIZE:
            raise ValueError(f"假设备需要 {flashlib.FLASH_SIZE} 字节 flash")
        self.flash = bytearray(flash)
        self.in_isp = in_isp
        self.gate = gate                     # 0x21 读门控
        self.gate_on_erase = gate_on_erase   # 只有 True 才模拟“擦除会打开读门控”（本机反汇编结论）
        self.read_ptr = 0
        self.write_ptr = 0
        self.commands: "list[bytes]" = []    # 所有 report 0x05 报文
        self.xfer_sends: "list[bytes]" = []  # 所有 report 0x06 SET_FEATURE 报文（每页）
        self.xfer_gets = 0
        self.reboot_count = 0
        self.app_running = not in_isp
        # 故障注入
        self.fail_write_page_index: "int | None" = None   # 第 N 页写报错（0-based）
        self.fail_read_page_index: "int | None" = None    # 第 N 页读报错
        self.corrupt_readback_at: "tuple[int, int] | None" = None  # (page 索引, 页内偏移) 读回时翻 0xFF
        self.fail_erase: "Exception | None" = None
        self._write_page_count = 0
        self._read_page_count = 0

    # ------------------------------------------------------------------
    @classmethod
    def from_backup(cls, *, dirty: bool = False, in_isp: bool = False, gate: bool = False,
                    gate_on_erase: bool = True) -> "FakeIspBootloader":
        """用原始 32 KiB 备份初始化（dirty=True 时改坏应用区一个字节，模拟“被改过”的设备）。

        备份文件是 ISP 读回视图（0x0000=02 41 C2；0x6FFB–0x6FFD 读回为 0），这里转成物理布局：
        0x0000–0x0002 = 02 00 70（bootloader 擦除后写入的跳 ISP 向量），
        0x6FFB–0x6FFD = 02 41 C2（0x55 使能标志 + 重启目标）。
        """
        data, _info = flashlib.load_backup()
        arr = bytearray(data)
        arr[0:3] = bytes([0x02, 0x00, 0x70])
        arr[0x6FFB:0x6FFE] = bytes([0x02, data[1], data[2]])
        if dirty:
            arr[0x0100] ^= 0xFF
        return cls(bytes(arr), in_isp=in_isp, gate=gate, gate_on_erase=gate_on_erase)

    # -- 应用态 / ISP 切换（模拟 isp_transport.enter_isp_from_app） ------------------
    def enter_isp(self) -> None:
        if self.in_isp:
            return
        # 只有可启动的应用才能响应 05 75
        if self.flash[0x6FFB] != 0x02:
            raise flashlib.ProtocolError("假设备：应用未运行，无法切进 ISP")
        self.in_isp = True
        self.app_running = False
        self.gate = False
        self.read_ptr = 0
        self.write_ptr = 0

    def close(self) -> None:  # 与真实 transport 的接口对齐
        pass

    def wait_for_app(self, timeout: float = 0.0) -> bool:
        return self.app_running

    # -- 协议 ------------------------------------------------------------------
    def _require_isp(self) -> None:
        if not self.in_isp:
            raise flashlib.ProtocolError("假设备不在 ISP 模式")

    def power_cycle(self) -> None:
        """模拟拔插/断电重启：bootloader 看 0x6FFB==0x02 且目标落在应用区才跳应用，否则留在 ISP。"""
        target = int.from_bytes(self.flash[0x6FFC:0x6FFE], "big")
        bootable = self.flash[0x6FFB] == 0x02 and flashlib.APP_START <= target < flashlib.APP_END
        self.in_isp = not bootable
        self.app_running = bootable
        self.gate = False
        self.read_ptr = 0
        self.write_ptr = 0

    def _erase(self) -> None:
        # 本机 bootloader 0x7382：擦 0x0000–0x6FFF，写 0x0000=02 00 70，置 0x21=1；不写 0x6FFB
        self.flash[: flashlib.APP_SIZE] = bytes(flashlib.APP_SIZE)
        self.flash[0:3] = bytes([0x02, 0x00, 0x70])
        if self.gate_on_erase:
            self.gate = True
        self.read_ptr = 0
        self.write_ptr = 0

    def _enable_firmware(self) -> None:
        self.flash[0x6FFB] = 0x02
        self.gate = True

    def _reboot(self) -> None:
        self.reboot_count += 1
        self.power_cycle()

    def _physical(self, addr: int) -> int:
        if addr in (1, 2):
            return flashlib.RELOCATED_TARGET_OFFSET + (addr - 1)
        return addr

    def _program(self, addr: int, byte: int) -> None:
        if addr == 0 or addr >= flashlib.APP_SIZE:
            return  # 跳过地址 0；绝不碰 bootloader
        self.flash[self._physical(addr)] = byte

    def _read_byte(self, addr: int) -> int:
        if not self.gate:
            # 0x21=0：bootloader 把读地址强制在 0x7000，每次 GET_FEATURE 都返回 bootloader 页 0
            return self.flash[addr]
        if addr == 0:
            return 0x02
        if flashlib.RELOCATED_VECTOR_OFFSET <= addr <= flashlib.APP_SIZE - 3:
            return 0x00  # 0x6FFB–0x6FFD 读回恒 0
        return self.flash[self._physical(addr)]

    def send_feature_report(self, data: bytes) -> None:
        self._require_isp()
        data = bytes(data)
        if len(data) < 2:
            raise FakeViolation(f"报文过短: {data.hex()}")
        if data[0] == flashlib.REPORT_ID_CMD:
            if len(data) != flashlib.CMD_REPORT_LEN:
                raise FakeViolation(f"命令报文长度 {len(data)} != 6")
            self.commands.append(data)
            cmd = data[1]
            addr = data[2] | (data[3] << 8)
            if cmd == flashlib.CMD_ENABLE_FIRMWARE:
                self._enable_firmware()
            elif cmd == flashlib.CMD_INIT_READ:
                self.read_ptr = addr
            elif cmd == flashlib.CMD_INIT_WRITE:
                self.write_ptr = addr
            elif cmd == flashlib.CMD_ERASE:
                if self.fail_erase is not None:
                    raise self.fail_erase
                self._erase()
            elif cmd == flashlib.CMD_REBOOT:
                self._reboot()
            else:
                raise FakeViolation(f"假设备不认识命令 0x{cmd:02X}（报文 {data.hex(' ')}）")
        elif data[0] == flashlib.REPORT_ID_XFER:
            if len(data) != flashlib.XFER_REPORT_BYTES:
                raise FakeViolation(f"传输报文长度 {len(data)} != {flashlib.XFER_REPORT_BYTES}")
            if data[1] != flashlib.XFER_WRITE_PAGE:
                raise FakeViolation(f"SET_FEATURE(report 0x06) 的子命令 0x{data[1]:02X} 不是 0x77")
            self.xfer_sends.append(data)
            idx = self._write_page_count
            self._write_page_count += 1
            if self.fail_write_page_index is not None and idx == self.fail_write_page_index:
                raise flashlib.ProtocolError("假设备：写入页时 HID 失败（注入故障）")
            if self.write_ptr + flashlib.PAGE_SIZE > flashlib.APP_SIZE:
                raise FakeViolation(
                    f"假设备收到越界写页 @0x{self.write_ptr:04X}+{flashlib.PAGE_SIZE}（会碰 bootloader，拒绝）"
                )
            start = self.write_ptr
            for i, byte in enumerate(data[2:]):
                self._program(start + i, byte)
            self.write_ptr = start + flashlib.PAGE_SIZE
        else:
            raise FakeViolation(f"假设备不认识的 report ID 0x{data[0]:02X}")

    def get_feature_report(self, report_id: int, length: int) -> bytes:
        self._require_isp()
        if report_id != flashlib.REPORT_ID_XFER or length != flashlib.XFER_REPORT_BYTES:
            raise FakeViolation(f"GET_FEATURE(report 0x{report_id:02X}, len {length}) 不符合协议")
        self.xfer_gets += 1
        idx = self._read_page_count
        self._read_page_count += 1
        if self.fail_read_page_index is not None and idx == self.fail_read_page_index:
            raise flashlib.ProtocolError("假设备：读取页时 HID 失败（注入故障）")
        start = self.read_ptr if self.gate else 0x7000
        page = bytearray(flashlib.PAGE_SIZE)
        for i in range(flashlib.PAGE_SIZE):
            addr = start + i
            page[i] = self._read_byte(addr)
        if self.corrupt_readback_at is not None:
            cpage, coff = self.corrupt_readback_at
            if idx == cpage:
                page[coff] ^= 0xFF
        if self.gate:
            self.read_ptr = (self.read_ptr + flashlib.PAGE_SIZE) & 0xFFFF
        raw = bytearray(length)
        raw[0] = flashlib.REPORT_ID_XFER
        raw[1] = flashlib.XFER_READ_PAGE
        raw[2:] = page
        return bytes(raw)
