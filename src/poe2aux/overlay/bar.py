"""游戏顶层零焦点悬浮条（Win32 无边框透明窗口）。

绝不抢焦点的三件套::

    WS_EX_TOPMOST     —— 始终置顶，压在游戏画面之上
    WS_EX_TOOLWINDOW  —— 不出现在 Alt+Tab 与任务栏
    WS_EX_NOACTIVATE  —— 点击时**不激活**该窗口，键盘焦点留在游戏里

再配合 ``WM_MOUSEACTIVATE`` 返回 ``MA_NOACTIVATE``，
即使玩家点「已阅」按钮，游戏也不会被切到后台 —— 这是不打断战斗的关键。

始终只显示 1 张卡片（按最低价排第 1），用 ◀ 1/N ▶ 翻看其余命中。
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.config import AppConfig
from ..core.logging_setup import get_logger

log = get_logger(__name__)

IS_WINDOWS = sys.platform.startswith("win")

# ---- 窗口风格 ----
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020

# ---- 消息 ----
WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_ERASEBKGND = 0x0014
WM_SETCURSOR = 0x0020
WM_MOUSEACTIVATE = 0x0021
WM_NCHITTEST = 0x0084
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200
WM_TIMER = 0x0113
WM_USER = 0x0400
WM_OVERLAY_UPDATE = WM_USER + 11
WM_OVERLAY_HIDE = WM_USER + 12
WM_OVERLAY_SHOW = WM_USER + 13

MA_NOACTIVATE = 3
HTCLIENT = 1

LWA_ALPHA = 0x00000002
LWA_COLORKEY = 0x00000001

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = -1

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

# ---- 绘制 ----
DT_LEFT = 0x0000
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_END_ELLIPSIS = 0x8000
DT_WORDBREAK = 0x0010

TRANSPARENT_BK = 1
OPAQUE_BK = 2

#: 蓝白金主题色（COLORREF 是 BGR 顺序）
THEME = {
    "bg": 0x1A1206,          # 深蓝黑底
    "bg_alt": 0x2A1E0C,
    "border": 0x2EA8E6,      # 亮蓝描边
    "gold": 0x28C8F5,        # 金色（BGR）
    "text": 0xF5F0EA,        # 近白
    "muted": 0xB0A89E,
    "accent": 0x5FD0FF,
    "danger": 0x4444E0,
}
THEME_HC = {
    "bg": 0x000000,
    "bg_alt": 0x101010,
    "border": 0x00FFFF,
    "gold": 0x00D7FF,
    "text": 0xFFFFFF,
    "muted": 0xD0D0D0,
    "accent": 0x00FFFF,
    "danger": 0x0000FF,
}

COLOR_KEY = 0x000001
"""用作透明色键的颜色 —— 选一个几乎不会用到的值。"""


@dataclass
class OverlayCard:
    """浮窗上显示的卡片数据。"""

    listing_id: str = ""
    title: str = ""
    price: str = ""
    seller: str = ""
    rule_name: str = ""
    mods: list[str] = field(default_factory=list)
    web_url: str = ""
    whisper: str = ""
    state: str = ""
    sort_value: float = float("inf")
    """归一化到神圣石的价格 —— 浮窗据此自行保证「第 1 张就是最低价」。"""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OverlayCard":
        price = (data.get("price") or {}).get("display") or "未标价"
        raw_sort = data.get("sort_value")
        try:
            sort_value = float(raw_sort) if raw_sort is not None else float("inf")
        except (TypeError, ValueError):
            sort_value = float("inf")
        return cls(
            listing_id=str(data.get("listing_id") or ""),
            title=str(data.get("title") or data.get("item_name") or "新命中"),
            price=price,
            seller=str(data.get("seller") or ""),
            rule_name=str(data.get("rule_name") or ""),
            mods=[str(m) for m in (data.get("mods") or [])][:3],
            web_url=str(data.get("web_url") or ""),
            whisper=str(data.get("whisper") or ""),
            state=str(data.get("state") or ""),
            sort_value=sort_value,
        )


@dataclass
class _Button:
    key: str
    left: int
    top: int
    right: int
    bottom: int
    label: str
    enabled: bool = True

    def hit(self, x: int, y: int) -> bool:
        return self.enabled and self.left <= x <= self.right and self.top <= y <= self.bottom


class OverlayBar:
    """Win32 零焦点悬浮条。

    非 Windows 平台不创建窗口，但保留完整的状态机，
    这样 Web 界面上的「浮窗预览」在开发机上也能工作。
    """

    CLASS_NAME = "PoE2AuxOverlayBar"

    def __init__(
        self,
        cfg: AppConfig,
        *,
        on_acknowledge: Callable[[str], None] | None = None,
        on_open: Callable[[str], None] | None = None,
        on_whisper: Callable[[str], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self._on_ack = on_acknowledge
        self._on_open = on_open
        self._on_whisper = on_whisper

        self._cards: list[OverlayCard] = []
        self._cursor = 0
        self._lock = threading.RLock()
        self._hwnd: int | None = None
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._buttons: list[_Button] = []
        self._visible = False
        self._last_shown = 0.0
        self._error = ""
        self._wndproc_ref: Any = None

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> bool:
        if not self.cfg.overlay.enabled:
            return False
        if not IS_WINDOWS:
            self._error = "悬浮条仅在 Windows 下可用（界面内仍可查看命中卡片）"
            log.info(self._error)
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="overlay-bar", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=4.0)
        return self._hwnd is not None

    def stop(self) -> None:
        self._stop.set()
        if IS_WINDOWS and self._hwnd:
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._hwnd = None
        self._visible = False

    def reload(self, cfg: AppConfig) -> bool:
        self.cfg = cfg
        if not IS_WINDOWS:
            return False
        was = self._thread is not None and self._thread.is_alive()
        self.stop()
        if cfg.overlay.enabled:
            return self.start()
        return not was

    # ------------------------------------------------------------------ 数据
    def set_cards(self, cards: list[dict[str, Any]]) -> None:
        """更新卡片列表。

        浮窗自己再排一次序：「始终显示按最低价排第 1 的那张」是本组件的
        硬不变量，不能依赖调用方是否已经排好。
        """
        with self._lock:
            self._cards = sorted(
                (OverlayCard.from_dict(c) for c in cards), key=lambda c: c.sort_value
            )
            # 始终回到第 1 张 —— 也就是最低价那张
            self._cursor = 0
        self._post_update()

    def push_card(self, card: dict[str, Any]) -> None:
        """插入一张卡片并立即显示它。

        热键查询结果没有价格（sort_value 为 inf），但用户刚按下热键、
        就是要看它 —— 所以这里把游标钉在新卡片上，而不是跳回最低价那张。
        """
        with self._lock:
            new = OverlayCard.from_dict(card)
            kept = [c for c in self._cards if c.listing_id != new.listing_id]
            self._cards = sorted([new, *kept], key=lambda c: c.sort_value)
            self._cursor = next(
                (i for i, c in enumerate(self._cards) if c.listing_id == new.listing_id), 0
            )
        self._post_update()

    def remove_card(self, listing_id: str) -> None:
        with self._lock:
            self._cards = [c for c in self._cards if c.listing_id != listing_id]
            if self._cursor >= len(self._cards):
                self._cursor = max(0, len(self._cards) - 1)
        self._post_update()

    def clear(self) -> None:
        with self._lock:
            self._cards = []
            self._cursor = 0
        self._post_update()

    def navigate(self, delta: int) -> dict[str, Any]:
        with self._lock:
            if not self._cards:
                return self.state()
            self._cursor = (self._cursor + delta) % len(self._cards)
        self._post_update()
        return self.state()

    def current(self) -> OverlayCard | None:
        with self._lock:
            if not self._cards:
                return None
            return self._cards[min(self._cursor, len(self._cards) - 1)]

    def state(self) -> dict[str, Any]:
        with self._lock:
            total = len(self._cards)
            card = self._cards[self._cursor] if total else None
            return {
                "platform_supported": IS_WINDOWS,
                "enabled": self.cfg.overlay.enabled,
                "running": bool(self._thread and self._thread.is_alive()),
                "visible": self._visible,
                "total": total,
                "index": self._cursor + 1 if total else 0,
                "error": self._error,
                "card": {
                    "listing_id": card.listing_id,
                    "title": card.title,
                    "price": card.price,
                    "seller": card.seller,
                    "rule_name": card.rule_name,
                    "mods": card.mods,
                    "web_url": card.web_url,
                    "whisper": card.whisper,
                    "state": card.state,
                }
                if card
                else None,
            }

    def _post_update(self) -> None:
        if not IS_WINDOWS or not self._hwnd:
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostMessageW(self._hwnd, WM_OVERLAY_UPDATE, 0, 0)
        except Exception:
            pass

    # ------------------------------------------------------------------ 窗口线程
    def _run(self) -> None:
        try:
            self._create_window()
        except Exception as exc:
            self._error = f"创建悬浮条失败：{exc}"
            log.exception("创建悬浮条失败")
            self._ready.set()
            return

        self._ready.set()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        msg = wintypes.MSG()
        while not self._stop.is_set():
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret in (0, -1):
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        log.info("悬浮条消息循环已退出")

    def _create_window(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._thread_id = kernel32.GetCurrentThreadId()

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

        self._wndproc_ref = WNDPROC(self._wndproc)
        hinst = kernel32.GetModuleHandleW(None)

        wc = WNDCLASS()
        wc.style = 0x0003  # CS_HREDRAW | CS_VREDRAW
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, 32512)  # IDC_ARROW
        wc.hbrBackground = gdi32.CreateSolidBrush(COLOR_KEY)
        wc.lpszClassName = self.CLASS_NAME

        if not user32.RegisterClassW(ctypes.byref(wc)):
            err = ctypes.get_last_error()
            if err != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                raise OSError(f"RegisterClassW 失败：{err}")

        ocfg = self.cfg.overlay
        ex_style = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED
        user32.CreateWindowExW.restype = wintypes.HWND
        hwnd = user32.CreateWindowExW(
            ex_style,
            self.CLASS_NAME,
            "PoE2 辅助台",
            WS_POPUP,
            int(ocfg.x),
            int(ocfg.y),
            int(ocfg.width),
            int(ocfg.height),
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            raise OSError(f"CreateWindowExW 失败：{ctypes.get_last_error()}")

        self._hwnd = int(hwnd)
        alpha = int(max(10, min(100, ocfg.opacity)) * 255 / 100)
        user32.SetLayeredWindowAttributes(hwnd, COLOR_KEY, alpha, LWA_ALPHA | LWA_COLORKEY)
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        user32.SetWindowPos(
            hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        )
        # 1 秒心跳：维持置顶 + 处理自动隐藏
        user32.SetTimer(hwnd, 1, 1000, None)
        self._visible = True
        self._last_shown = time.time()
        log.info("零焦点悬浮条已创建（TOPMOST|TOOLWINDOW|NOACTIVATE）")

    # ------------------------------------------------------------------ 消息处理
    def _wndproc(self, hwnd, msg, wparam, lparam):
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        if msg == WM_MOUSEACTIVATE:
            # 核心：点击浮窗绝不激活它，焦点留在游戏
            return MA_NOACTIVATE

        if msg == WM_ERASEBKGND:
            return 1  # 自己画，避免闪烁

        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0

        if msg == WM_OVERLAY_UPDATE:
            user32.InvalidateRect(hwnd, None, True)
            with self._lock:
                has_cards = bool(self._cards)
            if has_cards and not self._visible:
                user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                self._visible = True
                self._last_shown = time.time()
            return 0

        if msg == WM_OVERLAY_HIDE:
            user32.ShowWindow(hwnd, SW_HIDE)
            self._visible = False
            return 0

        if msg == WM_OVERLAY_SHOW:
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            self._visible = True
            self._last_shown = time.time()
            return 0

        if msg == WM_LBUTTONUP:
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            self._handle_click(hwnd, x, y)
            return 0

        if msg == WM_NCHITTEST:
            # 空闲穿透：没有卡片时让鼠标事件穿过去，不挡游戏操作
            with self._lock:
                empty = not self._cards
            if empty and self.cfg.overlay.click_through_idle:
                return -1  # HTTRANSPARENT
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        if msg == WM_TIMER:
            self._on_timer(hwnd)
            return 0

        if msg in (WM_CLOSE, WM_DESTROY):
            user32.KillTimer(hwnd, 1)
            user32.PostQuitMessage(0)
            return 0

        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _on_timer(self, hwnd: int) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        ocfg = self.cfg.overlay
        # 游戏切换全屏/分辨率时可能把我们挤下去，定期重置置顶
        if ocfg.always_on_top and self._visible:
            user32.SetWindowPos(
                hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
            )
        if ocfg.auto_hide_seconds > 0 and self._visible:
            with self._lock:
                empty = not self._cards
            if empty and time.time() - self._last_shown > ocfg.auto_hide_seconds:
                user32.ShowWindow(hwnd, SW_HIDE)
                self._visible = False

    def _handle_click(self, hwnd: int, x: int, y: int) -> None:
        for button in list(self._buttons):
            if not button.hit(x, y):
                continue
            card = self.current()
            if button.key == "ack" and card is not None:
                if self._on_ack is not None:
                    self._on_ack(card.listing_id)
                self.remove_card(card.listing_id)
            elif button.key == "open" and card is not None:
                if self._on_open is not None:
                    self._on_open(card.web_url)
            elif button.key == "whisper" and card is not None:
                if self._on_whisper is not None:
                    self._on_whisper(card.whisper)
            elif button.key == "prev":
                self.navigate(-1)
            elif button.key == "next":
                self.navigate(1)
            return

    # ------------------------------------------------------------------ 绘制
    def _paint(self, hwnd: int) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            width, height = rect.right, rect.bottom
            theme = THEME_HC if self.cfg.overlay.high_contrast else THEME

            # 底板 + 描边
            bg_brush = gdi32.CreateSolidBrush(theme["bg"])
            user32.FillRect(hdc, ctypes.byref(rect), bg_brush)
            gdi32.DeleteObject(bg_brush)
            self._draw_border(gdi32, hdc, 0, 0, width, height, theme["border"])

            font_size = max(10, int(self.cfg.overlay.font_size))
            font = self._make_font(gdi32, font_size, bold=False)
            font_bold = self._make_font(gdi32, font_size + 3, bold=True)
            font_small = self._make_font(gdi32, max(9, font_size - 2), bold=False)

            gdi32.SetBkMode(hdc, TRANSPARENT_BK)
            self._buttons = []

            with self._lock:
                total = len(self._cards)
                card = self._cards[self._cursor] if total else None

            pad = 10
            if card is None:
                gdi32.SelectObject(hdc, font)
                gdi32.SetTextColor(hdc, theme["muted"])
                self._text(user32, hdc, "监控中 · 暂无命中", pad, pad, width - pad * 2, height - pad * 2,
                           DT_CENTER | DT_VCENTER | DT_SINGLELINE)
            else:
                # 第 1 行：价格（金色加粗）+ 标题
                gdi32.SelectObject(hdc, font_bold)
                gdi32.SetTextColor(hdc, theme["gold"])
                price_w = min(150, width // 3)
                self._text(user32, hdc, card.price, pad, pad, price_w, font_size + 8,
                           DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

                gdi32.SelectObject(hdc, font)
                gdi32.SetTextColor(hdc, theme["text"])
                self._text(user32, hdc, card.title, pad + price_w + 6, pad + 2,
                           width - pad * 2 - price_w - 6, font_size + 6,
                           DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

                # 第 2 行：规则 / 卖家 / 状态
                gdi32.SelectObject(hdc, font_small)
                gdi32.SetTextColor(hdc, theme["muted"])
                meta_bits = [b for b in (card.rule_name, card.seller) if b]
                if card.state == "polling":
                    meta_bits.append("轮询兜底")
                elif card.state == "live":
                    meta_bits.append("Live")
                meta = " · ".join(meta_bits)
                y2 = pad + font_size + 12
                self._text(user32, hdc, meta, pad, y2, width - pad * 2, font_size + 4,
                           DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

                # 第 3 行：词缀摘要
                if card.mods:
                    gdi32.SetTextColor(hdc, theme["accent"])
                    y3 = y2 + font_size + 4
                    self._text(user32, hdc, " | ".join(card.mods), pad, y3,
                               width - pad * 2, font_size + 4,
                               DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

            # 底部按钮行
            self._draw_buttons(user32, gdi32, hdc, width, height, theme, font_small, total)

            for obj in (font, font_bold, font_small):
                gdi32.DeleteObject(obj)
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))

    def _draw_buttons(
        self, user32, gdi32, hdc, width: int, height: int, theme: dict[str, int], font, total: int
    ) -> None:
        bar_h = 26
        top = height - bar_h - 6
        x = 10

        def _button(key: str, label: str, w: int, enabled: bool = True) -> None:
            nonlocal x
            rect = wintypes.RECT(x, top, x + w, top + bar_h)
            brush = gdi32.CreateSolidBrush(theme["bg_alt"] if enabled else theme["bg"])
            user32.FillRect(hdc, ctypes.byref(rect), brush)
            gdi32.DeleteObject(brush)
            self._draw_border(gdi32, hdc, x, top, w, bar_h, theme["border"] if enabled else theme["muted"])
            gdi32.SelectObject(hdc, font)
            gdi32.SetTextColor(hdc, theme["text"] if enabled else theme["muted"])
            self._text(user32, hdc, label, x, top, w, bar_h, DT_CENTER | DT_VCENTER | DT_SINGLELINE)
            self._buttons.append(_Button(key, x, top, x + w, top + bar_h, label, enabled))
            x += w + 6

        has = total > 0
        _button("ack", "已阅", 54, has)
        _button("open", "直达市集", 78, has)
        _button("whisper", "复制密语", 78, has)

        # 右侧分页：◀ 1/N ▶
        if total > 1:
            nav_w = 26
            page_w = 56
            right = width - 10
            with self._lock:
                index = self._cursor + 1
            nx = right - nav_w
            rect = wintypes.RECT(nx, top, nx + nav_w, top + bar_h)
            brush = gdi32.CreateSolidBrush(theme["bg_alt"])
            user32.FillRect(hdc, ctypes.byref(rect), brush)
            gdi32.DeleteObject(brush)
            self._draw_border(gdi32, hdc, nx, top, nav_w, bar_h, theme["border"])
            gdi32.SetTextColor(hdc, theme["text"])
            self._text(user32, hdc, "▶", nx, top, nav_w, bar_h, DT_CENTER | DT_VCENTER | DT_SINGLELINE)
            self._buttons.append(_Button("next", nx, top, nx + nav_w, top + bar_h, "▶"))

            px = nx - page_w
            gdi32.SetTextColor(hdc, theme["gold"])
            self._text(user32, hdc, f"{index}/{total}", px, top, page_w, bar_h,
                       DT_CENTER | DT_VCENTER | DT_SINGLELINE)

            bx = px - nav_w
            rect = wintypes.RECT(bx, top, bx + nav_w, top + bar_h)
            brush = gdi32.CreateSolidBrush(theme["bg_alt"])
            user32.FillRect(hdc, ctypes.byref(rect), brush)
            gdi32.DeleteObject(brush)
            self._draw_border(gdi32, hdc, bx, top, nav_w, bar_h, theme["border"])
            gdi32.SetTextColor(hdc, theme["text"])
            self._text(user32, hdc, "◀", bx, top, nav_w, bar_h, DT_CENTER | DT_VCENTER | DT_SINGLELINE)
            self._buttons.append(_Button("prev", bx, top, bx + nav_w, top + bar_h, "◀"))

    @staticmethod
    def _draw_border(gdi32, hdc, x: int, y: int, w: int, h: int, color: int) -> None:
        pen = gdi32.CreatePen(0, 1, color)
        old_pen = gdi32.SelectObject(hdc, pen)
        old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(5))  # NULL_BRUSH
        gdi32.Rectangle(hdc, x, y, x + w, y + h)
        gdi32.SelectObject(hdc, old_pen)
        gdi32.SelectObject(hdc, old_brush)
        gdi32.DeleteObject(pen)

    @staticmethod
    def _make_font(gdi32, size: int, *, bold: bool):
        return gdi32.CreateFontW(
            -size, 0, 0, 0, 700 if bold else 400, 0, 0, 0,
            1,  # DEFAULT_CHARSET -> 支持中文
            0, 0, 5, 0,  # CLEARTYPE_QUALITY
            "Microsoft YaHei UI",
        )

    @staticmethod
    def _text(user32, hdc, text: str, x: int, y: int, w: int, h: int, flags: int) -> None:
        rect = wintypes.RECT(x, y, x + w, y + h)
        user32.DrawTextW(hdc, text, -1, ctypes.byref(rect), flags)

    # ------------------------------------------------------------------ 控制
    def show(self) -> None:
        if IS_WINDOWS and self._hwnd:
            ctypes.WinDLL("user32").PostMessageW(self._hwnd, WM_OVERLAY_SHOW, 0, 0)

    def hide(self) -> None:
        if IS_WINDOWS and self._hwnd:
            ctypes.WinDLL("user32").PostMessageW(self._hwnd, WM_OVERLAY_HIDE, 0, 0)

    def move(self, x: int, y: int) -> None:
        if not IS_WINDOWS or not self._hwnd:
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowPos(
            self._hwnd, HWND_TOPMOST, int(x), int(y), 0, 0, SWP_NOSIZE | SWP_NOACTIVATE
        )

    def resize(self, width: int, height: int) -> None:
        if not IS_WINDOWS or not self._hwnd:
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowPos(
            self._hwnd, HWND_TOPMOST, 0, 0, int(width), int(height), SWP_NOMOVE | SWP_NOACTIVATE
        )

    def set_opacity(self, opacity: int) -> None:
        if not IS_WINDOWS or not self._hwnd:
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        alpha = int(max(10, min(100, opacity)) * 255 / 100)
        user32.SetLayeredWindowAttributes(self._hwnd, COLOR_KEY, alpha, LWA_ALPHA | LWA_COLORKEY)
