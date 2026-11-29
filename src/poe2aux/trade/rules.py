"""监控规则 + 去重/已阅状态持久化。"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..core.logging_setup import get_logger
from ..core.paths import rules_path, seen_path
from .query import TradeQuery, query_from_dict

log = get_logger(__name__)


@dataclass
class MonitorRule:
    """一条监控规则。"""

    rule_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = "新规则"
    enabled: bool = True
    realm: str = ""
    """留空则跟随全局 trade.realm。"""

    league: str = ""
    query_data: dict[str, Any] = field(default_factory=dict)
    notify_sound: bool = True
    notify_overlay: bool = True
    notify_discord: bool = False
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    note: str = ""

    def query(self) -> TradeQuery:
        return query_from_dict(self.query_data)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "enabled": self.enabled,
            "realm": self.realm,
            "league": self.league,
            "query_data": dict(self.query_data),
            "notify_sound": self.notify_sound,
            "notify_overlay": self.notify_overlay,
            "notify_discord": self.notify_discord,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "note": self.note,
            "describe": self.query().describe(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MonitorRule":
        return cls(
            rule_id=str(data.get("rule_id") or uuid.uuid4().hex[:12]),
            name=str(data.get("name") or "新规则"),
            enabled=bool(data.get("enabled", True)),
            realm=str(data.get("realm") or ""),
            league=str(data.get("league") or ""),
            query_data=dict(data.get("query_data") or {}),
            notify_sound=bool(data.get("notify_sound", True)),
            notify_overlay=bool(data.get("notify_overlay", True)),
            notify_discord=bool(data.get("notify_discord", False)),
            created_at=float(data.get("created_at") or time.time()),
            updated_at=float(data.get("updated_at") or time.time()),
            note=str(data.get("note") or ""),
        )


class RuleStore:
    """规则持久化（data/rules.json）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rules: dict[str, MonitorRule] = {}
        self.load()

    def load(self) -> None:
        path = rules_path()
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("规则文件读取失败：%s", exc)
            return
        with self._lock:
            self._rules = {}
            for item in raw.get("rules") or []:
                if not isinstance(item, dict):
                    continue
                try:
                    rule = MonitorRule.from_dict(item)
                except Exception:
                    log.warning("跳过无法解析的规则：%s", str(item)[:120])
                    continue
                self._rules[rule.rule_id] = rule
        log.info("已载入 %s 条监控规则", len(self._rules))

    def save(self) -> None:
        path = rules_path()
        with self._lock:
            payload = {"version": 1, "rules": [r.as_dict() for r in self._rules.values()]}
        tmp = path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            log.warning("规则保存失败：%s", exc)

    def list(self) -> list[MonitorRule]:
        with self._lock:
            return sorted(self._rules.values(), key=lambda r: r.created_at)

    def get(self, rule_id: str) -> MonitorRule | None:
        with self._lock:
            return self._rules.get(rule_id)

    def upsert(self, rule: MonitorRule) -> MonitorRule:
        rule.updated_at = time.time()
        with self._lock:
            self._rules[rule.rule_id] = rule
        self.save()
        return rule

    def delete(self, rule_id: str) -> bool:
        with self._lock:
            existed = self._rules.pop(rule_id, None) is not None
        if existed:
            self.save()
        return existed

    def set_enabled(self, rule_id: str, enabled: bool) -> MonitorRule | None:
        with self._lock:
            rule = self._rules.get(rule_id)
            if rule is None:
                return None
            rule.enabled = enabled
            rule.updated_at = time.time()
        self.save()
        return rule


@dataclass
class SeenRecord:
    """一条命中的提醒状态。"""

    listing_id: str
    rule_id: str
    first_seen: float
    last_notified: float
    acknowledged: bool = False
    notify_count: int = 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "listing_id": self.listing_id,
            "rule_id": self.rule_id,
            "first_seen": self.first_seen,
            "last_notified": self.last_notified,
            "acknowledged": self.acknowledged,
            "notify_count": self.notify_count,
        }


