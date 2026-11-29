"""pystray 托盘：最小化后驻留，并在进托盘时回收内存。"""

from __future__ import annotations

import threading
from typing import Any, Callable

from ..core.logging_setup import get_logger
from .single_instance import memory_usage_mb, trim_working_set

log = get_logger(__name__)


def make_icon_image(size: int = 64):
    """程序化绘制托盘图标（蓝白金），避免打包额外的图片资源。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = 3
    # 深蓝圆底 + 金色描边
    d.ellipse([pad, pad, size - pad, size - pad], fill=(17, 34, 64, 255), outline=(232, 185, 97, 255), width=3)
    # 中间的「P2」字形：用两笔几何图形表达，避免依赖字体
    cx, cy = size / 2, size / 2
    d.rectangle([cx - 13, cy - 15, cx - 8, cy + 15], fill=(95, 168, 255, 255))
    d.ellipse([cx - 14, cy - 16, cx + 4, cy + 2], outline=(95, 168, 255, 255), width=5)
    d.line([cx + 6, cy + 4, cx + 15, cy + 4], fill=(232, 185, 97, 255), width=4)
    d.line([cx + 15, cy + 4, cx + 15, cy + 14], fill=(232, 185, 97, 255), width=4)
    d.line([cx + 6, cy + 14, cx + 15, cy + 14], fill=(232, 185, 97, 255), width=4)
    return img


class TrayIcon:
    """托盘图标。pystray 要求在独立线程里跑自己的循环。"""

    def __init__(
        self,
        *,
        on_show: Callable[[], None],
        on_quit: Callable[[], None],
        on_toggle_overlay: Callable[[], None] | None = None,
        on_ack_all: Callable[[], None] | None = None,
        title: str = "PoE2 国际服全能辅助台",
    ) -> None:
        self._on_show = on_show
        self._on_quit = on_quit
        self._on_toggle_overlay = on_toggle_overlay
        self._on_ack_all = on_ack_all
        self.title = title
        self._icon: Any = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        try:
            import pystray
        except ImportError:
            log.warning("pystray 不可用，托盘功能关闭")
            return False

        try:
            image = make_icon_image()
        except Exception as exc:
            log.warning("绘制托盘图标失败：%s", exc)
            return False

        def _menu():
            items = [
                pystray.MenuItem("显示主界面", lambda: self._safe(self._on_show), default=True),
            ]
            if self._on_ack_all is not None:
                items.append(pystray.MenuItem("全部标记已阅", lambda: self._safe(self._on_ack_all)))
            if self._on_toggle_overlay is not None:
                items.append(pystray.MenuItem("切换悬浮条", lambda: self._safe(self._on_toggle_overlay)))
            items.extend([
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    lambda _: f"内存占用：{_mem_text()}",
                    lambda: self._safe(self.trim_memory),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出", lambda: self._safe(self._on_quit)),
            ])
            return pystray.Menu(*items)

        self._icon = pystray.Icon("poe2aux", image, self.title, _menu())
        self._thread = threading.Thread(target=self._run, name="tray-icon", daemon=True)
        self._thread.start()
        log.info("托盘图标已启动")
        return True

    def _run(self) -> None:
        try:
            self._icon.run()
        except Exception:
            log.exception("托盘循环异常退出")

    @staticmethod
    def _safe(fn: Callable[[], None] | None) -> None:
        if fn is None:
            return
        try:
            fn()
        except Exception:
            log.exception("托盘菜单回调失败")

    def trim_memory(self) -> None:
        before = memory_usage_mb()
        trim_working_set()
        after = memory_usage_mb()
        if before and after:
            log.info("内存回收：%.1f MB -> %.1f MB", before, after)
        self.notify(f"内存已回收：{after:.0f} MB" if after else "内存已回收")

    def notify(self, message: str, title: str | None = None) -> None:
        if self._icon is None:
            return
        try:
            self._icon.notify(message, title or self.title)
        except Exception:
            log.debug("托盘通知失败", exc_info=True)

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None


def _mem_text() -> str:
    mb = memory_usage_mb()
    return f"{mb:.0f} MB（点击回收）" if mb else "点击回收"
