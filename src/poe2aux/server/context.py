"""应用上下文：六大模块的生命周期与依赖装配。"""

from __future__ import annotations

import asyncio
import threading
import time
import webbrowser
from typing import Any

from ..catalog.index import CatalogIndex, ensure_index, get_index
from ..core.config import AppConfig, ConfigStore, get_store
from ..core.logging_setup import get_logger, setup_logging
from ..gold.flipper import FlipperService
from ..gold.rates import RateService
from ..hotkey.service import HotkeyService
from ..notify.notifier import Notifier
from ..overlay.bar import OverlayBar
from ..trade.client import TradeClient
from ..trade.monitor import MonitorEngine
from ..trade.rate_limiter import RateLimiterRegistry

log = get_logger(__name__)


class EventBus:
    """SSE 事件总线：多订阅者、有界队列、慢消费者丢弃最旧事件。"""

    def __init__(self, maxsize: int = 256) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._lock = threading.Lock()
        self._maxsize = maxsize
        self._loop: asyncio.AbstractEventLoop | None = None
        self._history: list[dict[str, Any]] = []

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._maxsize)
        with self._lock:
            self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(queue)

    def publish(self, event: dict[str, Any]) -> None:
        """线程安全发布（热键/浮窗线程也会调用）。"""
        payload = dict(event)
        payload.setdefault("ts", time.time())
        with self._lock:
            self._history.append(payload)
            del self._history[:-50]
            queues = list(self._subscribers)

        loop = self._loop
        if loop is None or loop.is_closed():
            return
        for queue in queues:
            try:
                loop.call_soon_threadsafe(self._put, queue, payload)
            except RuntimeError:
                pass

    @staticmethod
    def _put(queue: asyncio.Queue[dict[str, Any]], payload: dict[str, Any]) -> None:
        try:
            queue.put_nowait(payload)
        except asyncio.QueueFull:
            # 慢消费者：丢最旧的一条，保证最新状态能到
            try:
                queue.get_nowait()
                queue.put_nowait(payload)
            except Exception:
                pass

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history[-limit:])


