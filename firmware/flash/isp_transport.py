#!/usr/bin/env python3
"""MK9 的 Windows HID 传输层（仅真实 --execute 路径使用）。

设计约束：
  * 模块导入时**不**加载 hid.dll / setupapi.dll，**不**枚举或打开任何设备；
    所有 ctypes 调用都在 _WinHid.__init__ 里，只有 open_session() 被调用时才会发生。
  * 只认 MK9 的 VID/PID：应用 17EF:61B6、bootloader 0603:1020/1021；其他设备一律拒绝。
  * 提供 send_feature_report / get_feature_report，语义与 sinowisp 的
    Transport trait 对齐（report ID 含在缓冲里）。
"""
from __future__ import annotations

import os
import time

import flashlib

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
ERROR_NO_MORE_ITEMS = 259
HIDP_STATUS_SUCCESS = 0x00110000


class TransportError(flashlib.FlashError):
    """HID 枚举/打开/读写失败。"""


class DeviceNotFoundError(TransportError):
    """找不到 MK9 应用接口或 bootloader。"""


class EnterIspError(TransportError):
    """发送 05 75 后未等到 bootloader。"""


class BootloaderShapeError(TransportError):
    """bootloader 接口存在但 feature 报告长度不符（设备形态不对，立即中止）。"""


