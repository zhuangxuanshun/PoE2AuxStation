"""全局配置模型 —— 六大核心模块的所有可调项集中在此，落盘为 data/config.json。"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .logging_setup import get_logger
from .paths import config_path

log = get_logger(__name__)

Realm = Literal["global", "tw", "cn"]
Lang = Literal["en", "zh_tw", "zh_cn"]
ProxyMode = Literal["smart", "system", "manual", "ipv4"]


# --------------------------------------------------------------------------- 网络
class NetworkConfig(BaseModel):
    """免 TUN 网络适配四档热切换。"""

    mode: ProxyMode = "smart"
    """smart=智能兼容 / system=跟随 Windows 系统代理 / manual=独立指定端口 / ipv4=强制 IPv4 直连"""

    manual_url: str = ""
    """manual 模式下的代理地址，如 http://127.0.0.1:7897 或 socks5://127.0.0.1:10808"""

    # 智能兼容模式会按顺序探测这些本地加速器/代理端口（UU、网易、Clash、V2Ray 等常见口）
    probe_ports: list[int] = Field(
        default_factory=lambda: [7897, 7890, 10809, 10808, 1080, 2080, 8889, 7891]
    )
    probe_timeout: float = 0.35
    """单端口 TCP 探测超时（秒），探测只在本机回环，开销极小。"""

    force_ipv4: bool = True
    """强制 IPv4：规避部分网络下 ::1 / AAAA 解析造成的秒级卡顿。"""

    normalize_localhost: bool = True
    """把 localhost 规范为 127.0.0.1，消除 ::1 回环卡顿。"""

    connect_timeout: float = 8.0
    read_timeout: float = 25.0
    verify_tls: bool = True
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 PoE2AuxStation/1.0"
    )

    @field_validator("manual_url")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


# --------------------------------------------------------------------------- 词库
class CatalogConfig(BaseModel):
    """三语词库与模糊对齐层。"""

    primary_lang: Lang = "zh_cn"
    """界面搜索默认输入语言。"""

    search_langs: list[Lang] = Field(default_factory=lambda: ["en", "zh_tw", "zh_cn"])
    fuzzy_threshold: int = 62
    """rapidfuzz 分数下限（0-100），低于该分不进候选。"""

    max_results: int = 25
    enforce_subtype_guard: bool = True
    """武器/防具子类型护栏：防止繁简混搜把「十字弓」错配到「细杖」。"""

    auto_refresh_hours: int = 24
    """词库缓存自动刷新间隔（小时），0 = 不自动刷新。"""

    enable_opencc: bool = True
    enable_slang_alias: bool = True
    """启用玩家黑话别名（mb/魔血、移速、精魂、es ...）。"""


# --------------------------------------------------------------------------- 限流
class RateLimitConfig(BaseModel):
    """防 429 限流 + 与浏览器共存礼让。"""

    reserve_ratio: float = 0.30
    """为玩家手刷网页预留的配额比例（0~0.9）。"""

    yield_on_browser: bool = True
    """检测到配额被外部（浏览器）并发占用时自动礼让降速。"""

    safety_margin: float = 0.90
    """滑动窗口内只用到官方配额的该比例，留出抖动余量。"""

    min_interval: float = 0.35
    """任意两次请求之间的最小间隔（秒）。"""

    max_retries: int = 4
    retry_base_delay: float = 1.6
    """429/5xx 指数退避基数（秒）。"""

    @field_validator("reserve_ratio")
    @classmethod
    def _clamp_reserve(cls, v: float) -> float:
        return max(0.0, min(0.9, v))

    @field_validator("safety_margin")
    @classmethod
    def _clamp_margin(cls, v: float) -> float:
        return max(0.3, min(1.0, v))


