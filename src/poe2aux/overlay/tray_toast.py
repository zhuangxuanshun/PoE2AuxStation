"""Windows 托盘气泡通知（Shell_NotifyIcon）。

相比 WinRT Toast 的优势：无额外依赖、不需要 AppUserModelID 注册、
且气泡本身不会抢焦点 —— 适合游戏中使用。
"""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Any

from ..core.logging_setup import get_logger

log = get_logger(__name__)

IS_WINDOWS = sys.platform.startswith("win")

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_INFO = 0x00000010
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIIF_INFO = 0x00000001
NIIF_NOSOUND = 0x00000010

_lock = threading.Lock()
_state: dict[str, Any] = {"hwnd": None, "added": False}


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
    ]


def _ensure_window() -> int | None:
    """气泡需要一个宿主窗口 —— 建一个不可见的消息窗口即可。"""
    if _state["hwnd"]:
        return _state["hwnd"]
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_longlong, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class WNDCLASS(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    proc = WNDPROC(lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l))
    _state["proc"] = proc  # 必须保持引用，否则会被 GC 回收导致崩溃

    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASS()
    wc.lpfnWndProc = proc
    wc.hInstance = hinst
    wc.lpszClassName = "PoE2AuxToastHost"
    if not user32.RegisterClassW(ctypes.byref(wc)):
        err = ctypes.get_last_error()
        if err != 1410:
            log.debug("注册通知宿主窗口类失败：%s", err)
            return None

    user32.CreateWindowExW.restype = wintypes.HWND
    hwnd = user32.CreateWindowExW(
        0, "PoE2AuxToastHost", "PoE2AuxToastHost", 0, 0, 0, 0, 0, None, None, hinst, None
    )
    if not hwnd:
        return None
    _state["hwnd"] = int(hwnd)
    return _state["hwnd"]


def show_balloon(title: str, message: str, *, silent: bool = True) -> bool:
    """显示托盘气泡。

    ``silent=True`` 时不播系统提示音 —— 我们自己的三音阶金铃已经响过了。
    """
    if not IS_WINDOWS:
        return False
    with _lock:
        hwnd = _ensure_window()
        if not hwnd:
            return False
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        data = NOTIFYICONDATA()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATA)
        data.hWnd = hwnd
        data.uID = 1
        data.uFlags = NIF_INFO | NIF_ICON | NIF_TIP
        data.hIcon = user32.LoadIconW(None, 32516)  # IDI_INFORMATION
        data.szTip = "PoE2 辅助台"[:127]
        data.szInfoTitle = (title or "PoE2 辅助台")[:63]
        data.szInfo = (message or "")[:255]
        data.dwInfoFlags = NIIF_INFO | (NIIF_NOSOUND if silent else 0)

        action = NIM_MODIFY if _state["added"] else NIM_ADD
        ok = bool(shell32.Shell_NotifyIconW(action, ctypes.byref(data)))
        if ok and action == NIM_ADD:
            _state["added"] = True
        elif not ok and action == NIM_MODIFY:
            # 图标可能已被清理，重新添加一次
            ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)))
            _state["added"] = ok
        return ok


def cleanup() -> None:
    if not IS_WINDOWS or not _state.get("added"):
        return
    with _lock:
        try:
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            data = NOTIFYICONDATA()
            data.cbSize = ctypes.sizeof(NOTIFYICONDATA)
            data.hWnd = _state["hwnd"]
            data.uID = 1
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
            _state["added"] = False
        except Exception:
            pass
