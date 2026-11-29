"""Win32 单实例互斥锁 + 已有实例窗口唤起。"""

from __future__ import annotations

import sys
from typing import Any

from ..core.logging_setup import get_logger
from ..core.paths import single_instance_mutex_name

log = get_logger(__name__)

IS_WINDOWS = sys.platform.startswith("win")

ERROR_ALREADY_EXISTS = 183


class SingleInstance:
    """进程级单实例守卫。

    Windows 下用命名互斥量（Global\\ 前缀，跨会话也唯一）。
    非 Windows 平台退化为文件锁，便于开发期测试。
    """

    def __init__(self, name: str | None = None) -> None:
        self.name = name or single_instance_mutex_name()
        self._handle: Any = None
        self._lock_file: Any = None
        self.is_primary = True

    def acquire(self) -> bool:
        if IS_WINDOWS:
            return self._acquire_windows()
        return self._acquire_posix()

    def _acquire_windows(self) -> bool:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, True, self.name)
        last_error = ctypes.get_last_error()
        if not handle:
            log.warning("创建互斥量失败（错误码 %s），跳过单实例检查", last_error)
            return True
        self._handle = handle
        if last_error == ERROR_ALREADY_EXISTS:
            self.is_primary = False
            log.info("检测到已有实例正在运行")
            return False
        return True

    def _acquire_posix(self) -> bool:
        import fcntl

        from ..core.paths import data_dir

        path = data_dir() / ".instance.lock"
        try:
            self._lock_file = open(path, "w")
            fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.is_primary = False
            log.info("检测到已有实例正在运行（文件锁）")
            return False

    def release(self) -> None:
        if self._handle is not None:
            try:
                import ctypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.ReleaseMutex(self._handle)
                kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        if self._lock_file is not None:
            try:
                self._lock_file.close()
            except Exception:
                pass
            self._lock_file = None

    def __enter__(self) -> "SingleInstance":
        self.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def activate_existing_window(title_fragment: str = "PoE2") -> bool:
    """把已在运行的实例窗口拉到前台 —— 避免用户重复双击后「什么都没发生」。"""
    if not IS_WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        found: list[int] = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
        )

        def _enum(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value or ""
            if title_fragment.lower() in title.lower() and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
                return False
            return True

        user32.EnumWindows(WNDENUMPROC(_enum), 0)
        if not found:
            return False

        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception as exc:
        log.debug("唤起已有窗口失败：%s", exc)
        return False


def trim_working_set() -> bool:
    """调用 SetProcessWorkingSetSize(-1, -1) 把物理内存交还系统。

    最小化到托盘后调用：Python 的对象仍在，但不活跃的页会被换出，
    任务管理器里的占用会明显下降。这是省内存的关键一招。
    """
    if not IS_WINDOWS:
        return False
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.GetCurrentProcess()
        # 传 (SIZE_T)-1 表示「尽可能清空工作集」
        minimum = ctypes.c_size_t(-1).value
        maximum = ctypes.c_size_t(-1).value
        ok = bool(kernel32.SetProcessWorkingSetSize(handle, minimum, maximum))
        if ok:
            log.info("已回收工作集内存（SetProcessWorkingSetSize）")
        else:
            log.debug("SetProcessWorkingSetSize 返回失败：%s", ctypes.get_last_error())
        # 顺手也让 Python 做一次 GC
        import gc

        gc.collect()
        return ok
    except Exception as exc:
        log.debug("回收内存失败：%s", exc)
        return False


def memory_usage_mb() -> float | None:
    """当前进程物理内存占用（MB），用于界面展示效果。"""
    if not IS_WINDOWS:
        try:
            import resource

            usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            # macOS 返回字节，Linux 返回 KB
            return usage / (1024 * 1024) if sys.platform == "darwin" else usage / 1024
        except Exception:
            return None
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # 不设 restype 时 ctypes 默认按 c_int 返回，64 位下会把句柄截断，
        # GetProcessMemoryInfo 拿到错误句柄就返回 False —— 表现为「内存统计不可用」。
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)

        # Windows 7+ kernel32 直接导出了 K32GetProcessMemoryInfo，
        # 比 psapi 更稳（psapi 在部分精简系统上缺失）。
        for dll_name, func_name in (
            ("kernel32", "K32GetProcessMemoryInfo"),
            ("psapi", "GetProcessMemoryInfo"),
        ):
            try:
                dll = ctypes.WinDLL(dll_name, use_last_error=True)
                func = getattr(dll, func_name)
            except (OSError, AttributeError):
                continue
            func.restype = wintypes.BOOL
            func.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                wintypes.DWORD,
            ]
            if func(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return counters.WorkingSetSize / (1024 * 1024)
    except Exception:
        pass

    # 最后兜底：读 /proc 不适用于 Windows，用 ctypes 走 NtQuerySystemInformation
    # 太重，这里退化成 psutil（若装了）或者干脆返回 None。
    try:
        import psutil  # type: ignore

        return psutil.Process().memory_info().rss / (1024 * 1024)
    except Exception:
        pass
    return None