# --------------------------------------------------------------------------- 市集
class TradeConfig(BaseModel):
    """官方市集实时物价监控。"""

    realm: Realm = "global"
    """global=国际服 / tw=台服 / cn=国服"""

    league: str = "Forbidden Rites"
    """当前赛季。官方每个赛季会换名，写错会导致所有市集请求 400/404。
    界面「设置」里有「检测赛季」按钮，可从官方实时拉取列表。"""

    poesessid: str = ""
    """浏览器 F12 里 pathofexile.com 的 POESESSID，仅本地明文存放于 data/config.json。"""

    prefer_live: bool = True
    """优先 Live Search WebSocket 毫秒级推送。"""

    poll_interval: float = 22.0
    """快照轮询兜底间隔（秒）。"""

    poll_fallback_on_error: bool = True
    """Live 遇官方 502/503/504 拥堵自动降级为快照轮询，恢复后无缝重连。"""

    live_reconnect_base: float = 3.0
    live_reconnect_max: float = 120.0
    fetch_batch: int = 10
    """Fetch 接口单次最多取 10 条（官方上限）。"""

    max_fetch_per_round: int = 30
    """单轮最多拉取条目数，避免一次打爆配额。"""

    dedupe_ttl_hours: float = 12.0
    """同一条挂单在该时长内不重复提醒。"""

    unseen_renotify_minutes: float = 10.0
    """超时未点「已阅」则再次提醒（0 = 关闭）。"""


# --------------------------------------------------------------------------- 金币
class GoldConfig(BaseModel):
    """藏身处 NPC 金币倒货计算器。"""

    budget_gold: int = 100_000
    """可投入金币预算。"""

    npc_fee_pct: float = 20.0
    """NPC 兑换手续费/点差（百分比），按自己观察到的实际盘口调。"""

    max_hops: int = 3
    """2 = 仅两步直倒；3 = 含三步闭环套利。"""

    min_roi_pct: float = 3.0
    """低于该 ROI 的路线不展示。"""

    top_n: int = 25
    scout_refresh_minutes: float = 15.0
    """poe2scout 盘口行情缓存刷新间隔（分钟）。"""

    sort_by: Literal["gold_efficiency", "roi", "profit"] = "gold_efficiency"
    """默认按每万金币收益排序。"""

    min_liquidity: int = 8
    """盘口挂单数低于该值视为流动性不足，降权或剔除。"""


# --------------------------------------------------------------------------- 热键
class HotkeyConfig(BaseModel):
    """游戏内悬停热键秒查编年史（纯合规零注入）。"""

    enabled: bool = True
    item_page: str = "Alt+W"
    """查物品页热键。"""

    modifiers_page: str = "Alt+E"
    """直达做装词缀池 #ModifiersCalc 热键。"""

    monitor_fill: str = "Alt+Q"
    """把剪贴板物品回填为市集监控规则。"""

    only_when_poe_foreground: bool = True
    """仅在 PoE2 游戏窗口前台时生效，避免干扰日常使用。"""

    restore_clipboard: bool = True
    """读取后自动还原原剪贴板内容。"""

    clipboard_wait_ms: int = 220
    """SendInput 模拟 Ctrl+C 后等待游戏写入剪贴板的时间（毫秒）。"""

    open_browser: bool = True
    """命中后一键直开浏览器。"""

    show_in_overlay: bool = True


# --------------------------------------------------------------------------- 浮窗
class OverlayConfig(BaseModel):
    """游戏顶层零焦点悬浮条。"""

    enabled: bool = True
    x: int = 40
    y: int = 40
    width: int = 430
    height: int = 132
    opacity: int = 92
    """0~100 不透明度。"""

    high_contrast: bool = False
    """高对比模式（暗底亮字，强光/HDR 下更清晰）。"""

    click_through_idle: bool = False
    """空闲时鼠标穿透（有卡片时自动恢复可点，保证「已阅」可按）。"""

    auto_hide_seconds: float = 0.0
    """无操作自动隐藏秒数（0 = 常驻）。"""

    always_on_top: bool = True
    font_size: int = 13


