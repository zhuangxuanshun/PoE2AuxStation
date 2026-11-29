"""三端词库拉取与缓存 —— 官方 data/items + data/stats + data/static。

离线优先策略：
  1. 命中本地缓存（data/cache/catalog/{realm}_{kind}.json）且未过期 -> 直接用
  2. 过期或缺失 -> 拉官方；失败则继续用过期缓存（stale-while-error）
  3. 缓存也没有 -> 回退内置种子词库，保证首次离线启动也能搜
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from ..core.config import AppConfig
from ..core.endpoints import RealmEndpoints, get_realm
from ..core.logging_setup import get_logger
from ..core.paths import catalog_cache_dir, seed_dir
from ..net.client import make_client, prepare_url

log = get_logger(__name__)

KINDS = ("items", "stats", "static")


@dataclass
class FetchReport:
    realm: str
    kind: str
    source: str
    """network / cache / stale-cache / seed / empty"""

    ok: bool
    age_seconds: float | None = None
    error: str = ""
    count: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "realm": self.realm,
            "kind": self.kind,
            "source": self.source,
            "ok": self.ok,
            "age_seconds": round(self.age_seconds, 1) if self.age_seconds is not None else None,
            "error": self.error,
            "count": self.count,
        }


def cache_file(realm: str, kind: str) -> Path:
    return catalog_cache_dir() / f"{realm}_{kind}.json"


def read_cache(realm: str, kind: str) -> tuple[dict[str, Any] | None, float | None]:
    path = cache_file(realm, kind)
    if not path.exists():
        return None, None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("缓存 %s 损坏(%s)，忽略", path.name, exc)
        return None, None
    fetched = float(payload.get("_fetched_at", 0) or 0)
    age = time.time() - fetched if fetched else None
    return payload, age


def write_cache(realm: str, kind: str, payload: dict[str, Any]) -> None:
    path = cache_file(realm, kind)
    body = dict(payload)
    body["_fetched_at"] = time.time()
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        log.warning("写入缓存 %s 失败：%s", path.name, exc)


def read_seed(kind: str) -> dict[str, Any] | None:
    path = seed_dir() / f"{kind}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("种子词库 %s 读取失败：%s", path.name, exc)
        return None


def _count_payload(kind: str, payload: dict[str, Any]) -> int:
    result = payload.get("result")
    if not isinstance(result, list):
        return 0
    total = 0
    for group in result:
        if isinstance(group, dict):
            entries = group.get("entries")
            if isinstance(entries, list):
                total += len(entries)
    return total or len(result)


async def fetch_kind(
    cfg: AppConfig,
    realm: RealmEndpoints,
    kind: str,
    *,
    force: bool = False,
) -> tuple[dict[str, Any] | None, FetchReport]:
    """拉取某一端的某一类数据，带完整的降级链。"""
    if kind not in KINDS:
        raise ValueError(f"未知数据类型：{kind}")

    ttl = max(0, cfg.catalog.auto_refresh_hours) * 3600
    cached, age = read_cache(realm.key, kind)

    if cached is not None and not force and ttl and age is not None and age < ttl:
        return cached, FetchReport(
            realm.key, kind, "cache", True, age, count=_count_payload(kind, cached)
        )

    url = {
        "items": realm.data_items,
        "stats": realm.data_stats,
        "static": realm.data_static,
    }[kind]

    bundle = make_client(cfg.network, realm, target_url=url, timeout=30.0)
    try:
        resp = await bundle.client.get(prepare_url(cfg.network, url))
        if resp.status_code == 200:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("result") is not None:
                write_cache(realm.key, kind, payload)
                count = _count_payload(kind, payload)
                log.info("已更新 %s/%s 词库（%s 条）", realm.key, kind, count)
                return payload, FetchReport(realm.key, kind, "network", True, 0.0, count=count)
            err = "响应结构不含 result 字段"
        else:
            err = f"HTTP {resp.status_code}"
    except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
        err = f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # 防御性：代理层可能抛各种异常
        err = f"{type(exc).__name__}: {exc}"
    finally:
        await bundle.aclose()

    if cached is not None:
        log.warning("拉取 %s/%s 失败（%s），沿用过期缓存", realm.key, kind, err)
        return cached, FetchReport(
            realm.key, kind, "stale-cache", True, age, err, _count_payload(kind, cached)
        )

    seed = read_seed(kind)
    if seed is not None:
        log.warning("拉取 %s/%s 失败（%s），回退内置种子词库", realm.key, kind, err)
        return seed, FetchReport(realm.key, kind, "seed", True, None, err, _count_payload(kind, seed))

    log.error("拉取 %s/%s 失败且无任何兜底：%s", realm.key, kind, err)
    return None, FetchReport(realm.key, kind, "empty", False, None, err, 0)


async def fetch_realm(
    cfg: AppConfig, realm_key: str, *, force: bool = False
) -> tuple[dict[str, dict[str, Any] | None], list[FetchReport]]:
    """拉取单端全部三类数据。"""
    realm = get_realm(realm_key)
    results = await asyncio.gather(
        *(fetch_kind(cfg, realm, kind, force=force) for kind in KINDS)
    )
    data = {kind: payload for kind, (payload, _) in zip(KINDS, results, strict=True)}
    reports = [report for _, report in results]
    return data, reports


async def fetch_all(
    cfg: AppConfig, realm_keys: list[str] | None = None, *, force: bool = False
) -> tuple[dict[str, dict[str, dict[str, Any] | None]], list[FetchReport]]:
    """拉取三端（国际服 / 台服 / 国服）全部数据，单端失败不影响其他端。"""
    keys = realm_keys or ["global", "tw", "cn"]
    bundles = await asyncio.gather(
        *(fetch_realm(cfg, key, force=force) for key in keys), return_exceptions=True
    )
    data: dict[str, dict[str, dict[str, Any] | None]] = {}
    reports: list[FetchReport] = []
    for key, item in zip(keys, bundles, strict=True):
        if isinstance(item, BaseException):
            log.warning("拉取 %s 端词库整体失败：%s", key, item)
            data[key] = {kind: None for kind in KINDS}
            reports.extend(
                FetchReport(key, kind, "empty", False, None, str(item), 0) for kind in KINDS
            )
            continue
        realm_data, realm_reports = item
        data[key] = realm_data
        reports.extend(realm_reports)
    return data, reports
