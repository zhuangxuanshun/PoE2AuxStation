"""词库数据模型 + 武器/防具子类型护栏。

护栏存在的原因：繁简混搜时，「十字弓」(Crossbow) 与「细杖」(Sceptre) 之类
完全不同的子类型，在字形/拼音/模糊分数上可能彼此接近。一旦错配，
监控规则会挂到错误的底子上，白等一整晚。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class SubtypeClass(str, Enum):
    """子类型大类 —— 护栏的最小隔离单位。"""

    # 武器
    BOW = "bow"
    CROSSBOW = "crossbow"
    WAND = "wand"
    SCEPTRE = "sceptre"
    STAFF = "staff"
    QUARTERSTAFF = "quarterstaff"
    SWORD = "sword"
    AXE = "axe"
    MACE = "mace"
    FLAIL = "flail"
    SPEAR = "spear"
    DAGGER = "dagger"
    CLAW = "claw"
    QUIVER = "quiver"
    FOCUS = "focus"
    SHIELD = "shield"
    BUCKLER = "buckler"
    # 防具
    HELMET = "helmet"
    BODY_ARMOUR = "body_armour"
    GLOVES = "gloves"
    BOOTS = "boots"
    # 饰品
    RING = "ring"
    AMULET = "amulet"
    BELT = "belt"
    # 其他
    JEWEL = "jewel"
    FLASK = "flask"
    CHARM = "charm"
    CURRENCY = "currency"
    GEM = "gem"
    WAYSTONE = "waystone"
    RELIC = "relic"
    SANCTUM = "sanctum"
    UNIQUE = "unique"
    OTHER = "other"


#: 互斥分组：同组内的子类型不可互换。跨组匹配在开启护栏时直接判废。
EXCLUSIVE_GROUPS: dict[str, set[SubtypeClass]] = {
    "one_hand_caster": {SubtypeClass.WAND, SubtypeClass.SCEPTRE},
    "two_hand_ranged": {SubtypeClass.BOW, SubtypeClass.CROSSBOW},
    "two_hand_caster": {SubtypeClass.STAFF, SubtypeClass.QUARTERSTAFF},
    "offhand": {SubtypeClass.QUIVER, SubtypeClass.FOCUS, SubtypeClass.SHIELD, SubtypeClass.BUCKLER},
    "armour_slot": {
        SubtypeClass.HELMET,
        SubtypeClass.BODY_ARMOUR,
        SubtypeClass.GLOVES,
        SubtypeClass.BOOTS,
    },
    "jewellery": {SubtypeClass.RING, SubtypeClass.AMULET, SubtypeClass.BELT},
    "one_hand_melee": {
        SubtypeClass.SWORD,
        SubtypeClass.AXE,
        SubtypeClass.MACE,
        SubtypeClass.FLAIL,
        SubtypeClass.DAGGER,
        SubtypeClass.CLAW,
    },
}

#: 三端类别名 -> 子类型大类。键统一小写后匹配（含繁中/简中/英文）。
SUBTYPE_KEYWORDS: dict[SubtypeClass, tuple[str, ...]] = {
    SubtypeClass.CROSSBOW: ("crossbow", "十字弓", "弩"),
    SubtypeClass.BOW: ("bow", "弓"),
    SubtypeClass.WAND: ("wand", "法杖", "魔杖"),
    SubtypeClass.SCEPTRE: ("sceptre", "scepter", "細杖", "细杖", "权杖", "權杖"),
    SubtypeClass.QUARTERSTAFF: ("quarterstaff", "warstaff", "長杖", "长杖", "棍", "武杖"),
    SubtypeClass.STAFF: ("staff", "法杖", "杖"),
    SubtypeClass.SPEAR: ("spear", "長矛", "长矛", "矛"),
    SubtypeClass.FLAIL: ("flail", "連枷", "连枷"),
    SubtypeClass.SWORD: ("sword", "劍", "剑"),
    SubtypeClass.AXE: ("axe", "斧"),
    SubtypeClass.MACE: ("mace", "錘", "锤"),
    SubtypeClass.DAGGER: ("dagger", "匕首"),
    SubtypeClass.CLAW: ("claw", "爪"),
    SubtypeClass.QUIVER: ("quiver", "箭袋", "箭筒"),
    SubtypeClass.FOCUS: ("focus", "法器", "聚焦"),
    SubtypeClass.BUCKLER: ("buckler", "小圓盾", "小圆盾"),
    SubtypeClass.SHIELD: ("shield", "盾"),
    SubtypeClass.HELMET: ("helmet", "helm", "頭盔", "头盔", "头部", "頭部"),
    SubtypeClass.BODY_ARMOUR: ("body armour", "body armor", "胸甲", "身體護甲", "身体护甲", "鎧甲", "铠甲"),
    SubtypeClass.GLOVES: ("glove", "手套"),
    SubtypeClass.BOOTS: ("boot", "鞋", "靴"),
    SubtypeClass.RING: ("ring", "戒指"),
    SubtypeClass.AMULET: ("amulet", "項鍊", "项链", "护身符", "護身符"),
    SubtypeClass.BELT: ("belt", "腰帶", "腰带"),
    SubtypeClass.JEWEL: ("jewel", "珠寶", "珠宝"),
    SubtypeClass.FLASK: ("flask", "藥劑", "药剂"),
    SubtypeClass.CHARM: ("charm", "護符", "符咒"),
    SubtypeClass.WAYSTONE: ("waystone", "map", "輿圖", "舆图", "地圖", "地图", "路徑石", "路径石"),
    SubtypeClass.GEM: ("gem", "skill gem", "技能寶石", "技能宝石", "寶石", "宝石"),
    SubtypeClass.CURRENCY: ("currency", "通貨", "通货", "fragment", "碎片", "essence", "精華", "精华"),
    SubtypeClass.RELIC: ("relic", "遺物", "遗物"),
    SubtypeClass.SANCTUM: ("sanctum", "聖域", "圣域", "tincture"),
}

#: 关键字匹配顺序：长词 / 易混词优先，避免 "弓" 抢掉 "十字弓"、"杖" 抢掉 "细杖"。
_MATCH_ORDER: tuple[SubtypeClass, ...] = (
    SubtypeClass.CROSSBOW,
    SubtypeClass.QUARTERSTAFF,
    SubtypeClass.SCEPTRE,
    SubtypeClass.BUCKLER,
    SubtypeClass.BODY_ARMOUR,
    SubtypeClass.WAYSTONE,
    SubtypeClass.BOW,
    SubtypeClass.WAND,
    SubtypeClass.STAFF,
    SubtypeClass.SPEAR,
    SubtypeClass.FLAIL,
    SubtypeClass.SWORD,
    SubtypeClass.AXE,
    SubtypeClass.MACE,
    SubtypeClass.DAGGER,
    SubtypeClass.CLAW,
    SubtypeClass.QUIVER,
    SubtypeClass.FOCUS,
    SubtypeClass.SHIELD,
    SubtypeClass.HELMET,
    SubtypeClass.GLOVES,
    SubtypeClass.BOOTS,
    SubtypeClass.RING,
    SubtypeClass.AMULET,
    SubtypeClass.BELT,
    SubtypeClass.JEWEL,
    SubtypeClass.FLASK,
    SubtypeClass.CHARM,
    SubtypeClass.GEM,
    SubtypeClass.RELIC,
    SubtypeClass.SANCTUM,
    SubtypeClass.CURRENCY,
)


def classify_subtype(*texts: str) -> SubtypeClass:
    """从类别名/物品名推断子类型大类。"""
    blob = " ".join(t for t in texts if t).lower()
    if not blob.strip():
        return SubtypeClass.OTHER
    for cls in _MATCH_ORDER:
        for kw in SUBTYPE_KEYWORDS[cls]:
            if kw in blob:
                return cls
    return SubtypeClass.OTHER


def groups_of(cls: SubtypeClass) -> set[str]:
    return {name for name, members in EXCLUSIVE_GROUPS.items() if cls in members}


def subtype_compatible(a: SubtypeClass, b: SubtypeClass) -> bool:
    """护栏判定：a 与 b 是否允许被视为同一候选。"""
    if a == b:
        return True
    if SubtypeClass.OTHER in (a, b):
        # 一方未能分类时不做强制拦截，交给模糊分数决定
        return True
    shared = groups_of(a) & groups_of(b)
    if shared:
        # 同在互斥组内但不是同一类 —— 典型的「十字弓 vs 细杖」误配，拦掉
        return False
    # 不同互斥组之间同样不可互换（戒指 vs 头盔）
    if groups_of(a) and groups_of(b):
        return False
    return False


@dataclass(slots=True)
class ItemEntry:
    """一个物品底子 / 独特物品条目的三语对齐结果。"""

    key: str
    """稳定标识（优先英文名的规范化形式）。"""

    name_en: str = ""
    name_tw: str = ""
    name_cn: str = ""
    type_en: str = ""
    type_tw: str = ""
    type_cn: str = ""
    category_en: str = ""
    category_label: str = ""
    subtype: SubtypeClass = SubtypeClass.OTHER
    unique: bool = False
    aliases: list[str] = field(default_factory=list)
    """玩家黑话别名。"""

    realms: set[str] = field(default_factory=set)
    """该条目出现在哪些服务器端的数据里。"""

    raw: dict[str, Any] = field(default_factory=dict)

    def display(self, lang: str = "zh_cn") -> str:
        order = {
            "zh_cn": (self.name_cn, self.name_tw, self.name_en),
            "zh_tw": (self.name_tw, self.name_cn, self.name_en),
            "en": (self.name_en, self.name_tw, self.name_cn),
        }.get(lang, (self.name_cn, self.name_en, self.name_tw))
        for candidate in order:
            if candidate:
                return candidate
        return self.key

    def type_display(self, lang: str = "zh_cn") -> str:
        order = {
            "zh_cn": (self.type_cn, self.type_tw, self.type_en),
            "zh_tw": (self.type_tw, self.type_cn, self.type_en),
            "en": (self.type_en, self.type_tw, self.type_cn),
        }.get(lang, (self.type_cn, self.type_en, self.type_tw))
        for candidate in order:
            if candidate:
                return candidate
        return ""

    def all_names(self) -> list[str]:
        values = [
            self.name_en,
            self.name_tw,
            self.name_cn,
            self.type_en,
            self.type_tw,
            self.type_cn,
            *self.aliases,
        ]
        seen: set[str] = set()
        out: list[str] = []
        for v in values:
            v = (v or "").strip()
            if v and v.lower() not in seen:
                seen.add(v.lower())
                out.append(v)
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name_en": self.name_en,
            "name_tw": self.name_tw,
            "name_cn": self.name_cn,
            "type_en": self.type_en,
            "type_tw": self.type_tw,
            "type_cn": self.type_cn,
            "category_en": self.category_en,
            "category_label": self.category_label,
            "subtype": self.subtype.value,
            "unique": self.unique,
            "aliases": list(self.aliases),
            "realms": sorted(self.realms),
        }


@dataclass(slots=True)
class StatEntry:
    """一条词缀（stat）的三语对齐结果。"""

    stat_id: str
    text_en: str = ""
    text_tw: str = ""
    text_cn: str = ""
    kind: str = "explicit"
    """explicit / implicit / fractured / crafted / enchant / rune / sanctum / pseudo ..."""

    aliases: list[str] = field(default_factory=list)
    realms: set[str] = field(default_factory=set)
    option_values: list[dict[str, Any]] = field(default_factory=list)

    def display(self, lang: str = "zh_cn") -> str:
        order = {
            "zh_cn": (self.text_cn, self.text_tw, self.text_en),
            "zh_tw": (self.text_tw, self.text_cn, self.text_en),
            "en": (self.text_en, self.text_tw, self.text_cn),
        }.get(lang, (self.text_cn, self.text_en, self.text_tw))
        for candidate in order:
            if candidate:
                return candidate
        return self.stat_id

    def all_texts(self) -> list[str]:
        values = [self.text_en, self.text_tw, self.text_cn, *self.aliases]
        seen: set[str] = set()
        out: list[str] = []
        for v in values:
            v = (v or "").strip()
            if v and v.lower() not in seen:
                seen.add(v.lower())
                out.append(v)
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "stat_id": self.stat_id,
            "text_en": self.text_en,
            "text_tw": self.text_tw,
            "text_cn": self.text_cn,
            "kind": self.kind,
            "aliases": list(self.aliases),
            "realms": sorted(self.realms),
            "has_options": bool(self.option_values),
        }


@dataclass(slots=True)
class MatchResult:
    """一次模糊搜索命中。"""

    score: float
    matched_text: str
    matched_lang: str
    entry: ItemEntry | StatEntry
    guard_blocked: bool = False
    reason: str = ""

    def as_dict(self, lang: str = "zh_cn") -> dict[str, Any]:
        payload = self.entry.as_dict()
        payload.update(
            {
                "score": round(self.score, 2),
                "matched_text": self.matched_text,
                "matched_lang": self.matched_lang,
                "display": self.entry.display(lang),
                "guard_blocked": self.guard_blocked,
                "reason": self.reason,
            }
        )
        return payload
