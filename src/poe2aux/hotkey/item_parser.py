"""游戏内物品文本解析（Ctrl+C 复制出来的那段文本）。

要点：
  * 兼容 **1.0 未汉化英文**、繁中、简中，以及**中英混合**文本。
  * 识别稀有度、物品名、底子、物品等级、防御组合（护甲/闪避/能量护盾）、
    品质、腐化、镶嵌符文、各类词缀分段。
  * 解析全程在本地内存完成，不做任何注入、不读游戏进程内存。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ..catalog.models import SubtypeClass, classify_subtype
from ..catalog.translate import to_simplified
from ..core.logging_setup import get_logger

log = get_logger(__name__)

SEPARATOR_RE = re.compile(r"^-{3,}$")


class Rarity(str, Enum):
    NORMAL = "normal"
    MAGIC = "magic"
    RARE = "rare"
    UNIQUE = "unique"
    CURRENCY = "currency"
    GEM = "gem"
    WAYSTONE = "waystone"
    QUEST = "quest"
    UNKNOWN = "unknown"


#: 三语稀有度标签
RARITY_LABELS: dict[str, Rarity] = {
    "normal": Rarity.NORMAL,
    "普通": Rarity.NORMAL,
    "magic": Rarity.MAGIC,
    "魔法": Rarity.MAGIC,
    "rare": Rarity.RARE,
    "稀有": Rarity.RARE,
    "unique": Rarity.UNIQUE,
    "独特": Rarity.UNIQUE,
    "獨特": Rarity.UNIQUE,
    "传奇": Rarity.UNIQUE,
    "傳奇": Rarity.UNIQUE,
    "currency": Rarity.CURRENCY,
    "通货": Rarity.CURRENCY,
    "通貨": Rarity.CURRENCY,
    "gem": Rarity.GEM,
    "宝石": Rarity.GEM,
    "寶石": Rarity.GEM,
    "quest": Rarity.QUEST,
    "任务": Rarity.QUEST,
}

#: 各类字段的三语键名（统一转简体小写后匹配）
FIELD_KEYS: dict[str, tuple[str, ...]] = {
    "item_class": ("item class", "物品类别", "物品种类"),
    "rarity": ("rarity", "稀有度", "稀有程度"),
    "quality": ("quality", "品质"),
    "armour": ("armour", "armor", "护甲", "护甲值"),
    "evasion": ("evasion rating", "evasion", "闪避值", "闪避"),
    "energy_shield": ("energy shield", "能量护盾"),
    "block": ("block chance", "block", "格挡几率", "格挡"),
    "ward": ("ward", "结界"),
    "item_level": ("item level", "物品等级"),
    "level_req": ("level", "等级"),
    "requires": ("requires", "需求", "需要"),
    "sockets": ("sockets", "插槽"),
    "rune_sockets": ("rune sockets", "符文插槽"),
    "spirit": ("spirit", "精魂"),
    "stack_size": ("stack size", "堆叠数量", "堆疊數量"),
    "gem_level": ("level", "等级"),
    "waystone_tier": ("waystone tier", "舆图阶级", "輿圖階級"),
    "area_level": ("area level", "区域等级"),
    "physical_damage": ("physical damage", "物理伤害"),
    "elemental_damage": ("elemental damage", "元素伤害"),
    "chaos_damage": ("chaos damage", "混沌伤害"),
    "crit_chance": ("critical hit chance", "critical strike chance", "暴击率", "暴击几率"),
    "aps": ("attacks per second", "每秒攻击次数"),
    "reload": ("reload time", "装填时间"),
    "range": ("weapon range", "武器范围"),
}

#: 状态行（独占一行的标记）
FLAG_LINES: dict[str, tuple[str, ...]] = {
    "corrupted": ("corrupted", "腐化"),
    "unidentified": ("unidentified", "未鉴定", "未鑑定"),
    "mirrored": ("mirrored", "复制", "複製"),
    "split": ("split", "分裂"),
    "fractured": ("fractured item", "裂变物品", "裂變物品"),
    "synthesised": ("synthesised item", "忆境物品"),
    "sanctified": ("sanctified", "圣化", "聖化"),
}

#: 词缀分段后缀标记（官方导出文本里会带括号标注）
MOD_MARKERS: dict[str, str] = {
    "implicit": "implicit",
    "固定": "implicit",
    "enchant": "enchant",
    "附魔": "enchant",
    "crafted": "crafted",
    "工艺": "crafted",
    "工藝": "crafted",
    "fractured": "fractured",
    "裂变": "fractured",
    "裂變": "fractured",
    "rune": "rune",
    "符文": "rune",
    "desecrated": "desecrated",
    "亵渎": "desecrated",
}

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass
class ParsedItem:
    """解析后的物品。"""

    raw: str = ""
    item_class: str = ""
    rarity: Rarity = Rarity.UNKNOWN
    name: str = ""
    base_type: str = ""
    subtype: SubtypeClass = SubtypeClass.OTHER
    item_level: int | None = None
    quality: int | None = None
    armour: int | None = None
    evasion: int | None = None
    energy_shield: int | None = None
    block: int | None = None
    ward: int | None = None
    spirit: int | None = None
    sockets: int | None = None
    rune_sockets: int | None = None
    stack_size: str = ""
    gem_level: int | None = None
    waystone_tier: int | None = None
    requirements: dict[str, int] = field(default_factory=dict)
    implicit_mods: list[str] = field(default_factory=list)
    explicit_mods: list[str] = field(default_factory=list)
    crafted_mods: list[str] = field(default_factory=list)
    enchant_mods: list[str] = field(default_factory=list)
    fractured_mods: list[str] = field(default_factory=list)
    rune_mods: list[str] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)
    is_english: bool = False
    """文本主体是否为英文（1.0 未汉化场景）。"""

    mixed_language: bool = False
    sections: list[list[str]] = field(default_factory=list)

    # ------------------------------------------------------------------ 派生
    @property
    def defence_combo(self) -> list[str]:
        """防御组合 —— 决定 poe2db 上该查哪个底子词缀池页面。"""
        combo: list[str] = []
        if self.armour:
            combo.append("armour")
        if self.evasion:
            combo.append("evasion")
        if self.energy_shield:
            combo.append("energy_shield")
        if self.ward:
            combo.append("ward")
        return combo

    @property
    def defence_label(self) -> str:
        names = {
            "armour": "护甲",
            "evasion": "闪避",
            "energy_shield": "能量护盾",
            "ward": "结界",
        }
        combo = self.defence_combo
        if not combo:
            return "无防御"
        return "/".join(names[c] for c in combo)

    @property
    def display_name(self) -> str:
        if self.name and self.base_type and self.name != self.base_type:
            return f"{self.name} · {self.base_type}"
        return self.name or self.base_type or "未知物品"

    @property
    def is_corrupted(self) -> bool:
        return bool(self.flags.get("corrupted"))

    @property
    def search_term(self) -> str:
        """用于市集/编年史查询的最佳关键词。"""
        if self.rarity is Rarity.UNIQUE and self.name:
            return self.name
        return self.base_type or self.name

    def as_dict(self) -> dict[str, Any]:
        return {
            "item_class": self.item_class,
            "rarity": self.rarity.value,
            "name": self.name,
            "base_type": self.base_type,
            "display_name": self.display_name,
            "subtype": self.subtype.value,
            "item_level": self.item_level,
            "quality": self.quality,
            "armour": self.armour,
            "evasion": self.evasion,
            "energy_shield": self.energy_shield,
            "block": self.block,
            "ward": self.ward,
            "spirit": self.spirit,
            "sockets": self.sockets,
            "rune_sockets": self.rune_sockets,
            "stack_size": self.stack_size,
            "gem_level": self.gem_level,
            "waystone_tier": self.waystone_tier,
            "requirements": dict(self.requirements),
            "implicit_mods": list(self.implicit_mods),
            "explicit_mods": list(self.explicit_mods),
            "crafted_mods": list(self.crafted_mods),
            "enchant_mods": list(self.enchant_mods),
            "fractured_mods": list(self.fractured_mods),
            "rune_mods": list(self.rune_mods),
            "flags": dict(self.flags),
            "defence_combo": self.defence_combo,
            "defence_label": self.defence_label,
            "is_english": self.is_english,
            "mixed_language": self.mixed_language,
            "search_term": self.search_term,
            "corrupted": self.is_corrupted,
        }


def _norm_key(text: str) -> str:
    return to_simplified(text).strip().lower()


def _match_field(key: str) -> str | None:
    norm = _norm_key(key)
    for field_name, keys in FIELD_KEYS.items():
        for candidate in keys:
            if norm == _norm_key(candidate):
                return field_name
    return None


def _first_int(text: str) -> int | None:
    match = _NUM_RE.search(text or "")
    if match is None:
        return None
    try:
        return int(float(match.group()))
    except ValueError:
        return None


def _strip_augmented(value: str) -> str:
    """去掉 ``(augmented)`` / ``(已强化)`` 之类后缀。"""
    return re.sub(r"\((?:augmented|已强化|已強化|unmet|未满足)\)", "", value, flags=re.IGNORECASE).strip()


def _detect_marker(line: str) -> tuple[str, str] | None:
    """识别行尾的 ``(implicit)`` / ``(工艺)`` 标记。"""
    match = re.search(r"\(([^)]+)\)\s*$", line)
    if match is None:
        return None
    marker = _norm_key(match.group(1))
    for key, kind in MOD_MARKERS.items():
        if marker == _norm_key(key):
            cleaned = line[: match.start()].strip()
            return kind, cleaned
    return None


def _looks_english(text: str) -> bool:
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    letters = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    return letters > cjk * 2


def parse_item(raw: str) -> ParsedItem | None:
    """解析游戏内 Ctrl+C 文本。无法识别时返回 None。"""
    if not raw or not raw.strip():
        return None
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [l.rstrip() for l in text.split("\n")]

    # 按 ``--------`` 分段
    sections: list[list[str]] = [[]]
    for line in lines:
        if SEPARATOR_RE.match(line.strip()):
            sections.append([])
            continue
        if line.strip():
            sections[-1].append(line.strip())
    sections = [s for s in sections if s]
    if not sections:
        return None

    item = ParsedItem(raw=text, sections=sections)
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    letters = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    item.is_english = _looks_english(text)
    item.mixed_language = cjk > 0 and letters > 8

    # ---- 第一段：类别 / 稀有度 / 名称 / 底子 ----
    head = sections[0]
    name_lines: list[str] = []
    for line in head:
        key, sep, value = line.partition(":")
        if sep:
            field_name = _match_field(key)
            value = _strip_augmented(value)
            if field_name == "item_class":
                item.item_class = value
                continue
            if field_name == "rarity":
                item.rarity = RARITY_LABELS.get(_norm_key(value), Rarity.UNKNOWN)
                continue
            if field_name is not None:
                _assign_field(item, field_name, value)
                continue
        name_lines.append(line)

    if name_lines:
        if len(name_lines) == 1:
            item.base_type = name_lines[0]
            item.name = name_lines[0]
        else:
            item.name = name_lines[0]
            item.base_type = name_lines[1]

    # ---- 其余段：属性 / 需求 / 词缀 / 状态 ----
    for section in sections[1:]:
        _consume_section(item, section)

    # 只用类别/底子/名称判断槽位。
    # 绝不能把 defence_label 掺进来 ——「能量护盾」里的「盾」会被当成盾类，
    # 导致头盔/鞋子错配到 Shield 词缀池页面。
    item.subtype = classify_subtype(item.item_class, item.base_type, item.name)

    if not item.name and not item.base_type:
        return None
    return item


def _assign_field(item: ParsedItem, field_name: str, value: str) -> None:
    number = _first_int(value)
    if field_name == "quality":
        item.quality = number
    elif field_name == "armour":
        item.armour = number
    elif field_name == "evasion":
        item.evasion = number
    elif field_name == "energy_shield":
        item.energy_shield = number
    elif field_name == "block":
        item.block = number
    elif field_name == "ward":
        item.ward = number
    elif field_name == "item_level":
        item.item_level = number
    elif field_name == "spirit":
        item.spirit = number
    elif field_name == "sockets":
        # "S S S" 或 "插槽: S S" -> 数插槽符号
        item.sockets = len([c for c in value if c.strip() and c not in "-"]) or number
    elif field_name == "rune_sockets":
        item.rune_sockets = number
    elif field_name == "stack_size":
        item.stack_size = value.strip()
    elif field_name == "waystone_tier":
        item.waystone_tier = number
    elif field_name == "gem_level":
        item.gem_level = number


def _consume_section(item: ParsedItem, section: list[str]) -> None:
    # 状态段（整段只有一个标记词）
    if len(section) == 1:
        norm = _norm_key(section[0])
        for flag, labels in FLAG_LINES.items():
            if any(norm == _norm_key(l) for l in labels):
                item.flags[flag] = True
                return

    is_requirement_section = False
    mods: list[str] = []

    for line in section:
        norm = _norm_key(line)

        # 单行状态标记
        matched_flag = False
        for flag, labels in FLAG_LINES.items():
            if any(norm == _norm_key(l) for l in labels):
                item.flags[flag] = True
                matched_flag = True
                break
        if matched_flag:
            continue

        # 带标记的词缀
        marker = _detect_marker(line)
        if marker is not None:
            kind, cleaned = marker
            target = {
                "implicit": item.implicit_mods,
                "crafted": item.crafted_mods,
                "enchant": item.enchant_mods,
                "fractured": item.fractured_mods,
                "rune": item.rune_mods,
                "desecrated": item.explicit_mods,
            }.get(kind, item.explicit_mods)
            target.append(cleaned)
            continue

        key, sep, value = line.partition(":")
        if sep:
            field_name = _match_field(key)
            value_clean = _strip_augmented(value)
            if field_name == "requires":
                is_requirement_section = True
                _parse_requirements(item, value_clean)
                continue
            if field_name == "level_req" and is_requirement_section:
                num = _first_int(value_clean)
                if num is not None:
                    item.requirements["level"] = num
                continue
            if field_name is not None:
                _assign_field(item, field_name, value_clean)
                continue
            # 诸如 "Physical Damage: 50-80" 这类未归类的属性行也不当词缀
            if _NUM_RE.search(value_clean or ""):
                continue

        mods.append(line)

    if mods:
        item.explicit_mods.extend(mods)


def _parse_requirements(item: ParsedItem, value: str) -> None:
    """解析 ``Requires: Level 65, 155 Dexterity`` 这类行。"""
    for chunk in re.split(r"[,，]", value):
        chunk = chunk.strip()
        if not chunk:
            continue
        num = _first_int(chunk)
        if num is None:
            continue
        label = _norm_key(_NUM_RE.sub("", chunk)).strip()
        key = {
            "level": "level",
            "等级": "level",
            "lvl": "level",
            "strength": "strength",
            "str": "strength",
            "力量": "strength",
            "dexterity": "dexterity",
            "dex": "dexterity",
            "敏捷": "dexterity",
            "intelligence": "intelligence",
            "int": "intelligence",
            "智慧": "intelligence",
            "智能": "intelligence",
        }.get(label, label or "level")
        item.requirements[key] = num
