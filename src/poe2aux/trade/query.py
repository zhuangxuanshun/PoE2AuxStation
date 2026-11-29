"""市集查询条件构造 —— 高价区间、腐化/圣化/裂变/工艺等官方状态项过滤。

高价区间的关键设计（用户明确要求）：
当目标价落在**高神圣 / 镜子档位**时，直接走「精准神圣筛选」，
即把 price.min 按神圣石计价下沉到官方查询里，让服务端先把便宜单滤掉，
而不是把一堆 1-5 div 的单子拉回本地再筛 —— 否则配额全浪费在垃圾单上。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from ..core.logging_setup import get_logger

log = get_logger(__name__)

#: 官方状态项（filters.misc_filters.filters 下的布尔/枚举项）
#: 键为本程序内部名，值为 (官方字段名, 中文标签)
STATUS_FILTERS: dict[str, tuple[str, str]] = {
    "corrupted": ("corrupted", "腐化"),
    "double_corrupted": ("double_corrupted", "双重腐化"),
    "sanctified": ("sanctified", "圣化"),
    "fractured": ("fractured_item", "裂变"),
    "crafted": ("crafted_item", "工艺"),
    "mirrored": ("mirrored", "复制"),
    "identified": ("identified", "已鉴定"),
    "enchanted": ("enchanted_item", "附魔"),
    "synthesised": ("synthesised_item", "忆境"),
    "veiled": ("veiled_item", "隐匿"),
    "unidentified_tier": ("unidentified_tier", "未鉴定阶级"),
}

#: 认定为「高价档位」的通货 —— 命中即启用精准筛选
HIGH_VALUE_CURRENCIES = {"divine", "mirror", "exalted"}

#: 高价阈值（以神圣石计）：目标价超过这个数就认为是高神圣档
HIGH_DIVINE_THRESHOLD = 8.0

Rarity = Literal["normal", "magic", "rare", "unique", "any", "nonunique"]


@dataclass
class StatFilter:
    """单条词缀筛选。"""

    stat_id: str
    min_value: float | None = None
    max_value: float | None = None
    disabled: bool = False
    label: str = ""

    def to_official(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"id": self.stat_id, "disabled": self.disabled}
        value: dict[str, float] = {}
        if self.min_value is not None:
            value["min"] = self.min_value
        if self.max_value is not None:
            value["max"] = self.max_value
        if value:
            payload["value"] = value
        return payload


@dataclass
class StatGroup:
    """词缀组：and / count / weight 等。"""

    kind: Literal["and", "if", "count", "not", "weight"] = "and"
    filters: list[StatFilter] = field(default_factory=list)
    min_count: int | None = None
    max_count: int | None = None

    def to_official(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": self.kind,
            "filters": [f.to_official() for f in self.filters],
        }
        if self.kind in {"count", "weight"}:
            value: dict[str, int] = {}
            if self.min_count is not None:
                value["min"] = self.min_count
            if self.max_count is not None:
                value["max"] = self.max_count
            if value:
                payload["value"] = value
        return payload


@dataclass
class PriceRange:
    """价格区间（核心需求：min_price ~ max_price）。"""

    min_price: float | None = None
    max_price: float | None = None
    currency: str = "divine"
    """计价通货：divine / chaos / exalted / mirror ... 官方 price.option 值。"""

    def is_high_value(self) -> bool:
        """是否属于高神圣 / 镜子档位。"""
        cur = (self.currency or "").lower()
        if cur in {"mirror", "mirror-of-kalandra"}:
            return True
        if cur not in HIGH_VALUE_CURRENCIES:
            return False
        if self.min_price is None:
            return False
        return self.min_price >= HIGH_DIVINE_THRESHOLD

    def to_official(self) -> dict[str, Any] | None:
        value: dict[str, Any] = {}
        if self.min_price is not None:
            value["min"] = self.min_price
        if self.max_price is not None:
            value["max"] = self.max_price
        if not value:
            return None
        if self.currency:
            value["option"] = self.currency
        return value

    def describe(self) -> str:
        cur = self.currency or "?"
        if self.min_price is not None and self.max_price is not None:
            return f"{self.min_price:g} ~ {self.max_price:g} {cur}"
        if self.min_price is not None:
            return f"≥ {self.min_price:g} {cur}"
        if self.max_price is not None:
            return f"≤ {self.max_price:g} {cur}"
        return "不限价"


@dataclass
class TradeQuery:
    """一次市集搜索的完整条件。"""

    name: str = ""
    """独特物品名（可空）。"""

    type_name: str = ""
    """底子英文名（官方 query.type）。"""

    term: str = ""
    """自由文本搜索。"""

    category: str = ""
    """官方 category 过滤，如 weapon.crossbow / armour.boots。"""

    rarity: Rarity | str = ""
    price: PriceRange = field(default_factory=PriceRange)
    stat_groups: list[StatGroup] = field(default_factory=list)
    status: dict[str, bool | str] = field(default_factory=dict)
    """腐化/圣化/裂变/工艺等，值为 True/False/"any"。"""

    item_level: tuple[int | None, int | None] = (None, None)
    quality: tuple[int | None, int | None] = (None, None)
    gem_level: tuple[int | None, int | None] = (None, None)
    sockets: tuple[int | None, int | None] = (None, None)
    online_only: bool = True
    listed_within: str = ""
    """挂单时间过滤：1day / 3days / 1week ...（官方 listed 选项）"""

    sort_by: str = "price"
    sort_dir: Literal["asc", "desc"] = "asc"
    """命中低价后按最低价优先 —— 默认 price asc。"""

    indexed_within: str = ""

    # ------------------------------------------------------------------ 构造
    def to_official(self) -> dict[str, Any]:
        """构造官方 POST /api/trade2/search/poe2/{league} 的 body。"""
        query: dict[str, Any] = {"status": {"option": "online" if self.online_only else "any"}}

        if self.name:
            query["name"] = self.name
        if self.type_name:
            query["type"] = self.type_name
        if self.term:
            query["term"] = self.term

        stats = [g.to_official() for g in self.stat_groups if g.filters]
        if stats:
            query["stats"] = stats

        filters: dict[str, Any] = {}

        # --- 交易筛选（价格 / 挂单时间）---
        trade_filters: dict[str, Any] = {}
        price = self.price.to_official()
        if price:
            trade_filters["price"] = price
            if self.price.is_high_value():
                log.debug(
                    "高价档位（%s）启用服务端精准筛选，避免被便宜单淹没",
                    self.price.describe(),
                )
        if self.listed_within:
            trade_filters["listed"] = {"option": self.listed_within}
        if self.indexed_within:
            trade_filters["indexed"] = {"option": self.indexed_within}
        if trade_filters:
            filters["trade_filters"] = {"filters": trade_filters}

        # --- 类型筛选 ---
        type_filters: dict[str, Any] = {}
        if self.category:
            type_filters["category"] = {"option": self.category}
        if self.rarity:
            type_filters["rarity"] = {"option": self.rarity}
        ilvl = _range_payload(self.item_level)
        if ilvl:
            type_filters["ilvl"] = ilvl
        quality = _range_payload(self.quality)
        if quality:
            type_filters["quality"] = quality
        if type_filters:
            filters["type_filters"] = {"filters": type_filters}

        # --- 杂项筛选（状态项 / 宝石等级）---
        misc: dict[str, Any] = {}
        for key, value in self.status.items():
            official = STATUS_FILTERS.get(key, (key, key))[0]
            if value is None or value == "any" or value == "":
                continue
            misc[official] = {"option": _bool_option(value)}
        glvl = _range_payload(self.gem_level)
        if glvl:
            misc["gem_level"] = glvl
        if misc:
            filters["misc_filters"] = {"filters": misc}

        socket_range = _range_payload(self.sockets)
        if socket_range:
            filters["socket_filters"] = {"filters": {"sockets": socket_range}}

        if filters:
            query["filters"] = filters

        return {
            "query": query,
            "sort": {self.sort_by: self.sort_dir},
        }

    def describe(self) -> str:
        bits = []
        if self.name:
            bits.append(self.name)
        if self.type_name:
            bits.append(self.type_name)
        if self.term:
            bits.append(f"“{self.term}”")
        if not bits:
            bits.append(self.category or "全部")
        desc = " / ".join(bits)
        price = self.price.describe()
        extras = [STATUS_FILTERS.get(k, (k, k))[1] for k, v in self.status.items() if v is True]
        suffix = f"（{'、'.join(extras)}）" if extras else ""
        return f"{desc} [{price}]{suffix}"

    @property
    def high_value_mode(self) -> bool:
        return self.price.is_high_value()


def _range_payload(pair: tuple[int | None, int | None]) -> dict[str, int] | None:
    low, high = pair
    payload: dict[str, int] = {}
    if low is not None:
        payload["min"] = low
    if high is not None:
        payload["max"] = high
    return payload or None


def _bool_option(value: bool | str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def query_from_dict(data: dict[str, Any]) -> TradeQuery:
    """从前端 / 规则文件的 dict 还原 TradeQuery。"""
    price_raw = data.get("price") or {}
    price = PriceRange(
        min_price=_opt_float(price_raw.get("min_price")),
        max_price=_opt_float(price_raw.get("max_price")),
        currency=str(price_raw.get("currency") or "divine"),
    )
    groups: list[StatGroup] = []
    for g in data.get("stat_groups") or []:
        filters = [
            StatFilter(
                stat_id=str(f.get("stat_id") or ""),
                min_value=_opt_float(f.get("min_value")),
                max_value=_opt_float(f.get("max_value")),
                disabled=bool(f.get("disabled")),
                label=str(f.get("label") or ""),
            )
            for f in g.get("filters") or []
            if f.get("stat_id")
        ]
        if filters:
            groups.append(
                StatGroup(
                    kind=str(g.get("kind") or "and"),  # type: ignore[arg-type]
                    filters=filters,
                    min_count=_opt_int(g.get("min_count")),
                    max_count=_opt_int(g.get("max_count")),
                )
            )
    return TradeQuery(
        name=str(data.get("name") or ""),
        type_name=str(data.get("type_name") or ""),
        term=str(data.get("term") or ""),
        category=str(data.get("category") or ""),
        rarity=str(data.get("rarity") or ""),
        price=price,
        stat_groups=groups,
        status={k: v for k, v in (data.get("status") or {}).items()},
        item_level=(_opt_int(data.get("ilvl_min")), _opt_int(data.get("ilvl_max"))),
        quality=(_opt_int(data.get("quality_min")), _opt_int(data.get("quality_max"))),
        gem_level=(_opt_int(data.get("gem_level_min")), _opt_int(data.get("gem_level_max"))),
        sockets=(_opt_int(data.get("sockets_min")), _opt_int(data.get("sockets_max"))),
        online_only=bool(data.get("online_only", True)),
        listed_within=str(data.get("listed_within") or ""),
        sort_by=str(data.get("sort_by") or "price"),
        sort_dir=str(data.get("sort_dir") or "asc"),  # type: ignore[arg-type]
        indexed_within=str(data.get("indexed_within") or ""),
    )


def _opt_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _opt_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None