class _WinHid:
    """hid.dll / setupapi.dll / kernel32.dll 的 ctypes 封装（首次实例化时才加载 DLL）。"""

    def __init__(self) -> None:
        if os.name != "nt":
            raise TransportError("isp_transport 只支持 Windows（需要 hid.dll / setupapi.dll / kernel32.dll）")
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.wintypes = wintypes
        hid = ctypes.WinDLL("hid", use_last_error=True)
        setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.hid = hid
        self.setupapi = setupapi
        self.kernel32 = kernel32

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("InterfaceClassGuid", GUID),
                ("Flags", wintypes.DWORD),
                ("Reserved", ctypes.c_void_p),
            ]

        class HIDD_ATTRIBUTES(ctypes.Structure):
            _fields_ = [
                ("Size", wintypes.ULONG),
                ("VendorID", wintypes.USHORT),
                ("ProductID", wintypes.USHORT),
                ("VersionNumber", wintypes.USHORT),
            ]

        class HIDP_CAPS(ctypes.Structure):
            _fields_ = [
                ("Usage", wintypes.USHORT),
                ("UsagePage", wintypes.USHORT),
                ("InputReportByteLength", wintypes.USHORT),
                ("OutputReportByteLength", wintypes.USHORT),
                ("FeatureReportByteLength", wintypes.USHORT),
                ("Reserved", wintypes.USHORT * 17),
                ("NumberLinkCollectionNodes", wintypes.USHORT),
                ("NumberInputButtonCaps", wintypes.USHORT),
                ("NumberInputValueCaps", wintypes.USHORT),
                ("NumberInputDataIndices", wintypes.USHORT),
                ("NumberOutputButtonCaps", wintypes.USHORT),
                ("NumberOutputValueCaps", wintypes.USHORT),
                ("NumberOutputDataIndices", wintypes.USHORT),
                ("NumberFeatureButtonCaps", wintypes.USHORT),
                ("NumberFeatureValueCaps", wintypes.USHORT),
                ("NumberFeatureDataIndices", wintypes.USHORT),
            ]

        self.GUID = GUID
        self.SP_DEVICE_INTERFACE_DATA = SP_DEVICE_INTERFACE_DATA
        self.HIDD_ATTRIBUTES = HIDD_ATTRIBUTES
        self.HIDP_CAPS = HIDP_CAPS
        self._wintypes = wintypes

        setupapi.SetupDiGetClassDevsW.argtypes = [
            ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD
        ]
        setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
        setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD,
            ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
        ]
        setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
        setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
        setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
        setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

        hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(GUID)]
        hid.HidD_GetHidGuid.restype = None
        hid.HidD_GetAttributes.argtypes = [wintypes.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
        hid.HidD_GetAttributes.restype = wintypes.BOOL
        hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        hid.HidD_GetPreparsedData.restype = wintypes.BOOL
        hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
        hid.HidP_GetCaps.restype = wintypes.LONG
        hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hid.HidD_FreePreparsedData.restype = wintypes.BOOL
        hid.HidD_GetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_GetFeature.restype = wintypes.BOOL
        hid.HidD_SetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
        hid.HidD_SetFeature.restype = wintypes.BOOL

        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

    # -- 句柄 ----------------------------------------------------------------
    def open(self, path: str, access: int) -> int:
        ctypes = self.ctypes
        handle = self.kernel32.CreateFileW(
            path, access, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
        )
        invalid = ctypes.c_void_p(-1).value
        if handle in (None, 0, invalid):
            err = ctypes.get_last_error()
            raise TransportError(f"CreateFileW 打开 HID 失败: {path} (Win32 err={err})")
        return int(handle)

    def close(self, handle: int) -> None:
        try:
            self.kernel32.CloseHandle(handle)
        except Exception:
            pass

    # -- 查询 ----------------------------------------------------------------
    def query_caps(self, path: str) -> dict:
        ctypes = self.ctypes
        access = GENERIC_READ
        handle = None
        err = 0
        try:
            handle = self.open(path, access)
        except TransportError:
            try:
                handle = self.open(path, 0)
            except TransportError as exc:
                return {"error": str(exc)}
        try:
            attrs = self.HIDD_ATTRIBUTES()
            attrs.Size = ctypes.sizeof(self.HIDD_ATTRIBUTES)
            result: dict = {}
            if self.hid.HidD_GetAttributes(handle, ctypes.byref(attrs)):
                result["vendor_id"] = attrs.VendorID
                result["product_id"] = attrs.ProductID
                result["version"] = attrs.VersionNumber
            preparsed = ctypes.c_void_p()
            if self.hid.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)):
                try:
                    caps = self.HIDP_CAPS()
                    status = self.hid.HidP_GetCaps(preparsed, ctypes.byref(caps))
                    if status == HIDP_STATUS_SUCCESS:
                        result["usage_page"] = caps.UsagePage
                        result["usage"] = caps.Usage
                        result["feature_report_bytes"] = caps.FeatureReportByteLength
                        result["input_report_bytes"] = caps.InputReportByteLength
                        result["output_report_bytes"] = caps.OutputReportByteLength
                    else:
                        result["error"] = f"HidP_GetCaps status=0x{status:08X}"
                finally:
                    self.hid.HidD_FreePreparsedData(preparsed)
            else:
                result["error"] = f"HidD_GetPreparsedData err={ctypes.get_last_error()}"
            return result
        finally:
            self.close(handle)

    def enumerate(self, vid: int, pid: int) -> "list[dict]":
        ctypes = self.ctypes
        wintypes = self._wintypes
        guid = self.GUID()
        self.hid.HidD_GetHidGuid(ctypes.byref(guid))
        hdev = self.setupapi.SetupDiGetClassDevsW(
            ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
        )
        if hdev in (None, 0, -1):
            raise TransportError(f"SetupDiGetClassDevsW 失败 err={ctypes.get_last_error()}")
        needle = f"vid_{vid:04x}&pid_{pid:04x}".lower()
        out: list[dict] = []
        try:
            index = 0
            while True:
                iface = self.SP_DEVICE_INTERFACE_DATA()
                iface.cbSize = ctypes.sizeof(self.SP_DEVICE_INTERFACE_DATA)
                if not self.setupapi.SetupDiEnumDeviceInterfaces(
                    hdev, None, ctypes.byref(guid), index, ctypes.byref(iface)
                ):
                    err = ctypes.get_last_error()
                    if err == ERROR_NO_MORE_ITEMS:
                        break
                    raise TransportError(f"SetupDiEnumDeviceInterfaces 失败 err={err}")
                index += 1
                required = wintypes.DWORD()
                self.setupapi.SetupDiGetDeviceInterfaceDetailW(
                    hdev, ctypes.byref(iface), None, 0, ctypes.byref(required), None
                )
                if required.value == 0:
                    continue
                detail = ctypes.create_string_buffer(required.value)
                cb_size = ctypes.c_uint32(8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6)
                ctypes.memmove(detail, ctypes.byref(cb_size), 4)
                if not self.setupapi.SetupDiGetDeviceInterfaceDetailW(
                    hdev, ctypes.byref(iface), detail, required.value, ctypes.byref(required), None
                ):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(detail) + 4)
                if needle in path.lower():
                    out.append({"path": path, "caps": self.query_caps(path)})
        finally:
            self.setupapi.SetupDiDestroyDeviceInfoList(hdev)
        return out

    # -- Feature 读写 ---------------------------------------------------------
    def set_feature(self, handle: int, data: bytes) -> "tuple[bool, int]":
        ctypes = self.ctypes
        data = bytes(data)
        buf = (ctypes.c_ubyte * len(data))(*data)
        ctypes.set_last_error(0)
        ok = bool(self.hid.HidD_SetFeature(handle, buf, len(data)))
        return ok, ctypes.get_last_error()

    def get_feature(self, handle: int, report_id: int, length: int) -> "tuple[bool, int, bytes | None]":
        ctypes = self.ctypes
        buf = (ctypes.c_ubyte * length)()
        buf[0] = report_id
        ctypes.set_last_error(0)
        ok = bool(self.hid.HidD_GetFeature(handle, buf, length))
        err = ctypes.get_last_error()
        return ok, err, (bytes(buf) if ok else None)


