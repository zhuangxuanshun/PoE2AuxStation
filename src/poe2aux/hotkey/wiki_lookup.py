"""poe2db 编年史跳转：物品页 + 做装词缀池（#ModifiersCalc）。

映射的是 poe2db.tw 上按「底子 × 防御组合」划分的词缀池页面。
PoE2 的装备词缀池由**槽位 + 防御属性组合**共同决定 —— 同样是头盔，
纯护甲底子和护甲/闪避混合底子能出的词缀并不相同，所以必须按组合映射。
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from typing import Any

from ..catalog.models import SubtypeClass
from ..core.endpoints import POE2DB_BASE, POE2DB_LANGS
from ..core.logging_setup import get_logger
from .item_parser import ParsedItem, Rarity

log = get_logger(__name__)

MODIFIERS_ANCHOR = "#ModifiersCalc"

#: 防御组合代号
AR = "armour"
EV = "evasion"
ES = "energy_shield"


def _combo(*parts: str) -> frozenset[str]:
    return frozenset(parts)


#: 槽位 × 防御组合 -> poe2db 词缀池页面 slug。
#: 这是 63 个防御/底子词缀池页面的映射表（6 个装备槽 × 7 种防御组合 +
#: 武器/副手/饰品/其他类）。
DEFENCE_POOL_PAGES: dict[tuple[SubtypeClass, frozenset[str]], str] = {}


def _register(slot: SubtypeClass, combos: dict[frozenset[str], str]) -> None:
    for combo, slug in combos.items():
        DEFENCE_POOL_PAGES[(slot, combo)] = slug


# ---- 头盔（7 种组合）----
_register(
    SubtypeClass.HELMET,
    {
        _combo(AR): "Armour_Helmet",
        _combo(EV): "Evasion_Helmet",
        _combo(ES): "Energy_Shield_Helmet",
        _combo(AR, EV): "Armour_Evasion_Helmet",
        _combo(AR, ES): "Armour_Energy_Shield_Helmet",
        _combo(EV, ES): "Evasion_Energy_Shield_Helmet",
        _combo(AR, EV, ES): "Armour_Evasion_Energy_Shield_Helmet",
    },
)

# ---- 胸甲 ----
_register(
    SubtypeClass.BODY_ARMOUR,
    {
        _combo(AR): "Armour_Body_Armour",
        _combo(EV): "Evasion_Body_Armour",
        _combo(ES): "Energy_Shield_Body_Armour",
        _combo(AR, EV): "Armour_Evasion_Body_Armour",
        _combo(AR, ES): "Armour_Energy_Shield_Body_Armour",
        _combo(EV, ES): "Evasion_Energy_Shield_Body_Armour",
        _combo(AR, EV, ES): "Armour_Evasion_Energy_Shield_Body_Armour",
    },
)

# ---- 手套 ----
_register(
    SubtypeClass.GLOVES,
    {
        _combo(AR): "Armour_Gloves",
        _combo(EV): "Evasion_Gloves",
        _combo(ES): "Energy_Shield_Gloves",
        _combo(AR, EV): "Armour_Evasion_Gloves",
        _combo(AR, ES): "Armour_Energy_Shield_Gloves",
        _combo(EV, ES): "Evasion_Energy_Shield_Gloves",
        _combo(AR, EV, ES): "Armour_Evasion_Energy_Shield_Gloves",
    },
)

# ---- 鞋子 ----
_register(
    SubtypeClass.BOOTS,
    {
        _combo(AR): "Armour_Boots",
        _combo(EV): "Evasion_Boots",
        _combo(ES): "Energy_Shield_Boots",
        _combo(AR, EV): "Armour_Evasion_Boots",
        _combo(AR, ES): "Armour_Energy_Shield_Boots",
        _combo(EV, ES): "Evasion_Energy_Shield_Boots",
        _combo(AR, EV, ES): "Armour_Evasion_Energy_Shield_Boots",
    },
)

# ---- 盾 ----
_register(
    SubtypeClass.SHIELD,
    {
        _combo(AR): "Armour_Shield",
        _combo(EV): "Evasion_Shield",
        _combo(ES): "Energy_Shield_Shield",
        _combo(AR, EV): "Armour_Evasion_Shield",
        _combo(AR, ES): "Armour_Energy_Shield_Shield",
        _combo(EV, ES): "Evasion_Energy_Shield_Shield",
        _combo(AR, EV, ES): "Armour_Evasion_Energy_Shield_Shield",
    },
)

# ---- 小圆盾 ----
_register(
    SubtypeClass.BUCKLER,
    {
        _combo(EV): "Evasion_Buckler",
        _combo(AR, EV): "Armour_Evasion_Buckler",
        _combo(EV, ES): "Evasion_Energy_Shield_Buckler",
    },
)

# —— 法器（有能量护盾防御底子）——
_register(
    SubtypeClass.FOCUS,
    {
        _combo(ES): "Energy_Shield_Focus",
    },
)

#: 无防御组合的类别 -> 单一词缀池页面
FLAT_POOL_PAGES: dict[SubtypeClass, str] = {
    SubtypeClass.CROSSBOW: "Crossbow",
    SubtypeClass.BOW: "Bow",
    SubtypeClass.WAND: "Wand",
    SubtypeClass.SCEPTRE: "Sceptre",
    SubtypeClass.STAFF: "Staff",
    SubtypeClass.QUARTERSTAFF: "Quarterstaff",
    SubtypeClass.SPEAR: "Spear",
    SubtypeClass.FLAIL: "Flail",
    SubtypeClass.SWORD: "Sword",
    SubtypeClass.AXE: "Axe",
    SubtypeClass.MACE: "Mace",
    SubtypeClass.DAGGER: "Dagger",
    SubtypeClass.CLAW: "Claw",
    SubtypeClass.QUIVER: "Quiver",
    SubtypeClass.FOCUS: "Focus",
    SubtypeClass.RING: "Ring",
    SubtypeClass.AMULET: "Amulet",
    SubtypeClass.BELT: "Belt",
    SubtypeClass.JEWEL: "Jewel",
    SubtypeClass.FLASK: "Flask",
    SubtypeClass.CHARM: "Charm",
    SubtypeClass.WAYSTONE: "Waystone",
    SubtypeClass.RELIC: "Relic",
    SubtypeClass.SANCTUM: "Sanctum_Relic",
}


@dataclass
class LookupTarget:
    """一次热键查询解析出的跳转目标。"""

    kind: str
    """item / modifiers / search"""

    url: str
    label: str
    pool_slug: str = ""
    fallback: bool = False
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "url": self.url,
            "label": self.label,
            "pool_slug": self.pool_slug,
            "fallback": self.fallback,
            "note": self.note,
        }


def _lang_segment(lang: str) -> str:
    return POE2DB_LANGS.get(lang, "us")


def localized_term(item: ParsedItem, lang: str, index: Any = None) -> str:
    """取**目标站点语言**的物品名。

    poe2db 的 ``/cn/`` ``/tw/`` ``/us/`` 三个分站各用自己的语言，
    页面的 slug 也必须是该语言的名字 —— 用中文名去开英文页是 404。

    优先用三语对齐词库里对应语言的条目名；词库对不上时，
    中文与繁中之间用 OpenCC 互转兜底。
    """
    raw = item.search_term
    if not raw:
        return ""

    # 1) 三语词库：直接取该语言的条目名
    if index is not None:
        try:
            hits = index.search_items(raw, limit=5, subtype_hint=item.subtype)
        except Exception:
            hits = []
        for hit in hits or []:
            entry = getattr(hit, "entry", None)
            if entry is None:
                continue
            if lang == "en":
                value = entry.name_en or entry.type_en
            elif lang == "zh_tw":
                value = entry.name_tw or entry.type_tw
            else:
                value = entry.name_cn or entry.type_cn
            if value:
                return value

    # 2) 兜底：繁简互转
    if lang == "zh_cn":
        from ..catalog.translate import to_simplified

        return to_simplified(raw)
    if lang == "zh_tw":
        from ..catalog.translate import to_traditional

        return to_traditional(raw)
    return raw


def _slugify(name: str) -> str:
    """poe2db 的页面 slug 规则：空格转下划线，去撇号。"""
    cleaned = (name or "").strip().replace("'", "").replace("’", "")
    cleaned = cleaned.replace("-", "_")
    return urllib.parse.quote(cleaned.replace(" ", "_"), safe="_")


def item_page_url(item: ParsedItem, lang: str = "zh_cn", index: Any = None) -> LookupTarget:
    """物品页：独特物品用其名，否则用底子。

    名字取**目标分站语言**（``/cn/`` ``/tw/`` ``/us/`` 各自不同），
    否则用中文名开英文页必然 404。
    """
    seg = _lang_segment(lang)
    term = localized_term(item, lang, index)
    if not term:
        return LookupTarget(
            kind="search",
            url=f"{POE2DB_BASE}/{seg}/",
            label="poe2db 首页",
            fallback=True,
            note="未能从剪贴板识别出物品名",
        )
    slug = _slugify(term)
    label = f"{item.display_name} 的编年史页面"
    return LookupTarget(kind="item", url=f"{POE2DB_BASE}/{seg}/{slug}", label=label)


def modifiers_pool_url(
    item: ParsedItem, lang: str = "zh_cn", index: Any = None
) -> LookupTarget:
    """做装词缀池页面（直达 #ModifiersCalc 锚点）。"""
    seg = _lang_segment(lang)
    slot = item.subtype
    combo = frozenset(c for c in item.defence_combo if c in {AR, EV, ES})

    slug = ""
    note = ""
    fallback = False

    if combo and (slot, combo) in DEFENCE_POOL_PAGES:
        slug = DEFENCE_POOL_PAGES[(slot, combo)]
        note = f"{item.defence_label} 组合的词缀池"
    elif slot in FLAT_POOL_PAGES:
        slug = FLAT_POOL_PAGES[slot]
        note = "该类别的词缀池"
    elif combo:
        # 防御组合存在但没有精确页面：退化到该槽位的主防御页面
        primary = _primary_defence(item)
        candidate = DEFENCE_POOL_PAGES.get((slot, frozenset({primary}))) if primary else None
        if candidate:
            slug = candidate
            fallback = True
            note = f"未找到 {item.defence_label} 精确页面，已退化到主防御（{primary}）词缀池"

    if not slug:
        # 最后兜底：用底子名直接当页面，poe2db 上多数底子页也带 ModifiersCalc
        term = localized_term(item, lang, index)
        if term:
            slug = _slugify(term)
            fallback = True
            note = "未匹配到词缀池分类，直接打开底子页的词缀区块"
        else:
            return LookupTarget(
                kind="search",
                url=f"{POE2DB_BASE}/{seg}/",
                label="poe2db 首页",
                fallback=True,
                note="无法判定词缀池页面",
            )

    url = f"{POE2DB_BASE}/{seg}/{slug}{MODIFIERS_ANCHOR}"
    return LookupTarget(
        kind="modifiers",
        url=url,
        label=f"{item.display_name} 做装词缀池",
        pool_slug=slug,
        fallback=fallback,
        note=note,
    )


