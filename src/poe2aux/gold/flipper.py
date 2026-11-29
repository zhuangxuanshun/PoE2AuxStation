"""藏身处 NPC 金币倒货套利计算器。

模型
----
NPC（藏身处商人）按**固定比例**用金币卖出通货；玩家市场则按供需定价。
两者存在偏差时就有套利空间。

路线类型：
  * **2 步直倒**：金币 ──NPC买入──► 通货 A ──玩家市场卖出──► 金币/神圣
  * **3 步闭环**：金币 ──NPC──► A ──玩家市场──► B ──玩家市场/NPC──► 回到金币
    闭环要求终点能折回金币标度，否则无法衡量「每万金币收益」。

排序指标
--------
  * **Gold Efficiency（每万金币收益）** = 净收益(神圣) / 投入金币 × 10000
    —— 这是金币受限时的首要指标：金币是稀缺资源，而不是神圣。
  * **ROI** = 净收益 / 投入成本
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from ..core.config import AppConfig, GoldConfig
from ..core.logging_setup import get_logger
from .rates import CurrencyQuote, RateBook

log = get_logger(__name__)

#: 藏身处 NPC 可用金币直接购买的通货及其基准单价（金币/个）。
#: 这些是社区观测值，玩家可在界面上按自己服务器的实际盘口覆盖。
DEFAULT_NPC_GOLD_PRICES: dict[str, float] = {
    "transmute": 300.0,
    "aug": 600.0,
    "alch": 2_000.0,
    "regal": 6_000.0,
    "chance": 9_000.0,
    "vaal": 18_000.0,
    "chaos": 25_000.0,
    "exalted": 30_000.0,
    "annul": 220_000.0,
    "artificer": 20_000.0,
    "glassblower": 4_000.0,
    "whetstone": 1_500.0,
    "scrap": 1_500.0,
    "arcanist": 4_000.0,
}

StepKind = Literal["npc_buy", "market_sell", "market_swap", "npc_sell"]


@dataclass
class Step:
    """路线中的一步。"""

    kind: StepKind
    from_currency: str
    to_currency: str
    from_amount: float
    to_amount: float
    unit_price: float = 0.0
    venue: str = ""
    """NPC / 玩家市场"""

    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "from_currency": self.from_currency,
            "to_currency": self.to_currency,
            "from_amount": round(self.from_amount, 4),
            "to_amount": round(self.to_amount, 4),
            "unit_price": round(self.unit_price, 4),
            "venue": self.venue,
            "note": self.note,
        }


@dataclass
class Route:
    """一条完整套利路线。"""

    route_id: str
    hops: int
    steps: list[Step] = field(default_factory=list)
    gold_in: float = 0.0
    """投入金币。"""

    divine_out: float = 0.0
    """产出（折算为神圣石）。"""

    divine_cost: float = 0.0
    """投入成本（金币折算为神圣石）。"""

    fee_divine: float = 0.0
    profit_divine: float = 0.0
    roi_pct: float = 0.0
    gold_efficiency: float = 0.0
    """每万金币收益（神圣石）。"""

    liquidity: int = 0
    """路线上最弱一环的挂单数。"""

    labels: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    @property
    def path_text(self) -> str:
        if not self.steps:
            return ""
        names = [self.steps[0].from_currency] + [s.to_currency for s in self.steps]
        return " → ".join(names)

    def as_dict(self) -> dict[str, Any]:
        return {
            "route_id": self.route_id,
            "hops": self.hops,
            "path": self.path_text,
            "path_labels": " → ".join(self.labels) if self.labels else self.path_text,
            "steps": [s.as_dict() for s in self.steps],
            "gold_in": round(self.gold_in, 1),
            "divine_out": round(self.divine_out, 4),
            "divine_cost": round(self.divine_cost, 4),
            "fee_divine": round(self.fee_divine, 4),
            "profit_divine": round(self.profit_divine, 4),
            "roi_pct": round(self.roi_pct, 2),
            "gold_efficiency": round(self.gold_efficiency, 4),
            "liquidity": self.liquidity,
            "warnings": list(self.warnings),
            "created_at": self.created_at,
        }


class GoldFlipper:
    """套利路线搜索。"""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.npc_prices: dict[str, float] = dict(DEFAULT_NPC_GOLD_PRICES)

    def update_config(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def set_npc_price(self, key: str, gold_price: float) -> None:
        """允许玩家按自己服的实际 NPC 盘口覆盖单价。"""
        if gold_price > 0:
            self.npc_prices[key] = gold_price
        else:
            self.npc_prices.pop(key, None)

    # ------------------------------------------------------------------ 计算
    def compute(self, book: RateBook, gcfg: GoldConfig | None = None) -> list[Route]:
        """枚举所有可行路线并排序。"""
        gcfg = gcfg or self.cfg.gold
        gold_per_divine = book.gold_per_divine()
        if gold_per_divine <= 0:
            log.warning("缺少金币汇率，无法计算套利")
            return []

        budget = max(0.0, float(gcfg.budget_gold))
        if budget <= 0:
            return []

        fee_rate = max(0.0, gcfg.npc_fee_pct) / 100.0
        routes: list[Route] = []

        # 可从 NPC 买到、且玩家市场有报价的通货
        buyable: list[tuple[str, float, CurrencyQuote]] = []
        for key, npc_price in self.npc_prices.items():
            quote = book.quotes.get(key)
            if quote is None or quote.divine_value <= 0 or npc_price <= 0:
                continue
            buyable.append((key, npc_price, quote))

        if not buyable:
            log.warning("没有可用的 NPC 盘口与市场报价交集")
            return []

        for key, npc_price, quote in buyable:
            route = self._two_step(key, npc_price, quote, budget, fee_rate, gold_per_divine, gcfg)
            if route is not None:
                routes.append(route)

        if gcfg.max_hops >= 3:
            targets = book.tradeable(min_listed=0)
            for (key, npc_price, quote) in buyable:
                for mid in targets:
                    if mid.key == key:
                        continue
                    route = self._three_step(
                        key, npc_price, quote, mid, budget, fee_rate, gold_per_divine, gcfg, book
                    )
                    if route is not None:
                        routes.append(route)

        # 过滤与排序
        filtered = [r for r in routes if r.roi_pct >= gcfg.min_roi_pct]
        key_fn = {
            "gold_efficiency": lambda r: -r.gold_efficiency,
            "roi": lambda r: -r.roi_pct,
            "profit": lambda r: -r.profit_divine,
        }.get(gcfg.sort_by, lambda r: -r.gold_efficiency)
        filtered.sort(key=key_fn)
        return filtered[: max(1, gcfg.top_n)]

    def _two_step(
        self,
        key: str,
        npc_price: float,
        quote: CurrencyQuote,
        budget: float,
        fee_rate: float,
        gold_per_divine: float,
        gcfg: GoldConfig,
    ) -> Route | None:
        """金币 → NPC 买通货 → 玩家市场卖出。"""
        units = budget / npc_price
        if units < 1:
            return None
        units = float(int(units))  # 通货按整个买
        gold_spent = units * npc_price

        # 卖给玩家同样要吃一次买卖价差，否则会系统性高估收益
        spread = self._spread(quote)
        gross_divine = units * quote.divine_value
        net_divine = gross_divine * (1.0 - fee_rate) * (1.0 - spread)
        fee_divine = gross_divine - net_divine
        cost_divine = gold_spent / gold_per_divine
        profit = net_divine - cost_divine

        route = Route(
            route_id=f"2:{key}",
            hops=2,
            gold_in=gold_spent,
            divine_out=net_divine,
            divine_cost=cost_divine,
            fee_divine=fee_divine,
            profit_divine=profit,
            roi_pct=(profit / cost_divine * 100.0) if cost_divine > 0 else 0.0,
            gold_efficiency=(profit / gold_spent * 10_000.0) if gold_spent > 0 else 0.0,
            liquidity=quote.listed,
            labels=["金币", quote.label],
        )
        route.steps = [
            Step(
                kind="npc_buy",
                from_currency="gold",
                to_currency=key,
                from_amount=gold_spent,
                to_amount=units,
                unit_price=npc_price,
                venue="藏身处 NPC",
                note=f"{npc_price:,.0f} 金币/个",
            ),
            Step(
                kind="market_sell",
                from_currency=key,
                to_currency="divine",
                from_amount=units,
                to_amount=net_divine,
                unit_price=quote.divine_value,
                venue="玩家市场",
                note=f"扣 {fee_rate * 100:.1f}% 手续费 + {spread * 100:.1f}% 价差后 {net_divine:.3f} 神圣",
            ),
        ]
        self._annotate(route, quote, gcfg)
        return route

    def _three_step(
        self,
        key: str,
        npc_price: float,
        quote: CurrencyQuote,
        mid: CurrencyQuote,
        budget: float,
        fee_rate: float,
        gold_per_divine: float,
        gcfg: GoldConfig,
        book: RateBook,
    ) -> Route | None:
        """金币 → NPC 买 A → 市场换 B → B 折现回金币标度（三步闭环）。

        这里必须用 **买卖双边价差**，否则三步在数学上会退化：
        若 A→B 与 B→神圣 都按同一组中间价换算，中间币会被直接约掉，
        所有中间币算出来的收益完全相同（而且会冒出 A→神圣→神圣 这种假路线）。
        真实世界里每次成交都要吃一次买卖价差 ``spread``，这才是三步闭环
        跑不跑得通的决定因素。
        """
        if mid.divine_value <= 0 or quote.divine_value <= 0:
            return None
        # 终点必须折回金币标度，且中间币不能与起点/终点重合，否则不是有效闭环
        if mid.key in {key, "divine", "gold"}:
            return None

        units_a = budget / npc_price
        if units_a < 1:
            return None
        units_a = float(int(units_a))
        gold_spent = units_a * npc_price

        spread = self._spread(mid, quote)

        # 第 1 次成交：A -> B，吃一次价差 + 手续费
        value_a_divine = units_a * quote.divine_value
        proceeds_a = value_a_divine * (1.0 - fee_rate) * (1.0 - spread)
        units_b = proceeds_a / mid.divine_value
        if units_b <= 0:
            return None

        # 第 2 次成交：B -> 神圣，再吃一次
        gross_b = units_b * mid.divine_value
        net_divine = gross_b * (1.0 - fee_rate) * (1.0 - spread)

        fee_total = max(0.0, value_a_divine - net_divine)
        cost_divine = gold_spent / gold_per_divine
        profit = net_divine - cost_divine

        route = Route(
            route_id=f"3:{key}:{mid.key}",
            hops=3,
            gold_in=gold_spent,
            divine_out=net_divine,
            divine_cost=cost_divine,
            fee_divine=fee_total,
            profit_divine=profit,
            roi_pct=(profit / cost_divine * 100.0) if cost_divine > 0 else 0.0,
            gold_efficiency=(profit / gold_spent * 10_000.0) if gold_spent > 0 else 0.0,
            liquidity=min(quote.listed, mid.listed),
            labels=["金币", quote.label, mid.label],
        )
        route.steps = [
            Step(
                kind="npc_buy",
                from_currency="gold",
                to_currency=key,
                from_amount=gold_spent,
                to_amount=units_a,
                unit_price=npc_price,
                venue="藏身处 NPC",
                note=f"{npc_price:,.0f} 金币/个",
            ),
            Step(
                kind="market_swap",
                from_currency=key,
                to_currency=mid.key,
                from_amount=units_a,
                to_amount=units_b,
                unit_price=quote.divine_value / mid.divine_value,
                venue="玩家市场",
                note=f"换得 {units_b:.2f} {mid.label}（价差 {spread * 100:.1f}%）",
            ),
            Step(
                kind="market_sell",
                from_currency=mid.key,
                to_currency="divine",
                from_amount=units_b,
                to_amount=net_divine,
                unit_price=mid.divine_value,
                venue="玩家市场",
                note=f"折现 {net_divine:.3f} 神圣",
            ),
        ]
        self._annotate(route, quote, gcfg, mid)
        return route

    @staticmethod
    def _spread(*quotes: CurrencyQuote) -> float:
        """按流动性估算单次成交的买卖价差。

        薄盘口（挂单少）的价差显著更大 —— 这正是为什么高收益的冷门
        中间币往往实际跑不出来。取路线上最薄一环为准。
        """
        worst = 0.0
        for quote in quotes:
            listed = max(0, quote.listed)
            if listed >= 1000:
                spread = 0.01
            elif listed >= 300:
                spread = 0.025
            elif listed >= 100:
                spread = 0.05
            elif listed >= 20:
                spread = 0.09
            else:
                spread = 0.15
            worst = max(worst, spread)
        return worst

    def _annotate(
        self,
        route: Route,
        quote: CurrencyQuote,
        gcfg: GoldConfig,
        mid: CurrencyQuote | None = None,
    ) -> None:
        """补充风险提示 —— 收益再高，流动性不足也换不出去。"""
        for q in (quote, mid):
            if q is None:
                continue
            if q.source == "fallback":
                route.warnings.append(f"{q.label} 使用的是内置兜底汇率，请以实盘为准")
            if gcfg.min_liquidity and 0 < q.listed < gcfg.min_liquidity:
                route.warnings.append(f"{q.label} 盘口仅 {q.listed} 单，流动性不足")
            elif q.listed == 0:
                route.warnings.append(f"{q.label} 无挂单数据，成交速度未知")
        if route.hops == 3:
            route.warnings.append("三步闭环需两次市场成交，实际滑点通常高于估算")


class FlipperService:
    """倒货服务门面。"""

    def __init__(self, cfg: AppConfig, rate_service: Any) -> None:
        self.cfg = cfg
        self.rates = rate_service
        self.flipper = GoldFlipper(cfg)

    def update_config(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.flipper.update_config(cfg)
        self.rates.update_config(cfg)

    async def best_routes(self, *, force: bool = False) -> dict[str, Any]:
        book = await self.rates.ensure(force=force)
        routes = self.flipper.compute(book, self.cfg.gold)
        return {
            "routes": [r.as_dict() for r in routes],
            "count": len(routes),
            "gold_per_divine": round(book.gold_per_divine(), 2),
            "budget_gold": self.cfg.gold.budget_gold,
            "npc_fee_pct": self.cfg.gold.npc_fee_pct,
            "sort_by": self.cfg.gold.sort_by,
            "rates_updated_at": book.updated_at,
            "rate_sources": book.sources,
            "npc_prices": dict(self.flipper.npc_prices),
        }

    async def rate_table(self, *, force: bool = False) -> dict[str, Any]:
        book = await self.rates.ensure(force=force)
        return book.as_dict()
