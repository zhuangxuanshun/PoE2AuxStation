"""生成内置种子词库（data seed）—— 官方接口不可达时的离线兜底。

结构刻意与官方 /api/trade2/data/{items,stats,static} 对齐，
这样解析器只需一套代码路径。覆盖范围是「够用」而非「完整」：
常见底子 + 高频词缀 + 全部通货，首次离线启动即可搜索与试算。
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "poe2aux" / "catalog" / "seed"

# --------------------------------------------------------------------------- items
# (英文名, 繁中, 简中, 类别英文, 类别中文)
WEAPONS = [
    ("Crossbow", "十字弓", "十字弓", "Crossbow", "十字弓"),
    ("Bombard Crossbow", "砲擊十字弓", "炮击十字弓", "Crossbow", "十字弓"),
    ("Dualstring Bow", "雙弦弓", "双弦弓", "Bow", "弓"),
    ("Shortbow", "短弓", "短弓", "Bow", "弓"),
    ("Recurve Bow", "反曲弓", "反曲弓", "Bow", "弓"),
    ("Sceptre", "細杖", "细杖", "Sceptre", "细杖"),
    ("Rattling Sceptre", "搖響細杖", "摇响细杖", "Sceptre", "细杖"),
    ("Wand", "法杖", "法杖", "Wand", "法杖"),
    ("Attuned Wand", "調諧法杖", "调谐法杖", "Wand", "法杖"),
    ("Siphoning Wand", "虹吸法杖", "虹吸法杖", "Wand", "法杖"),
    ("Quarterstaff", "長杖", "长杖", "Quarterstaff", "长杖"),
    ("Gothic Quarterstaff", "哥德長杖", "哥德长杖", "Quarterstaff", "长杖"),
    ("Staff", "長杖", "法杖", "Staff", "法杖"),
    ("Spear", "長矛", "长矛", "Spear", "长矛"),
    ("Flail", "連枷", "连枷", "Flail", "连枷"),
    ("Mace", "錘", "锤", "One Hand Mace", "单手锤"),
    ("Greatsword", "巨劍", "巨剑", "Two Hand Sword", "双手剑"),
    ("Sword", "劍", "剑", "One Hand Sword", "单手剑"),
    ("Axe", "斧", "斧", "One Hand Axe", "单手斧"),
    ("Dagger", "匕首", "匕首", "Dagger", "匕首"),
    ("Claw", "爪", "爪", "Claw", "爪"),
]

OFFHAND = [
    ("Quiver", "箭袋", "箭袋", "Quiver", "箭袋"),
    ("Broadhead Arrow Quiver", "寬頭箭袋", "宽头箭袋", "Quiver", "箭袋"),
    ("Focus", "法器", "法器", "Focus", "法器"),
    ("Crystal Focus", "水晶法器", "水晶法器", "Focus", "法器"),
    ("Buckler", "小圓盾", "小圆盾", "Buckler", "小圆盾"),
    ("Tower Shield", "塔盾", "塔盾", "Shield", "盾"),
    ("Targe", "圓盾", "圆盾", "Shield", "盾"),
]

ARMOUR = [
    ("Helmet", "頭盔", "头盔", "Helmet", "头盔"),
    ("Iron Helmet", "鐵頭盔", "铁头盔", "Helmet", "头盔"),
    ("Feathered Tiara", "羽飾頭冠", "羽饰头冠", "Helmet", "头盔"),
    ("Body Armour", "身體護甲", "胸甲", "Body Armour", "胸甲"),
    ("Plate Vest", "板甲衣", "板甲衣", "Body Armour", "胸甲"),
    ("Silk Robe", "絲質長袍", "丝质长袍", "Body Armour", "胸甲"),
    ("Gloves", "手套", "手套", "Gloves", "手套"),
    ("Iron Gauntlets", "鐵護手", "铁护手", "Gloves", "手套"),
    ("Boots", "鞋子", "鞋子", "Boots", "鞋子"),
    ("Iron Greaves", "鐵脛甲", "铁胫甲", "Boots", "鞋子"),
    ("Goathide Boots", "山羊皮靴", "山羊皮靴", "Boots", "鞋子"),
]

JEWELLERY = [
    ("Ring", "戒指", "戒指", "Ring", "戒指"),
    ("Sapphire Ring", "藍寶石戒指", "蓝宝石戒指", "Ring", "戒指"),
    ("Ruby Ring", "紅寶石戒指", "红宝石戒指", "Ring", "戒指"),
    ("Topaz Ring", "黃寶石戒指", "黄宝石戒指", "Ring", "戒指"),
    ("Gold Ring", "黃金戒指", "黄金戒指", "Ring", "戒指"),
    ("Amulet", "項鍊", "项链", "Amulet", "项链"),
    ("Stellar Amulet", "星辰項鍊", "星辰项链", "Amulet", "项链"),
    ("Gold Amulet", "黃金項鍊", "黄金项链", "Amulet", "项链"),
    ("Belt", "腰帶", "腰带", "Belt", "腰带"),
    ("Heavy Belt", "重型腰帶", "重型腰带", "Belt", "腰带"),
    ("Utility Belt", "工具腰帶", "工具腰带", "Belt", "腰带"),
]

MISC = [
    ("Waystone", "輿圖", "舆图", "Waystone", "舆图"),
    ("Timeless Jewel", "永恆珠寶", "永恒珠宝", "Jewel", "珠宝"),
    ("Emerald", "翠綠珠寶", "翠绿珠宝", "Jewel", "珠宝"),
    ("Ruby", "赤紅珠寶", "赤红珠宝", "Jewel", "珠宝"),
    ("Sapphire", "藍寶珠寶", "蓝宝珠宝", "Jewel", "珠宝"),
    ("Life Flask", "生命藥劑", "生命药剂", "Flask", "药剂"),
    ("Mana Flask", "魔力藥劑", "魔力药剂", "Flask", "药剂"),
    ("Charm", "護符", "护符", "Charm", "护符"),
]

# 常见独特物品（三语）
UNIQUES = [
    ("Headhunter", "獵首", "猎首", "Belt", "腰带"),
    ("Mageblood", "法師之血", "法师之血", "Belt", "腰带"),
    ("Original Sin", "原罪", "原罪", "Ring", "戒指"),
    ("The Adorned", "華麗之裝", "华丽之装", "Body Armour", "胸甲"),
    ("Ingenuity", "巧思", "巧思", "Belt", "腰带"),
    ("Astramentis", "星辰之鍊", "星辰之链", "Amulet", "项链"),
    ("Ventor's Gamble", "凡特的賭局", "凡特的赌局", "Ring", "戒指"),
    ("Widowhail", "寡婦之悼", "寡妇之悼", "Quiver", "箭袋"),
    ("Pillar of the Caged God", "囚神之柱", "囚神之柱", "Quarterstaff", "长杖"),
    ("Morior Invictus", "不敗之死", "不败之死", "Body Armour", "胸甲"),
]

CURRENCY = [
    ("Divine Orb", "神聖寶珠", "神圣石", "Currency", "通货"),
    ("Chaos Orb", "混沌寶珠", "混乱石", "Currency", "通货"),
    ("Exalted Orb", "崇高寶珠", "崇高石", "Currency", "通货"),
    ("Mirror of Kalandra", "卡蘭德的鏡子", "卡兰德的镜子", "Currency", "通货"),
    ("Orb of Annulment", "消除寶珠", "消除石", "Currency", "通货"),
    ("Vaal Orb", "瓦爾寶珠", "瓦尔宝珠", "Currency", "通货"),
    ("Orb of Alchemy", "鍊金寶珠", "点金石", "Currency", "通货"),
    ("Orb of Transmutation", "蛻變寶珠", "蜕变石", "Currency", "通货"),
    ("Orb of Augmentation", "增幅寶珠", "增幅石", "Currency", "通货"),
    ("Regal Orb", "富豪寶珠", "富豪石", "Currency", "通货"),
    ("Chance Shard", "機會碎片", "机会碎片", "Currency", "通货"),
    ("Gold", "金幣", "金币", "Currency", "通货"),
    ("Artificer's Orb", "工匠寶珠", "工匠石", "Currency", "通货"),
    ("Greater Jeweller's Orb", "高級珠寶匠寶珠", "高级珠宝匠石", "Currency", "通货"),
    ("Perfect Jeweller's Orb", "完美珠寶匠寶珠", "完美珠宝匠石", "Currency", "通货"),
    ("Exotic Coinage", "異國錢幣", "异国钱币", "Currency", "通货"),
]


def build_items() -> dict:
    groups = [
        ("weapon", "Weapons", "武器", WEAPONS),
        ("armour", "Armour", "防具", ARMOUR),
        ("offhand", "Off-hand", "副手", OFFHAND),
        ("accessory", "Accessories", "飾品", JEWELLERY),
        ("misc", "Miscellaneous", "其他", MISC),
        ("currency", "Currency", "通貨", CURRENCY),
    ]
    result = []
    for gid, label_en, label_zh, rows in groups:
        entries = []
        for en, tw, cn, cat_en, cat_zh in rows:
            entries.append(
                {
                    "type": en,
                    "text": en,
                    "name_en": en,
                    "name_tw": tw,
                    "name_cn": cn,
                    "category_en": cat_en,
                    "category_zh": cat_zh,
                }
            )
        result.append({"id": gid, "label": label_en, "label_zh": label_zh, "entries": entries})

    unique_entries = []
    for en, tw, cn, cat_en, cat_zh in UNIQUES:
        unique_entries.append(
            {
                "type": cat_en,
                "name": en,
                "text": f"{en} {cat_en}",
                "name_en": en,
                "name_tw": tw,
                "name_cn": cn,
                "category_en": cat_en,
                "category_zh": cat_zh,
                "unique": True,
                "flags": {"unique": True},
            }
        )
    result.append(
        {"id": "unique", "label": "Unique", "label_zh": "獨特", "entries": unique_entries}
    )
    return {"result": result, "_seed": True}


# --------------------------------------------------------------------------- stats
# (stat_id, 英文模板, 繁中, 简中)
EXPLICIT_STATS = [
    ("explicit.stat_3299347043", "+# to maximum Life", "+# 最大生命", "+# 最大生命"),
    ("explicit.stat_1050105434", "+# to maximum Mana", "+# 最大魔力", "+# 最大魔力"),
    ("explicit.stat_3489782002", "+# to maximum Energy Shield", "+# 最大能量護盾", "+# 最大能量护盾"),
    ("explicit.stat_4015621042", "#% increased Energy Shield", "#% 增加能量護盾", "#% 增加能量护盾"),
    ("explicit.stat_2250533757", "#% increased Movement Speed", "#% 增加移動速度", "#% 增加移动速度"),
    ("explicit.stat_681332047", "#% increased Attack Speed", "#% 增加攻擊速度", "#% 增加攻击速度"),
    ("explicit.stat_2891184298", "#% increased Cast Speed", "#% 增加施放速度", "#% 增加施法速度"),
    ("explicit.stat_3372524247", "+#% to Fire Resistance", "+#% 火焰抗性", "+#% 火焰抗性"),
    ("explicit.stat_4220027924", "+#% to Cold Resistance", "+#% 冰冷抗性", "+#% 冰冷抗性"),
    ("explicit.stat_1671376347", "+#% to Lightning Resistance", "+#% 閃電抗性", "+#% 闪电抗性"),
    ("explicit.stat_2923486259", "+#% to Chaos Resistance", "+#% 混沌抗性", "+#% 混沌抗性"),
    ("explicit.stat_2901986750", "+#% to all Elemental Resistances", "+#% 所有元素抗性", "+#% 所有元素抗性"),
    ("explicit.stat_3261801346", "+# to Dexterity", "+# 敏捷", "+# 敏捷"),
    ("explicit.stat_4080418644", "+# to Strength", "+# 力量", "+# 力量"),
    ("explicit.stat_328541901", "+# to Intelligence", "+# 智慧", "+# 智能"),
    ("explicit.stat_1379411836", "+# to all Attributes", "+# 所有屬性", "+# 所有属性"),
    ("explicit.stat_3917489142", "#% increased Rarity of Items found", "#% 增加物品稀有度", "#% 增加物品稀有度"),
    ("explicit.stat_587431675", "#% increased Critical Hit Chance", "#% 增加暴擊率", "#% 增加暴击率"),
    ("explicit.stat_2375316951", "#% increased Critical Damage Bonus", "#% 增加暴擊傷害加成", "#% 增加暴击伤害加成"),
    ("explicit.stat_1509134228", "#% increased Physical Damage", "#% 增加物理傷害", "#% 增加物理伤害"),
    ("explicit.stat_2974417149", "#% increased Spell Damage", "#% 增加法術傷害", "#% 增加法术伤害"),
    ("explicit.stat_3017642943", "#% increased Elemental Damage", "#% 增加元素傷害", "#% 增加元素伤害"),
    ("explicit.stat_3freeze_spirit", "+# to Spirit", "+# 精魂", "+# 精魂"),
    ("explicit.stat_1050105123", "#% increased Armour", "#% 增加護甲", "#% 增加护甲"),
    ("explicit.stat_2106365538", "#% increased Evasion Rating", "#% 增加閃避值", "#% 增加闪避值"),
    ("explicit.stat_124859000", "#% increased Attack and Cast Speed", "#% 增加攻擊及施放速度", "#% 增加攻击及施法速度"),
    ("explicit.stat_210067635", "#% increased Area of Effect", "#% 增加範圍效果", "#% 增加范围效果"),
    ("explicit.stat_3885405204", "+# to Level of all Skill Gems", "+# 所有技能寶石等級", "+# 所有技能宝石等级"),
    ("explicit.stat_2250533742", "Adds # to # Physical Damage", "增加 # 至 # 物理傷害", "增加 # 至 # 物理伤害"),
    ("explicit.stat_1573130764", "Adds # to # Fire Damage", "增加 # 至 # 火焰傷害", "增加 # 至 # 火焰伤害"),
    ("explicit.stat_4067062424", "Adds # to # Cold Damage", "增加 # 至 # 冰冷傷害", "增加 # 至 # 冰冷伤害"),
    ("explicit.stat_1754445556", "Adds # to # Lightning Damage", "增加 # 至 # 閃電傷害", "增加 # 至 # 闪电伤害"),
    ("explicit.stat_3962278098", "Life Leech from Hits", "攻擊命中時偷取生命", "攻击命中时偷取生命"),
    ("explicit.stat_3321629045", "#% of Damage taken bypasses Energy Shield", "#% 承受傷害繞過能量護盾", "#% 承受伤害绕过能量护盾"),
]

IMPLICIT_STATS = [
    ("implicit.stat_3372524247", "+#% to Fire Resistance", "+#% 火焰抗性", "+#% 火焰抗性"),
    ("implicit.stat_3299347043", "+# to maximum Life", "+# 最大生命", "+# 最大生命"),
    ("implicit.stat_2250533757", "#% increased Movement Speed", "#% 增加移動速度", "#% 增加移动速度"),
    ("implicit.stat_1379411836", "+# to all Attributes", "+# 所有屬性", "+# 所有属性"),
]

PSEUDO_STATS = [
    ("pseudo.pseudo_total_life", "+# total maximum Life", "+# 總計最大生命", "+# 总计最大生命"),
    ("pseudo.pseudo_total_energy_shield", "+# total maximum Energy Shield", "+# 總計最大能量護盾", "+# 总计最大能量护盾"),
    ("pseudo.pseudo_total_elemental_resistance", "+#% total Elemental Resistance", "+#% 總計元素抗性", "+#% 总计元素抗性"),
    ("pseudo.pseudo_total_resistance", "+#% total Resistance", "+#% 總計抗性", "+#% 总计抗性"),
    ("pseudo.pseudo_total_attributes", "+# total to all Attributes", "+# 總計所有屬性", "+# 总计所有属性"),
    ("pseudo.pseudo_total_spirit", "+# total Spirit", "+# 總計精魂", "+# 总计精魂"),
]

RUNE_STATS = [
    ("rune.stat_3372524247", "+#% to Fire Resistance (Rune)", "+#% 火焰抗性（符文）", "+#% 火焰抗性（符文）"),
    ("rune.stat_3299347043", "+# to maximum Life (Rune)", "+# 最大生命（符文）", "+# 最大生命（符文）"),
]


def build_stats() -> dict:
    groups = [
        ("explicit", "Explicit", "明確", EXPLICIT_STATS),
        ("implicit", "Implicit", "固定", IMPLICIT_STATS),
        ("pseudo", "Pseudo", "虛擬", PSEUDO_STATS),
        ("rune", "Rune", "符文", RUNE_STATS),
    ]
    result = []
    for gid, label, label_zh, rows in groups:
        entries = []
        for sid, en, tw, cn in rows:
            entries.append(
                {
                    "id": sid,
                    "text": en,
                    "text_en": en,
                    "text_tw": tw,
                    "text_cn": cn,
                    "type": gid,
                }
            )
        result.append({"id": gid, "label": label, "label_zh": label_zh, "entries": entries})
    return {"result": result, "_seed": True}


def build_static() -> dict:
    """静态数据：通货兑换项（金币倒货与价格换算要用）。"""
    entries = []
    for en, tw, cn, _cat, _catzh in CURRENCY:
        entries.append(
            {
                "id": en.lower().replace(" ", "-").replace("'", ""),
                "text": en,
                "name_en": en,
                "name_tw": tw,
                "name_cn": cn,
                "image": "",
            }
        )
    return {
        "result": [
            {"id": "Currency", "label": "Currency", "label_zh": "通貨", "entries": entries}
        ],
        "_seed": True,
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, builder in (
        ("items", build_items),
        ("stats", build_stats),
        ("static", build_static),
    ):
        payload = builder()
        path = OUT / f"{name}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        total = sum(len(g["entries"]) for g in payload["result"])
        print(f"{path.name}: {len(payload['result'])} 组 / {total} 条")


if __name__ == "__main__":
    main()
