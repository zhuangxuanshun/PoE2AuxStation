"""挂单结果解析与价格归一化。

「按最低价优先排序」必须先把 chaos / exalted / divine / mirror 等不同计价
统一到同一标度，否则 `1 mirror` 会排在 `300 divine` 后面。
标度选 **神圣石 (divine)**，因为高价区间的参照物就是神圣。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..core.logging_setup import get_logger

log = get_logger(__name__)

#: 兜底汇率（以神圣石为 1.0）。运行时会被 rates 模块的实时汇率覆盖。
FALLBACK_RATES_IN_DIVINE: dict[str, float] = {
    "divine": 1.0,
    "mirror": 350.0,
    "exalted": 1.0 / 180.0,
    "chaos": 1.0 / 220.0,
    "annul": 1.0 / 12.0,
    "vaal": 1.0 / 90.0,
    "regal": 1.0 / 150.0,
    "alch": 1.0 / 400.0,
    "aug": 1.0 / 900.0,
    "transmute": 1.0 / 1200.0,
    "gold": 1.0 / 2_000_000.0,
    "chance": 1.0 / 60.0,
    "artificer": 1.0 / 100.0,
    "greater-jewellers-orb": 1.0 / 20.0,
    "perfect-jewellers-orb": 1.0 / 3.0,
    "exotic": 1.0 / 5.0,
}

#: 官方 price.currency 短名 -> 中文显示
CURRENCY_LABELS: dict[str, str] = {
    "divine": "神圣石",
    "mirror": "镜像石",
    "exalted": "崇高石",
    "chaos": "混乱石",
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
}


@dataclass
class Price:
    amount: float
    currency: str
    divine_value: float | None = None
    """归一化到神圣石的价值，用于跨币种比价排序。"""

    @property
    def label(self) -> str:
        return CURRENCY_LABELS.get(self.currency, self.currency)

    def display(self) -> str:
        amount = f"{self.amount:g}"
        return f"{amount} {self.label}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "amount": self.amount,
            "currency": self.currency,
            "label": self.label,
            "display": self.display(),
            "divine_value": round(self.divine_value, 4) if self.divine_value is not None else None,
        }


@dataclass
class Listing:
    """一条市集挂单。"""

    listing_id: str
    item_name: str = ""
    type_line: str = ""
    rarity: str = ""
    icon: str = ""
    seller: str = ""
    seller_online: bool = False
    price: Price | None = None
    whisper: str = ""
    indexed_at: str = ""
    item_level: int | None = None
    corrupted: bool = False
    identified: bool = True
    mods: list[str] = field(default_factory=list)
    implicit_mods: list[str] = field(default_factory=list)
    note: str = ""
    realm: str = "global"
    league: str = ""
    web_url: str = ""
    first_seen: float = field(default_factory=time.time)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def sort_key(self) -> float:
        """最低价优先的排序键；无价格的排到最后。"""
        if self.price is None:
            return float("inf")
        if self.price.divine_value is not None:
            return self.price.divine_value
        return float("inf")

    @property
    def title(self) -> str:
        if self.item_name and self.type_line and self.item_name != self.type_line:
            return f"{self.item_name} · {self.type_line}"
        return self.item_name or self.type_line or self.listing_id

    def as_dict(self) -> dict[str, Any]:
        return {
            "listing_id": self.listing_id,
            "title": self.title,
            "item_name": self.item_name,
            "type_line": self.type_line,
            "rarity": self.rarity,
            "icon": self.icon,
            "seller": self.seller,
            "seller_online": self.seller_online,
            "price": self.price.as_dict() if self.price else None,
            "whisper": self.whisper,
            "indexed_at": self.indexed_at,
            "item_level": self.item_level,
            "corrupted": self.corrupted,
            "identified": self.identified,
            "mods": list(self.mods),
            "implicit_mods": list(self.implicit_mods),
            "note": self.note,
            "realm": self.realm,
            "league": self.league,
            "web_url": self.web_url,
            "first_seen": self.first_seen,
            "sort_value": None if self.sort_key == float("inf") else round(self.sort_key, 4),
        }


class PriceNormalizer:
    """把任意计价换算到神圣石标度。"""

    def __init__(self, rates: dict[str, float] | None = None) -> None:
        self._rates = dict(FALLBACK_RATES_IN_DIVINE)
        if rates:
            self.update(rates)

    def update(self, rates: dict[str, float]) -> None:
        """注入实时汇率（key 为官方短名，value 为「1 单位 = 多少神圣石」）。"""
        for key, value in rates.items():
            try:
                val = float(value)
            except (TypeError, ValueError):
                continue
            if val > 0:
                self._rates[key.lower()] = val

    def to_divine(self, amount: float, currency: str) -> float | None:
        rate = self._rates.get((currency or "").lower())
        if rate is None:
            return None
        return amount * rate

    def normalize(self, price: Price | None) -> Price | None:
        if price is None:
            return None
        price.divine_value = self.to_divine(price.amount, price.currency)
        return price

    @property
    def rates(self) -> dict[str, float]:
        return dict(self._rates)


def parse_price(raw: dict[str, Any] | None) -> Price | None:
    if not isinstance(raw, dict):
        return None
    amount = raw.get("amount")
    currency = raw.get("currency")
    if amount is None or not currency:
        return None
    try:
        return Price(amount=float(amount), currency=str(currency).lower())
    except (TypeError, ValueError):
        return None


def parse_listing(
    entry: dict[str, Any],
    *,
    realm: str = "global",
    league: str = "",
    web_url: str = "",
    normalizer: PriceNormalizer | None = None,
) -> Listing | None:
    """解析官方 fetch 返回的单条 result。"""
    if not isinstance(entry, dict):
        return None
    listing_id = str(entry.get("id") or "")
    listing_raw = entry.get("listing") or {}
    item_raw = entry.get("item") or {}
    if not listing_id or not isinstance(listing_raw, dict) or not isinstance(item_raw, dict):
        return None

    account = listing_raw.get("account") or {}
    online = account.get("online")
    price = parse_price(listing_raw.get("price"))
    if normalizer is not None:
        price = normalizer.normalize(price)

    mods: list[str] = []
    for key in ("explicitMods", "craftedMods", "fracturedMods", "enchantMods", "runeMods"):
        values = item_raw.get(key)
        if isinstance(values, list):
            mods.extend(str(v) for v in values)

    implicits = item_raw.get("implicitMods")
    implicit_list = [str(v) for v in implicits] if isinstance(implicits, list) else []

    return Listing(
        listing_id=listing_id,
        item_name=str(item_raw.get("name") or ""),
        type_line=str(item_raw.get("typeLine") or item_raw.get("baseType") or ""),
        rarity=str(item_raw.get("rarity") or item_raw.get("frameType") or ""),
        icon=str(item_raw.get("icon") or ""),
        seller=str(account.get("name") or ""),
        seller_online=bool(online),
        price=price,
        whisper=str(listing_raw.get("whisper") or ""),
        indexed_at=str(listing_raw.get("indexed") or ""),
        item_level=_opt_int(item_raw.get("ilvl")),
        corrupted=bool(item_raw.get("corrupted")),
        identified=bool(item_raw.get("identified", True)),
        mods=mods,
        implicit_mods=implicit_list,
        note=str(item_raw.get("note") or ""),
        realm=realm,
        league=league,
        web_url=web_url,
        raw=entry,
    )


def sort_listings(listings: list[Listing]) -> list[Listing]:
    """最低价优先。"""
    return sorted(listings, key=lambda l: (l.sort_key, l.indexed_at))


def dedupe_listings(listings: list[Listing]) -> list[Listing]:
    """按 listing_id 去重，保留首次出现。"""
    seen: set[str] = set()
    out: list[Listing] = []
    for item in listings:
        if item.listing_id in seen:
            continue
        seen.add(item.listing_id)
        out.append(item)
    return out


def _opt_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