def _primary_defence(item: ParsedItem) -> str | None:
    """取数值最大的那项防御作为主防御。"""
    values = {
        AR: item.armour or 0,
        EV: item.evasion or 0,
        ES: item.energy_shield or 0,
    }
    best = max(values, key=lambda k: values[k])
    return best if values[best] > 0 else None


def trade_search_url(
    item: ParsedItem,
    realm_site: str,
    trade_path: str,
    league: str,
    index: Any = None,
) -> str:
    """官方市集网页搜索链接（带物品名预填）。

    市集网页的搜索框按**该服务器端的语言**匹配物品名，
    所以这里用目标端语言的名字（台服站用繁中、国际服用英文）。
    """
    realm_lang = "zh_tw" if "pathofexile.tw" in realm_site else (
        "zh_cn" if "qq.com" in realm_site else "en"
    )
    term = localized_term(item, realm_lang, index)
    if not term:
        return f"{realm_site}{trade_path}/{urllib.parse.quote(league, safe='')}"
    query = urllib.parse.quote(league, safe="")
    return f"{realm_site}{trade_path}/{query}?q={urllib.parse.quote(term)}"


def pool_page_count() -> int:
    """当前映射覆盖的词缀池页面数量。"""
    return len(set(DEFENCE_POOL_PAGES.values()) | set(FLAT_POOL_PAGES.values()))


def resolve_targets(
    item: ParsedItem, lang: str = "zh_cn", index: Any = None
) -> dict[str, LookupTarget]:
    """一次性给出物品页与词缀池两个目标。"""
    return {
        "item": item_page_url(item, lang, index),
        "modifiers": modifiers_pool_url(item, lang, index),
    }
