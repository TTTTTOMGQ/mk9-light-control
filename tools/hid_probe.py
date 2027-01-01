#!/usr/bin/env python3
"""Read-only HID enumeration/probe for the Lenovo MK9 keyboard.

Only opens HID interfaces for reading and queries descriptors/strings.
It never writes reports or changes keyboard state.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

hid = ctypes.WinDLL("hid", use_last_error=True)
setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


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


class _HIDP_USAGE_RANGE(ctypes.Structure):
    _fields_ = [
        ("UsageMin", wintypes.USHORT), ("UsageMax", wintypes.USHORT),
        ("StringMin", wintypes.USHORT), ("StringMax", wintypes.USHORT),
        ("DesignatorMin", wintypes.USHORT), ("DesignatorMax", wintypes.USHORT),
        ("DataIndexMin", wintypes.USHORT), ("DataIndexMax", wintypes.USHORT),
    ]


class _HIDP_USAGE_NOT_RANGE(ctypes.Structure):
    _fields_ = [
        ("Usage", wintypes.USHORT), ("Reserved1", wintypes.USHORT),
        ("StringIndex", wintypes.USHORT), ("Reserved2", wintypes.USHORT),
        ("DesignatorIndex", wintypes.USHORT), ("Reserved3", wintypes.USHORT),
        ("DataIndex", wintypes.USHORT), ("Reserved4", wintypes.USHORT),
    ]


class _HIDP_USAGE_UNION(ctypes.Union):
    _fields_ = [("Range", _HIDP_USAGE_RANGE), ("NotRange", _HIDP_USAGE_NOT_RANGE)]


class HIDP_VALUE_CAPS(ctypes.Structure):
    _fields_ = [
        ("UsagePage", wintypes.USHORT),
        ("ReportID", ctypes.c_ubyte),
        ("IsAlias", ctypes.c_ubyte),
        ("BitField", wintypes.USHORT),
        ("LinkCollection", wintypes.USHORT),
        ("LinkUsage", wintypes.USHORT),
        ("LinkUsagePage", wintypes.USHORT),
        ("IsRange", ctypes.c_ubyte),
        ("IsStringRange", ctypes.c_ubyte),
        ("IsDesignatorRange", ctypes.c_ubyte),
        ("IsAbsolute", ctypes.c_ubyte),
        ("HasNull", ctypes.c_ubyte),
        ("Reserved", ctypes.c_ubyte),
        ("BitSize", wintypes.USHORT),
        ("ReportCount", wintypes.USHORT),
        ("Reserved2", wintypes.USHORT * 5),
        ("UnitsExp", wintypes.ULONG),
        ("Units", wintypes.ULONG),
        ("LogicalMin", wintypes.LONG),
        ("LogicalMax", wintypes.LONG),
        ("PhysicalMin", wintypes.LONG),
        ("PhysicalMax", wintypes.LONG),
        ("u", _HIDP_USAGE_UNION),
    ]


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
hid.HidD_GetManufacturerString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
hid.HidD_GetManufacturerString.restype = wintypes.BOOL
hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
hid.HidD_GetProductString.restype = wintypes.BOOL
hid.HidD_GetSerialNumberString.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
hid.HidD_GetSerialNumberString.restype = wintypes.BOOL
hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
hid.HidD_GetPreparsedData.restype = wintypes.BOOL
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid.HidP_GetCaps.restype = wintypes.LONG
hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
hid.HidD_FreePreparsedData.restype = wintypes.BOOL
hid.HidD_GetFeature.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG]
hid.HidD_GetFeature.restype = wintypes.BOOL
hid.HidP_GetValueCaps.argtypes = [
    ctypes.c_int, ctypes.POINTER(HIDP_VALUE_CAPS), ctypes.POINTER(wintypes.USHORT), ctypes.c_void_p
]
hid.HidP_GetValueCaps.restype = wintypes.LONG
if hasattr(hid, "HidD_GetReportDescriptor"):
    hid.HidD_GetReportDescriptor.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)
    ]
    hid.HidD_GetReportDescriptor.restype = wintypes.BOOL

kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL



IOCTL_HID_GET_REPORT_DESCRIPTOR = 0x000B0004


def get_report_descriptor(handle: int) -> bytes | None:
    """Fetch the raw HID report descriptor using IOCTL_HID_GET_REPORT_DESCRIPTOR."""
    buf_len = 16384
    buf = (ctypes.c_ubyte * buf_len)()
    returned = wintypes.DWORD()
    ok = kernel32.DeviceIoControl(
        handle, IOCTL_HID_GET_REPORT_DESCRIPTOR, None, 0,
        buf, buf_len, ctypes.byref(returned), None,
    )
    if ok and returned.value:
        return bytes(buf[: returned.value])
    return None


def open_hid(path: str, access: int) -> tuple[int | None, int]:
    handle = kernel32.CreateFileW(
        path, access, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
    )
    if handle == INVALID_HANDLE_VALUE or handle == 0:
        return None, ctypes.get_last_error()
    return int(handle), 0


def hid_string(fn, handle: int, chars: int = 256) -> str | None:
    buf = ctypes.create_unicode_buffer(chars)
    ok = fn(handle, buf, ctypes.sizeof(buf))
    if not ok:
        return None
    return buf.value


def get_value_caps(preparsed: ctypes.c_void_p, report_type: int, count: int) -> list[dict[str, Any]]:
    """Return HIDP value caps for Input(0)/Output(1)/Feature(2) reports."""
    if count <= 0:
        return []
    array = (HIDP_VALUE_CAPS * count)()
    length = wintypes.USHORT(count)
    status = hid.HidP_GetValueCaps(report_type, array, ctypes.byref(length), preparsed)
    if status != 0x00110000:
        return [{"_error": f"status=0x{status:08X}"}]
    items: list[dict[str, Any]] = []
    for i in range(length.value):
        cap = array[i]
        item: dict[str, Any] = {
            "usage_page": f"0x{cap.UsagePage:04X}",
            "report_id": cap.ReportID,
            "bit_size": cap.BitSize,
            "report_count": cap.ReportCount,
            "bit_offset": cap.BitField,
            "link_collection": cap.LinkCollection,
            "link_usage_page": f"0x{cap.LinkUsagePage:04X}",
            "link_usage": f"0x{cap.LinkUsage:04X}",
            "is_range": bool(cap.IsRange),
            "is_absolute": bool(cap.IsAbsolute),
            "logical_min": cap.LogicalMin,
            "logical_max": cap.LogicalMax,
            "units_exp": cap.UnitsExp,
            "units": cap.Units,
        }
        if cap.IsRange:
            item["usage_min"] = f"0x{cap.u.Range.UsageMin:04X}"
            item["usage_max"] = f"0x{cap.u.Range.UsageMax:04X}"
            item["data_index_min"] = cap.u.Range.DataIndexMin
            item["data_index_max"] = cap.u.Range.DataIndexMax
        else:
            item["usage"] = f"0x{cap.u.NotRange.Usage:04X}"
            item["data_index"] = cap.u.NotRange.DataIndex
        items.append(item)
    return items


def read_feature_report(handle: int, report_id: int, length: int) -> dict[str, Any]:
    """Read a single Feature report. Read-only; never calls HidD_SetFeature."""
    buf = (ctypes.c_ubyte * length)()
    buf[0] = report_id
    ctypes.set_last_error(0)
    ok = hid.HidD_GetFeature(handle, buf, length)
    item: dict[str, Any] = {"report_id": report_id, "length": length, "ok": bool(ok)}
    if ok:
        raw = bytes(buf)
        item["hex"] = raw.hex()
        item["nonzero"] = sum(1 for b in raw if b)
    else:
        item["error"] = ctypes.get_last_error()
    return item


def query_device(path: str, read_features: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {"path": path}
    handle, err = open_hid(path, GENERIC_READ)
    access = "GENERIC_READ"
    if handle is None:
        handle, err2 = open_hid(path, 0)
        access = "0"
        if handle is None:
            result["open_error"] = {"GENERIC_READ": err, "0": err2}
            return result
    result["opened_with"] = access
    try:
        attrs = HIDD_ATTRIBUTES()
        attrs.Size = ctypes.sizeof(HIDD_ATTRIBUTES)
        if hid.HidD_GetAttributes(handle, ctypes.byref(attrs)):
            result["attributes"] = {
                "vendor_id": f"0x{attrs.VendorID:04X}",
                "product_id": f"0x{attrs.ProductID:04X}",
                "version": f"0x{attrs.VersionNumber:04X}",
            }
        else:
            result["attributes_error"] = ctypes.get_last_error()

        for key, fn in (
            ("manufacturer", hid.HidD_GetManufacturerString),
            ("product", hid.HidD_GetProductString),
            ("serial", hid.HidD_GetSerialNumberString),
        ):
            try:
                value = hid_string(fn, handle)
            except Exception as exc:  # pragma: no cover - defensive
                value = None
                result[f"{key}_error"] = repr(exc)
            if value is not None:
                result[key] = value

        preparsed = ctypes.c_void_p()
        if hid.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)):
            try:
                caps = HIDP_CAPS()
                status = hid.HidP_GetCaps(preparsed, ctypes.byref(caps))
                if status == 0x00110000:  # HIDP_STATUS_SUCCESS
                    result["caps"] = {
                        "usage_page": f"0x{caps.UsagePage:04X}",
                        "usage": f"0x{caps.Usage:04X}",
                        "input_report_bytes": caps.InputReportByteLength,
                        "output_report_bytes": caps.OutputReportByteLength,
                        "feature_report_bytes": caps.FeatureReportByteLength,
                        "link_collection_nodes": caps.NumberLinkCollectionNodes,
                        "input_button_caps": caps.NumberInputButtonCaps,
                        "input_value_caps": caps.NumberInputValueCaps,
                        "input_data_indices": caps.NumberInputDataIndices,
                        "output_button_caps": caps.NumberOutputButtonCaps,
                        "output_value_caps": caps.NumberOutputValueCaps,
                        "output_data_indices": caps.NumberOutputDataIndices,
                        "feature_button_caps": caps.NumberFeatureButtonCaps,
                        "feature_value_caps": caps.NumberFeatureValueCaps,
                        "feature_data_indices": caps.NumberFeatureDataIndices,
                    }
                    result["value_caps"] = {
                        "input": get_value_caps(preparsed, 0, caps.NumberInputValueCaps),
                        "output": get_value_caps(preparsed, 1, caps.NumberOutputValueCaps),
                        "feature": get_value_caps(preparsed, 2, caps.NumberFeatureValueCaps),
                    }
                else:
                    result["caps_error"] = f"status=0x{status:08X}"
            finally:
                hid.HidD_FreePreparsedData(preparsed)
        else:
            result["preparsed_error"] = ctypes.get_last_error()

        raw = get_report_descriptor(handle)
        if raw:
            result["report_descriptor_hex"] = raw.hex()
            result["report_descriptor_len"] = len(raw)
        else:
            result["report_descriptor_error"] = ctypes.get_last_error()
        if read_features and result.get("caps", {}).get("feature_report_bytes", 0) > 0:
            feature_len = result["caps"]["feature_report_bytes"]
            rids = [
                int(c["report_id"]) for c in result.get("value_caps", {}).get("feature", [])
                if "report_id" in c
            ]
            result["feature_reads"] = [
                read_feature_report(handle, rid, feature_len) for rid in rids
            ]
    finally:
        kernel32.CloseHandle(handle)
    return result


def enumerate_hid(vid: int, pid: int, read_features: bool = False) -> list[dict[str, Any]]:
    guid = GUID()
    hid.HidD_GetHidGuid(ctypes.byref(guid))
    hdev = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if hdev in (None, 0, -1):
        raise ctypes.WinError(ctypes.get_last_error())
    needle = f"vid_{vid:04x}&pid_{pid:04x}".lower()
    results: list[dict[str, Any]] = []
    try:
        index = 0
        while True:
            iface = SP_DEVICE_INTERFACE_DATA()
            iface.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                hdev, None, ctypes.byref(guid), index, ctypes.byref(iface)
            ):
                err = ctypes.get_last_error()
                if err == 259:  # ERROR_NO_MORE_ITEMS
                    break
                raise ctypes.WinError(err)
            index += 1
            required = wintypes.DWORD()
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                hdev, ctypes.byref(iface), None, 0, ctypes.byref(required), None
            )
            if required.value == 0:
                continue
            detail = ctypes.create_string_buffer(required.value)
            cb_size = ctypes.c_uint32(8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6)
            ctypes.memmove(detail, ctypes.byref(cb_size), 4)
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                hdev, ctypes.byref(iface), detail, required.value, ctypes.byref(required), None
            ):
                continue
            path = ctypes.wstring_at(ctypes.addressof(detail) + 4)
            if needle in path.lower():
                results.append(query_device(path, read_features=read_features))
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vid", type=lambda s: int(s, 0), default=0x17EF)
    parser.add_argument("--pid", type=lambda s: int(s, 0), default=0x61B6)
    parser.add_argument("--out", type=Path, help="write JSON result to this path")
    parser.add_argument("--summary", action="store_true", help="print compact summary to stdout")
    parser.add_argument("--read-features", action="store_true", help="read Feature reports (read-only)")
    args = parser.parse_args()

    devices = enumerate_hid(args.vid, args.pid, read_features=args.read_features)
    payload = {
        "vendor_id": f"0x{args.vid:04X}",
        "product_id": f"0x{args.pid:04X}",
        "device_count": len(devices),
        "devices": devices,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {len(devices)} device interfaces to {args.out}")
    else:
        print(text)
    if args.summary:
        for dev in devices:
            caps = dev.get("caps", {})
            attrs = dev.get("attributes", {})
            print(
                f"{dev['path']}\n  vid={attrs.get('vendor_id')} pid={attrs.get('product_id')} "
                f"ver={attrs.get('version')} product={dev.get('product')!r} "
                f"caps={caps} errors={ {k: v for k, v in dev.items() if k.endswith('error')} }"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())

