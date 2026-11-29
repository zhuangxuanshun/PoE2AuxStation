"""全局热键：Win32 RegisterHotKey + 独立消息循环线程。

为什么用 RegisterHotKey 而不是键盘钩子：
  * 它是系统级的公开 API，由系统分发事件，**不监听其他按键**，
    不会被反作弊视为键盘记录器；
  * 不需要注入、不需要管理员权限；
  * 热键被其他程序占用时会明确失败，可以提示用户换键。

实现细节：RegisterHotKey 要求注册与消息循环在同一线程，
因此这里起一个专用线程跑 GetMessage 循环。
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.logging_setup import get_logger

log = get_logger(__name__)

IS_WINDOWS = sys.platform.startswith("win")

# 修饰键掩码
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_MODIFIER_NAMES: dict[str, int] = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "cmd": MOD_WIN,
    "super": MOD_WIN,
}

#: 虚拟键码表（覆盖常用键）
_VK_MAP: dict[str, int] = {
    **{chr(c): c for c in range(0x41, 0x5B)},  # A-Z
    **{str(d): 0x30 + d for d in range(10)},  # 0-9
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B,
    "escape": 0x1B, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25,
    "right": 0x27, "backspace": 0x08, "`": 0xC0, "-": 0xBD, "=": 0xBB,
    "[": 0xDB, "]": 0xDD, "\\": 0xDC, ";": 0xBA, "'": 0xDE, ",": 0xBC,
    ".": 0xBE, "/": 0xBF, "numpad0": 0x60, "numpad1": 0x61, "numpad2": 0x62,
    "numpad3": 0x63, "numpad4": 0x64, "numpad5": 0x65, "numpad6": 0x66,
    "numpad7": 0x67, "numpad8": 0x68, "numpad9": 0x69,
}


@dataclass
class HotkeySpec:
    """解析后的热键。"""

    action: str
    combo: str
    modifiers: int
    vk: int
    hotkey_id: int = 0
    registered: bool = False
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "combo": self.combo,
            "registered": self.registered,
            "error": self.error,
        }


def parse_combo(combo: str) -> tuple[int, int] | None:
    """把 ``Alt+W`` 解析为 (modifiers, vk)。"""
    if not combo or not combo.strip():
        return None
    parts = [p.strip().lower() for p in combo.replace(" ", "").split("+") if p.strip()]
    if not parts:
        return None
    modifiers = 0
    key: str | None = None
    for part in parts:
        if part in _MODIFIER_NAMES:
            modifiers |= _MODIFIER_NAMES[part]
        else:
            key = part
    if key is None:
        return None
    vk = _VK_MAP.get(key) or _VK_MAP.get(key.upper())
    if vk is None and len(key) == 1:
        vk = ord(key.upper())
    if vk is None:
        return None
    # MOD_NOREPEAT：按住不放只触发一次，避免连发刷爆查询
    return modifiers | MOD_NOREPEAT, vk


def is_poe_foreground() -> bool:
    """当前前台窗口是否为 PoE2。

    用于「仅在游戏前台生效」—— 避免在浏览器里按 Alt+W 被误触发。
    """
    if not IS_WINDOWS:
        return True
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = (buf.value or "").strip().lower()
        if not title:
            return False
        return any(
            marker in title
            for marker in ("path of exile 2", "path of exile", "流放之路", "poe2", "pathofexile")
        )
    except Exception:
        return True  # 判断失败时放行，不要让用户的热键彻底失灵


class HotkeyManager:
    """全局热键管理器（Windows）。非 Windows 平台降级为可手动触发的空壳。"""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._specs: dict[int, HotkeySpec] = {}
        self._handlers: dict[str, Callable[[], None]] = {}
        self._thread_id: int | None = None
        self._lock = threading.RLock()
        self._only_when_foreground = True
        self._last_error = ""
        self._pending: list[tuple[str, str]] = []

    # ------------------------------------------------------------------ 注册
    def register(self, action: str, combo: str, handler: Callable[[], None]) -> None:
        """登记一个动作（需在 start() 前或会触发重启）。"""
        with self._lock:
            self._handlers[action] = handler
            self._pending = [(a, c) for a, c in self._pending if a != action]
            self._pending.append((action, combo))

    def set_foreground_only(self, value: bool) -> None:
        self._only_when_foreground = value

    def start(self) -> bool:
        if not IS_WINDOWS:
            log.info("非 Windows 平台：全局热键不可用（可用界面按钮手动触发同样功能）")
            self._last_error = "全局热键仅在 Windows 下可用"
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="hotkey-loop", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return any(s.registered for s in self._specs.values())

    def stop(self) -> None:
        if not IS_WINDOWS or self._thread is None:
            return
        self._stop.set()
        # 用 PostThreadMessage 唤醒 GetMessage 循环
        if self._thread_id is not None:
            try:
                import ctypes

                ctypes.WinDLL("user32", use_last_error=True).PostThreadMessageW(
                    self._thread_id, WM_QUIT, 0, 0
                )
            except Exception:
                pass
        self._thread.join(timeout=2.0)
        self._thread = None

    def restart(self) -> bool:
        self.stop()
        return self.start()

    # ------------------------------------------------------------------ 消息循环
    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._thread_id = kernel32.GetCurrentThreadId()

        with self._lock:
            pending = list(self._pending)
            self._specs = {}

        next_id = 1
        for action, combo in pending:
            parsed = parse_combo(combo)
            if parsed is None:
                log.warning("热键 %s 的组合 %r 无法解析", action, combo)
                self._specs[next_id] = HotkeySpec(
                    action=action, combo=combo, modifiers=0, vk=0, hotkey_id=next_id,
                    error="组合无法解析",
                )
                next_id += 1
                continue
            modifiers, vk = parsed
            spec = HotkeySpec(
                action=action, combo=combo, modifiers=modifiers, vk=vk, hotkey_id=next_id
            )
            if user32.RegisterHotKey(None, next_id, modifiers, vk):
                spec.registered = True
                log.info("已注册全局热键 %s = %s", action, combo)
            else:
                err = ctypes.get_last_error()
                spec.error = f"注册失败（错误码 {err}），可能已被其他程序占用"
                log.warning("热键 %s (%s) 注册失败：%s", action, combo, spec.error)
            self._specs[next_id] = spec
            next_id += 1

        self._ready.set()

        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == WM_HOTKEY:
                    self._dispatch(int(msg.wParam))
        finally:
            for hotkey_id, spec in self._specs.items():
                if spec.registered:
                    try:
                        user32.UnregisterHotKey(None, hotkey_id)
                    except Exception:
                        pass
            log.info("热键消息循环已退出")

    def _dispatch(self, hotkey_id: int) -> None:
        spec = self._specs.get(hotkey_id)
        if spec is None:
            return
        if self._only_when_foreground and not is_poe_foreground():
            log.debug("热键 %s 触发，但 PoE2 不在前台，已忽略", spec.action)
            return
        handler = self._handlers.get(spec.action)
        if handler is None:
            return
        # 处理逻辑可能较慢（网络/解析），放到独立线程避免堵住消息循环
        threading.Thread(
            target=_safe_call, args=(handler, spec.action), name=f"hotkey-{spec.action}", daemon=True
        ).start()

    # ------------------------------------------------------------------ 状态
    def trigger(self, action: str) -> bool:
        """手动触发（界面按钮 / 非 Windows 平台使用）。"""
        handler = self._handlers.get(action)
        if handler is None:
            return False
        _safe_call(handler, action)
        return True

    def status(self) -> dict[str, Any]:
        with self._lock:
            specs = [s.as_dict() for s in self._specs.values()]
            if not specs:
                specs = [
                    {"action": a, "combo": c, "registered": False, "error": self._last_error}
                    for a, c in self._pending
                ]
        return {
            "platform_supported": IS_WINDOWS,
            "running": bool(self._thread and self._thread.is_alive()),
            "only_when_foreground": self._only_when_foreground,
            "hotkeys": specs,
            "last_error": self._last_error,
        }


def _safe_call(handler: Callable[[], None], action: str) -> None:
    try:
        handler()
    except Exception:
        log.exception("热键动作 %s 执行失败", action)
