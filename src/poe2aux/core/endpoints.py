"""官方端点配置表 —— 三端（国际服 / 台服 / 国服）域名与路由集中声明。

端点结构按 PoE 官方 Trade2 的通用形式组织（search / fetch / live WS / 静态数据），
并且**全部可被 data/endpoints.json 覆盖**：官方若调整路由，用户无需等更新、
自己改一份 JSON 即可继续用。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any

from .logging_setup import get_logger
from .paths import data_dir

log = get_logger(__name__)


@dataclass(frozen=True)
class RealmEndpoints:
    """单个服务器区域（realm）的端点集合。"""

    key: str
    label: str
    lang: str
    site: str
    """站点根，用于拼 Referer / Origin / Cookie 域。"""

    trade_path: str
    """市集前端路径前缀，例如 /trade2/search/poe2。"""

    api_search: str
    """POST 搜索：{league} 占位。"""

    api_fetch: str
    """GET 取详情：{ids} 与 {query} 占位。"""

    api_exchange: str
    """POST 通货兑换（金币/通货盘口）：{league} 占位。"""

    ws_live: str
    """Live Search WebSocket：{league}/{search_id} 占位。"""

    data_items: str
    """静态数据：物品底子分类。"""

    data_stats: str
    """静态数据：词缀（stats）。"""

    data_static: str
    """静态数据：通货图标与兑换项。"""

    cookie_domain: str = ""
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def web_search_url(self, league: str, search_id: str) -> str:
        """玩家可点击的「直达市集」网页地址。"""
        return f"{self.site}{self.trade_path}/{_q(league)}/{search_id}"

    def search_url(self, league: str) -> str:
        return self.api_search.format(league=_q(league))

    def fetch_url(self, ids: list[str], query_id: str | None = None) -> str:
        joined = ",".join(ids)
        suffix = f"?query={query_id}" if query_id else ""
        return self.api_fetch.format(ids=joined, query=suffix)

    def exchange_url(self, league: str) -> str:
        return self.api_exchange.format(league=_q(league))

    def live_url(self, league: str, search_id: str) -> str:
        return self.ws_live.format(league=_q(league), search_id=search_id)

    @property
    def origin(self) -> str:
        return self.site


def _q(value: str) -> str:
    from urllib.parse import quote

    return quote(value, safe="")


# --------------------------------------------------------------------------- 内置表
_GLOBAL = RealmEndpoints(
    key="global",
    label="国际服 (pathofexile.com)",
    lang="en",
    site="https://www.pathofexile.com",
    trade_path="/trade2/search/poe2",
    api_search="https://www.pathofexile.com/api/trade2/search/poe2/{league}",
    api_fetch="https://www.pathofexile.com/api/trade2/fetch/{ids}{query}",
    api_exchange="https://www.pathofexile.com/api/trade2/exchange/poe2/{league}",
    ws_live="wss://www.pathofexile.com/api/trade2/live/poe2/{league}/{search_id}",
    data_items="https://www.pathofexile.com/api/trade2/data/items",
    data_stats="https://www.pathofexile.com/api/trade2/data/stats",
    data_static="https://www.pathofexile.com/api/trade2/data/static",
    cookie_domain=".pathofexile.com",
    notes="英文词库主源；POESESSID 取自 pathofexile.com。",
)

_TW = RealmEndpoints(
    key="tw",
    label="台服 (pathofexile.tw / Garena)",
    lang="zh_tw",
    site="https://pathofexile.tw",
    trade_path="/trade2/search/poe2",
    api_search="https://pathofexile.tw/api/trade2/search/poe2/{league}",
    api_fetch="https://pathofexile.tw/api/trade2/fetch/{ids}{query}",
    api_exchange="https://pathofexile.tw/api/trade2/exchange/poe2/{league}",
    ws_live="wss://pathofexile.tw/api/trade2/live/poe2/{league}/{search_id}",
    data_items="https://pathofexile.tw/api/trade2/data/items",
    data_stats="https://pathofexile.tw/api/trade2/data/stats",
    data_static="https://pathofexile.tw/api/trade2/data/static",
    cookie_domain=".pathofexile.tw",
    notes="繁中词库主源；台服赛季名与国际服不同，需各自填写。",
)

_CN = RealmEndpoints(
    key="cn",
    label="国服 (poe2.qq.com)",
    lang="zh_cn",
    site="https://poe2.qq.com",
    trade_path="/trade2/search/poe2",
    api_search="https://poe2.qq.com/api/trade2/search/poe2/{league}",
    api_fetch="https://poe2.qq.com/api/trade2/fetch/{ids}{query}",
    api_exchange="https://poe2.qq.com/api/trade2/exchange/poe2/{league}",
    ws_live="wss://poe2.qq.com/api/trade2/live/poe2/{league}/{search_id}",
    data_items="https://poe2.qq.com/api/trade2/data/items",
    data_stats="https://poe2.qq.com/api/trade2/data/stats",
    data_static="https://poe2.qq.com/api/trade2/data/static",
    cookie_domain=".qq.com",
    notes="简中词库源；国服接口与国际服可能存在差异，失败时自动回退内置种子词库。",
)

REALMS: dict[str, RealmEndpoints] = {r.key: r for r in (_GLOBAL, _TW, _CN)}

# 第三方行情源（金币倒货用）
POE2SCOUT_BASE = "https://poe2scout.com"
POE2SCOUT_API = "https://poe2scout.com/api"

# 编年史 / 词缀池
POE2DB_BASE = "https://poe2db.tw"
POE2DB_LANGS = {"en": "us", "zh_tw": "tw", "zh_cn": "cn"}

OVERRIDE_FILE = "endpoints.json"


def load_realms() -> dict[str, RealmEndpoints]:
    """加载端点表，并应用 data/endpoints.json 的用户覆盖。"""
    realms = dict(REALMS)
    path = data_dir() / OVERRIDE_FILE
    if not path.exists():
        return realms
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("endpoints.json 解析失败(%s)，使用内置端点表", exc)
        return realms

    valid = {f.name for f in RealmEndpoints.__dataclass_fields__.values()}
    for key, patch in (raw or {}).items():
        if not isinstance(patch, dict):
            continue
        base = realms.get(key)
        clean = {k: v for k, v in patch.items() if k in valid and k != "key"}
        if base is None:
            required = valid - {"cookie_domain", "notes", "extra"}
            if not required.issubset(set(clean) | {"key"}):
                log.warning("endpoints.json 中新区域 %s 字段不完整，已跳过", key)
                continue
            try:
                realms[key] = RealmEndpoints(key=key, **clean)
            except TypeError as exc:
                log.warning("endpoints.json 中新区域 %s 构造失败：%s", key, exc)
            continue
        try:
            realms[key] = replace(base, **clean)
            log.info("已应用 endpoints.json 对 %s 的覆盖：%s", key, sorted(clean))
        except TypeError as exc:
            log.warning("endpoints.json 覆盖 %s 失败：%s", key, exc)
    return realms


def get_realm(key: str) -> RealmEndpoints:
    realms = load_realms()
    if key in realms:
        return realms[key]
    log.warning("未知 realm=%s，回退 global", key)
    return realms["global"]


def write_override_template() -> str:
    """导出一份覆盖模板，方便用户在官方改路由时自助修正。"""
    template = {
        key: {
            "label": r.label,
            "site": r.site,
            "trade_path": r.trade_path,
            "api_search": r.api_search,
            "api_fetch": r.api_fetch,
            "api_exchange": r.api_exchange,
            "ws_live": r.ws_live,
            "data_items": r.data_items,
            "data_stats": r.data_stats,
            "data_static": r.data_static,
        }
        for key, r in REALMS.items()
    }
    return json.dumps(template, ensure_ascii=False, indent=2)
