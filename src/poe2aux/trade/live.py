"""Live Search WebSocket 毫秒级推送，带 poll_fallback 快照轮询兜底。

状态机::

    starting ──► live (WS 已连接，毫秒推送)
                  │  官方 502/503/504 / WS 反复断开
                  ▼
                polling (快照轮询兜底) ──► 探测到 WS 恢复 ──► live（无缝重连）

关键点：
  * 降级与恢复都不丢事件：polling 期间照样产出命中，只是延迟从毫秒变成秒级。
  * 重连退避带抖动上限，避免官方拥堵时自己变成压力源。
  * Live 推来的只是 id 列表，需要再走 Fetch 取详情（同样过限流闸门）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable

import httpx

from ..core.config import AppConfig
from ..core.endpoints import RealmEndpoints, get_realm
from ..core.logging_setup import get_logger
from ..net.client import build_headers
from ..net.proxy import resolve_proxy
from .client import AuthError, TradeClient, TradeError
from .listings import Listing
from .query import TradeQuery

log = get_logger(__name__)

ListingCallback = Callable[[list[Listing], "LiveState"], Awaitable[None]]
StateCallback = Callable[["LiveStatus"], Awaitable[None]]


class LiveState(str, Enum):
    IDLE = "idle"
    STARTING = "starting"
    LIVE = "live"
    POLLING = "polling"
    ERROR = "error"
    STOPPED = "stopped"


@dataclass
class LiveStatus:
    rule_id: str
    state: LiveState = LiveState.IDLE
    detail: str = ""
    search_id: str = ""
    web_url: str = ""
    total: int = 0
    connected_at: float | None = None
    last_event_at: float | None = None
    last_error: str = ""
    reconnects: int = 0
    degradations: int = 0
    events: int = 0
    hits: int = 0
    updated_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "state": self.state.value,
            "detail": self.detail,
            "search_id": self.search_id,
            "web_url": self.web_url,
            "total": self.total,
            "connected_at": self.connected_at,
            "last_event_at": self.last_event_at,
            "last_error": self.last_error,
            "reconnects": self.reconnects,
            "degradations": self.degradations,
            "events": self.events,
            "hits": self.hits,
            "updated_at": self.updated_at,
        }


class LiveSearchWorker:
    """单条规则的 Live 监控（含降级兜底）。"""

    def __init__(
        self,
        rule_id: str,
        query: TradeQuery,
        client: TradeClient,
        cfg: AppConfig,
        *,
        on_listings: ListingCallback,
        on_state: StateCallback | None = None,
        league: str | None = None,
    ) -> None:
        self.rule_id = rule_id
        self.query = query
        self.client = client
        self.cfg = cfg
        self.league = league or cfg.trade.league
        self._on_listings = on_listings
        self._on_state = on_state
        self.status = LiveStatus(rule_id=rule_id)
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._seen_ids: set[str] = set()
        self._ws_unavailable_until = 0.0

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name=f"live-{self.rule_id}")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self._set_state(LiveState.STOPPED, "已停止")

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _set_state(self, state: LiveState, detail: str = "") -> None:
        self.status.state = state
        self.status.detail = detail
        self.status.updated_at = time.time()
        if self._on_state is not None:
            try:
                await self._on_state(self.status)
            except Exception:
                log.exception("状态回调失败")

    # ------------------------------------------------------------------ 主循环
    async def _run(self) -> None:
        backoff = self.cfg.trade.live_reconnect_base
        while not self._stop.is_set():
            try:
                await self._set_state(LiveState.STARTING, "正在建立搜索…")
                result = await self.client.search(self.query, league=self.league)
                self.status.search_id = result.search_id
                self.status.web_url = result.web_url
                self.status.total = result.total

                if not result.search_id:
                    raise TradeError("官方未返回 search_id")

                # 先吃一次首屏快照，避免错过建立连接前已存在的低价单
                await self._consume_ids(result.ids[: self.cfg.trade.max_fetch_per_round], initial=True)

                use_live = self.cfg.trade.prefer_live and time.time() >= self._ws_unavailable_until
                if use_live:
                    await self._run_live(result.search_id)
                else:
                    await self._run_polling(result.search_id)

                backoff = self.cfg.trade.live_reconnect_base

            except asyncio.CancelledError:
                raise
            except AuthError as exc:
                self.status.last_error = str(exc)
                await self._set_state(LiveState.ERROR, f"鉴权失败：{exc}")
                # 票据问题重试无意义，等用户改配置
                await self._sleep(60.0)
            except TradeError as exc:
                self.status.last_error = str(exc)
                if exc.congested and self.cfg.trade.poll_fallback_on_error:
                    self.status.degradations += 1
                    self._ws_unavailable_until = time.time() + 120
                    await self._set_state(
                        LiveState.POLLING, f"官方拥堵（{exc}），已降级为快照轮询兜底"
                    )
                else:
                    await self._set_state(LiveState.ERROR, str(exc))
                await self._sleep(backoff)
                backoff = min(self.cfg.trade.live_reconnect_max, backoff * 1.8)
            except Exception as exc:  # 兜底：任何意外都不该让 worker 静默死掉
                self.status.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("[%s] Live worker 异常", self.rule_id)
                await self._set_state(LiveState.ERROR, self.status.last_error)
                await self._sleep(backoff)
                backoff = min(self.cfg.trade.live_reconnect_max, backoff * 1.8)

    async def _sleep(self, seconds: float) -> None:
        jitter = random.uniform(0.0, min(2.0, seconds * 0.2))
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds + jitter)

    # ------------------------------------------------------------------ Live WS
    async def _run_live(self, search_id: str) -> None:
        realm = self.client.realm
        url = realm.live_url(self.league, search_id)
        headers = _ws_headers(self.cfg, realm)

        try:
            from httpx_ws import aconnect_ws  # type: ignore
        except ImportError:
            log.warning("httpx-ws 不可用，直接使用快照轮询")
            self._ws_unavailable_until = time.time() + 3600
            await self._run_polling(search_id)
            return

        proxy = resolve_proxy(self.cfg.network, realm.site)
        transport_kwargs: dict[str, Any] = {"verify": self.cfg.network.verify_tls}
        if proxy.proxy_url:
            transport_kwargs["proxy"] = proxy.proxy_url
        if self.cfg.network.force_ipv4:
            transport_kwargs["local_address"] = "0.0.0.0"

        try:
            async with httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(**transport_kwargs),
                timeout=httpx.Timeout(self.cfg.network.read_timeout, connect=self.cfg.network.connect_timeout),
                headers=headers,
            ) as http_client:
                async with aconnect_ws(url, http_client) as ws:
                    self.status.connected_at = time.time()
                    self.status.reconnects += 1
                    await self._set_state(LiveState.LIVE, "Live 已连接，毫秒级推送中")
                    log.info("[%s] Live WebSocket 已连接", self.rule_id)
                    await self._live_loop(ws)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            congested = any(code in message for code in ("502", "503", "504"))
            if congested and self.cfg.trade.poll_fallback_on_error:
                self.status.degradations += 1
                self.status.last_error = message
                self._ws_unavailable_until = time.time() + 120
                await self._set_state(LiveState.POLLING, f"Live 遇官方拥堵，降级轮询：{message}")
                await self._run_polling(search_id)
                return
            raise TradeError(f"Live 连接失败：{message}", congested=congested) from exc

    async def _live_loop(self, ws: Any) -> None:
        """读 WS 消息；心跳超时则主动重连。"""
        idle_limit = max(60.0, self.cfg.trade.poll_interval * 4)
        while not self._stop.is_set():
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=idle_limit)
            except asyncio.TimeoutError:
                log.info("[%s] Live 空闲 %.0fs 无消息，主动重连保活", self.rule_id, idle_limit)
                return
            except Exception as exc:
                raise TradeError(f"Live 连接中断：{type(exc).__name__}: {exc}") from exc

            self.status.events += 1
            self.status.last_event_at = time.time()
            ids = _extract_ids(raw)
            if ids:
                log.debug("[%s] Live 推送 %s 条新挂单", self.rule_id, len(ids))
                await self._consume_ids(ids)

    # ------------------------------------------------------------------ 轮询兜底
    async def _run_polling(self, search_id: str) -> None:
        await self._set_state(
            LiveState.POLLING, f"快照轮询兜底（每 {self.cfg.trade.poll_interval:.0f}s），将自动尝试恢复 Live"
        )
        recovery_deadline = self._ws_unavailable_until
        while not self._stop.is_set():
            await self._sleep(self.cfg.trade.poll_interval)
            if self._stop.is_set():
                return
            try:
                result = await self.client.search(self.query, league=self.league)
                self.status.search_id = result.search_id
                self.status.web_url = result.web_url
                self.status.total = result.total
                self.status.events += 1
                self.status.last_event_at = time.time()
                await self._consume_ids(result.ids[: self.cfg.trade.max_fetch_per_round])
                search_id = result.search_id or search_id
            except AuthError:
                raise
            except TradeError as exc:
                self.status.last_error = str(exc)
                if not exc.congested:
                    log.warning("[%s] 轮询失败：%s", self.rule_id, exc)
                continue

            # 拥堵冷却期已过 -> 尝试回到 Live（无缝重连）
            if self.cfg.trade.prefer_live and time.time() >= recovery_deadline:
                log.info("[%s] 拥堵冷却结束，尝试恢复 Live 推送", self.rule_id)
                self._ws_unavailable_until = 0.0
                return

    # ------------------------------------------------------------------ 取详情
    async def _consume_ids(self, ids: list[str], *, initial: bool = False) -> None:
        fresh = [i for i in ids if i and i not in self._seen_ids]
        if not fresh:
            return
        self._seen_ids.update(fresh)
        if len(self._seen_ids) > 4000:
            # 控制内存：只保留最近的一批
            self._seen_ids = set(list(self._seen_ids)[-2000:])

        try:
            listings = await self.client.fetch(
                fresh, search_id=self.status.search_id, league=self.league
            )
        except AuthError:
            raise
        except TradeError as exc:
            self.status.last_error = str(exc)
            log.warning("[%s] 取详情失败：%s", self.rule_id, exc)
            return

        if not listings:
            return
        self.status.hits += len(listings)
        if initial:
            log.info("[%s] 首屏快照取得 %s 条挂单", self.rule_id, len(listings))
        try:
            await self._on_listings(listings, self.status.state)
        except Exception:
            log.exception("[%s] 命中回调失败", self.rule_id)


def _ws_headers(cfg: AppConfig, realm: RealmEndpoints) -> dict[str, str]:
    headers = build_headers(cfg.network, realm, poesessid=cfg.trade.poesessid)
    headers.pop("Accept", None)
    headers.pop("X-Requested-With", None)
    return headers


def _extract_ids(raw: str) -> list[str]:
    """Live 推送体形如 ``{"new": ["id1","id2"]}``，也兼容 auth/错误消息。"""
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(payload, dict):
        return []
    if payload.get("auth") is False:
        raise AuthError("Live 鉴权被拒：POESESSID 失效")
    ids = payload.get("new")
    if isinstance(ids, list):
        return [str(i) for i in ids if i]
    return []
