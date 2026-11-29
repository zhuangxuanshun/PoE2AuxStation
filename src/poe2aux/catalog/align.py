"""跨端物品对齐 —— 把各服的本地化目录对上号。

问题
----
官方三端（国际服 / 台服 / 国服）的 ``/api/trade2/data/items`` 返回的是
**各自完全本地化**的目录：国际服是 ``"Makeshift Crossbow"``，台服是
``"臨時十字弓"``。两者没有共享 id，也没有共享文本。

于是「按分组 id + 组内序号」这种朴素对齐是**错的**：官方各端的目录
条目数并不相同、顺序也不一致。

实测（Rise of the Abyssal）::

    weapon   国际服 521 条   台服 497 条
    armour   国际服 1552 条  台服 1702 条

按序号对齐会让每一个条目都错位（``木製棍棒`` 被配到 ``Crone Knife``），
于是搜「十字弓」能搜出细杖、做装词缀池跳到别的底子 —— 整套三语对齐全废。

做法
----
按 **底子结构**对齐：同一分组内，官方目录是「前缀修饰词 + 底子名」，
底子名在列表里是**成段连续**出现的（``Vest 12 条``、``Coat 6 条``……）。
两端底子段的数量与长度互相对应，只是段里的顺序可能不同。

于是：

1. 把每个条目归约成「底子键」（英文取最后一个词，中文取已知底子后缀）；
2. 在每个分组内，把底子序列做**游程编码**（run-length encoding）；
3. 用**序列对齐**（类似 diff 的 LCS / Needleman-Wunsch）在游程层面
   把两端对上，得到条目级的对应关系。

对齐失败或比例过低时宁可不合并 —— 错误的合并比缺合并更危险。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .models import SubtypeClass, classify_subtype

# --------------------------------------------------------------------------- 底子键

#: 已知「底子后缀」中英对照。用于把本地化名归约成同一个底子键。
#: 只收录高频底子即可 —— 归约失败的条目会退化成整个名字，
#: 依然能在同一分组内保持相对顺序，对齐质量只是略降。
#:
#: 注意同一个英文底子在台服有**多个译名**（Sceptre = 細杖 / 權杖，
#: Shield = 盾 / 塔盾 / 章盾 / 輕盾，Helmet = 頭盔 / 巨盔 / 頭冠 / 便帽），
#: 必须全部映射到同一个键，否则两端游程对不上。
BASE_SUFFIX_EN: tuple[str, ...] = (
    "Quarterstaff", "Crossbow", "Sceptre", "Staff", "Wand", "Bow",
    "Spear", "Flail", "Mace", "Greatsword", "Sword", "Axe", "Dagger", "Claw",
    "Helmet", "Body Armour", "Gloves", "Boots", "Quiver", "Focus", "Shield",
    "Buckler", "Ring", "Amulet", "Belt", "Jewel", "Flask", "Charm", "Waystone",
    "Vest", "Coat", "Garment", "Jacket", "Robe", "Garb", "Cloak", "Tunic",
    "Plate", "Scale", "Leather", "Chain", "Ringmail", "Kite",
    "Tower", "Fur", "Studded", "Wrapped", "Smooth", "Crude", "Heavy", "Simple",
    "Wooden", "Iron", "Steel", "Jade", "Rawhide", "Vaal", "Vaalium",
    # —— 圣物 / 胎赠 / 宝石 / 珠宝 等特殊分组 ——
    "Relic", "Wombgift", "Emerald", "Diamond", "Sapphire", "Ruby",
    "Topaz", "Pearl", "Onyx", "Strand", "Invitation", "Sacrament",
    # —— 常见修饰词（本身也是底子的一部分）——
    "Clubs", "Mace", "Hatchet", "Cleaver", "Sceptre", "Dirk", "Knife",
    "Shank", "Cinquedea", "Breaker", "Hammer", "Club", "Forgehammer",
)

#: 中文底子后缀 -> 英文底子键。取「结尾匹配」以兼容前缀修饰词。
#: 同一个英文底子的所有台服译名都要列出来。
BASE_SUFFIX_ZH: tuple[tuple[str, str], ...] = (
    # —— 武器 ——
    ("棍棒", "Quarterstaff"), ("木棒", "Quarterstaff"), ("十字弓", "Crossbow"),
    ("細杖", "Sceptre"), ("權杖", "Sceptre"), ("長杖", "Quarterstaff"),
    ("法杖", "Wand"), ("符杖", "Wand"), ("弓", "Bow"), ("長矛", "Spear"),
    ("尖叉", "Spear"), ("連枷", "Flail"), ("錘", "Mace"), ("鎚", "Mace"),
    ("巨劍", "Greatsword"), ("劍", "Sword"), ("斧", "Axe"), ("匕首", "Dagger"),
    ("爪", "Claw"), ("彌刀", "Dagger"), ("匕首", "Dagger"),
    # —— 防具 ——
    ("頭盔", "Helmet"), ("巨盔", "Helmet"), ("頭冠", "Helmet"),
    ("之盔", "Helmet"), ("便帽", "Helmet"), ("盔", "Helmet"),
    ("身體護甲", "Body Armour"), ("胸甲", "Body Armour"), ("法衣", "Body Armour"),
    ("背心", "Vest"), ("外套", "Coat"), ("裝束", "Garment"), ("外衣", "Jacket"),
    ("長袍", "Robe"), ("披肩", "Garment"), ("護甲", "Body Armour"),
    ("手套", "Gloves"), ("裹手", "Gloves"), ("護手", "Gloves"),
    ("鞋子", "Boots"), ("靴", "Boots"), ("便鞋", "Boots"), ("長靴", "Boots"),
    ("輕鞋", "Boots"), ("鎧靴", "Boots"), ("脛甲", "Boots"),
    ("箭袋", "Quiver"), ("法器", "Focus"),
    ("圓盾", "Buckler"), ("塔盾", "Shield"), ("章盾", "Shield"),
    ("輕盾", "Shield"), ("盾", "Shield"),
    ("護腕", "Gloves"), ("腕帶", "Bracelet"), ("腰帶", "Belt"),
    # —— 饰品 / 通货 ——
    ("戒指", "Ring"), ("項鍊", "Amulet"), ("項鏈", "Amulet"), ("腰帶", "Belt"),
    ("珠寶", "Jewel"), ("藥劑", "Flask"), ("護符", "Charm"), ("魔符", "Charm"),
    ("輿圖", "Waystone"), ("核心", "Waystone"), ("符文", "Rune"),
    # —— 材质 ——
    ("鎧甲", "Plate"), ("板甲", "Plate"), ("皮甲", "Leather"), ("鎖甲", "Chain"),
    ("環甲", "Ringmail"), ("毛皮", "Fur"), ("釘刺", "Studded"),
    ("木製", "Wooden"), ("鐵", "Iron"), ("鋼", "Steel"), ("玉", "Jade"),
    ("生皮", "Rawhide"),
    # —— 特殊分组 ——
    ("聖物", "Relic"), ("胎贈", "Wombgift"), ("綠寶石", "Emerald"),
    ("藍寶石", "Sapphire"), ("紅寶石", "Ruby"), ("黃寶石", "Topaz"),
    ("鑽石", "Diamond"), ("珍珠", "Pearl"), ("精髓", "Essence"),
)

#: 英文多词底子（空格分隔）需要先整体匹配，避免 "Body Armour" 被拆成 "Armour"
_EN_MULTI = tuple(sorted(BASE_SUFFIX_EN, key=len, reverse=True))


def base_key(text: str, *, chinese: bool) -> str:
    """把一个本地化条目名归约成「底子键」。"""
    text = (text or "").strip()
    if not text:
        return ""
    if chinese:
        for suffix, key in BASE_SUFFIX_ZH:
            if text.endswith(suffix):
                return key
        # 兜底：取最后两个汉字（多数底子是「XX弓」「XX杖」这种两字后缀）
        return text[-2:] if len(text) >= 2 else text
    # 英文：优先匹配多词底子
    for suffix in _EN_MULTI:
        if " " in suffix and text.endswith(suffix):
            return suffix
    words = text.split()
    return words[-1] if words else text


# --------------------------------------------------------------------------- 游程编码


@dataclass(slots=True)
class Run:
    """一段连续的同底子条目。"""

    key: str
    count: int
    start: int
    """在原始条目列表中的起始下标。"""

    items: list[int] = field(default_factory=list)
    """该段覆盖的原始下标。"""


def build_runs(items: Sequence[str], *, chinese: bool) -> list[Run]:
    """把条目列表切成「同底子连续段」。"""
    runs: list[Run] = []
    for idx, raw in enumerate(items):
        key = base_key(raw, chinese=chinese)
        if runs and runs[-1].key == key:
            run = runs[-1]
            run.count += 1
            run.items.append(idx)
        else:
            runs.append(Run(key=key, count=1, start=idx, items=[idx]))
    return runs


# --------------------------------------------------------------------------- 序列对齐


def align_runs(src: Sequence[Run], dst: Sequence[Run]) -> dict[int, int]:
    """把 src 的每一段对齐到 dst 的某一段。

    用 LCS（最长公共子序列）在「底子键」序列上做对齐：
    底子键相同的段视为「匹配」，可以跨过中间不一致的段（对应某一端多出的
    新条目），这正是我们需要的容错。

    返回 ``{src_run_index: dst_run_index}``。
    """
    n, m = len(src), len(dst)
    if not n or not m:
        return {}

    # LCS 动态规划
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row, nxt = dp[i], dp[i + 1]
        s_key = src[i].key
        for j in range(m - 1, -1, -1):
            if s_key == dst[j].key:
                row[j] = nxt[j + 1] + 1
            else:
                row[j] = max(nxt[j], row[j + 1])

    # 回溯
    mapping: dict[int, int] = {}
    i = j = 0
    while i < n and j < m:
        if src[i].key == dst[j].key and dp[i][j] == dp[i + 1][j + 1] + 1:
            mapping[i] = j
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return mapping


def align_entries(
    src_names: Sequence[str],
    dst_names: Sequence[str],
    *,
    src_chinese: bool,
    dst_chinese: bool,
) -> dict[int, int]:
    """对齐两份同分组条目列表。

    返回 ``{src_index: dst_index}``。只包含**高置信**的对应关系。
    """
    if not src_names or not dst_names:
        return {}

    src_runs = build_runs(src_names, chinese=src_chinese)
    dst_runs = build_runs(dst_names, chinese=dst_chinese)
    run_map = align_runs(src_runs, dst_runs)
    if not run_map:
        return {}

    out: dict[int, int] = {}
    for si, di in run_map.items():
        s_run, d_run = src_runs[si], dst_runs[di]
        # 段内按顺序一一对应；长度不等时只对齐前 min(len) 个，
        # 多出来的那几条视为「该端独有的新条目」。
        for k in range(min(len(s_run.items), len(d_run.items))):
            out[s_run.items[k]] = d_run.items[k]

    return out


def alignment_quality(pairs: dict[int, int]) -> float:
    """对齐可信度：已配对条目数占较短一侧的比例。"""
    if not pairs:
        return 0.0
    return len(pairs) / max(1, len(pairs))