class NotifyConfig(BaseModel):
    """穿透提示音与外部通知。"""

    sound_enabled: bool = True
    volume: int = 70
    """0~100 音量。"""

    sound_style: Literal["gold_bell", "triad", "soft"] = "gold_bell"
    """三音阶金铃 / 纯三和弦 / 轻柔。"""

    windows_toast: bool = False
    discord_webhook: str = ""
    throttle_seconds: float = 2.0
    """提示音最小间隔，防止刷屏炸耳。"""


# --------------------------------------------------------------------------- 外壳
class DesktopConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8731
    window_width: int = 1280
    window_height: int = 820
    minimize_to_tray: bool = True
    trim_memory_on_minimize: bool = True
    """最小化进托盘后调用 SetProcessWorkingSetSize(-1, -1) 回收内存。"""

    single_instance: bool = True
    open_devtools: bool = False
    theme: Literal["blue_white_gold"] = "blue_white_gold"


class AppConfig(BaseModel):
    """根配置。"""

    version: int = 1
    log_level: str = "INFO"
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    catalog: CatalogConfig = Field(default_factory=CatalogConfig)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    trade: TradeConfig = Field(default_factory=TradeConfig)
    gold: GoldConfig = Field(default_factory=GoldConfig)
    hotkey: HotkeyConfig = Field(default_factory=HotkeyConfig)
    overlay: OverlayConfig = Field(default_factory=OverlayConfig)
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    desktop: DesktopConfig = Field(default_factory=DesktopConfig)

    # ------------------------------------------------------------------ 持久化
    def save(self, path: Path | None = None) -> Path:
        target = path or config_path()
        payload = self.model_dump(mode="json")
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
        return target

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        target = path or config_path()
        if not target.exists():
            cfg = cls()
            cfg.save(target)
            log.info("已生成默认配置：%s", target)
            return cfg
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("配置读取失败(%s)，回退默认配置", exc)
            return cls()
        try:
            return cls.model_validate(raw)
        except Exception as exc:  # pydantic ValidationError 等
            log.warning("配置字段不合法(%s)，按容错方式合并默认值", exc)
            return cls._lenient(raw)

    @classmethod
    def _lenient(cls, raw: dict[str, Any]) -> "AppConfig":
        """逐段校验，坏掉的小节回退默认值，不让单个字段毁掉整份配置。"""
        cfg = cls()
        for name, field in cls.model_fields.items():
            if name not in raw:
                continue
            annotation = field.annotation
            if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                try:
                    setattr(cfg, name, annotation.model_validate(raw[name]))
                except Exception:
                    log.warning("配置小节 %s 不合法，已使用默认值", name)
            else:
                try:
                    setattr(cfg, name, raw[name])
                except Exception:
                    pass
        return cfg

    def apply_patch(self, patch: dict[str, Any]) -> "AppConfig":
        """深度合并补丁（前端只提交变更的字段）。"""
        merged = _deep_merge(self.model_dump(mode="json"), patch)
        return type(self).model_validate(merged)


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


# --------------------------------------------------------------------------- 单例
class ConfigStore:
    """线程安全的配置单例 + 变更订阅。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._config = AppConfig.load(path)
        self._listeners: list[Any] = []

    @property
    def config(self) -> AppConfig:
        with self._lock:
            return self._config

    def update(self, patch: dict[str, Any]) -> AppConfig:
        with self._lock:
            new_cfg = self._config.apply_patch(patch)
            new_cfg.save(self._path)
            old, self._config = self._config, new_cfg
        for cb in list(self._listeners):
            try:
                cb(old, new_cfg)
            except Exception:
                log.exception("配置变更回调失败")
        return new_cfg

    def replace(self, cfg: AppConfig) -> AppConfig:
        with self._lock:
            cfg.save(self._path)
            old, self._config = self._config, cfg
        for cb in list(self._listeners):
            try:
                cb(old, cfg)
            except Exception:
                log.exception("配置变更回调失败")
        return cfg

    def subscribe(self, callback: Any) -> None:
        self._listeners.append(callback)


_store: ConfigStore | None = None
_store_lock = threading.Lock()


def get_store() -> ConfigStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = ConfigStore()
        return _store


def get_config() -> AppConfig:
    return get_store().config