_WIN_API: "_WinHid | None" = None


def _api() -> _WinHid:
    global _WIN_API
    if _WIN_API is None:
        _WIN_API = _WinHid()
    return _WIN_API


class WindowsIspTransport:
    """bootloader 的命令句柄（col02, report 0x05）与传输句柄（col03, report 0x06）。"""

    def __init__(self, api: _WinHid, cmd_handle: int, xfer_handle: int, info: dict) -> None:
        self.api = api
        self.cmd_handle = cmd_handle
        self.xfer_handle = xfer_handle
        self.info = info
        self.closed = False

    def send_feature_report(self, data: bytes) -> None:
        data = bytes(data)
        handle = self.xfer_handle if data[0] == flashlib.REPORT_ID_XFER else self.cmd_handle
        ok, err = self.api.set_feature(handle, data)
        if not ok:
            raise TransportError(
                f"HidD_SetFeature(report 0x{data[0]:02X}, {len(data)} B) 失败，Win32 err={err}"
            )

    def get_feature_report(self, report_id: int, length: int) -> bytes:
        handle = self.xfer_handle if report_id == flashlib.REPORT_ID_XFER else self.cmd_handle
        ok, err, raw = self.api.get_feature(handle, report_id, length)
        if not ok or raw is None:
            raise TransportError(
                f"HidD_GetFeature(report 0x{report_id:02X}, {length} B) 失败，Win32 err={err}"
            )
        return raw

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.api.close(self.cmd_handle)
        self.api.close(self.xfer_handle)


def _find_app_col03(api: _WinHid) -> "dict | None":
    for dev in api.enumerate(flashlib.APP_VID, flashlib.APP_PID):
        if flashlib.APP_COL03_MARKER in dev["path"].lower():
            return dev
    return None


def _find_bootloader(api: _WinHid) -> "dict | None":
    """返回 {'cmd': dev, 'xfer': dev} 或 None；只查询枚举与 descriptor caps，不发送任何报文。"""
    devices: list[dict] = []
    for pid in flashlib.ISP_PIDS:
        try:
            devices.extend(api.enumerate(flashlib.ISP_VID, pid))
        except TransportError:
            raise
    if not devices:
        return None
    cmd = next((d for d in devices if flashlib.ISP_CMD_COL in d["path"].lower()), None)
    xfer = next((d for d in devices if flashlib.ISP_XFER_COL in d["path"].lower()), None)
    if cmd is None or xfer is None:
        return None
    cmd_bytes = cmd.get("caps", {}).get("feature_report_bytes")
    xfer_bytes = xfer.get("caps", {}).get("feature_report_bytes")
    if cmd_bytes != flashlib.ISP_CMD_REPORT_BYTES:
        raise BootloaderShapeError(
            f"bootloader 命令接口 col02 feature 长度 {cmd_bytes}，预期 {flashlib.ISP_CMD_REPORT_BYTES}；"
            "设备形态不符，停止（未发送任何命令）。"
        )
    if xfer_bytes != flashlib.ISP_XFER_REPORT_BYTES:
        raise BootloaderShapeError(
            f"bootloader 传输接口 col03 feature 长度 {xfer_bytes}，预期 "
            f"{flashlib.ISP_XFER_REPORT_BYTES}（2048 页 + report id + 状态字节）；设备形态不符，停止。"
        )
    return {"cmd": cmd, "xfer": xfer}


