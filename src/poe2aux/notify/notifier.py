"""通知汇总：提示音 + Windows 系统通知 + Discord Webhook。"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from typing import Any

import httpx

from ..core.config import AppConfig
from ..core.logging_setup import get_logger
from ..net.client import make_client, prepare_url
from .sound import SoundPlayer, wav_info

log = get_logger(__name__)

IS_WINDOWS = sys.platform.startswith("win")


@dataclass
class NotifyResult:
    sound: dict[str, Any]
    toast: dict[str, Any]
    discord: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {"sound": self.sound, "toast": self.toast, "discord": self.discord}


class Notifier:
    """统一通知出口。"""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.player = SoundPlayer(throttle_seconds=cfg.notify.throttle_seconds)

    def update_config(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.player.configure(cfg.notify.throttle_seconds)

    # ------------------------------------------------------------------ 主入口
    async def notify_hit(
        self,
        card: dict[str, Any],
        *,
        sound: bool = True,
        discord: bool = False,
    ) -> NotifyResult:
        """一条命中的完整通知。"""
        ncfg = self.cfg.notify
        sound_result: dict[str, Any] = {"played": False, "reason": "已关闭"}
        toast_result: dict[str, Any] = {"shown": False, "reason": "已关闭"}
        discord_result: dict[str, Any] = {"sent": False, "reason": "已关闭"}

        if sound and ncfg.sound_enabled:
            sound_result = self.player.play(style=ncfg.sound_style, volume=ncfg.volume)

        title, body = _format_card(card)

        if ncfg.windows_toast:
            toast_result = self._toast(title, body)

        if discord and ncfg.discord_webhook.strip():
            discord_result = await self._discord(card, title, body)

        return NotifyResult(sound_result, toast_result, discord_result)

    def play_sound(self, *, force: bool = False) -> dict[str, Any]:
        ncfg = self.cfg.notify
        return self.player.play(style=ncfg.sound_style, volume=ncfg.volume, force=force)

    def preview_sound(self, style: str | None = None, volume: int | None = None) -> dict[str, Any]:
        ncfg = self.cfg.notify
        return self.player.preview(style or ncfg.sound_style, volume if volume is not None else ncfg.volume)

    def sound_info(self) -> dict[str, Any]:
        ncfg = self.cfg.notify
        return wav_info(ncfg.sound_style, ncfg.volume)

    # ------------------------------------------------------------------ Windows 通知
    def _toast(self, title: str, body: str) -> dict[str, Any]:
        if not IS_WINDOWS:
            return {"shown": False, "reason": "非 Windows 平台"}
        try:
            # 优先用 Shell_NotifyIcon 气泡（无额外依赖，且不抢焦点）
            from ..overlay.tray_toast import show_balloon  # type: ignore

            ok = show_balloon(title, body)
            return {"shown": bool(ok), "backend": "shell_notifyicon"}
        except Exception as exc:
            log.debug("系统通知失败：%s", exc)
            return {"shown": False, "reason": str(exc)}

    # ------------------------------------------------------------------ Discord
    async def _discord(self, card: dict[str, Any], title: str, body: str) -> dict[str, Any]:
        url = self.cfg.notify.discord_webhook.strip()
        if not url:
            return {"sent": False, "reason": "未配置 Webhook"}

        price = (card.get("price") or {}).get("display") or "未标价"
        fields = [
            {"name": "价格", "value": price, "inline": True},
            {"name": "卖家", "value": card.get("seller") or "—", "inline": True},
        ]
        if card.get("rule_name"):
            fields.append({"name": "规则", "value": card["rule_name"], "inline": True})
        mods = card.get("mods") or []
        if mods:
            fields.append({"name": "词缀", "value": "\n".join(str(m) for m in mods[:6])[:1000]})

        payload = {
            "username": "PoE2 辅助台",
            "embeds": [
                {
                    "title": title[:250],
                    "description": body[:1800],
                    "color": 0x2E6BE6,
                    "fields": fields,
                    "url": card.get("web_url") or None,
                    "footer": {"text": "最低价优先 · 命中提醒"},
                }
            ],
        }

        bundle = make_client(self.cfg.network, None, target_url=url, timeout=12.0)
        try:
            resp = await bundle.client.post(
                prepare_url(self.cfg.network, url),
                json=payload,
                headers={"Content-Type": "application/json"},
            )
            if resp.status_code in {200, 204}:
                return {"sent": True}
            return {"sent": False, "reason": f"HTTP {resp.status_code}"}
        except httpx.HTTPError as exc:
            return {"sent": False, "reason": f"{type(exc).__name__}: {exc}"}
        finally:
            await bundle.aclose()

    async def test_discord(self) -> dict[str, Any]:
        card = {
            "title": "测试消息",
            "price": {"display": "1 神圣石"},
            "seller": "TestSeller",
            "rule_name": "连通性测试",
            "mods": ["+95 最大生命", "+28% 火焰抗性"],
            "web_url": "",
        }
        return await self._discord(card, "PoE2 辅助台 · Discord 测试", "如果你看到这条消息，Webhook 配置正确。")


def _format_card(card: dict[str, Any]) -> tuple[str, str]:
    title = card.get("title") or card.get("item_name") or "新命中"
    price = (card.get("price") or {}).get("display") or "未标价"
    seller = card.get("seller") or "—"
    rule = card.get("rule_name") or ""
    head = f"{price} · {title}"
    lines = [f"卖家：{seller}"]
    if rule:
        lines.append(f"规则：{rule}")
    mods = card.get("mods") or []
    if mods:
        lines.extend(str(m) for m in mods[:4])
    return head, "\n".join(lines)
