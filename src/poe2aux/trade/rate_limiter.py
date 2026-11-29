"""防 429 限流器：解析官方 ``X-Rate-Limit-*`` 响应头，按滑动窗口自管配额。

官方头格式（可能出现多组策略，用 `,` 分隔）::

    X-Rate-Limit-Policy: trade-search-request-limit
    X-Rate-Limit-Rules: Ip,Account
    X-Rate-Limit-Ip: 8:10:60,15:60:120
    X-Rate-Limit-Ip-State: 1:10:0,3:60:0
    X-Rate-Limit-Account: 3:5:60
    X-Rate-Limit-Account-State: 1:5:0
    Retry-After: 42

每条规则是 ``<max_hits>:<window_seconds>:<penalty_seconds>``，
State 是对应的 ``<current_hits>:<window_seconds>:<active_penalty>``。

与浏览器共存的要点：**配额是按 IP/账号算的，玩家手刷网页和本程序共用同一份**。
因此这里做两件事：
  1. ``reserve_ratio`` 预留一部分配额给浏览器，本程序永不用满；
  2. 对比「官方回报的已用量」与「本程序自己记的用量」，差值即为外部（浏览器）
     占用；检测到外部占用就自动礼让降速。
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from ..core.config import RateLimitConfig
from ..core.logging_setup import get_logger

log = get_logger(__name__)


class RateLimitTimeout(RuntimeError):
    """等待配额超过允许上限 —— 调用方应跳过本轮而不是无限等待。"""


@dataclass
class Rule:
    """单条限流规则 + 官方回报状态。"""

    max_hits: int
    window: int
    penalty: int
    current_hits: int = 0
    active_penalty: int = 0
    observed_at: float = field(default_factory=time.time)
    """该状态是哪一刻的快照 —— 官方回报的 current_hits 会随时间过期。"""

    @property
    def key(self) -> str:
        return f"{self.max_hits}:{self.window}"

    def decayed_hits(self, now: float | None = None) -> float:
        """把官方快照按时间线性衰减。

        官方 ``current_hits`` 只代表响应那一刻的窗口占用。等待 window 秒后，
        这些请求必然已滑出窗口；若不衰减，限流器会被一个陈旧读数永久锁死。
        """
        now = now if now is not None else time.time()
        age = max(0.0, now - self.observed_at)
        if self.window <= 0 or age >= self.window:
            return 0.0
        return self.current_hits * (1.0 - age / self.window)

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_hits": self.max_hits,
            "window": self.window,
            "penalty": self.penalty,
            "current_hits": self.current_hits,
            "decayed_hits": round(self.decayed_hits(), 2),
            "active_penalty": self.active_penalty,
        }


@dataclass
class PolicyState:
    """某一维度（Ip / Account / Client）的规则组。"""

    name: str
    rules: list[Rule] = field(default_factory=list)
    updated_at: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "rules": [r.as_dict() for r in self.rules],
            "updated_at": self.updated_at,
        }


def parse_rule_spec(spec: str) -> list[tuple[int, int, int]]:
    """解析 ``8:10:60,15:60:120`` 形式。"""
    out: list[tuple[int, int, int]] = []
    for chunk in (spec or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split(":")
        if len(parts) < 2:
            continue
        try:
            hits = int(parts[0])
            window = int(parts[1])
            penalty = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            continue
        if window <= 0:
            continue
        out.append((hits, window, penalty))
    return out


class RateLimiter:
    """单个端点族（search / fetch / exchange）的限流闸门。"""

    def __init__(self, name: str, cfg: RateLimitConfig) -> None:
        self.name = name
        self.cfg = cfg
        self._policies: dict[str, PolicyState] = {}
        self._own_hits: deque[float] = deque()
        """本程序自己发出的请求时间戳，用于推算外部占用。"""

        self._lock = asyncio.Lock()
        self._last_request = 0.0
        self._penalty_until = 0.0
        self._external_pressure = 0.0
        """0~1，外部（浏览器）占用强度。"""

        self._last_headers: dict[str, str] = {}
        self._stats = {"requests": 0, "waits": 0, "429": 0, "yields": 0, "total_wait": 0.0}

    # ------------------------------------------------------------------ 解析
    def update_from_headers(self, headers: Mapping[str, str]) -> None:
        """从官方响应头刷新配额状态。"""
        norm = {k.lower(): v for k, v in headers.items()}
        rules_header = norm.get("x-rate-limit-rules", "")
        dimensions = [d.strip() for d in rules_header.split(",") if d.strip()]
        if not dimensions:
            dimensions = [
                k[len("x-rate-limit-") :]
                for k in norm
                if k.startswith("x-rate-limit-")
                and not k.endswith("-state")
                and k[len("x-rate-limit-") :] not in {"policy", "rules"}
            ]

        captured: dict[str, str] = {}
        for dim in dimensions:
            limit_spec = norm.get(f"x-rate-limit-{dim.lower()}")
            state_spec = norm.get(f"x-rate-limit-{dim.lower()}-state")
            if not limit_spec:
                continue
            captured[dim] = limit_spec
            limits = parse_rule_spec(limit_spec)
            states = parse_rule_spec(state_spec or "")
            state_map = {f"{w}": (h, p) for h, w, p in states}

            rules: list[Rule] = []
            for hits, window, penalty in limits:
                cur, active = state_map.get(str(window), (0, 0))
                rules.append(
                    Rule(
                        max_hits=hits,
                        window=window,
                        penalty=penalty,
                        current_hits=cur,
                        active_penalty=active,
                    )
                )
            if rules:
                self._policies[dim] = PolicyState(dim, rules, time.time())

        if captured:
            self._last_headers = {
                "policy": norm.get("x-rate-limit-policy", ""),
                "rules": rules_header,
                **captured,
            }

        # 官方已下发惩罚 -> 直接锁死到期
        worst_penalty = 0
        for policy in self._policies.values():
            for rule in policy.rules:
                worst_penalty = max(worst_penalty, rule.active_penalty)
        if worst_penalty > 0:
            self._penalty_until = max(self._penalty_until, time.time() + worst_penalty)
            log.warning("[%s] 官方下发限流惩罚 %ss", self.name, worst_penalty)

        self._recompute_external_pressure()

    def _recompute_external_pressure(self) -> None:
        """官方记的用量 - 本程序记的用量 = 浏览器等外部占用。"""
        if not self.cfg.yield_on_browser:
            self._external_pressure = 0.0
            return
        pressures: list[float] = []
        now = time.time()
        for policy in self._policies.values():
            for rule in policy.rules:
                if rule.max_hits <= 0:
                    continue
                own = sum(1 for ts in self._own_hits if now - ts <= rule.window)
                external = max(0.0, rule.decayed_hits(now) - own)
                pressures.append(min(1.0, external / rule.max_hits))
        new_pressure = max(pressures) if pressures else 0.0
        if new_pressure > 0.15 and new_pressure > self._external_pressure:
            log.info(
                "[%s] 检测到外部（浏览器）占用约 %.0f%% 配额，自动礼让降速",
                self.name,
                new_pressure * 100,
            )
            self._stats["yields"] += 1
        self._external_pressure = new_pressure

    # ------------------------------------------------------------------ 配额计算
    def _effective_budget(self, rule: Rule) -> float:
        """本程序在该规则下可用的有效上限。

        下限锁在 1：极小的官方配额（如 3:5）乘上预留比例后可能不足 1，
        那样会让限流器永远拿不到许可。宁可慢，不要死。
        """
        budget = rule.max_hits * self.cfg.safety_margin
        budget *= 1.0 - self.cfg.reserve_ratio  # 给浏览器留口子
        budget *= 1.0 - self._external_pressure * 0.6  # 外部占用时进一步礼让
        return max(1.0, budget)

    def _wait_needed(self) -> float:
        """算出还需等待多久才能安全发出下一个请求。"""
        now = time.time()
        waits: list[float] = []

        if self._penalty_until > now:
            waits.append(self._penalty_until - now)

        gap = self.cfg.min_interval - (now - self._last_request)
        if gap > 0:
            waits.append(gap)

        for policy in self._policies.values():
            for rule in policy.rules:
                budget = self._effective_budget(rule)
                own = [ts for ts in self._own_hits if now - ts <= rule.window]
                # 官方回报要按时间衰减，否则陈旧读数会把闸门永久关死
                used = max(float(len(own)), rule.decayed_hits(now))
                if used + 1.0 <= budget:
                    continue
                if own:
                    oldest = min(own)
                    waits.append(max(0.0, rule.window - (now - oldest)) + 0.05)
                else:
                    # 配额被外部占满：等到官方快照衰减到有空位为止
                    need = used + 1.0 - budget
                    ratio = min(1.0, need / max(rule.current_hits, 1))
                    elapsed = now - rule.observed_at
                    waits.append(max(0.2, rule.window * ratio - elapsed))

        return max(waits) if waits else 0.0

    # ------------------------------------------------------------------ 闸门
    async def acquire(self, *, max_wait: float = 180.0) -> float:
        """获取一次请求许可，必要时等待。返回实际等待秒数。

        ``max_wait`` 是硬上限：超过就放弃等待并抛 ``RateLimitTimeout``，
        避免调用方（监控循环 / HTTP 请求）被无限期挂住。
        """
        total_wait = 0.0
        while True:
            async with self._lock:
                wait = self._wait_needed()
                if wait <= 0:
                    now = time.time()
                    self._last_request = now
                    self._own_hits.append(now)
                    self._trim(now)
                    self._stats["requests"] += 1
                    return total_wait
            if total_wait + min(wait, 30.0) > max_wait:
                raise RateLimitTimeout(
                    f"[{self.name}] 限流等待超过 {max_wait:.0f}s（还需 {wait:.1f}s），本轮放弃"
                )
            capped = min(wait, 30.0)
            if total_wait == 0:
                self._stats["waits"] += 1
            log.debug("[%s] 限流等待 %.2fs", self.name, capped)
            await asyncio.sleep(capped)
            total_wait += capped
            self._stats["total_wait"] += capped

    def _trim(self, now: float) -> None:
        horizon = 0
        for policy in self._policies.values():
            for rule in policy.rules:
                horizon = max(horizon, rule.window)
        horizon = horizon or 300
        while self._own_hits and now - self._own_hits[0] > horizon:
            self._own_hits.popleft()

    def note_429(self, retry_after: float | None = None) -> float:
        """收到 429 时登记惩罚，返回建议等待秒数。"""
        self._stats["429"] += 1
        delay = retry_after if retry_after and retry_after > 0 else self.cfg.retry_base_delay * 4
        self._penalty_until = max(self._penalty_until, time.time() + delay)
        log.warning("[%s] 命中 429，冷却 %.1fs", self.name, delay)
        return delay

    def backoff_delay(self, attempt: int) -> float:
        """指数退避（含抖动）。"""
        base = self.cfg.retry_base_delay * (2 ** max(0, attempt - 1))
        jitter = 0.25 * base * ((time.time() * 1000) % 100) / 100.0
        return min(90.0, base + jitter)

    @property
    def penalised(self) -> bool:
        return self._penalty_until > time.time()

    def snapshot(self) -> dict[str, Any]:
        """给前端限流面板用的状态快照。"""
        now = time.time()
        usage: list[dict[str, Any]] = []
        for policy in self._policies.values():
            for rule in policy.rules:
                own = sum(1 for ts in self._own_hits if now - ts <= rule.window)
                budget = self._effective_budget(rule)
                decayed = rule.decayed_hits(now)
                usage.append(
                    {
                        "dimension": policy.name,
                        "window": rule.window,
                        "max_hits": rule.max_hits,
                        "official_hits": rule.current_hits,
                        "decayed_hits": round(decayed, 2),
                        "own_hits": own,
                        "external_hits": round(max(0.0, decayed - own), 2),
                        "our_budget": round(budget, 1),
                        "utilisation": round(min(1.0, decayed / rule.max_hits), 3)
                        if rule.max_hits
                        else 0.0,
                    }
                )
        return {
            "name": self.name,
            "policy": self._last_headers.get("policy", ""),
            "usage": usage,
            "external_pressure": round(self._external_pressure, 3),
            "penalised": self.penalised,
            "penalty_remaining": round(max(0.0, self._penalty_until - now), 1),
            "reserve_ratio": self.cfg.reserve_ratio,
            "stats": dict(self._stats),
        }


class RateLimiterRegistry:
    """按端点族管理多个限流器（search / fetch / exchange 各有独立配额）。"""

    def __init__(self, cfg: RateLimitConfig) -> None:
        self.cfg = cfg
        self._limiters: dict[str, RateLimiter] = {}
        self._lock = asyncio.Lock()

    def get(self, name: str) -> RateLimiter:
        limiter = self._limiters.get(name)
        if limiter is None:
            limiter = RateLimiter(name, self.cfg)
            self._limiters[name] = limiter
        return limiter

    def update_config(self, cfg: RateLimitConfig) -> None:
        self.cfg = cfg
        for limiter in self._limiters.values():
            limiter.cfg = cfg

    def snapshot(self) -> list[dict[str, Any]]:
        return [limiter.snapshot() for limiter in self._limiters.values()]

    @property
    def any_penalised(self) -> bool:
        return any(limiter.penalised for limiter in self._limiters.values())


def retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    raw = None
    for key in headers:
        if key.lower() == "retry-after":
            raw = headers[key]
            break
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None
