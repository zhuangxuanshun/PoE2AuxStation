"""热键服务：串起 剪贴板 → 解析 → 词库匹配 → 跳转/回填。

本地内存索引查询目标 <1ms：解析与词库匹配全在内存里完成，
只有「打开浏览器」这一步才涉及外部动作。
"""

from __future__ import annotations

import asyncio
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from typing import Any, Callable

from ..catalog.index import CatalogIndex
from ..core.config import AppConfig
from ..core.endpoints import get_realm
from ..core.logging_setup import get_logger
from .clipboard import read_item_clipboard, set_clipboard
from .item_parser import ParsedItem, Rarity, parse_item
from .manager import HotkeyManager, is_poe_foreground
from .wiki_lookup import resolve_targets, trade_search_url

log = get_logger(__name__)

ACTION_ITEM = "item_page"
ACTION_MODS = "modifiers_page"
ACTION_FILL = "monitor_fill"


@dataclass
class LookupRecord:
    """一次热键查询的完整结果。"""

    action: str
    ok: bool
    created_at: float = field(default_factory=time.time)
    parse_ms: float = 0.0
    clipboard_ms: float = 0.0
    item: dict[str, Any] | None = None
    targets: dict[str, Any] = field(default_factory=dict)
    catalog_matches: list[dict[str, Any]] = field(default_factory=list)
    stat_matches: list[dict[str, Any]] = field(default_factory=list)
    trade_name: str = ""
    """解析出的官方英文名（可直接用于市集查询）。剪贴板是中文时，
    这是词库对齐出来的英文底子/独特名；本来就是英文时等于原名。"""
    opened_url: str = ""
    trade_url: str = ""
    error: str = ""
    raw_text: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "ok": self.ok,
            "created_at": self.created_at,
            "parse_ms": round(self.parse_ms, 3),
            "clipboard_ms": round(self.clipboard_ms, 1),
            "item": self.item,
            "targets": self.targets,
            "catalog_matches": self.catalog_matches,
            "stat_matches": self.stat_matches,
            "trade_name": self.trade_name,
            "opened_url": self.opened_url,
            "trade_url": self.trade_url,
            "error": self.error,
            "raw_preview": self.raw_text[:400],
        }