class SeenStore:
    """去重 + 「超时未看复提醒」+ 「已阅后不再提醒」。"""

    def __init__(self, dedupe_ttl_hours: float = 12.0, renotify_minutes: float = 10.0) -> None:
        self.dedupe_ttl = max(0.0, dedupe_ttl_hours) * 3600
        self.renotify = max(0.0, renotify_minutes) * 60
        self._lock = threading.RLock()
        self._records: dict[str, SeenRecord] = {}
        self._dirty = False
        self.load()

    def configure(self, dedupe_ttl_hours: float, renotify_minutes: float) -> None:
        self.dedupe_ttl = max(0.0, dedupe_ttl_hours) * 3600
        self.renotify = max(0.0, renotify_minutes) * 60

    def load(self) -> None:
        path = seen_path()
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        now = time.time()
        with self._lock:
            for item in raw.get("records") or []:
                if not isinstance(item, dict):
                    continue
                lid = str(item.get("listing_id") or "")
                if not lid:
                    continue
                first = float(item.get("first_seen") or now)
                if self.dedupe_ttl and now - first > self.dedupe_ttl:
                    continue  # 已过期，不载入
                self._records[lid] = SeenRecord(
                    listing_id=lid,
                    rule_id=str(item.get("rule_id") or ""),
                    first_seen=first,
                    last_notified=float(item.get("last_notified") or first),
                    acknowledged=bool(item.get("acknowledged")),
                    notify_count=int(item.get("notify_count") or 1),
                )

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            payload = {
                "version": 1,
                "records": [r.as_dict() for r in self._records.values()],
            }
            self._dirty = False
        path = seen_path()
        tmp = path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            log.debug("已阅状态保存失败：%s", exc)

    def should_notify(self, listing_id: str, rule_id: str) -> tuple[bool, str]:
        """判断是否该提醒。

        返回 (是否提醒, 原因)。三种情况：
          * 全新挂单 -> 提醒（new）
          * 已提醒但用户未点「已阅」且超过 renotify 间隔 -> 复提醒（renotify）
          * 已阅 / 在去重窗口内 -> 不提醒
        """
        now = time.time()
        with self._lock:
            record = self._records.get(listing_id)
            if record is None:
                self._records[listing_id] = SeenRecord(
                    listing_id=listing_id,
                    rule_id=rule_id,
                    first_seen=now,
                    last_notified=now,
                )
                self._dirty = True
                return True, "new"

            if record.acknowledged:
                return False, "acknowledged"

            if self.dedupe_ttl and now - record.first_seen > self.dedupe_ttl:
                # 超出去重窗口，视作新挂单重新计时
                record.first_seen = now
                record.last_notified = now
                record.notify_count = 1
                self._dirty = True
                return True, "ttl-expired"

            if self.renotify and now - record.last_notified >= self.renotify:
                record.last_notified = now
                record.notify_count += 1
                self._dirty = True
                return True, "renotify"

            return False, "deduped"

    def acknowledge(self, listing_id: str) -> bool:
        with self._lock:
            record = self._records.get(listing_id)
            if record is None:
                # 允许「先已阅后入库」，避免竞态下重复响铃
                self._records[listing_id] = SeenRecord(
                    listing_id=listing_id,
                    rule_id="",
                    first_seen=time.time(),
                    last_notified=time.time(),
                    acknowledged=True,
                )
                self._dirty = True
                return True
            record.acknowledged = True
            self._dirty = True
        self.save()
        return True

    def acknowledge_all(self, rule_id: str = "") -> int:
        count = 0
        with self._lock:
            for record in self._records.values():
                if rule_id and record.rule_id != rule_id:
                    continue
                if not record.acknowledged:
                    record.acknowledged = True
                    count += 1
            if count:
                self._dirty = True
        self.save()
        return count

    def pending(self, rule_id: str = "") -> list[SeenRecord]:
        """未阅记录（浮窗要显示的就是这些）。"""
        with self._lock:
            return [
                r
                for r in self._records.values()
                if not r.acknowledged and (not rule_id or r.rule_id == rule_id)
            ]

    def prune(self) -> int:
        """清掉过期记录，控制文件大小。"""
        if not self.dedupe_ttl:
            return 0
        now = time.time()
        with self._lock:
            stale = [
                lid
                for lid, rec in self._records.items()
                if now - rec.first_seen > self.dedupe_ttl * 2
            ]
            for lid in stale:
                self._records.pop(lid, None)
            if stale:
                self._dirty = True
        if stale:
            self.save()
        return len(stale)