class AppContext:
    """全局应用上下文。"""

    def __init__(self, store: ConfigStore | None = None) -> None:
        self.store = store or get_store()
        setup_logging(self.store.config.log_level)
        self.bus = EventBus()
        self.limiters = RateLimiterRegistry(self.cfg.rate_limit)
        self.trade_client = TradeClient(self.cfg, self.limiters)
        self.index: CatalogIndex = get_index(self.cfg)
        self.monitor = MonitorEngine(self.cfg, self.trade_client)
        self.rate_service = RateService(self.cfg)
        self.flipper = FlipperService(self.cfg, self.rate_service)
        self.notifier = Notifier(self.cfg)
        self.overlay = OverlayBar(
            self.cfg,
            on_acknowledge=self._overlay_ack,
            on_open=self._overlay_open,
            on_whisper=self._overlay_whisper,
        )
        self.hotkeys = HotkeyService(self.cfg, self.index, on_result=self._hotkey_result)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._started = False
        self._catalog_task: asyncio.Task[None] | None = None

        self.monitor.subscribe(self._on_monitor_event)
        self.store.subscribe(self._on_config_changed)

    @property
    def cfg(self) -> AppConfig:
        return self.store.config

    # ------------------------------------------------------------------ 生命周期
    async def startup(self) -> None:
        if self._started:
            return
        self._started = True
        self._loop = asyncio.get_running_loop()
        self.bus.bind_loop(self._loop)
        self.hotkeys.bind_loop(self._loop)

        # 词库在后台加载，不堵住界面首屏
        self._catalog_task = asyncio.create_task(self._load_catalog(), name="catalog-load")

        self.hotkeys.start()
        self.overlay.start()
        await self.monitor.start()

        # 汇率预热
        asyncio.create_task(self._warm_rates(), name="rates-warm")
        log.info("应用上下文已启动")

    async def shutdown(self) -> None:
        if not self._started:
            return
        self._started = False
        if self._catalog_task is not None:
            self._catalog_task.cancel()
        await self.monitor.stop()
        self.hotkeys.stop()
        self.overlay.stop()
        await self.trade_client.aclose()
        try:
            from ..overlay.tray_toast import cleanup

            cleanup()
        except Exception:
            pass
        log.info("应用上下文已关闭")

    async def _load_catalog(self) -> None:
        try:
            self.bus.publish({"type": "catalog_loading"})
            await ensure_index(self.cfg)
            stats = self.index.stats_info.as_dict()
            # 把实时汇率喂给价格归一化器，让跨币种比价更准
            self.bus.publish({"type": "catalog_ready", "stats": stats})
            log.info("词库就绪：%s 物品 / %s 词缀", stats["items"], stats["stats"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("词库加载失败")
            self.bus.publish({"type": "catalog_error", "error": str(exc)})

    async def _warm_rates(self) -> None:
        try:
            book = await self.rate_service.ensure()
            self.trade_client.normalizer.update(book.as_rate_map())
            self.bus.publish(
                {"type": "rates_ready", "gold_per_divine": book.gold_per_divine()}
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("汇率预热失败：%s", exc)

    # ------------------------------------------------------------------ 事件
    async def _on_monitor_event(self, event: dict[str, Any]) -> None:
        """监控事件 -> 浮窗 + 提示音 + SSE。"""
        kind = event.get("type")

        if kind == "hits":
            cards = event.get("cards") or []
            all_cards = await self.monitor.cards(limit=50)
            self.overlay.set_cards(all_cards)
            if cards:
                await self.notifier.notify_hit(
                    cards[0],
                    sound=bool(event.get("notify_sound", True)),
                    discord=bool(event.get("notify_discord", False)),
                )
        elif kind in {"acknowledged", "acknowledged_all"}:
            all_cards = await self.monitor.cards(limit=50)
            self.overlay.set_cards(all_cards)

        self.bus.publish(event)

    def _overlay_ack(self, listing_id: str) -> None:
        """浮窗「已阅」—— 从 Win32 线程回到事件循环。"""
        if self._loop is None or not listing_id:
            return
        asyncio.run_coroutine_threadsafe(self.monitor.acknowledge(listing_id), self._loop)

    def _overlay_open(self, url: str) -> None:
        if not url:
            return
        try:
            webbrowser.open(url, new=2)
        except Exception as exc:
            log.warning("打开市集失败：%s", exc)

    def _overlay_whisper(self, whisper: str) -> None:
        if whisper:
            self.hotkeys.copy_whisper(whisper)
            self.bus.publish({"type": "whisper_copied", "whisper": whisper})

    def _hotkey_result(self, record: Any) -> None:
        payload = record.as_dict() if hasattr(record, "as_dict") else dict(record)
        self.bus.publish({"type": "hotkey_result", "record": payload})
        if payload.get("ok") and self.cfg.hotkey.show_in_overlay:
            item = payload.get("item") or {}
            targets = payload.get("targets") or {}
            self.overlay.push_card(
                {
                    "listing_id": f"hotkey:{int(time.time() * 1000)}",
                    "title": item.get("display_name") or "热键查询",
                    "price": {"display": item.get("defence_label") or "—"},
                    "seller": item.get("base_type") or "",
                    "rule_name": "热键查询",
                    "mods": (item.get("explicit_mods") or [])[:3],
                    "web_url": (targets.get("modifiers") or {}).get("url", ""),
                    "whisper": "",
                    "state": "hotkey",
                }
            )

    def _on_config_changed(self, old: AppConfig, new: AppConfig) -> None:
        """配置热更新：按变更的小节分别重启对应模块。"""
        if self._loop is None:
            return

        def _reload() -> None:
            try:
                if old.network != new.network or old.trade != new.trade:
                    self.trade_client.update_config(new)
                if old.rate_limit != new.rate_limit:
                    self.limiters.update_config(new.rate_limit)
                if old.catalog != new.catalog:
                    self.index.cfg = new.catalog
                if old.gold != new.gold:
                    self.flipper.update_config(new)
                if old.notify != new.notify:
                    self.notifier.update_config(new)
                if old.hotkey != new.hotkey:
                    self.hotkeys.reload(new)
                if old.overlay != new.overlay:
                    self.overlay.reload(new)
                if old.trade != new.trade or old.network != new.network:
                    asyncio.run_coroutine_threadsafe(self.monitor.reload(new), self._loop)
                self.bus.publish({"type": "config_changed"})
            except Exception:
                log.exception("配置热更新失败")

        threading.Thread(target=_reload, name="config-reload", daemon=True).start()

    # ------------------------------------------------------------------ 状态
    def status(self) -> dict[str, Any]:
        return {
            "monitor": self.monitor.status(),
            "hotkey": self.hotkeys.status(),
            "overlay": self.overlay.state(),
            "catalog": self.index.stats_info.as_dict(),
            "sse_subscribers": self.bus.subscriber_count,
            "config_version": self.cfg.version,
        }


_context: AppContext | None = None
_context_lock = threading.Lock()


def get_context() -> AppContext:
    global _context
    with _context_lock:
        if _context is None:
            _context = AppContext()
        return _context
