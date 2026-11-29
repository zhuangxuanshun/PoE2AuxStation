"""汇率聚合：poe2scout 盘口 + 官方 exchange + 兜底表。

数据分两类，不能混用：
  * **玩家市场汇率**（poe2scout / 官方 exchange）—— 玩家之间的真实成交比价。
  * **NPC 兑换汇率**（藏身处 NPC）—— 固定/半固定点差，是套利的另一条腿。

套利收益正是来自二者之差：用金币在 NPC 处换到通货，再按玩家市场价折现。
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..core.config import AppConfig
from ..core.endpoints import POE2SCOUT_API
from ..core.logging_setup import get_logger
from ..core.paths import cache_dir
from ..net.client import make_client, prepare_url
from ..trade.listings import FALLBACK_RATES_IN_DIVINE, CURRENCY_LABELS

log = get_logger(__name__)

CACHE_FILE = "rates.json"


@dataclass
class CurrencyQuote:
    """单个通货的盘口。"""

    key: str
    """内部短名，如 divine / chaos / exalted。"""

    name_en: str = ""
    name_cn: str = ""
    divine_value: float = 0.0
    """1 单位该通货 = 多少神圣石。"""

    chaos_value: float = 0.0
    listed: int = 0
    """盘口挂单数 —— 流动性指标。"""

    source: str = "fallback"
    updated_at: float = field(default_factory=time.time)

    @property
    def label(self) -> str:
        return self.name_cn or CURRENCY_LABELS.get(self.key, self.name_en or self.key)

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name_en": self.name_en,
            "name_cn": self.name_cn,
            "label": self.label,
            "divine_value": round(self.divine_value, 6),
            "chaos_value": round(self.chaos_value, 4),
            "listed": self.listed,
            "source": self.source,
            "updated_at": self.updated_at,
        }


#: poe2scout / 官方 api 里的名字 -> 本程序短名
NAME_TO_KEY: dict[str, str] = {
    "divine orb": "divine",
    "chaos orb": "chaos",
    "exalted orb": "exalted",
    "mirror of kalandra": "mirror",
    "orb of annulment": "annul",
    "vaal orb": "vaal",
    "regal orb": "regal",
    "orb of alchemy": "alch",
    "orb of augmentation": "aug",
    "orb of transmutation": "transmute",
    "gold": "gold",
    "chance shard": "chance",
    "artificer's orb": "artificer",
    "greater jeweller's orb": "greater-jewellers-orb",
    "perfect jeweller's orb": "perfect-jewellers-orb",
    "exotic coinage": "exotic",
    "orb of chance": "chance-orb",
    "glassblower's bauble": "glassblower",
    "arcanist's etcher": "arcanist",
    "blacksmith's whetstone": "whetstone",
    "armourer's scrap": "scrap",
}

#: 中文名（简中/繁中都归到简中键）
KEY_TO_CN: dict[str, str] = {
    "divine": "神圣石",
    "chaos": "混乱石",
    "exalted": "崇高石",
    "mirror": "卡兰德的镜子",
    "annul": "消除石",
    "vaal": "瓦尔宝珠",
    "regal": "富豪石",
    "alch": "点金石",
    "aug": "增幅石",
    "transmute": "蜕变石",
    "gold": "金币",
    "chance": "机会碎片",
    "artificer": "工匠石",
    "greater-jewellers-orb": "高级珠宝匠石",
    "perfect-jewellers-orb": "完美珠宝匠石",
    "exotic": "异国钱币",
    "glassblower": "玻璃匠的宝瓶",
    "arcanist": "奥术师的蚀刻之物",
    "whetstone": "铁匠的磨刀石",
    "scrap": "护甲片",
}


def normalize_currency_key(name: str) -> str:
    """把各种来源的通货名统一到内部短名。"""
    raw = (name or "").strip().lower()
    if not raw:
        return ""
    if raw in NAME_TO_KEY:
        return NAME_TO_KEY[raw]
    # poe2scout 可能给 slug 形式
    slug = raw.replace(" ", "-").replace("'", "")
    for candidate, key in NAME_TO_KEY.items():
        if candidate.replace(" ", "-").replace("'", "") == slug:
            return key
    if raw in FALLBACK_RATES_IN_DIVINE:
        return raw
    return slug


class RateBook:
    """汇率总账：聚合多源，按优先级合并。"""

    def __init__(self) -> None:
        self.quotes: dict[str, CurrencyQuote] = {}
        self.updated_at: float = 0.0
        self.sources: list[dict[str, Any]] = []
        self._load_fallback()

    def _load_fallback(self) -> None:
        # chaos 的神圣价用来把兜底表换算成「以混乱石计价」
        chaos_in_divine = FALLBACK_RATES_IN_DIVINE.get("chaos", 0.0)
        for key, divine in FALLBACK_RATES_IN_DIVINE.items():
            chaos_value = divine / chaos_in_divine if chaos_in_divine > 0 else 0.0
            self.quotes[key] = CurrencyQuote(
                key=key,
                name_en=key,
                name_cn=KEY_TO_CN.get(key, ""),
                divine_value=divine,
                chaos_value=chaos_value,
                source="fallback",
            )

    def upsert(self, quote: CurrencyQuote) -> None:
        existing = self.quotes.get(quote.key)
        # 实时来源优先于兜底
        if existing is not None and existing.source != "fallback" and quote.source == "fallback":
            return
        self.quotes[quote.key] = quote

    def divine_value(self, key: str) -> float:
        quote = self.quotes.get(key)
        return quote.divine_value if quote else 0.0

    def gold_per_divine(self) -> float:
        """1 神圣石值多少金币（金币效率计算的基准）。"""
        gold = self.quotes.get("gold")
        if gold and gold.divine_value > 0:
            return 1.0 / gold.divine_value
        return 1.0 / FALLBACK_RATES_IN_DIVINE["gold"]

    def as_rate_map(self) -> dict[str, float]:
        """给 PriceNormalizer 用的 {短名: 神圣值}。"""
        return {k: q.divine_value for k, q in self.quotes.items() if q.divine_value > 0}

    def tradeable(self, *, min_listed: int = 0) -> list[CurrencyQuote]:
        out = [
            q
            for q in self.quotes.values()
            if q.divine_value > 0 and q.key != "gold" and q.listed >= min_listed
        ]
        return sorted(out, key=lambda q: -q.divine_value)

    def as_dict(self) -> dict[str, Any]:
        return {
            "updated_at": self.updated_at,
            "age_seconds": round(time.time() - self.updated_at, 1) if self.updated_at else None,
            "gold_per_divine": round(self.gold_per_divine(), 2),
            "sources": list(self.sources),
            "quotes": [q.as_dict() for q in sorted(self.quotes.values(), key=lambda q: -q.divine_value)],
        }

    # ------------------------------------------------------------------ 缓存
    def save_cache(self) -> None:
        path = cache_dir() / CACHE_FILE
        payload = {
            "updated_at": self.updated_at,
            "sources": self.sources,
            "quotes": [q.as_dict() for q in self.quotes.values()],
        }
        try:
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            log.debug("汇率缓存写入失败：%s", exc)

    def load_cache(self, *, max_age: float = 3600.0) -> bool:
        path = cache_dir() / CACHE_FILE
        if not path.exists():
            return False
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        updated = float(payload.get("updated_at") or 0)
        if not updated or time.time() - updated > max_age:
            return False
        for item in payload.get("quotes") or []:
            if not isinstance(item, dict) or not item.get("key"):
                continue
            self.upsert(
                CurrencyQuote(
                    key=str(item["key"]),
                    name_en=str(item.get("name_en") or ""),
                    name_cn=str(item.get("name_cn") or ""),
                    divine_value=float(item.get("divine_value") or 0),
                    chaos_value=float(item.get("chaos_value") or 0),
                    listed=int(item.get("listed") or 0),
                    source=str(item.get("source") or "cache"),
                    updated_at=updated,
                )
            )
        self.updated_at = updated
        self.sources = list(payload.get("sources") or [])
        log.info("已从缓存载入汇率（%.0f 分钟前）", (time.time() - updated) / 60)
        return True


# --------------------------------------------------------------------------- poe2scout
async def fetch_poe2scout(cfg: AppConfig, league: str = "") -> tuple[list[CurrencyQuote], dict[str, Any]]:
    """拉 poe2scout 的通货盘口。

    端点在社区项目里有多个版本，这里按优先级逐个尝试，首个成功即用。
    """
    candidates = [
        f"{POE2SCOUT_API}/items/currency",
        f"{POE2SCOUT_API}/items/currency?league={league}" if league else "",
        f"{POE2SCOUT_API}/currency",
        f"{POE2SCOUT_API}/items/currency/all",
    ]
    bundle = make_client(cfg.network, None, target_url=POE2SCOUT_API, timeout=20.0)
    report: dict[str, Any] = {"source": "poe2scout", "ok": False, "error": "", "url": ""}
    try:
        for url in [c for c in candidates if c]:
            try:
                resp = await bundle.client.get(prepare_url(cfg.network, url))
            except httpx.HTTPError as exc:
                report["error"] = f"{type(exc).__name__}: {exc}"
                continue
            if resp.status_code != 200:
                report["error"] = f"HTTP {resp.status_code}"
                continue
            try:
                payload = resp.json()
            except (json.JSONDecodeError, ValueError) as exc:
                report["error"] = f"JSON 解析失败：{exc}"
                continue
            quotes = _parse_scout(payload)
            if quotes:
                report.update({"ok": True, "url": url, "count": len(quotes), "error": ""})
                return quotes, report
            report["error"] = "响应结构无法解析"
        return [], report
    finally:
        await bundle.aclose()


def _parse_scout(payload: Any) -> list[CurrencyQuote]:
    """兼容 poe2scout 的若干返回结构。"""
    rows: list[dict[str, Any]] = []
    if isinstance(payload, list):
        rows = [r for r in payload if isinstance(r, dict)]
    elif isinstance(payload, dict):
        for field_name in ("items", "lines", "result", "data", "currencies"):
            value = payload.get(field_name)
            if isinstance(value, list):
                rows = [r for r in value if isinstance(r, dict)]
                break

    quotes: list[CurrencyQuote] = []
    for row in rows:
        name = (
            row.get("currencyTypeName")
            or row.get("name")
            or row.get("itemName")
            or row.get("text")
            or row.get("apiId")
            or ""
        )
        key = normalize_currency_key(str(name))
        if not key:
            continue
        # 价格字段同样有多种命名
        divine = _first_float(
            row,
            ("divineValue", "divine_value", "priceInDivine", "currentPriceDivine", "divinePrice"),
        )
        chaos = _first_float(
            row,
            ("chaosValue", "chaos_value", "priceInChaos", "currentPrice", "chaosPrice", "price"),
        )
        listed = _first_int(row, ("listingCount", "listed", "count", "quantity", "stock"))

        if divine is None and chaos is None:
            continue
        quotes.append(
            CurrencyQuote(
                key=key,
                name_en=str(name),
                name_cn=KEY_TO_CN.get(key, ""),
                divine_value=divine or 0.0,
                chaos_value=chaos or 0.0,
                listed=listed or 0,
                source="poe2scout",
            )
        )
    return quotes


def _first_float(row: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key in row and row[key] is not None:
            try:
                value = float(row[key])
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
    return None


def _first_int(row: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        if key in row and row[key] is not None:
            try:
                return int(float(row[key]))
            except (TypeError, ValueError):
                continue
    return None


# --------------------------------------------------------------------------- 聚合
class RateService:
    """汇率服务：定时刷新 + 缓存 + 多源聚合。"""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.book = RateBook()
        self._lock = asyncio.Lock()
        self._last_refresh = 0.0

    async def ensure(self, *, force: bool = False) -> RateBook:
        ttl = max(1.0, self.cfg.gold.scout_refresh_minutes) * 60
        if not force and self._last_refresh and time.time() - self._last_refresh < ttl:
            return self.book
        async with self._lock:
            if not force and self._last_refresh and time.time() - self._last_refresh < ttl:
                return self.book
            if not force and not self._last_refresh and self.book.load_cache(max_age=ttl):
                self._last_refresh = self.book.updated_at
                return self.book
            await self._refresh()
            return self.book

    async def _refresh(self) -> None:
        sources: list[dict[str, Any]] = []
        quotes, report = await fetch_poe2scout(self.cfg, self.cfg.trade.league)
        sources.append(report)
        for quote in quotes:
            self.book.upsert(quote)

        # 用神圣/混乱的相对价把缺失的 divine_value 补齐
        self._fill_divine_values()

        if quotes:
            self.book.updated_at = time.time()
            self.book.sources = sources
            self.book.save_cache()
            self._last_refresh = self.book.updated_at
            log.info("汇率已更新：%s 个通货（来源 poe2scout）", len(quotes))
        else:
            self.book.sources = sources
            self._last_refresh = time.time()
            if self.book.load_cache(max_age=86400):
                log.warning("poe2scout 不可用（%s），沿用本地缓存汇率", report.get("error"))
            else:
                log.warning("poe2scout 不可用（%s），使用内置兜底汇率", report.get("error"))

    def _fill_divine_values(self) -> None:
        """只有 chaos 价的条目，用 divine/chaos 比率换算出神圣价。"""
        divine = self.book.quotes.get("divine")
        chaos_per_divine = 0.0
        if divine and divine.chaos_value > 0:
            chaos_per_divine = divine.chaos_value
        else:
            chaos_quote = self.book.quotes.get("chaos")
            if chaos_quote and chaos_quote.divine_value > 0:
                chaos_per_divine = 1.0 / chaos_quote.divine_value
        if chaos_per_divine <= 0:
            return
        for quote in self.book.quotes.values():
            if quote.divine_value <= 0 and quote.chaos_value > 0:
                quote.divine_value = quote.chaos_value / chaos_per_divine

    def update_config(self, cfg: AppConfig) -> None:
        self.cfg = cfg
