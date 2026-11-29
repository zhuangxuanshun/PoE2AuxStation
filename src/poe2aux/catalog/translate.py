"""繁简转换与玩家黑话别名 —— 让「mb」「移速」「es」能搜到官方英文/繁中原文。

两件事：
1. OpenCC 繁简双向转换（t2s / s2t），缺库时退化为内置常用字映射，不致整个搜索崩掉。
2. 社区黑话别名表：玩家嘴里的简称 -> 规范词。
"""

from __future__ import annotations

import re
from functools import lru_cache

from ..core.logging_setup import get_logger

log = get_logger(__name__)

_T2S = None
_S2T = None
_OPENCC_READY: bool | None = None

# OpenCC 缺失时的兜底映射（PoE 高频字，覆盖不了全部但好过没有）
_FALLBACK_T2S = str.maketrans(
    {
        "護": "护", "項": "项", "鍊": "链", "鍊": "链", "個": "个", "後": "后",
        "進": "进", "擊": "击", "傷": "伤", "害": "害", "點": "点", "數": "数",
        "級": "级", "經": "经", "驗": "验", "圖": "图", "輿": "舆", "區": "区",
        "機": "机", "會": "会", "總": "总", "價": "价", "錢": "钱", "幣": "币",
        "鐵": "铁", "鋼": "钢", "鎧": "铠", "盔": "盔", "劍": "剑", "錘": "锤",
        "長": "长", "寬": "宽", "細": "细", "權": "权", "連": "连", "枷": "枷",
        "箭": "箭", "盾": "盾", "體": "体", "魔": "魔", "靈": "灵", "魂": "魂",
        "精": "精", "華": "华", "腐": "腐", "蝕": "蚀", "聖": "圣", "化": "化",
        "裂": "裂", "變": "变", "藝": "艺", "寶": "宝", "飾": "饰", "藥": "药",
        "劑": "剂", "強": "强", "減": "减", "增": "增", "與": "与", "為": "为",
        "獲": "获", "得": "得", "額": "额", "外": "外", "層": "层", "級": "级",
        "閃": "闪", "電": "电", "雷": "雷", "寒": "寒", "凍": "冻", "燃": "燃",
        "燒": "烧", "混": "混", "沌": "沌", "物": "物", "理": "理", "穿": "穿",
        "透": "透", "暴": "暴", "擊": "击", "率": "率", "速": "速", "度": "度",
        "攻": "攻", "施": "施", "法": "法", "移": "移", "動": "动", "恢": "恢",
        "復": "复", "吸": "吸", "血": "血", "護": "护", "罩": "罩", "抗": "抗",
        "性": "性", "最": "最", "大": "大", "值": "值", "回": "回", "復": "复",
        "開": "开", "啟": "启", "關": "关", "閉": "闭", "腰": "腰", "帶": "带",
        "頭": "头", "腳": "脚", "鞋": "鞋", "靴": "靴", "鬥": "斗", "戰": "战",
        "獨": "独", "特": "特", "稀": "稀", "有": "有", "無": "无", "雙": "双",
        "單": "单", "鑽": "钻", "鎖": "锁", "鑰": "钥", "匙": "匙", "試": "试",
        "煉": "炼", "詞": "词", "綴": "缀", "製": "制", "作": "作", "台": "台",
        "師": "师", "傑": "杰", "贏": "赢", "輸": "输",
    }
)
def _build_fallback_s2t() -> dict[int, str]:
    """由繁->简表反推简->繁（一对多时取首个，仅作兜底）。"""
    reverse: dict[int, str] = {}
    for code, simplified in _FALLBACK_T2S.items():
        trad = chr(code)
        key = ord(simplified[0])
        reverse.setdefault(key, trad)
    return reverse


_FALLBACK_S2T: dict[int, str] = _build_fallback_s2t()


def _init_opencc() -> bool:
    """惰性初始化 OpenCC。"""
    global _T2S, _S2T, _OPENCC_READY
    if _OPENCC_READY is not None:
        return _OPENCC_READY
    try:
        import opencc  # type: ignore

        _T2S = opencc.OpenCC("t2s")
        _S2T = opencc.OpenCC("s2t")
        _OPENCC_READY = True
        log.info("OpenCC 繁简转换已就绪")
    except Exception as exc:
        _OPENCC_READY = False
        log.warning("OpenCC 不可用(%s)，使用内置简易繁简映射兜底", exc)
    return _OPENCC_READY


@lru_cache(maxsize=20000)
def to_simplified(text: str) -> str:
    """繁 -> 简。"""
    if not text:
        return text
    if _init_opencc() and _T2S is not None:
        try:
            return _T2S.convert(text)
        except Exception:
            pass
    return text.translate(_FALLBACK_T2S)


@lru_cache(maxsize=20000)
def to_traditional(text: str) -> str:
    """简 -> 繁。"""
    if not text:
        return text
    if _init_opencc() and _S2T is not None:
        try:
            return _S2T.convert(text)
        except Exception:
            pass
    return text.translate(_FALLBACK_S2T)

def opencc_available() -> bool:
    return bool(_init_opencc())


