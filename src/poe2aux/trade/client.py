"""官方 Trade2 REST 客户端：搜索 / Fetch / 兑换盘口，全程走限流闸门。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

import httpx

from ..core.config import AppConfig
from ..core.endpoints import RealmEndpoints, get_realm
from ..core.logging_setup import get_logger
from ..net.client import build_headers, make_client, prepare_url
from .listings import Listing, PriceNormalizer, parse_listing
from .query import TradeQuery
from .rate_limiter import RateLimiterRegistry, RateLimitTimeout, retry_after_seconds

log = get_logger(__name__)

#: 官方拥堵状态码 —— 触发 Live 降级为快照轮询
CONGESTION_CODES = {502, 503, 504}


class TradeError(RuntimeError):
    """市集请求失败。"""

    def __init__(self, message: str, *, status: int | None = None, congested: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.congested = congested


class AuthError(TradeError):
    """POESESSID 缺失 / 失效。"""


@dataclass
class SearchResult:
    search_id: str
    total: int
    ids: list[str]
    complexity: int | None = None
    web_url: str = ""
    inexact: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "search_id": self.search_id,
            "total": self.total,
            "returned": len(self.ids),
            "complexity": self.complexity,
            "web_url": self.web_url,
            "inexact": self.inexact,
        }


class TradeClient:
    """官方市集 API 客户端。

    注意：每次请求都新建 client 的代价较高，因此这里做了连接复用 ——
    同一 realm + 同一网络档位下复用同一个 AsyncClient，配置变更时重建。
    """

    def __init__(self, cfg: AppConfig, limiters: RateLimiterRegistry | None = None) -> None:
        self.cfg = cfg
        self.limiters = limiters or RateLimiterRegistry(cfg.rate_limit)
        self.normalizer = PriceNormalizer()
        self._bundle = None
        self._bundle_key: tuple[str, str, str, bool] | None = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ 基础
    @property
    def realm(self) -> RealmEndpoints:
        return get_realm(self.cfg.trade.realm)

    def update_config(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.limiters.update_config(cfg.rate_limit)
        self._bundle_key = None  # 强制重建客户端

    async def _client(self) -> httpx.AsyncClient:
        realm = self.realm
        net = self.cfg.network
        key = (realm.key, net.mode, net.manual_url, net.force_ipv4)
        async with self._lock:
            if self._bundle is not None and self._bundle_key == key:
                return self._bundle.client
            if self._bundle is not None:
                await self._bundle.aclose()
            self._bundle = make_client(
                net,
                realm,
                poesessid=self.cfg.trade.poesessid,
                target_url=realm.site,
            )
            self._bundle_key = key
            return self._bundle.client

    async def aclose(self) -> None:
        async with self._lock:
            if self._bundle is not None:
                await self._bundle.aclose()
                self._bundle = None
                self._bundle_key = None

    @property
    def proxy_info(self) -> dict[str, Any]:
        if self._bundle is None:
            return {}
        return self._bundle.resolution.as_dict()

    # ------------------------------------------------------------------ 请求
    async def _request(
        self,
        limiter_name: str,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        require_auth: bool = False,
        max_wait: float = 180.0,
    ) -> dict[str, Any]:
        """带限流 + 退避 + 429/5xx 处理的请求。"""
        if require_auth and not self.cfg.trade.poesessid.strip():
            raise AuthError("未填写 POESESSID —— 市集搜索需要浏览器会话票据")

        limiter = self.limiters.get(limiter_name)
        client = await self._client()
        realm = self.realm
        headers = build_headers(
            self.cfg.network,
            realm,
            poesessid=self.cfg.trade.poesessid,
            json_body=json_body is not None,
        )
        attempts = max(1, self.cfg.rate_limit.max_retries)
        last_error: Exception | None = None

        for attempt in range(1, attempts + 1):
            try:
                await limiter.acquire(max_wait=max_wait)
            except RateLimitTimeout as exc:
                raise TradeError(str(exc)) from exc

            try:
                resp = await client.request(
                    method,
                    prepare_url(self.cfg.network, url),
                    json=json_body,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                last_error = exc
                delay = limiter.backoff_delay(attempt)
                log.warning(
                    "%s 请求异常（%s），%.1fs 后重试 %s/%s", limiter_name, exc, delay, attempt, attempts
                )
                await asyncio.sleep(delay)
                continue

            limiter.update_from_headers(resp.headers)

            if resp.status_code == 200:
                try:
                    return resp.json()
                except (json.JSONDecodeError, ValueError) as exc:
                    raise TradeError(f"响应不是合法 JSON：{exc}", status=200) from exc

            if resp.status_code == 429:
                delay = limiter.note_429(retry_after_seconds(resp.headers))
                last_error = TradeError("命中官方限流 429", status=429)
                if attempt < attempts:
                    await asyncio.sleep(min(delay, 60.0))
                    continue
                raise TradeError(
                    f"连续命中 429，已退避 {delay:.0f}s —— 建议降低刷新频率或提高预留配额", status=429
                )

            if resp.status_code in {401, 403}:
                raise AuthError(
                    f"鉴权失败（HTTP {resp.status_code}）：POESESSID 可能已过期，请重新从浏览器复制",
                    status=resp.status_code,
                )

            if resp.status_code in CONGESTION_CODES:
                last_error = TradeError(
                    f"官方服务器拥堵（HTTP {resp.status_code}）", status=resp.status_code, congested=True
                )
                if attempt < attempts:
                    delay = limiter.backoff_delay(attempt)
                    log.warning("官方拥堵 %s，%.1fs 后重试", resp.status_code, delay)
                    await asyncio.sleep(delay)
                    continue
                raise last_error

            detail = _error_detail(resp)
            raise TradeError(f"HTTP {resp.status_code}{detail}", status=resp.status_code)

        if isinstance(last_error, TradeError):
            raise last_error
        raise TradeError(f"{limiter_name} 请求失败：{last_error}")

    # ------------------------------------------------------------------ 搜索
    async def search(self, query: TradeQuery, *, league: str | None = None) -> SearchResult:
        """POST 搜索，返回 search_id 与命中 id 列表。"""
        realm = self.realm
        league = league or self.cfg.trade.league
        body = query.to_official()
        log.debug("搜索 %s：%s", realm.key, json.dumps(body, ensure_ascii=False)[:400])

        payload = await self._request(
            "search", "POST", realm.search_url(league), json_body=body, require_auth=True
        )
        search_id = str(payload.get("id") or "")
        ids = [str(i) for i in (payload.get("result") or []) if i]
        total = int(payload.get("total") or 0)
        return SearchResult(
            search_id=search_id,
            total=total,
            ids=ids,
            complexity=_opt_int(payload.get("complexity")),
            web_url=realm.web_search_url(league, search_id) if search_id else "",
            inexact=bool(payload.get("inexact")),
        )

    async def fetch(
        self, ids: list[str], *, search_id: str = "", league: str | None = None
    ) -> list[Listing]:
        """GET 取挂单详情（官方每次最多 10 个 id）。"""
        if not ids:
            return []
        realm = self.realm
        league = league or self.cfg.trade.league
        batch = max(1, min(10, self.cfg.trade.fetch_batch))
        web_url = realm.web_search_url(league, search_id) if search_id else ""

        out: list[Listing] = []
        for chunk_start in range(0, len(ids), batch):
            chunk = ids[chunk_start : chunk_start + batch]
            url = realm.fetch_url(chunk, search_id or None)
            try:
                payload = await self._request("fetch", "GET", url, require_auth=True)
            except TradeError as exc:
                if exc.congested:
                    log.warning("Fetch 遇官方拥堵，已取回 %s 条后中断", len(out))
                    break
                raise
            for entry in payload.get("result") or []:
                listing = parse_listing(
                    entry,
                    realm=realm.key,
                    league=league,
                    web_url=web_url,
                    normalizer=self.normalizer,
                )
                if listing is not None:
                    out.append(listing)
        return out

    async def search_and_fetch(
        self, query: TradeQuery, *, league: str | None = None, limit: int | None = None
    ) -> tuple[SearchResult, list[Listing]]:
        """一次完整的「搜索 + 取详情」。"""
        result = await self.search(query, league=league)
        cap = limit or self.cfg.trade.max_fetch_per_round
        ids = result.ids[: max(0, cap)]
        listings = await self.fetch(ids, search_id=result.search_id, league=league)
        return result, listings

    async def exchange(
        self, want: str, have: str, *, league: str | None = None, min_stock: int = 1
    ) -> dict[str, Any]:
        """通货兑换盘口（金币倒货计算器的官方数据源）。"""
        realm = self.realm
        league = league or self.cfg.trade.league
        body = {
            "query": {
                "status": {"option": "online"},
                "have": [have],
                "want": [want],
                "minimum": min_stock,
            },
            "sort": {"have": "asc"},
            "engine": "new",
        }
        return await self._request(
            "exchange", "POST", realm.exchange_url(league), json_body=body, require_auth=True
        )

    # ------------------------------------------------------------------ 诊断
    async def list_leagues(self) -> dict[str, Any]:
        """拉取当前区域的赛季列表。

        赛季名写错会让市集请求直接 400/404，官方没有稳定文档，
        只能实时拉 ``/api/trade2/data/leagues``。
        """
        realm = self.realm
        url = f"{realm.site}/api/trade2/data/leagues"
        try:
            client = await self._client()
            resp = await client.get(
                prepare_url(self.cfg.network, url),
                headers=build_headers(self.cfg.network, realm),
                timeout=20.0,
            )
            if resp.status_code != 200:
                return {"ok": False, "reason": f"HTTP {resp.status_code}", "leagues": []}
            payload = resp.json()
            names = [
                str(item.get("id"))
                for item in (payload.get("result") or [])
                if isinstance(item, dict) and item.get("id")
            ]
            current = self.cfg.trade.league
            return {
                "ok": True,
                "leagues": names,
                "current": current,
                # 当前配置的赛季不在列表里 —— 大概率过期了
                "stale": bool(names and current not in names),
            }
        except httpx.HTTPError as exc:
            return {"ok": False, "reason": f"网络不可达：{exc}", "leagues": []}
        except Exception as exc:
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}", "leagues": []}

    async def check_session(self) -> dict[str, Any]:
        """验证 POESESSID 是否可用。

        注意：不能用 ``/api/trade2/data/*`` 这类公开数据接口来判断 ——
        官方对它们不校验会话，无 Cookie / 乱填 Cookie 都返回 200，
        验证按钮会永远显示「会话可用」，等于没验证。

        实测唯一会因会话失效而返回 401 的是 **Live Search WebSocket**
        （``/api/trade2/live/...``）。所以这里：
        1. 先发一次真实搜索拿到 search_id（顺带确认网络与赛季名有效）
        2. 再用这个 search_id 连 Live，握手被拒即会话无效
        """
        sess = self.cfg.trade.poesessid.strip()
        if not sess:
            return {"ok": False, "reason": "未填写 POESESSID"}
        realm = self.realm
        league = self.cfg.trade.league

        # ---- 第 1 步：真实搜索，顺便确认赛季名/网络 ----
        try:
            result = await self.search(TradeQuery(term="exotic"))
            if not result.search_id:
                return {"ok": False, "reason": "搜索未返回 search_id"}
        except AuthError:
            return {"ok": False, "reason": "POESESSID 已失效，请重新复制"}
        except TradeError as exc:
            if exc.congested:
                return {"ok": False, "reason": "官方拥堵，稍后重试验证"}
            return {"ok": False, "reason": f"搜索失败：{exc}"}
        except httpx.HTTPError as exc:
            return {"ok": False, "reason": f"网络不可达：{exc}"}

        # ---- 第 2 步：Live 握手（唯一真正校验会话的端点）----
        try:
            from httpx_ws import aconnect_ws  # type: ignore

            url = realm.live_url(league, result.search_id)
            headers = build_headers(self.cfg.network, realm, poesessid=sess)
            headers.pop("Accept", None)
            headers.pop("X-Requested-With", None)
            async with aconnect_ws(url, headers=headers, timeout=15.0) as ws:
                await ws.receive_text(timeout=10.0)
            return {"ok": True, "reason": "会话可用", "realm": realm.key}
        except Exception as exc:
            status = getattr(exc, "response", None)
            code = getattr(status, "status_code", None)
            if code in {401, 403}:
                return {"ok": False, "reason": "POESESSID 已失效，请重新复制"}
            if code == 404:
                return {
                    "ok": False,
                    "reason": f"赛季名无效（{league}），请检查「当前赛季」",
                }
            name = type(exc).__name__
            if name in {"TimeoutException", "TimeoutError", "WSHandshakeError"}:
                return {
                    "ok": False,
                    "reason": f"Live 握手超时（{name}）：网络或代理可能不通",
                }
            return {"ok": False, "reason": f"Live 握手失败：{type(exc).__name__}: {exc}"}

    def limiter_snapshot(self) -> list[dict[str, Any]]:
        return self.limiters.snapshot()


def _error_detail(resp: httpx.Response) -> str:
    try:
        payload = resp.json()
    except (json.JSONDecodeError, ValueError):
        text = (resp.text or "").strip()
        return f" — {text[:160]}" if text else ""
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        message = error.get("message") or error.get("code")
        return f" — {message}" if message else ""
    return ""


def _opt_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
