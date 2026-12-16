# -*- coding: utf-8 -*-
"""用 DirectShow 枚举摄像头友好名，供相机选择排除虚拟摄像头。

OpenCV 只能按序号打开相机，无法直接拿到设备名。这里用 ctypes 调
DirectShow 的 ICreateDevEnum / IMoniker / IPropertyBag，枚举顺序与
OpenCV 的 CAP_DSHOW 序号一致（本机实测 0=USB-ZH, 1=Integrated Camera,
2=vivo办公套件摄像头）。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, text: str) -> "GUID":
        text = text.strip().strip("{}")
        parts = text.split("-")
        data4 = bytes.fromhex(parts[3] + parts[4])
        return cls(
            int(parts[0], 16),
            int(parts[1], 16),
            int(parts[2], 16),
            (ctypes.c_ubyte * 8)(*data4),
        )


class VARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wt.WORD),
        ("r1", wt.WORD),
        ("r2", wt.WORD),
        ("r3", wt.WORD),
        ("bstrVal", ctypes.c_void_p),
        ("p", ctypes.c_void_p),
    ]


HRESULT = ctypes.c_long
ULONG = ctypes.c_ulong
DWORD = wt.DWORD
LPWSTR = ctypes.c_wchar_p

CLSID_SystemDeviceEnum = GUID.parse("62BE5D10-60EB-11D0-BD3B-00A0C911CE86")
IID_ICreateDevEnum = GUID.parse("29840822-5B84-11D0-BD3B-00A0C911CE86")
CLSID_VideoInputDeviceCategory = GUID.parse("860BB310-5D01-11D0-BD3B-00A0C911CE86")
IID_IPropertyBag = GUID.parse("55272A00-42CB-11CE-8135-00AA004BB851")

_ole32 = ctypes.windll.ole32
_oleaut32 = ctypes.windll.oleaut32
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, DWORD]
_ole32.CoInitializeEx.restype = HRESULT
_ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(GUID),
    ctypes.c_void_p,
    DWORD,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
_ole32.CoCreateInstance.restype = HRESULT
_oleaut32.VariantClear.argtypes = [ctypes.POINTER(VARIANT)]
_oleaut32.VariantClear.restype = HRESULT


def _vtable(ptr: ctypes.c_void_p) -> ctypes.Array:
    if not ptr:
        raise ValueError("空 COM 指针")
    return ctypes.cast(
        ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents


def _release(ptr: ctypes.c_void_p) -> None:
    if not ptr:
        return
    func = ctypes.WINFUNCTYPE(ULONG, ctypes.c_void_p)(_vtable(ptr)[2])
    func(ptr)


def list_camera_names() -> list[str]:
    """按 DirectShow 顺序返回摄像头名；失败返回空列表。"""
    initialized = False
    enum_ptr = ctypes.c_void_p()
    try:
        hr = _ole32.CoInitializeEx(None, 0x2)  # STA
        initialized = hr >= 0
        created = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(
            ctypes.byref(CLSID_SystemDeviceEnum),
            None,
            1,  # CLSCTX_INPROC_SERVER
            ctypes.byref(IID_ICreateDevEnum),
            ctypes.byref(created),
        )
        if hr < 0 or not created:
            return []
        try:
            create_enum = ctypes.WINFUNCTYPE(
                HRESULT,
                ctypes.c_void_p,
                ctypes.POINTER(GUID),
                ctypes.POINTER(ctypes.c_void_p),
                DWORD,
            )(_vtable(created)[3])
            hr = create_enum(
                created,
                ctypes.byref(CLSID_VideoInputDeviceCategory),
                ctypes.byref(enum_ptr),
                0,
            )
            if hr < 0 or not enum_ptr:
                return []
        finally:
            _release(created)

        next_func = ctypes.WINFUNCTYPE(
            HRESULT,
            ctypes.c_void_p,
            ULONG,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ULONG),
        )(_vtable(enum_ptr)[3])

        names: list[str] = []
        while True:
            moniker = ctypes.c_void_p()
            fetched = ULONG()
            hr = next_func(enum_ptr, 1, ctypes.byref(moniker), ctypes.byref(fetched))
            if hr != 0 or fetched.value == 0 or not moniker:
                break
            try:
                bind_storage = ctypes.WINFUNCTYPE(
                    HRESULT,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.POINTER(GUID),
                    ctypes.POINTER(ctypes.c_void_p),
                )(_vtable(moniker)[9])
                bag = ctypes.c_void_p()
                hr = bind_storage(
                    moniker,
                    None,
                    None,
                    ctypes.byref(IID_IPropertyBag),
                    ctypes.byref(bag),
                )
                if hr < 0 or not bag:
                    names.append("")
                    continue
                try:
                    read_func = ctypes.WINFUNCTYPE(
                        HRESULT,
                        ctypes.c_void_p,
                        LPWSTR,
                        ctypes.POINTER(VARIANT),
                        ctypes.c_void_p,
                    )(_vtable(bag)[3])
                    value = VARIANT()
                    hr = read_func(bag, "FriendlyName", ctypes.byref(value), None)
                    name = ""
                    if (
                        hr == 0
                        and value.vt == 8  # VT_BSTR
                        and value.bstrVal
                    ):
                        name = ctypes.wstring_at(value.bstrVal)
                    _oleaut32.VariantClear(ctypes.byref(value))
                    names.append(name)
                finally:
                    _release(bag)
            finally:
                _release(moniker)
        return names
    except Exception:
        return []
    finally:
        if enum_ptr:
            _release(enum_ptr)
        if initialized:
            try:
                _ole32.CoUninitialize()
            except Exception:
                pass


def is_virtual_camera(name: str) -> bool:
    """vivo 办公套件等手机投屏/虚拟摄像头，不能当光谱仪。"""
    lowered = (name or "").strip().lower()
    if not lowered:
        return False
    return any(
        key in lowered
        for key in ("vivo", "办公套件", "phone", "手机", "投屏", "virtual", "虚拟")
    )