class HotkeyService:
    """热键总控。"""

    def __init__(
        self,
        cfg: AppConfig,
        index: CatalogIndex,
        *,
        on_result: Callable[[LookupRecord], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.index = index
        self.manager = HotkeyManager()
        self._on_result = on_result
        self._history: list[LookupRecord] = []
        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._register_all()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """绑定主事件循环，便于从热键线程回推 SSE 事件。"""
        self._loop = loop

    def _register_all(self) -> None:
        hk = self.cfg.hotkey
        self.manager.register(ACTION_ITEM, hk.item_page, lambda: self.run_action(ACTION_ITEM))
        self.manager.register(ACTION_MODS, hk.modifiers_page, lambda: self.run_action(ACTION_MODS))
        self.manager.register(ACTION_FILL, hk.monitor_fill, lambda: self.run_action(ACTION_FILL))
        self.manager.set_foreground_only(hk.only_when_poe_foreground)

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> bool:
        if not self.cfg.hotkey.enabled:
            log.info("热键功能已在配置中关闭")
            return False
        return self.manager.start()

    def stop(self) -> None:
        self.manager.stop()

    def reload(self, cfg: AppConfig) -> bool:
        self.cfg = cfg
        self.manager.stop()
        self.manager = HotkeyManager()
        self._register_all()
        if not cfg.hotkey.enabled:
            return False
        return self.manager.start()

    # ------------------------------------------------------------------ 主流程
    def run_action(self, action: str) -> LookupRecord:
        """执行一次热键动作（可被热键线程或界面按钮调用）。"""
        started = time.perf_counter()
        hk = self.cfg.hotkey

        clip = read_item_clipboard(
            wait_ms=hk.clipboard_wait_ms, restore=hk.restore_clipboard
        )
        if not clip.ok:
            record = LookupRecord(
                action=action,
                ok=False,
                clipboard_ms=clip.elapsed_ms,
                error=clip.error or "读取剪贴板失败",
            )
            self._finish(record)
            return record

        parse_start = time.perf_counter()
        item = parse_item(clip.text)
        parse_ms = (time.perf_counter() - parse_start) * 1000

        if item is None:
            record = LookupRecord(
                action=action,
                ok=False,
                clipboard_ms=clip.elapsed_ms,
                parse_ms=parse_ms,
                raw_text=clip.text,
                error="剪贴板内容不是可识别的物品文本",
            )
            self._finish(record)
            return record

        record = self._build_record(action, item, clip.text, clip.elapsed_ms, parse_ms)
        self._finish(record)
        log.info(
            "热键 %s：%s（解析 %.2fms，剪贴板 %.0fms%s）",
            action,
            item.display_name,
            parse_ms,
            clip.elapsed_ms,
            "，已还原剪贴板" if clip.restored else "",
        )
        return record

    def lookup_text(self, action: str, text: str) -> LookupRecord:
        """直接解析给定文本（界面粘贴框 / 测试用）。"""
        parse_start = time.perf_counter()
        item = parse_item(text)
        parse_ms = (time.perf_counter() - parse_start) * 1000
        if item is None:
            record = LookupRecord(
                action=action, ok=False, parse_ms=parse_ms, raw_text=text,
                error="不是可识别的物品文本",
            )
            self._finish(record)
            return record
        record = self._build_record(action, item, text, 0.0, parse_ms)
        self._finish(record)
        return record

    def _build_record(
        self, action: str, item: ParsedItem, raw: str, clip_ms: float, parse_ms: float
    ) -> LookupRecord:
        lang = self.cfg.catalog.primary_lang
        targets = resolve_targets(item, lang, self.index)
        realm = get_realm(self.cfg.trade.realm)

        record = LookupRecord(
            action=action,
            ok=True,
            clipboard_ms=clip_ms,
            parse_ms=parse_ms,
            item=item.as_dict(),
            targets={k: v.as_dict() for k, v in targets.items()},
            raw_text=raw,
            trade_url=trade_search_url(
                item, realm.site, realm.trade_path, self.cfg.trade.league, self.index
            ),
        )

        # 本地内存索引匹配（底子 + 词缀），用于回填监控规则
        if self.index.ready:
            term = item.search_term
            if term:
                hits = self.index.search_items(term, limit=5, subtype_hint=item.subtype)
                record.catalog_matches = [h.as_dict(lang) for h in hits]
                # 官方市集只认英文名。剪贴板若是中文（台服/国服游戏），
                # 直接把中文发过去是搜不到东西的 —— 这里用三语对齐的
                # 词库把它翻回官方英文底子/独特名。
                record.trade_name = self._resolve_english(item, hits)
            stat_hits: list[dict[str, Any]] = []
            # 词缀分段要各自匹配对应 kind：装备上的 explicit 词缀若配到
            # implicit.* 的 stat_id，拿去搜市集是搜不到东西的。
            for mods, kinds in (
                (item.explicit_mods, ["explicit"]),
                (item.implicit_mods, ["implicit"]),
                (item.crafted_mods, ["crafted", "explicit"]),
                (item.fractured_mods, ["fractured", "explicit"]),
                (item.enchant_mods, ["enchant"]),
                (item.rune_mods, ["rune", "explicit"]),
            ):
                for mod in mods[:8]:
                    best = self.index.best_stat(mod, kinds=kinds)
                    if best is None:
                        # 该分段没有对应 id 时退回全局匹配，至少给出参考
                        best = self.index.best_stat(mod)
                    if best is not None:
                        payload = best.as_dict(lang)
                        payload["source_text"] = mod
                        payload["source_kind"] = kinds[0]
                        stat_hits.append(payload)
            record.stat_matches = stat_hits

        if action == ACTION_ITEM and self.cfg.hotkey.open_browser:
            record.opened_url = self._open(targets["item"].url)
        elif action == ACTION_MODS and self.cfg.hotkey.open_browser:
            record.opened_url = self._open(targets["modifiers"].url)

        return record

    def _resolve_english(self, item: ParsedItem, hits: list[Any]) -> str:
        """把剪贴板里的物品名解析成官方英文名（用于市集查询）。

        官方市集 API 只接受英文 ``type`` / ``name``。台服、国服游戏复制出来
        的是本地化名，直接发过去搜不到东西。三语对齐词库正好能补上这一环：

        * 独特物品 -> 取 ``name_en``（如 Mageblood）；
        * 普通底子 -> 取 ``type_en``（如 Makeshift Crossbow）。

        词库里对不上时退回原文，不猜。
        """
        from ..catalog.models import ItemEntry

        is_unique = item.rarity is Rarity.UNIQUE

        # 先看词库命中的条目
        for hit in hits or []:
            entry = getattr(hit, "entry", None)
            if not isinstance(entry, ItemEntry):
                continue
            if is_unique:
                if entry.unique and entry.name_en:
                    return entry.name_en
            else:
                if not entry.unique and entry.type_en:
                    return entry.type_en
                if entry.type_en:
                    return entry.type_en

        # 词库没命中：原文本身就是英文就原样用
        raw = item.search_term
        if raw and all(ord(ch) < 128 for ch in raw):
            return raw
        return ""

    def _open(self, url: str) -> str:
        if not url:
            return ""
        try:
            webbrowser.open(url, new=2)
            return url
        except Exception as exc:
            log.warning("打开浏览器失败：%s", exc)
            return ""

    def _finish(self, record: LookupRecord) -> None:
        with self._lock:
            self._history.insert(0, record)
            del self._history[30:]
        if self._on_result is not None:
            try:
                self._on_result(record)
            except Exception:
                log.exception("热键结果回调失败")

    # ------------------------------------------------------------------ 查询
    def history(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            return [r.as_dict() for r in self._history[:limit]]

    def last(self) -> dict[str, Any] | None:
        with self._lock:
            return self._history[0].as_dict() if self._history else None

    def build_monitor_rule(self, record_index: int = 0) -> dict[str, Any] | None:
        """把某次查询结果转成监控规则草稿（Alt+Q 回填）。"""
        with self._lock:
            if record_index >= len(self._history):
                return None
            record = self._history[record_index]
        if not record.ok or record.item is None:
            return None

        item = record.item
        query_data: dict[str, Any] = {
            "online_only": True,
            "sort_by": "price",
            "sort_dir": "asc",
            "price": {"currency": "divine"},
            "status": {},
        }
        # 市集只认英文名。剪贴板是中文时用词库对齐出的英文名；
        # 词库没给出英文名时退回原文（本来就是英文的情况）。
        if item.get("rarity") == "unique":
            query_data["name"] = record.trade_name or item.get("name") or ""
        else:
            query_data["type_name"] = record.trade_name or item.get("base_type") or ""
        if item.get("corrupted"):
            query_data["status"]["corrupted"] = True
        if item.get("item_level"):
            query_data["ilvl_min"] = item["item_level"]

        # 把识别到的词缀作为筛选项带上（默认不设下限，由用户再调）
        groups = [
            {
                "kind": "and",
                "filters": [
                    {"stat_id": m["stat_id"], "label": m.get("display", "")}
                    for m in record.stat_matches[:4]
                ],
            }
        ]
        if groups[0]["filters"]:
            query_data["stat_groups"] = groups

        return {
            "name": item.get("display_name") or "热键回填规则",
            "query_data": query_data,
            "source": "hotkey",
            "note": f"由热键于 {time.strftime('%H:%M:%S')} 回填",
        }

    def copy_whisper(self, whisper: str) -> bool:
        return set_clipboard(whisper)

    def status(self) -> dict[str, Any]:
        status = self.manager.status()
        status.update(
            {
                "enabled": self.cfg.hotkey.enabled,
                "poe_foreground": is_poe_foreground(),
                "combos": {
                    ACTION_ITEM: self.cfg.hotkey.item_page,
                    ACTION_MODS: self.cfg.hotkey.modifiers_page,
                    ACTION_FILL: self.cfg.hotkey.monitor_fill,
                },
                "history": len(self._history),
            }
        )
        return status
