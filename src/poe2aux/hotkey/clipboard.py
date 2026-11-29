"""剪贴板读取：SendInput 模拟 Ctrl+C + 自动还原原剪贴板内容。

合规性说明：全程只用公开的 Win32 用户态输入/剪贴板 API，
不读写游戏进程内存、不注入 DLL、不挂钩游戏。等价于玩家自己按 Ctrl+C。

非 Windows 平台走降级实现（仅读系统剪贴板，不模拟按键），
这样界面与解析逻辑在开发机上也能完整测试。
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Any

from ..core.logging_setup import get_logger

log = get_logger(__name__)

IS_WINDOWS = sys.platform.startswith("win")

# Win32 常量
_VK_CONTROL = 0x11
_VK_C = 0x43
_KEYEVENTF_KEYUP = 0x0002
_INPUT_KEYBOARD = 1
_CF_UNICODETEXT = 13


@dataclass
class ClipboardResult:
    text: str
    ok: bool
    restored: bool = False
    error: str = ""
    elapsed_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "restored": self.restored,
            "error": self.error,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "length": len(self.text),
        }


# --------------------------------------------------------------------------- Win32
def _win_read_clipboard() -> str:
    import win32clipboard  # type: ignore

    for attempt in range(6):
        try:
            win32clipboard.OpenClipboard()
        except Exception:
            # 剪贴板可能被其他进程短暂占用
            time.sleep(0.03 * (attempt + 1))
            continue
        try:
            if win32clipboard.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                data = win32clipboard.GetClipboardData(_CF_UNICODETEXT)
                return str(data or "")
            return ""
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:
                pass
    return ""


def _win_write_clipboard(text: str) -> bool:
    import win32clipboard  # type: ignore

    for attempt in range(6):
        try:
            win32clipboard.OpenClipboard()
        except Exception:
            time.sleep(0.03 * (attempt + 1))
            continue
        try:
            win32clipboard.EmptyClipboard()
            if text:
                win32clipboard.SetClipboardData(_CF_UNICODETEXT, text)
            return True
        except Exception as exc:
            log.debug("写回剪贴板失败：%s", exc)
            return False
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:
                pass
    return False


def _win_send_ctrl_c() -> None:
    """用 SendInput 发送 Ctrl+C。

    比 keybd_event 更可靠：SendInput 的事件会进入同一输入队列，
    不会被游戏的原始输入处理顺序打乱。
    """
    import ctypes
    from ctypes import wintypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", INPUT_UNION)]

    def _key(vk: int, keyup: bool) -> INPUT:
        return INPUT(
            type=_INPUT_KEYBOARD,
            union=INPUT_UNION(
                ki=KEYBDINPUT(
                    wVk=vk,
                    wScan=0,
                    dwFlags=_KEYEVENTF_KEYUP if keyup else 0,
                    time=0,
                    dwExtraInfo=None,
                )
            ),
        )

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    events = [
        _key(_VK_CONTROL, False),
        _key(_VK_C, False),
        _key(_VK_C, True),
        _key(_VK_CONTROL, True),
    ]
    array = (INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), array, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise OSError(f"SendInput 仅发送 {sent}/{len(events)} 个事件")


def _win_release_modifiers() -> None:
    """清掉可能仍被按住的 Alt/Ctrl/Shift。

    热键本身是 Alt+W —— 触发瞬间 Alt 还是按下状态。
    若不先松开 Alt，游戏收到的会是 Ctrl+Alt+C 而不是 Ctrl+C，复制就失败。
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for vk in (0x12, 0x11, 0x10):  # ALT, CTRL, SHIFT
        if user32.GetAsyncKeyState(vk) & 0x8000:
            user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)


def read_item_clipboard(*, wait_ms: int = 220, restore: bool = True) -> ClipboardResult:
    """模拟 Ctrl+C 读取游戏中鼠标悬停的物品，并还原原剪贴板。"""
    started = time.perf_counter()

    if not IS_WINDOWS:
        text = _fallback_read()
        return ClipboardResult(
            text=text,
            ok=bool(text),
            restored=False,
            error="" if text else "非 Windows 平台：仅能读取系统剪贴板，无法模拟按键",
            elapsed_ms=(time.perf_counter() - started) * 1000,
        )

    original = ""
    restored = False
    try:
        original = _win_read_clipboard()
    except Exception as exc:
        log.debug("读取原剪贴板失败：%s", exc)

    try:
        _win_release_modifiers()
        # 极短延迟，确保修饰键的 keyup 先被游戏处理
        time.sleep(0.02)
        _win_send_ctrl_c()
    except Exception as exc:
        return ClipboardResult(
            text="",
            ok=False,
            error=f"模拟 Ctrl+C 失败：{exc}",
            elapsed_ms=(time.perf_counter() - started) * 1000,
        )

    # 轮询等待游戏写入剪贴板（比固定 sleep 更快响应）
    deadline = time.perf_counter() + max(0.05, wait_ms / 1000.0)
    text = ""
    while time.perf_counter() < deadline:
        time.sleep(0.02)
        try:
            current = _win_read_clipboard()
        except Exception:
            continue
        if current and current != original:
            text = current
            break

    if restore and original:
        try:
            restored = _win_write_clipboard(original)
        except Exception as exc:
            log.debug("还原剪贴板失败：%s", exc)

    elapsed = (time.perf_counter() - started) * 1000
    if not text:
        return ClipboardResult(
            text="",
            ok=False,
            restored=restored,
            error="未读到物品文本：请把鼠标悬停在游戏内物品上再按热键",
            elapsed_ms=elapsed,
        )
    return ClipboardResult(text=text, ok=True, restored=restored, elapsed_ms=elapsed)


def _fallback_read() -> str:
    """非 Windows 平台读剪贴板（开发期便利）。"""
    if sys.platform == "darwin":
        try:
            import subprocess

            out = subprocess.run(["pbpaste"], capture_output=True, timeout=3)
            return out.stdout.decode("utf-8", errors="replace")
        except Exception:
            return ""
    try:
        import subprocess

        out = subprocess.run(["xclip", "-selection", "clipboard", "-o"], capture_output=True, timeout=3)
        return out.stdout.decode("utf-8", errors="replace")
    except Exception:
        return ""


def set_clipboard(text: str) -> bool:
    """写入剪贴板（「复制密语」按钮用）。"""
    if IS_WINDOWS:
        try:
            return _win_write_clipboard(text)
        except Exception as exc:
            log.warning("写剪贴板失败：%s", exc)
            return False
    if sys.platform == "darwin":
        try:
            import subprocess

            proc = subprocess.run(["pbcopy"], input=text.encode("utf-8"), timeout=3)
            return proc.returncode == 0
        except Exception:
            return False
    return False
