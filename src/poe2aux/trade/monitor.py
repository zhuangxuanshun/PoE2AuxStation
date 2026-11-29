"""监控引擎：编排 Live/轮询 worker、去重、排序、事件分发。"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..core.config import AppConfig
from ..core.logging_setup import get_logger
from .client import TradeClient
from .listings import Listing, dedupe_listings, sort_listings
from .live import LiveSearchWorker, LiveState
from .rules import MonitorRule, RuleStore, SeenStore

log = get_logger(__name__)

EventSink = Callable[[dict[str, Any]], Awaitable[None]] | Callable[[dict[str, Any]], None]


@dataclass
class HitCard:
    """推给浮窗/界面的一张命中卡片（已排序、已去重）。"""

    listing: Listing
    rule_id: str
    rule_name: str
    reason: str
    state: str
    created_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        payload = self.listing.as_dict()
        payload.update(
            {
                "rule_id": self.rule_id,
                "rule_name": self.rule_name,
                "reason": self.reason,
                "state": self.state,
                "created_at": self.created_at,
            }
        )
        return payload


class MonitorEngine:
    """市集监控总控。"""

    def __init__(
        self,
        cfg: AppConfig,
        client: TradeClient,
        *,
        rule_store: RuleStore | None = None,
        seen_store: SeenStore | None = None,
    ) -> None:
        self.cfg = cfg
        self.client = client
        self.rules = rule_store or RuleStore()
        self.seen = seen_store or SeenStore(
            cfg.trade.dedupe_ttl_hours, cfg.trade.unseen_renotify_minutes
        )
        self._workers: dict[str, LiveSearchWorker] = {}
        self._cards: list[HitCard] = []
        self._card_lock = asyncio.Lock()
        self._sinks: list[EventSink] = []
        self._prune_task: asyncio.Task[None] | None = None
        self._max_cards = 200

    # ------------------------------------------------------------------ 事件
    def subscribe(self, sink: EventSink) -> None:
        self._sinks.append(sink)

    def unsubscribe(self, sink: EventSink) -> None:
        with contextlib.suppress(ValueError):
            self._sinks.remove(sink)

    async def _emit(self, event: dict[str, Any]) -> None:
        for sink in list(self._sinks):
            try:
                result = sink(event)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                log.exception("事件分发失败")

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        for rule in self.rules.list():
            if rule.enabled:
                await self.start_rule(rule.rule_id)
        if self._prune_task is None:
            self._prune_task = asyncio.create_task(self._prune_loop(), name="monitor-prune")

    async def stop(self) -> None:
        for rule_id in list(self._workers):
            await self.stop_rule(rule_id)
        if self._prune_task is not None:
            self._prune_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._prune_task
            self._prune_task = None
        self.seen.save()

    async def _prune_loop(self) -> None:
        while True:
            await asyncio.sleep(600)
            removed = self.seen.prune()
            if removed:
                log.debug("清理 %s 条过期已阅记录", removed)
            self.seen.save()

    async def start_rule(self, rule_id: str) -> bool:
        rule = self.rules.get(rule_id)
        if rule is None:
            return False
        existing = self._workers.get(rule_id)
        if existing is not None and existing.running:
            return True

        worker = LiveSearchWorker(
            rule_id=rule_id,
            query=rule.query(),
            client=self.client,
            cfg=self.cfg,
            league=rule.league or self.cfg.trade.league,
            on_listings=self._make_listing_handler(rule),
            on_state=self._on_worker_state,
        )
        self._workers[rule_id] = worker
        await worker.start()
        log.info("监控已启动：%s（%s）", rule.name, rule.query().describe())
        await self._emit({"type": "rule_started", "rule": rule.as_dict()})
        return True

    async def stop_rule(self, rule_id: str) -> bool:
        worker = self._workers.pop(rule_id, None)
        if worker is None:
            return False
        await worker.stop()
        await self._emit({"type": "rule_stopped", "rule_id": rule_id})
        return True

    async def restart_rule(self, rule_id: str) -> bool:
        await self.stop_rule(rule_id)
        return await self.start_rule(rule_id)

    async def reload(self, cfg: AppConfig) -> None:
        """配置热更新：重启所有在跑的规则。"""
        self.cfg = cfg
        self.client.update_config(cfg)
        self.seen.configure(cfg.trade.dedupe_ttl_hours, cfg.trade.unseen_renotify_minutes)
        running = [rid for rid, w in self._workers.items() if w.running]
        for rule_id in running:
            await self.stop_rule(rule_id)
        for rule_id in running:
            await self.start_rule(rule_id)

    # ------------------------------------------------------------------ 命中处理
    def _make_listing_handler(self, rule: MonitorRule):
        async def handler(listings: list[Listing], state: LiveState) -> None:
            await self._handle_listings(rule, listings, state)

        return handler

    async def _handle_listings(
        self, rule: MonitorRule, listings: list[Listing], state: LiveState
    ) -> None:
        if not listings:
            return
        # 最低价优先 + 去重
        ordered = sort_listings(dedupe_listings(listings))

        cards: list[HitCard] = []
        for listing in ordered:
            should, reason = self.seen.should_notify(listing.listing_id, rule.rule_id)
            if not should:
                continue
            cards.append(
                HitCard(
                    listing=listing,
                    rule_id=rule.rule_id,
                    rule_name=rule.name,
                    reason=reason,
                    state=state.value if isinstance(state, LiveState) else str(state),
                )
            )

        if not cards:
            return

        async with self._card_lock:
            # 复提醒的是同一条挂单 —— 替换旧卡片而不是叠加，
            # 否则「超时未看」会让同一个单在列表里堆成好几张。
            fresh_ids = {c.listing.listing_id for c in cards}
            kept = [c for c in self._cards if c.listing.listing_id not in fresh_ids]
            # 全局保持最低价优先：浮窗只展示第 1 张
            self._cards = sorted(cards + kept, key=lambda c: c.listing.sort_key)[: self._max_cards]
            top = self._cards[0] if self._cards else None
            total_pending = len(self._cards)

        self.seen.save()
        log.info(
            "命中 %s 条（规则：%s，状态：%s），最低价 %s",
            len(cards),
            rule.name,
            state.value if isinstance(state, LiveState) else state,
            cards[0].listing.price.display() if cards[0].listing.price else "未标价",
        )

        await self._emit(
            {
                "type": "hits",
                "rule_id": rule.rule_id,
                "rule_name": rule.name,
                "cards": [c.as_dict() for c in cards],
                "top": top.as_dict() if top else None,
                "pending": total_pending,
                "notify_sound": rule.notify_sound,
                "notify_overlay": rule.notify_overlay,
                "notify_discord": rule.notify_discord,
            }
        )

    async def _on_worker_state(self, status: Any) -> None:
        await self._emit({"type": "worker_state", "status": status.as_dict()})

    # ------------------------------------------------------------------ 查询接口
    async def cards(self, *, limit: int = 50) -> list[dict[str, Any]]:
        async with self._card_lock:
            return [c.as_dict() for c in self._cards[:limit]]

    async def top_card(self) -> dict[str, Any] | None:
        """浮窗始终只显示按最低价排第 1 的那张。"""
        async with self._card_lock:
            return self._cards[0].as_dict() if self._cards else None

    async def acknowledge(self, listing_id: str) -> bool:
        self.seen.acknowledge(listing_id)
        async with self._card_lock:
            before = len(self._cards)
            self._cards = [c for c in self._cards if c.listing.listing_id != listing_id]
            removed = before != len(self._cards)
            top = self._cards[0].as_dict() if self._cards else None
            pending = len(self._cards)
        await self._emit({"type": "acknowledged", "listing_id": listing_id, "top": top, "pending": pending})
        return removed

    async def acknowledge_all(self, rule_id: str = "") -> int:
        count = self.seen.acknowledge_all(rule_id)
        async with self._card_lock:
            if rule_id:
                self._cards = [c for c in self._cards if c.rule_id != rule_id]
            else:
                self._cards = []
            pending = len(self._cards)
            top = self._cards[0].as_dict() if self._cards else None
        await self._emit({"type": "acknowledged_all", "rule_id": rule_id, "top": top, "pending": pending})
        return count

    def status(self) -> dict[str, Any]:
        workers = [w.status.as_dict() for w in self._workers.values()]
        states = {w["state"] for w in workers}
        return {
            "running": sum(1 for w in self._workers.values() if w.running),
            "rules": len(self.rules.list()),
            "workers": workers,
            "degraded": "polling" in states,
            "live": "live" in states,
            "limiters": self.client.limiter_snapshot(),
            "proxy": self.client.proxy_info,
            "pending": len(self._cards),
        }

    async def test_rule(self, rule_id: str) -> dict[str, Any]:
        """立即跑一次搜索（不进提醒流程），用于界面上的「试一下」。"""
        rule = self.rules.get(rule_id)
        if rule is None:
            return {"ok": False, "error": "规则不存在"}
        try:
            result, listings = await self.client.search_and_fetch(
                rule.query(), league=rule.league or self.cfg.trade.league, limit=10
            )
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        ordered = sort_listings(dedupe_listings(listings))
        return {
            "ok": True,
            "search": result.as_dict(),
            "listings": [l.as_dict() for l in ordered],
            "describe": rule.query().describe(),
            "high_value_mode": rule.query().high_value_mode,
        }
