"""FastAPI 应用：REST + SSE，服务六大核心模块。"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ..catalog.index import ensure_index
from ..catalog.sources import fetch_all
from ..core.config import AppConfig
from ..core.endpoints import load_realms, write_override_template
from ..core.logging_setup import get_logger
from ..core.paths import data_dir, log_dir, static_dir
from ..gold.flipper import DEFAULT_NPC_GOLD_PRICES
from ..hotkey.service import ACTION_FILL, ACTION_ITEM, ACTION_MODS
from ..net.client import run_diagnostics
from ..net.proxy import resolve_proxy
from ..trade.query import STATUS_FILTERS, query_from_dict
from ..trade.rules import MonitorRule
from .context import AppContext, get_context

log = get_logger(__name__)


def create_app(context: AppContext | None = None) -> FastAPI:
    ctx = context or get_context()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await ctx.startup()
        try:
            yield
        finally:
            await ctx.shutdown()

    app = FastAPI(
        title="PoE2 国际服全能辅助台",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.ctx = ctx

    # ==================================================================== 基础
    @app.get("/api/status")
    async def api_status() -> dict[str, Any]:
        return ctx.status()

    @app.get("/api/config")
    async def api_get_config() -> dict[str, Any]:
        payload = ctx.cfg.model_dump(mode="json")
        # 不把完整票据回传前端，只给掩码
        sess = payload.get("trade", {}).get("poesessid") or ""
        if sess:
            payload["trade"]["poesessid"] = f"{sess[:4]}…{sess[-4:]}" if len(sess) > 10 else "已设置"
            payload["trade"]["poesessid_set"] = True
        else:
            payload["trade"]["poesessid_set"] = False
        return payload

    @app.patch("/api/config")
    async def api_patch_config(patch: dict[str, Any]) -> dict[str, Any]:
        # 掩码值不应覆盖真实票据
        trade_patch = patch.get("trade") or {}
        if "poesessid" in trade_patch:
            value = str(trade_patch["poesessid"] or "")
            if "…" in value or value == "已设置":
                trade_patch.pop("poesessid")
        try:
            cfg = ctx.store.update(patch)
        except Exception as exc:
            raise HTTPException(400, f"配置不合法：{exc}") from exc
        return {"ok": True, "version": cfg.version}

    @app.get("/api/meta")
    async def api_meta() -> dict[str, Any]:
        realms = load_realms()
        return {
            "realms": [
                {"key": k, "label": r.label, "lang": r.lang, "site": r.site, "notes": r.notes}
                for k, r in realms.items()
            ],
            "status_filters": {k: v[1] for k, v in STATUS_FILTERS.items()},
            "npc_gold_prices": DEFAULT_NPC_GOLD_PRICES,
            "sound_styles": ctx.notifier.sound_info()["styles"],
            "data_dir": str(data_dir()),
            "log_dir": str(log_dir()),
            "hotkey_actions": [ACTION_ITEM, ACTION_MODS, ACTION_FILL],
        }

    # ==================================================================== SSE
    @app.get("/api/events")
    async def api_events(request: Request) -> StreamingResponse:
        queue = ctx.bus.subscribe()

        async def generator():
            try:
                # 首帧立刻推送当前状态，前端无需额外请求
                yield _sse({"type": "hello", "status": ctx.status()})
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15.0)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"  # 心跳，防代理断流
                        continue
                    yield _sse(event)
            finally:
                ctx.bus.unsubscribe(queue)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    # ==================================================================== 词库
    @app.get("/api/catalog/status")
    async def api_catalog_status() -> dict[str, Any]:
        return ctx.index.stats_info.as_dict()

    @app.post("/api/catalog/refresh")
    async def api_catalog_refresh(force: bool = Query(True)) -> dict[str, Any]:
        payloads, reports = await fetch_all(ctx.cfg, force=force)
        stats = ctx.index.build(payloads, reports=reports)
        ctx.bus.publish({"type": "catalog_ready", "stats": stats.as_dict()})
        return {"ok": True, "stats": stats.as_dict(), "reports": [r.as_dict() for r in reports]}

    @app.get("/api/catalog/items")
    async def api_search_items(
        q: str = Query(..., min_length=1),
        limit: int = Query(20, ge=1, le=100),
        subtype: str = Query(""),
        unique: bool | None = Query(None),
    ) -> dict[str, Any]:
        await _ensure_catalog(ctx)
        lang = ctx.cfg.catalog.primary_lang
        hits = ctx.index.search_items(
            q, limit=limit, lang=lang, subtype_hint=subtype or None, unique_only=unique
        )
        return {"query": q, "count": len(hits), "results": [h.as_dict(lang) for h in hits]}

    @app.get("/api/catalog/stats")
    async def api_search_stats(
        q: str = Query(..., min_length=1),
        limit: int = Query(20, ge=1, le=100),
        kinds: str = Query(""),
    ) -> dict[str, Any]:
        await _ensure_catalog(ctx)
        lang = ctx.cfg.catalog.primary_lang
        kind_list = [k.strip() for k in kinds.split(",") if k.strip()] or None
        hits = ctx.index.search_stats(q, limit=limit, kinds=kind_list)
        return {"query": q, "count": len(hits), "results": [h.as_dict(lang) for h in hits]}

    # ==================================================================== 市集
    @app.get("/api/trade/rules")
    async def api_list_rules() -> dict[str, Any]:
        return {"rules": [r.as_dict() for r in ctx.monitor.rules.list()]}

    @app.post("/api/trade/rules")
    async def api_create_rule(payload: dict[str, Any]) -> dict[str, Any]:
        rule = MonitorRule.from_dict(payload)
        try:
            rule.query()  # 提前校验，别等到运行时才炸
        except Exception as exc:
            raise HTTPException(400, f"查询条件不合法：{exc}") from exc
        ctx.monitor.rules.upsert(rule)
        if rule.enabled:
            await ctx.monitor.start_rule(rule.rule_id)
        return {"ok": True, "rule": rule.as_dict()}

    @app.put("/api/trade/rules/{rule_id}")
    async def api_update_rule(rule_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        existing = ctx.monitor.rules.get(rule_id)
        if existing is None:
            raise HTTPException(404, "规则不存在")
        merged = {**existing.as_dict(), **payload, "rule_id": rule_id}
        rule = MonitorRule.from_dict(merged)
        ctx.monitor.rules.upsert(rule)
        if rule.enabled:
            await ctx.monitor.restart_rule(rule_id)
        else:
            await ctx.monitor.stop_rule(rule_id)
        return {"ok": True, "rule": rule.as_dict()}

    @app.delete("/api/trade/rules/{rule_id}")
    async def api_delete_rule(rule_id: str) -> dict[str, Any]:
        await ctx.monitor.stop_rule(rule_id)
        ok = ctx.monitor.rules.delete(rule_id)
        if not ok:
            raise HTTPException(404, "规则不存在")
        return {"ok": True}

    @app.post("/api/trade/rules/{rule_id}/toggle")
    async def api_toggle_rule(rule_id: str, enabled: bool = Query(...)) -> dict[str, Any]:
        rule = ctx.monitor.rules.set_enabled(rule_id, enabled)
        if rule is None:
            raise HTTPException(404, "规则不存在")
        if enabled:
            await ctx.monitor.start_rule(rule_id)
        else:
            await ctx.monitor.stop_rule(rule_id)
        return {"ok": True, "rule": rule.as_dict()}

    @app.post("/api/trade/rules/{rule_id}/test")
    async def api_test_rule(rule_id: str) -> dict[str, Any]:
        return await ctx.monitor.test_rule(rule_id)

    @app.get("/api/trade/cards")
    async def api_cards(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
        cards = await ctx.monitor.cards(limit=limit)
        return {"cards": cards, "count": len(cards)}

    @app.post("/api/trade/acknowledge")
    async def api_acknowledge(payload: dict[str, Any]) -> dict[str, Any]:
        listing_id = str(payload.get("listing_id") or "")
        if listing_id:
            removed = await ctx.monitor.acknowledge(listing_id)
            return {"ok": True, "removed": removed}
        count = await ctx.monitor.acknowledge_all(str(payload.get("rule_id") or ""))
        return {"ok": True, "count": count}

    @app.get("/api/trade/session")
    async def api_check_session() -> dict[str, Any]:
        return await ctx.trade_client.check_session()

    @app.get("/api/trade/leagues")
    async def api_leagues() -> dict[str, Any]:
        """当前区域的赛季列表（用于自动填「当前赛季」）。

        赛季名写错会让所有市集请求返回 400 / 404，
        而官方并未提供稳定的文档，只能实时拉一次。
        """
        return await ctx.trade_client.list_leagues()

    @app.get("/api/trade/limits")
    async def api_limits() -> dict[str, Any]:
        return {"limiters": ctx.trade_client.limiter_snapshot()}

    @app.post("/api/trade/search")
    async def api_adhoc_search(payload: dict[str, Any]) -> dict[str, Any]:
        """即席搜索（不建规则）。"""
        query = query_from_dict(payload.get("query_data") or payload)
        try:
            result, listings = await ctx.trade_client.search_and_fetch(
                query, limit=int(payload.get("limit") or 10)
            )
        except Exception as exc:
            raise HTTPException(502, f"{type(exc).__name__}: {exc}") from exc
        from ..trade.listings import dedupe_listings, sort_listings

        ordered = sort_listings(dedupe_listings(listings))
        return {
            "search": result.as_dict(),
            "listings": [l.as_dict() for l in ordered],
            "describe": query.describe(),
            "high_value_mode": query.high_value_mode,
        }

    # ==================================================================== 金币
    @app.get("/api/gold/routes")
    async def api_gold_routes(force: bool = Query(False)) -> dict[str, Any]:
        return await ctx.flipper.best_routes(force=force)

    @app.get("/api/gold/rates")
    async def api_gold_rates(force: bool = Query(False)) -> dict[str, Any]:
        book = await ctx.flipper.rate_table(force=force)
        ctx.trade_client.normalizer.update(
            {q["key"]: q["divine_value"] for q in book["quotes"] if q["divine_value"] > 0}
        )
        return book

    @app.post("/api/gold/npc-price")
    async def api_set_npc_price(payload: dict[str, Any]) -> dict[str, Any]:
        key = str(payload.get("key") or "")
        if not key:
            raise HTTPException(400, "缺少 key")
        try:
            price = float(payload.get("gold_price") or 0)
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "gold_price 必须是数字") from exc
        ctx.flipper.flipper.set_npc_price(key, price)
        return {"ok": True, "npc_prices": ctx.flipper.flipper.npc_prices}

    # ==================================================================== 热键
    @app.get("/api/hotkey/status")
    async def api_hotkey_status() -> dict[str, Any]:
        return ctx.hotkeys.status()

    @app.post("/api/hotkey/trigger")
    async def api_hotkey_trigger(payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or ACTION_ITEM)
        text = payload.get("text")
        if text:
            record = await asyncio.to_thread(ctx.hotkeys.lookup_text, action, str(text))
        else:
            record = await asyncio.to_thread(ctx.hotkeys.run_action, action)
        return record.as_dict()

    @app.get("/api/hotkey/history")
    async def api_hotkey_history(limit: int = Query(10, ge=1, le=30)) -> dict[str, Any]:
        return {"history": ctx.hotkeys.history(limit)}

    @app.post("/api/hotkey/to-rule")
    async def api_hotkey_to_rule(payload: dict[str, Any]) -> dict[str, Any]:
        index = int(payload.get("index") or 0)
        draft = ctx.hotkeys.build_monitor_rule(index)
        if draft is None:
            raise HTTPException(404, "没有可回填的查询结果")
        if payload.get("create"):
            rule = MonitorRule.from_dict(draft)
            ctx.monitor.rules.upsert(rule)
            if rule.enabled:
                await ctx.monitor.start_rule(rule.rule_id)
            return {"ok": True, "created": True, "rule": rule.as_dict()}
        return {"ok": True, "created": False, "draft": draft}

    @app.post("/api/hotkey/restart")
    async def api_hotkey_restart() -> dict[str, Any]:
        ok = ctx.hotkeys.reload(ctx.cfg)
        return {"ok": ok, "status": ctx.hotkeys.status()}

    # ==================================================================== 浮窗 / 通知
    @app.get("/api/overlay/state")
    async def api_overlay_state() -> dict[str, Any]:
        return ctx.overlay.state()

    @app.post("/api/overlay/navigate")
    async def api_overlay_navigate(payload: dict[str, Any]) -> dict[str, Any]:
        delta = int(payload.get("delta") or 1)
        return ctx.overlay.navigate(delta)

    @app.post("/api/overlay/control")
    async def api_overlay_control(payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or "")
        if action == "show":
            ctx.overlay.show()
        elif action == "hide":
            ctx.overlay.hide()
        elif action == "clear":
            ctx.overlay.clear()
        elif action == "restart":
            ctx.overlay.reload(ctx.cfg)
        elif action == "move":
            ctx.overlay.move(int(payload.get("x") or 0), int(payload.get("y") or 0))
        elif action == "opacity":
            ctx.overlay.set_opacity(int(payload.get("opacity") or 90))
        else:
            raise HTTPException(400, f"未知操作：{action}")
        return ctx.overlay.state()

    @app.post("/api/notify/preview")
    async def api_notify_preview(payload: dict[str, Any]) -> dict[str, Any]:
        style = payload.get("style")
        volume = payload.get("volume")
        return ctx.notifier.preview_sound(
            str(style) if style else None,
            int(volume) if volume is not None else None,
        )

    @app.get("/api/notify/sound-info")
    async def api_sound_info() -> dict[str, Any]:
        return ctx.notifier.sound_info()

    @app.post("/api/notify/test-discord")
    async def api_test_discord() -> dict[str, Any]:
        return await ctx.notifier.test_discord()

    # ==================================================================== 网络
    @app.get("/api/network/resolve")
    async def api_network_resolve() -> dict[str, Any]:
        realms = load_realms()
        realm = realms.get(ctx.cfg.trade.realm) or realms["global"]
        return resolve_proxy(ctx.cfg.network, realm.site).as_dict()

    @app.post("/api/network/diagnose")
    async def api_network_diagnose() -> dict[str, Any]:
        realms = load_realms()
        realm = realms.get(ctx.cfg.trade.realm) or realms["global"]
        return await run_diagnostics(ctx.cfg, realm)

    @app.get("/api/network/endpoints-template")
    async def api_endpoints_template() -> JSONResponse:
        return JSONResponse(json.loads(write_override_template()))

    # ==================================================================== 静态
    static = static_dir()
    if static.exists():
        app.mount("/assets", StaticFiles(directory=str(static)), name="assets")

        @app.get("/", response_class=HTMLResponse)
        async def index_page() -> Any:
            html = static / "index.html"
            if html.exists():
                return FileResponse(str(html))
            return HTMLResponse("<h1>PoE2 辅助台</h1><p>前端资源缺失</p>", status_code=500)
    else:

        @app.get("/", response_class=HTMLResponse)
        async def index_fallback() -> Any:
            return HTMLResponse(
                "<h1>PoE2 辅助台</h1><p>后端已启动，但未找到前端资源目录。</p>"
                '<p><a href="/api/docs">查看 API 文档</a></p>'
            )

    return app


async def _ensure_catalog(ctx: AppContext) -> None:
    if not ctx.index.ready:
        await ensure_index(ctx.cfg)


def _sse(event: dict[str, Any]) -> str:
    kind = event.get("type", "message")
    body = json.dumps(event, ensure_ascii=False, default=str)
    return f"event: {kind}\ndata: {body}\n\n"