# --------------------------------------------------------------------------- 归一化
_PUNCT_RE = re.compile(r"[\s\u3000,，.。、;；:：'\"“”‘’()（）\[\]【】{}<>《》!！?？~～\-_+/\\|@#$%^&*=]+")
_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def normalize(text: str, *, drop_numbers: bool = False) -> str:
    """搜索归一化：统一简体 + 去标点 + 小写。

    drop_numbers=True 时把数字替换为 ``#``，用于词缀文本对齐
    （官方词缀模板本身就写成 ``+# to maximum Life``）。
    """
    if not text:
        return ""
    out = to_simplified(text).lower()
    if drop_numbers:
        out = _NUM_RE.sub("#", out)
    out = _PUNCT_RE.sub("", out)
    return out


def stat_template(text: str) -> str:
    """把具体数值词缀转成模板形式：``+85 to maximum Life`` -> ``+# to maximum life``。"""
    if not text:
        return ""
    out = to_simplified(text).strip().lower()
    out = _NUM_RE.sub("#", out)
    out = re.sub(r"\s+", " ", out)
    return out


# --------------------------------------------------------------------------- 黑话别名
#: 玩家黑话 -> 规范词（可多个）。键会被 normalize() 归一化后索引。
SLANG_ALIASES: dict[str, tuple[str, ...]] = {
    # —— 属性/防御 ——
    # mb 在 PoE2 社区同时指「法师之血」腰带与「魔血」天赋，两条都给出来
    "mb": ("Mageblood", "法师之血", "魔血", "Mind over Matter", "智慧胜物"),
    "法血": ("Mageblood", "法师之血"),
    # 「魔血」是台服对 Mageblood 腰带的官方译名，同时也是 Mind over Matter
    # 天赋的通用俗称 —— 两个词条都给出来，避免只命中天赋、漏掉腰带。
    "魔血": ("Mageblood", "法师之血", "Mind over Matter", "智慧胜物"),
    "mom": ("Mind over Matter", "智慧胜物"),
    "hh": ("Headhunter", "猎首"),
    "猎头": ("Headhunter", "猎首"),
    "原罪": ("Original Sin", "原罪"),
    "星链": ("Astramentis", "星辰之链"),
    "寡妇": ("Widowhail", "寡妇之悼"),
    "神柱": ("Pillar of the Caged God", "囚神之柱"),
    "es": ("能量护盾", "Energy Shield", "能量護盾"),
    "能护": ("能量护盾", "Energy Shield"),
    "护盾": ("能量护盾", "Energy Shield"),
    "ev": ("闪避", "Evasion", "閃避"),
    "闪避值": ("Evasion Rating", "闪避值"),
    "ar": ("护甲", "Armour", "護甲"),
    "甲": ("护甲", "Armour"),
    "hp": ("生命", "Life", "maximum Life"),
    "血": ("生命", "Life"),
    "大血": ("最大生命", "maximum Life"),
    "life": ("maximum Life", "生命"),
    "抗": ("抗性", "Resistance"),
    "三抗": ("元素抗性", "Elemental Resistance", "to Fire Resistance"),
    "四抗": ("混沌抗性", "Chaos Resistance", "Elemental Resistance"),
    "混抗": ("混沌抗性", "Chaos Resistance"),
    "火抗": ("火焰抗性", "Fire Resistance"),
    "冰抗": ("冰冷抗性", "Cold Resistance"),
    "电抗": ("闪电抗性", "Lightning Resistance"),
    "雷抗": ("闪电抗性", "Lightning Resistance"),
    # —— 速度 ——
    "移速": ("移动速度", "Movement Speed", "移動速度"),
    "ms": ("移动速度", "Movement Speed"),
    "攻速": ("攻击速度", "Attack Speed", "攻擊速度"),
    "ias": ("攻击速度", "Attack Speed"),
    "施法速度": ("Cast Speed", "施放速度"),
    "法速": ("施法速度", "Cast Speed"),
    "cast": ("Cast Speed", "施法速度"),
    # —— 伤害 ——
    "暴击": ("暴击率", "Critical Hit Chance", "暴擊"),
    "暴伤": ("暴击伤害加成", "Critical Damage Bonus", "暴擊傷害"),
    "crit": ("Critical Hit Chance", "暴击率"),
    "物伤": ("物理伤害", "Physical Damage"),
    "法伤": ("法术伤害", "Spell Damage"),
    "元伤": ("元素伤害", "Elemental Damage"),
    "增伤": ("增加伤害", "increased Damage"),
    "pdps": ("物理伤害", "Physical DPS"),
    "edps": ("元素伤害", "Elemental DPS"),
    "dps": ("每秒伤害", "Damage per Second"),
    "aoe": ("范围", "Area of Effect", "範圍"),
    "穿透": ("抗性穿透", "Penetration"),
    # —— 精魂 / 技能 ——
    "精魂": ("精魂", "Spirit"),
    "spirit": ("精魂", "Spirit"),
    "灵魂": ("精魂", "Spirit"),
    "魂": ("精魂", "Spirit"),
    "宝石等级": ("技能宝石等级", "Level of all Skill Gems"),
    "全技能": ("所有技能宝石等级", "Level of all Skill Gems"),
    "+1": ("Level of all Skill Gems", "技能宝石等级"),
    # —— 通货 ——
    "神圣": ("神圣石", "Divine Orb", "神聖石"),
    "div": ("神圣石", "Divine Orb"),
    "d": ("神圣石", "Divine Orb"),
    "混乱": ("混乱石", "Chaos Orb", "混亂石"),
    "c": ("混乱石", "Chaos Orb"),
    "崇高": ("崇高石", "Exalted Orb"),
    "ex": ("崇高石", "Exalted Orb"),
    "e": ("崇高石", "Exalted Orb"),
    "镜子": ("镜像石", "Mirror of Kalandra", "卡蘭德的鏡子"),
    "mirror": ("Mirror of Kalandra", "镜像石"),
    "金": ("金币", "Gold"),
    "金币": ("金币", "Gold"),
    "维萨": ("维萨瑞的狂喜", "Vaal Orb"),
    "瓦尔": ("瓦尔宝珠", "Vaal Orb"),
    "vaal": ("Vaal Orb", "瓦尔宝珠"),
    "蜕变": ("蜕变石", "Orb of Transmutation"),
    "增幅": ("增幅石", "Orb of Augmentation"),
    "富豪": ("富豪石", "Regal Orb"),
    "强化": ("强化通货", "Exotic Currency"),
    "精华": ("精华", "Essence", "精華"),
    "命运卡": ("命运卡", "Divination Card"),
    # —— 底子 / 装备 ——
    "弩": ("十字弓", "Crossbow"),
    "十字弓": ("十字弓", "Crossbow"),
    "细杖": ("细杖", "Sceptre", "細杖"),
    "长杖": ("长杖", "Quarterstaff", "長杖"),
    "棍": ("长杖", "Quarterstaff"),
    "法器": ("法器", "Focus"),
    "箭袋": ("箭袋", "Quiver"),
    "胸甲": ("胸甲", "Body Armour", "身體護甲"),
    "头": ("头盔", "Helmet"),
    "手": ("手套", "Gloves"),
    "鞋": ("鞋子", "Boots"),
    "项链": ("项链", "Amulet", "項鍊"),
    "护符": ("护身符", "Amulet"),
    "腰带": ("腰带", "Belt", "腰帶"),
    "戒": ("戒指", "Ring"),
    "珠宝": ("珠宝", "Jewel", "珠寶"),
    "图": ("舆图", "Waystone", "輿圖"),
    "地图": ("舆图", "Waystone"),
    "路径石": ("路径石", "Waystone"),
    # —— 状态 ——
    "腐化": ("腐化", "Corrupted"),
    "双腐": ("双重腐化", "Double Corrupted"),
    "圣化": ("圣化", "Sanctified", "聖化"),
    "裂变": ("裂变", "Fractured", "裂變"),
    "工艺": ("工艺", "Crafted", "工藝"),
    "镶嵌": ("镶嵌", "Rune", "符文"),
    "传奇": ("独特", "Unique"),
    "金装": ("独特", "Unique"),
    "橙装": ("独特", "Unique"),
    "黄装": ("稀有", "Rare"),
    "蓝装": ("魔法", "Magic"),
    "白装": ("普通", "Normal"),
}


