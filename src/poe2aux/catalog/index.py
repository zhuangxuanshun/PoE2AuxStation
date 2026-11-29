"""三语对齐索引 + rapidfuzz 模糊搜索（带子类型护栏）。

对齐策略（跨端 key 的选择）：
  - 物品：以**英文名**的归一化形式为锚。国际服给英文，台/国服给中文；
    官方三端的同一条目在 items 数据里 ``type`` 字段通常是同一英文串，
    因此用 type 做锚最稳；若某端只给了本地化文本，则退化为
    「同组 + 同序号」对齐，并记录来源端，避免张冠李戴。
  - 词缀：以 ``stat_id`` 为锚（三端 id 一致），这是最可靠的对齐键。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from rapidfuzz import fuzz, process

from ..core.config import AppConfig, CatalogConfig
from ..core.logging_setup import get_logger
from .align import align_entries
from .models import (
    ItemEntry,
    MatchResult,
    StatEntry,
    SubtypeClass,
    classify_subtype,
    subtype_compatible,
)
from .translate import SLANG_ALIASES, normalize, query_variants, stat_template, to_simplified

log = get_logger(__name__)

_REALM_LANG = {"global": "en", "tw": "zh_tw", "cn": "zh_cn"}


#: 短查询（如 "mb" / "es" / "d"）直接丢给 WRatio 会满屏乱配 ——
#: 这类输入只认精确别名/前缀命中，不进模糊通道。
_FUZZY_MIN_LEN = 3

#: 由黑话别名/繁简转换衍生出的变体，置信度低于用户原始输入，
#: 因此要求更高的分数线，并对最终得分打折，避免「es」这类扩展把
#: 不相关底子（塔盾）捞进结果。
_DERIVED_CUTOFF_BONUS = 22
_DERIVED_SCORE_PENALTY = 0.88


def _too_short_for_fuzzy(norm: str) -> bool:
    """纯 ASCII 短串不做模糊；中文 2 字已有足够信息量，放行。"""
    if len(norm) >= _FUZZY_MIN_LEN:
        return False
    return all(ord(ch) < 128 for ch in norm)


@dataclass
class IndexStats:
    items: int = 0
    stats: int = 0
    currencies: int = 0
    built_at: float = 0.0
    realms: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": self.items,
            "stats": self.stats,
            "currencies": self.currencies,
            "built_at": self.built_at,
            "age_seconds": round(time.time() - self.built_at, 1) if self.built_at else None,
            "realms": list(self.realms),
            "sources": list(self.sources),
        }


# --------------------------------------------------------------------------- 解析
def _entry_texts(entry: dict[str, Any]) -> dict[str, str]:
    """从一条 items entry 里尽可能抽出三语文本。"""
    return {
        "en": str(entry.get("name_en") or "").strip(),
        "tw": str(entry.get("name_tw") or "").strip(),
        "cn": str(entry.get("name_cn") or "").strip(),
        "name": str(entry.get("name") or "").strip(),
        "type": str(entry.get("type") or "").strip(),
        "text": str(entry.get("text") or "").strip(),
    }


def _is_unique(entry: dict[str, Any], group_id: str) -> bool:
    if entry.get("unique") is True:
        return True
    flags = entry.get("flags")
    if isinstance(flags, dict) and flags.get("unique"):
        return True
    return group_id.lower() in {"unique", "uniques"}


class CatalogIndex:
    """三端对齐后的内存索引，供模糊搜索与热键解析共用。"""

    def __init__(self, cfg: CatalogConfig | None = None) -> None:
        self.cfg = cfg or CatalogConfig()
        self.items: dict[str, ItemEntry] = {}
        self.stats: dict[str, StatEntry] = {}
        self.currencies: dict[str, ItemEntry] = {}
        self.stats_info = IndexStats()

        # 检索用倒排结构
        self._item_choices: list[str] = []
        self._item_owner: list[tuple[str, str]] = []  # (item_key, lang)
        self._stat_choices: list[str] = []
        self._stat_owner: list[tuple[str, str]] = []
        self._exact_items: dict[str, set[str]] = {}
        self._exact_stats: dict[str, set[str]] = {}

        # 文本锚 → 对齐键。官方三端各自本地化，不能用文本当跨端锚点；
        # 但内置种子词库「一条记录自带三语」，用英文名当锚可以让三端
        # 合并成同一条 ItemEntry。
        self._anchor_map: dict[str, str] = {}

        # 各端 items 的原始条目（尚未跨端合并），键为 realm_key。
        # 跨端合并由 align_entries() 按底子结构完成，见 _merge_realm_items()。
        self._realm_items: dict[str, dict[str, list[dict[str, Any]]]] = {}

        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 构建
    def build(
        self,
        payloads: dict[str, dict[str, dict[str, Any] | None]],
        *,
        reports: Iterable[Any] = (),
    ) -> IndexStats:
        """payloads: {realm_key: {"items": {...}, "stats": {...}, "static": {...}}}"""
        with self._lock:
            self.items.clear()
            self.stats.clear()
            self.currencies.clear()
            self._anchor_map.clear()
            self._realm_items.clear()

            for realm_key, kinds in payloads.items():
                lang = _REALM_LANG.get(realm_key, "en")
                if kinds.get("items"):
                    self._ingest_items(kinds["items"], realm_key, lang)
                if kinds.get("stats"):
                    self._ingest_stats(kinds["stats"], realm_key, lang)
                if kinds.get("static"):
                    self._ingest_static(kinds["static"], realm_key, lang)

            # 跨端合并（必须放在所有端都收完之后）
            self._merge_realm_items()

            self._apply_aliases()
            self._derive_missing_cn()
            self._rebuild_choices()

            self.stats_info = IndexStats(
                items=len(self.items),
                stats=len(self.stats),
                currencies=len(self.currencies),
                built_at=time.time(),
                realms=sorted(payloads.keys()),
                sources=[r.as_dict() if hasattr(r, "as_dict") else dict(r) for r in reports],
            )
            log.info(
                "词库索引完成：%s 物品 / %s 词缀 / %s 通货（端：%s）",
                self.stats_info.items,
                self.stats_info.stats,
                self.stats_info.currencies,
                ",".join(self.stats_info.realms),
            )
            return self.stats_info

    def _ingest_items(self, payload: dict[str, Any], realm_key: str, lang: str) -> None:
        """收集一端的 items 数据（暂不跨端合并）。

        官方三端返回的是**各自完全本地化**的内容：台服的 ``type`` 就是
        「重革腰帶」，不是 "Heavy Belt"。因此不能用文本当跨端锚点。

        而「按分组 id + 组内序号」对齐同样是**错的** —— 各端的目录条目数
        与顺序并不一致（实测 weapon 组国际服 521 条 / 台服 497 条），
        按序号对齐会让每一条都错位。

        所以这里只把每端的原始条目**分别收下**，跨端合并推迟到
        ``_merge_realm_items()``，由 ``align_entries()`` 按底子结构对齐。
        """
        slot = {"en": "en", "zh_tw": "tw", "zh_cn": "cn"}[lang]
        collected: dict[str, list[dict[str, Any]]] = {}

        for group in payload.get("result") or []:
            if not isinstance(group, dict):
                continue
            group_id = str(group.get("id") or "")
            label = str(group.get("label") or "")
            label_zh = str(group.get("label_zh") or "")
            bucket = collected.setdefault(group_id, [])

            for position, entry in enumerate(group.get("entries") or []):
                if not isinstance(entry, dict):
                    continue
                texts = _entry_texts(entry)
                unique = _is_unique(entry, group_id)

                local_name = texts[slot] or texts["name"] or texts["type"] or texts["text"]
                local_type = texts[slot] if texts[slot] and not texts["type"] else texts["type"]
                if not local_name and not local_type:
                    continue

                bucket.append(
                    {
                        "texts": texts,
                        "unique": unique,
                        "name": local_name,
                        "type": local_type,
                        "lang": lang,
                        "position": position,
                        "group": group_id,
                        "label": label,
                        "label_zh": label_zh,
                        "category_en": str(entry.get("category_en") or label),
                        "category_zh": str(entry.get("category_zh") or label_zh or label),
                    }
                )

        self._realm_items[realm_key] = collected

    def _merge_realm_items(self) -> None:
        """把各端的 items 合并成三语对齐的条目。

        策略：
        1. 以**英文端**（国际服）为基准，因为它带官方英文名，是发市集查询时
           要用的那个名字；
        2. 用 ``align_entries()`` 把其它端按底子结构对齐到英文端；
        3. 对齐到的条目合并三语；对齐不到的，各自成为独立条目（保留原端语言）。

        内置种子词库「一条记录自带三语」，走的是英文名文本锚，直接合并。
        """
        realms = list(self._realm_items.keys())
        if not realms:
            return

        # —— 英文基准端 ——
        base_realm = next((r for r in realms if _REALM_LANG.get(r) == "en"), realms[0])
        base_groups = self._realm_items.get(base_realm, {})
        base_lang = _REALM_LANG.get(base_realm, "en")

        # 先把英文端全部落成条目
        for group_id, entries in base_groups.items():
            for rec in entries:
                self._add_item_record(rec, base_realm, base_lang, group_id)

        # —— 其它端对齐过来 ——
        for realm_key in realms:
            if realm_key == base_realm:
                continue
            lang = _REALM_LANG.get(realm_key, "en")
            groups = self._realm_items.get(realm_key, {})
            merged = 0
            for group_id, entries in groups.items():
                base_entries = base_groups.get(group_id)
                if not base_entries:
                    # 该端独有的分组：整组独立落库
                    for rec in entries:
                        self._add_item_record(rec, realm_key, lang, group_id)
                    continue

                base_names = [r["type"] or r["name"] for r in base_entries]
                other_names = [r["type"] or r["name"] for r in entries]
                # align_entries 返回 {src_index: dst_index}，此处 src=英文基准端
                pairs = align_entries(
                    base_names,
                    other_names,
                    src_chinese=(base_lang != "en"),
                    dst_chinese=(lang != "en"),
                )
                # base_index -> other_index
                paired_other: set[int] = set()
                for base_idx, other_idx in pairs.items():
                    self._merge_into_base(
                        base_entries[base_idx], entries[other_idx], realm_key, lang
                    )
                    paired_other.add(other_idx)
                    merged += 1

                # 没对上号的：作为独立条目保留（不丢数据）
                for other_idx, rec in enumerate(entries):
                    if other_idx not in paired_other:
                        self._add_item_record(rec, realm_key, lang, group_id)

            if merged:
                log.info("[%s] 与英文端对齐合并 %s 条物品", realm_key, merged)

    def _add_item_record(
        self, rec: dict[str, Any], realm_key: str, lang: str, group_id: str
    ) -> ItemEntry:
        """把一条端内原始记录落成一个独立条目。"""
        texts = rec["texts"]
        unique = bool(rec["unique"])
        key = f"{'u' if unique else 'b'}:{group_id}:{rec['position']}"

        # 内置种子词库自带三语，用英文名当锚点与其它端/官方数据合并
        text_anchor = self._anchor_of(rec)
        if text_anchor:
            alias_key = f"{'u' if unique else 'b'}:t:{text_anchor}"
            existing = self._anchor_map.get(alias_key)
            if existing is not None:
                key = existing
            else:
                self._anchor_map[alias_key] = key

        item = self.items.get(key)
        if item is None:
            item = ItemEntry(key=key, unique=unique)
            self.items[key] = item

        self._fill_item_slot(item, rec, lang)
        item.realms.add(realm_key)
        if not item.raw:
            item.raw = {"group": group_id, "position": rec["position"]}
        if item.subtype is SubtypeClass.OTHER:
            item.subtype = classify_subtype(
                rec["type"],
                rec["category_en"],
                rec["category_zh"],
                item.name_en,
                item.name_cn,
                item.name_tw,
            )
        return item

    @staticmethod
    def _anchor_of(rec: dict[str, Any]) -> str:
        """取一条记录的「锚点」（跨端/跨来源的合并键）。

        * **独特物品**：用独特名（``name``）——「法師之血」是唯一标识，
          而底子名「實用腰帶」会被几十个物品共用，不能当锚点；
        * **普通底子**：用英文底子名（国际服的 ``type``）。

        归一化后作为合并键。
        """
        texts = rec.get("texts") or {}
        unique = bool(rec.get("unique"))
        if unique:
            # 独特物品优先用 name（国际服是 "Mageblood"，台服是 "魔血"）
            candidates = [
                texts.get("en"),
                texts.get("name"),
                texts.get("text"),
            ]
        else:
            candidates = [
                texts.get("en"),
                rec.get("type") if rec.get("lang") == "en" else "",
                texts.get("name"),
                texts.get("text"),
            ]
        for value in candidates:
            norm = normalize(str(value or ""))
            if norm:
                return norm
        return ""

    def _merge_into_base(
        self, base_rec: dict[str, Any], rec: dict[str, Any], realm_key: str, lang: str
    ) -> None:
        """把已对齐的另一端记录合并进英文基准条目。"""
        text_anchor = self._anchor_of(base_rec)
        key = ""
        if text_anchor:
            alias_key = f"{'u' if base_rec['unique'] else 'b'}:t:{text_anchor}"
            key = self._anchor_map.get(alias_key, "")
        if not key:
            return
        item = self.items.get(key)
        if item is None:
            return
        self._fill_item_slot(item, rec, lang)
        item.realms.add(realm_key)

    def _fill_item_slot(self, item: ItemEntry, rec: dict[str, Any], lang: str) -> None:
        """把一条记录写进对应语言的槽位（不覆盖已有值）。"""
        texts = rec["texts"]
        local_name = rec["name"]
        local_type = rec["type"]

        if lang == "en":
            item.name_en = item.name_en or local_name
            item.type_en = item.type_en or local_type
        elif lang == "zh_tw":
            item.name_tw = item.name_tw or local_name
            item.type_tw = item.type_tw or local_type
        else:
            item.name_cn = item.name_cn or local_name
            item.type_cn = item.type_cn or local_type

        # 一条记录自带多语（内置种子词库）时直接补齐
        for field_slot, attr in (("en", "name_en"), ("tw", "name_tw"), ("cn", "name_cn")):
            value = texts[field_slot]
            if value and not getattr(item, attr):
                setattr(item, attr, value)

        item.category_en = item.category_en or rec["category_en"]
        item.category_label = item.category_label or rec["category_zh"]

    def _ingest_stats(self, payload: dict[str, Any], realm_key: str, lang: str) -> None:
        for group in payload.get("result") or []:
            if not isinstance(group, dict):
                continue
            kind = str(group.get("id") or "explicit")
            for entry in group.get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                sid = str(entry.get("id") or "").strip()
                if not sid:
                    continue
                stat = self.stats.get(sid)
                if stat is None:
                    stat = StatEntry(stat_id=sid, kind=kind)
                    self.stats[sid] = stat

                text = str(entry.get("text") or "").strip()
                if lang == "en":
                    stat.text_en = stat.text_en or str(entry.get("text_en") or text)
                elif lang == "zh_tw":
                    stat.text_tw = stat.text_tw or str(entry.get("text_tw") or text)
                else:
                    stat.text_cn = stat.text_cn or str(entry.get("text_cn") or text)

                for slot, field_name in (("text_en", "text_en"), ("text_tw", "text_tw"), ("text_cn", "text_cn")):
                    val = str(entry.get(field_name) or "").strip()
                    if val and not getattr(stat, slot):
                        setattr(stat, slot, val)

                options = entry.get("option")
                if isinstance(options, dict) and isinstance(options.get("options"), list):
                    if not stat.option_values:
                        stat.option_values = [
                            o for o in options["options"] if isinstance(o, dict)
                        ]
                stat.realms.add(realm_key)

    def _ingest_static(self, payload: dict[str, Any], realm_key: str, lang: str) -> None:
        for group in payload.get("result") or []:
            if not isinstance(group, dict):
                continue
            gid = str(group.get("id") or "")
            for entry in group.get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                texts = _entry_texts(entry)
                anchor = texts["en"] or texts["text"] or texts["name"] or str(entry.get("id") or "")
                key = normalize(anchor)
                if not key:
                    continue
                cur = self.currencies.get(key)
                if cur is None:
                    cur = ItemEntry(key=key, subtype=SubtypeClass.CURRENCY)
                    self.currencies[key] = cur
                value = texts[{"en": "en", "zh_tw": "tw", "zh_cn": "cn"}[lang]] or texts["text"]
                if lang == "en":
                    cur.name_en = cur.name_en or value
                elif lang == "zh_tw":
                    cur.name_tw = cur.name_tw or value
                else:
                    cur.name_cn = cur.name_cn or value
                for slot, fname in (("name_en", "name_en"), ("name_tw", "name_tw"), ("name_cn", "name_cn")):
                    val = str(entry.get(fname) or "").strip()
                    if val and not getattr(cur, slot):
                        setattr(cur, slot, val)
                cur.category_en = cur.category_en or gid
                cur.category_label = cur.category_label or str(group.get("label_zh") or gid)
                cur.realms.add(realm_key)
                if entry.get("id"):
                    cur.raw.setdefault("static_id", str(entry["id"]))

    def _derive_missing_cn(self) -> None:
        """国服接口不可用时，用繁中经 OpenCC 推导出简中。

        国服（poe2.qq.com）的 /api/trade2/data/* 目前返回 404，所以
        ``name_cn`` / ``text_cn`` 常常是空的，界面与热键解析就会显示空白。
        台服繁中与国服简中是同一套本地化文本，繁简转换后基本等价，
        因此这里做一次兜底推导，保证「三语」名副其实。

        注意：
        * 只**填补空位**，绝不覆盖官方已经给出的简中；
        * 繁简本来就一样的词（如「穿刺十字弓」）转换后与原串相同，
          也要填进去 —— 否则简中槽位会是空的，界面显示会跳到繁中；
        * OpenCC 不可用时 ``to_simplified`` 会退回内置字表，行为一致。
        """
        derived = 0
        for item in list(self.items.values()) + list(self.currencies.values()):
            if not item.name_cn and item.name_tw:
                cn = to_simplified(item.name_tw)
                if cn:
                    item.name_cn = cn
                    derived += 1
            if not item.type_cn and item.type_tw:
                cn = to_simplified(item.type_tw)
                if cn:
                    item.type_cn = cn

        for stat in self.stats.values():
            if not stat.text_cn and stat.text_tw:
                cn = to_simplified(stat.text_tw)
                if cn:
                    stat.text_cn = cn
                    derived += 1

        if derived:
            log.info("由繁中推导出简中条目：%s 条", derived)

    def _apply_aliases(self) -> None:
        """把黑话别名挂到对应条目上，让「mb」直接命中法师之血/魔血。"""
        if not self.cfg.enable_slang_alias:
            return
        lookup: dict[str, list[ItemEntry | StatEntry]] = {}
        for item in list(self.items.values()) + list(self.currencies.values()):
            for name in item.all_names():
                lookup.setdefault(normalize(name), []).append(item)
        for stat in self.stats.values():
            for text in stat.all_texts():
                lookup.setdefault(normalize(text), []).append(stat)

        for slang, targets in SLANG_ALIASES.items():
            for target in targets:
                for owner in lookup.get(normalize(target), []):
                    if slang not in owner.aliases:
                        owner.aliases.append(slang)

    def _rebuild_choices(self) -> None:
        self._item_choices = []
        self._item_owner = []
        self._exact_items = {}
        pool = list(self.items.items()) + list(self.currencies.items())
        for key, item in pool:
            for name in item.all_names():
                norm = normalize(name)
                if not norm:
                    continue
                self._item_choices.append(norm)
                self._item_owner.append((key, _guess_lang(item, name)))
                self._exact_items.setdefault(norm, set()).add(key)

        self._stat_choices = []
        self._stat_owner = []
        self._exact_stats = {}
        for sid, stat in self.stats.items():
            for text in stat.all_texts():
                norm = normalize(text, drop_numbers=True)
                tpl = normalize(stat_template(text))
                for variant in {norm, tpl}:
                    if not variant:
                        continue
                    self._stat_choices.append(variant)
                    self._stat_owner.append((sid, _guess_stat_lang(stat, text)))
                    self._exact_stats.setdefault(variant, set()).add(sid)

    # ------------------------------------------------------------------ 查询
    def search_items(
        self,
        query: str,
        *,
        limit: int | None = None,
        lang: str | None = None,
        subtype_hint: SubtypeClass | str | None = None,
        unique_only: bool | None = None,
        include_blocked: bool = False,
    ) -> list[MatchResult]:
        """物品模糊搜索（三语 + 黑话 + 护栏）。"""
        with self._lock:
            if not self._item_choices:
                return []
            cfg = self.cfg
            limit = limit or cfg.max_results
            hint = _coerce_subtype(subtype_hint)
            variants = query_variants(
                query, enable_slang=cfg.enable_slang_alias, enable_opencc=cfg.enable_opencc
            )
            if not variants:
                return []

            # 查询串里自带子类型线索时（"移速 十字弓"），自动开启护栏
            if hint is None and cfg.enforce_subtype_guard:
                inferred = classify_subtype(*variants)
                if inferred is not SubtypeClass.OTHER:
                    hint = inferred

            best: dict[str, MatchResult] = {}
            for position, variant in enumerate(variants):
                derived = position > 0
                norm = normalize(variant)
                if not norm:
                    continue
                # 精确命中直接满分
                for key in self._exact_items.get(norm, set()):
                    self._offer_item(best, key, 100.0, variant, hint, include_blocked)
                if _too_short_for_fuzzy(norm):
                    # 短串（mb/es/d）只认前缀，避免 WRatio 满屏乱配。
                    # 它展开出的别名（Mageblood/法师之血）是正常长词，走下面的常规通道。
                    for idx_i, choice in enumerate(self._item_choices):
                        if choice.startswith(norm):
                            key, matched_lang = self._item_owner[idx_i]
                            self._offer_item(
                                best, key, 92.0, choice, hint, include_blocked, matched_lang
                            )
                    continue
                cutoff = cfg.fuzzy_threshold + (_DERIVED_CUTOFF_BONUS if derived else 0)
                raw = process.extract(
                    norm,
                    self._item_choices,
                    scorer=fuzz.WRatio,
                    limit=max(limit * 6, 60),
                    score_cutoff=min(cutoff, 99),
                )
                for matched_text, score, idx in raw:
                    key, matched_lang = self._item_owner[idx]
                    value = float(score) * (_DERIVED_SCORE_PENALTY if derived else 1.0)
                    self._offer_item(
                        best, key, value, matched_text, hint, include_blocked, matched_lang
                    )

            results = list(best.values())
            if unique_only is not None:
                results = [r for r in results if isinstance(r.entry, ItemEntry) and r.entry.unique == unique_only]
            results.sort(key=lambda r: (-r.score, r.entry.display(lang or self.cfg.primary_lang)))
            return results[:limit]

    def _offer_item(
        self,
        best: dict[str, MatchResult],
        key: str,
        score: float,
        matched_text: str,
        hint: SubtypeClass | None,
        include_blocked: bool,
        matched_lang: str = "",
    ) -> None:
        item = self.items.get(key) or self.currencies.get(key)
        if item is None:
            return
        blocked = False
        reason = ""
        if hint is not None and self.cfg.enforce_subtype_guard:
            if not subtype_compatible(hint, item.subtype):
                blocked = True
                reason = f"子类型护栏：{hint.value} ≠ {item.subtype.value}"
        if blocked and not include_blocked:
            return
        prev = best.get(key)
        if prev is None or score > prev.score:
            best[key] = MatchResult(
                score=score,
                matched_text=matched_text,
                matched_lang=matched_lang or _guess_lang(item, matched_text),
                entry=item,
                guard_blocked=blocked,
                reason=reason,
            )

    def search_stats(
        self,
        query: str,
        *,
        limit: int | None = None,
        kinds: list[str] | None = None,
    ) -> list[MatchResult]:
        """词缀模糊搜索：先把数值抹成 ``#`` 再比，`+85 最大生命` 能直接命中模板。"""
        with self._lock:
            if not self._stat_choices:
                return []
            cfg = self.cfg
            limit = limit or cfg.max_results
            variants = query_variants(
                query, enable_slang=cfg.enable_slang_alias, enable_opencc=cfg.enable_opencc
            )
            best: dict[str, MatchResult] = {}
            for position, variant in enumerate(variants):
                derived = position > 0
                for norm in {
                    normalize(variant, drop_numbers=True),
                    normalize(stat_template(variant)),
                }:
                    if not norm:
                        continue
                    for sid in self._exact_stats.get(norm, set()):
                        self._offer_stat(best, sid, 100.0, variant, kinds)
                    if _too_short_for_fuzzy(norm):
                        continue
                    cutoff = cfg.fuzzy_threshold + (_DERIVED_CUTOFF_BONUS if derived else 0)
                    raw = process.extract(
                        norm,
                        self._stat_choices,
                        scorer=fuzz.WRatio,
                        limit=max(limit * 6, 60),
                        score_cutoff=min(cutoff, 99),
                    )
                    for matched_text, score, idx in raw:
                        sid, matched_lang = self._stat_owner[idx]
                        value = float(score) * (_DERIVED_SCORE_PENALTY if derived else 1.0)
                        self._offer_stat(best, sid, value, matched_text, kinds, matched_lang)

            results = list(best.values())
            results.sort(key=lambda r: -r.score)
            return results[:limit]

    def _offer_stat(
        self,
        best: dict[str, MatchResult],
        sid: str,
        score: float,
        matched_text: str,
        kinds: list[str] | None,
        matched_lang: str = "",
    ) -> None:
        stat = self.stats.get(sid)
        if stat is None:
            return
        if kinds and stat.kind not in kinds:
            return
        prev = best.get(sid)
        if prev is None or score > prev.score:
            best[sid] = MatchResult(
                score=score,
                matched_text=matched_text,
                matched_lang=matched_lang or _guess_stat_lang(stat, matched_text),
                entry=stat,
            )

    def best_item(self, query: str, **kwargs: Any) -> MatchResult | None:
        hits = self.search_items(query, limit=1, **kwargs)
        return hits[0] if hits else None

    def best_stat(self, query: str, **kwargs: Any) -> MatchResult | None:
        hits = self.search_stats(query, limit=1, **kwargs)
        return hits[0] if hits else None

    def resolve_currency(self, query: str) -> ItemEntry | None:
        """把「神圣 / div / Divine Orb」统一解析到通货条目。"""
        norm = normalize(query)
        for key in self._exact_items.get(norm, set()):
            cur = self.currencies.get(key)
            if cur is not None:
                return cur
        hits = self.search_items(query, limit=5)
        for hit in hits:
            if isinstance(hit.entry, ItemEntry) and hit.entry.subtype is SubtypeClass.CURRENCY:
                return hit.entry
        return None

    @property
    def ready(self) -> bool:
        return bool(self.items or self.stats)


def _guess_lang(item: ItemEntry, text: str) -> str:
    norm = normalize(text)
    if norm and norm == normalize(item.name_en):
        return "en"
    if norm and norm == normalize(item.name_tw):
        return "zh_tw"
    if norm and norm == normalize(item.name_cn):
        return "zh_cn"
    return "alias" if text in item.aliases else ""


def _guess_stat_lang(stat: StatEntry, text: str) -> str:
    norm = normalize(text, drop_numbers=True)
    for slot, lang in (("text_en", "en"), ("text_tw", "zh_tw"), ("text_cn", "zh_cn")):
        value = getattr(stat, slot)
        if value and normalize(value, drop_numbers=True) == norm:
            return lang
    return ""


def _coerce_subtype(value: SubtypeClass | str | None) -> SubtypeClass | None:
    if value is None:
        return None
    if isinstance(value, SubtypeClass):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return SubtypeClass(text)
    except ValueError:
        inferred = classify_subtype(text)
        return inferred if inferred is not SubtypeClass.OTHER else None


# --------------------------------------------------------------------------- 单例
_index: CatalogIndex | None = None
_index_lock = threading.Lock()


def get_index(cfg: AppConfig | None = None) -> CatalogIndex:
    global _index
    with _index_lock:
        if _index is None:
            from ..core.config import get_config

            app_cfg = cfg or get_config()
            _index = CatalogIndex(app_cfg.catalog)
        return _index


async def ensure_index(cfg: AppConfig, *, force: bool = False) -> CatalogIndex:
    """确保索引已构建（必要时拉取三端数据）。"""
    index = get_index(cfg)
    index.cfg = cfg.catalog
    if index.ready and not force:
        return index
    from .sources import fetch_all

    payloads, reports = await fetch_all(cfg, force=force)
    index.build(payloads, reports=reports)
    return index