def _open_transport(api: _WinHid, boot: dict) -> WindowsIspTransport:
    cmd_h = api.open(boot["cmd"]["path"], GENERIC_READ | GENERIC_WRITE)
    try:
        xfer_h = api.open(boot["xfer"]["path"], GENERIC_READ | GENERIC_WRITE)
    except Exception:
        api.close(cmd_h)
        raise
    return WindowsIspTransport(api, cmd_h, xfer_h, boot)


def open_session(*, log=print, enter_timeout: float = 12.0, poll: float = 0.4) -> "tuple[WindowsIspTransport, bool]":
    """检测/进入 ISP 并打开 bootloader 句柄。

    返回 (transport, fresh_from_app)：
      * fresh_from_app=True ：本次由应用 17EF:61B6 发 05 75 切进 ISP（应用本来是能启动的）；
      * fresh_from_app=False：开始前 bootloader 0603:1020/1021 已在枚举，直接接管（不发送 05 75）。
    失败抛 DeviceNotFoundError / EnterIspError / TransportError。
    """
    api = _api()
    boot = _find_bootloader(api)
    if boot is not None:
        log("检测到设备开始前已在 ISP（0603:1020/1021），直接接管；不发送 05 75，也不发送 0x55")
        log(f"  bootloader 命令接口: {boot['cmd']['path']}")
        log(f"  bootloader 传输接口: {boot['xfer']['path']}（feature {boot['xfer']['caps'].get('feature_report_bytes')} B）")
        return _open_transport(api, boot), False

    app = _find_app_col03(api)
    if app is None:
        raise DeviceNotFoundError(
            "未找到 MK9 应用接口 17EF:61B6 的 mi_01&col03，也没有 0603:1020/1021 bootloader。"
            "请确认键盘已连接、未被其他程序占用；若键盘无任何枚举且非已知 ISP 状态，参见 RECOVERY_PLAN.md。"
        )
    log(f"找到 MK9 应用接口: {app['path']}")
    handle = api.open(app["path"], GENERIC_READ | GENERIC_WRITE)
    try:
        ok, err = api.set_feature(handle, flashlib.ENTER_ISP_REPORT)
    finally:
        api.close(handle)
    log(
        "发送 05 75 00 00 00 00 进入 ISP：HidD_SetFeature ok="
        f"{ok} err={err}（设备切 bootloader 时断开，报错/err 31 属预期）"
    )
    deadline = time.monotonic() + enter_timeout
    while True:
        try:
            boot = _find_bootloader(api)
        except BootloaderShapeError:
            raise
        except TransportError:
            boot = None  # 枚举瞬态错误（设备正在切换）继续轮询到超时
        if boot is not None:
            break
        if time.monotonic() >= deadline:
            raise EnterIspError(
                f"发送 05 75 后 {enter_timeout:g}s 内未等到 0603:1020/1021 bootloader"
                "（col02 report 0x05 6 B + col03 report 0x06 2050 B）。"
                "此时尚未擦除/写入任何 flash；请检查连接后重试或参见 RECOVERY_PLAN.md。"
            )
        time.sleep(poll)
    log("bootloader 已出现：")
    log(f"  命令接口: {boot['cmd']['path']}（feature {boot['cmd']['caps'].get('feature_report_bytes')} B）")
    log(f"  传输接口: {boot['xfer']['path']}（feature {boot['xfer']['caps'].get('feature_report_bytes')} B）")
    return _open_transport(api, boot), True


def wait_for_app(timeout: float = 20.0, *, log=print, poll: float = 0.5) -> bool:
    """轮询等待主固件 17EF:61B6 重新枚举；只做枚举，不发送报文。"""
    api = _api()
    deadline = time.monotonic() + timeout
    announced = False
    while True:
        try:
            if api.enumerate(flashlib.APP_VID, flashlib.APP_PID):
                return True
        except Exception:  # noqa: BLE001 - 枚举瞬态错误继续轮询
            pass
        if time.monotonic() >= deadline:
            return False
        if not announced:
            log(f"  等待 17EF:61B6 重新枚举（最多 {timeout:g}s）...")
            announced = True
        time.sleep(poll)


def bootloader_present() -> bool:
    """只读枚举：当前是否存在 bootloader（用于重启失败后的诊断）。"""
    try:
        return _find_bootloader(_api()) is not None
    except Exception:  # noqa: BLE001 - 诊断用只读枚举，失败按“不在”处理
        return False