@lru_cache(maxsize=1)
def _alias_index() -> dict[str, tuple[str, ...]]:
    index: dict[str, tuple[str, ...]] = {}
    for slang, targets in SLANG_ALIASES.items():
        key = normalize(slang)
        if not key:
            continue
        index.setdefault(key, ())
        merged = list(index[key])
        for t in targets:
            if t not in merged:
                merged.append(t)
        index[key] = tuple(merged)
    return index


def expand_slang(query: str) -> list[str]:
    """把黑话查询扩展为若干规范候选词（原查询始终在首位）。"""
    query = (query or "").strip()
    if not query:
        return []
    out = [query]
    index = _alias_index()

    direct = index.get(normalize(query))
    if direct:
        out.extend(direct)

    # 分词级别扩展："移速 靴子" -> 补上 "Movement Speed"
    tokens = re.split(r"[\s,，/|+]+", query)
    if len(tokens) > 1:
        for tok in tokens:
            hits = index.get(normalize(tok))
            if hits:
                out.extend(hits)

    seen: set[str] = set()
    unique: list[str] = []
    for item in out:
        item = item.strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            unique.append(item)
    return unique


def query_variants(query: str, *, enable_slang: bool = True, enable_opencc: bool = True) -> list[str]:
    """生成用于检索的全部查询变体：原文 + 繁简互转 + 黑话展开。"""
    base = [query] if query else []
    if enable_slang:
        base = expand_slang(query)

    variants: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        value = (value or "").strip()
        if not value:
            return
        low = value.lower()
        if low not in seen:
            seen.add(low)
            variants.append(value)

    for item in base:
        _add(item)
        if enable_opencc:
            _add(to_simplified(item))
            _add(to_traditional(item))
    return variants
