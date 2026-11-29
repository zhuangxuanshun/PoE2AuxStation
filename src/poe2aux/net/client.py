"""httpx 客户端工厂：按网络配置构造带代理 / IPv4 强制 / 统一请求头的异步客户端。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx

from ..core.config import NetworkConfig
from ..core.endpoints import RealmEndpoints
from ..core.logging_setup import get_logger
from .proxy import ProxyResolution, normalize_url, resolve_proxy

log = get_logger(__name__)

# local_address="0.0.0.0" 会把 socket 绑定到 IPv4 本地地址，
# 从而强制整条连接走 IPv4，绕开 ::1 / AAAA 造成的卡顿。
_IPV4_LOCAL_ADDRESS = "0.0.0.0"


@dataclass
class ClientBundle:
    """客户端 + 本次解析出的代理信息。"""

    client: httpx.AsyncClient
    resolution: ProxyResolution
    created_at: float

    async def aclose(self) -> None:
        try:
            await self.client.aclose()
        except Exception:
            log.debug("关闭 httpx 客户端异常", exc_info=True)


def build_headers(
    cfg: NetworkConfig,
    realm: RealmEndpoints | None = None,
    *,
    poesessid: str = "",
    json_body: bool = False,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """构造贴近浏览器的请求头，官方接口对 UA / Referer 较敏感。"""
    headers: dict[str, str] = {
        "User-Agent": cfg.user_agent,
        "Accept": "application/json",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    if realm is not None:
        headers["Origin"] = realm.origin
        headers["Referer"] = f"{realm.site}{realm.trade_path}"
        headers["X-Requested-With"] = "XMLHttpRequest"
    if poesessid:
        headers["Cookie"] = f"POESESSID={poesessid.strip()}"
    if extra:
        headers.update(extra)
    return headers


def _transport(cfg: NetworkConfig, proxy_url: str | None) -> httpx.AsyncBaseTransport:
    kwargs: dict[str, Any] = {
        "retries": 0,
        "verify": cfg.verify_tls,
        "http2": False,
    }
    if proxy_url:
        kwargs["proxy"] = proxy_url
    if cfg.force_ipv4 or cfg.mode == "ipv4":
        kwargs["local_address"] = _IPV4_LOCAL_ADDRESS
    try:
        return httpx.AsyncHTTPTransport(**kwargs)
    except (TypeError, ValueError) as exc:
        # 某些环境下 local_address 绑定可能失败，退化为不强制 IPv4
        log.warning("构造 transport 失败(%s)，回退默认参数", exc)
        kwargs.pop("local_address", None)
        return httpx.AsyncHTTPTransport(**kwargs)


def make_client(
    cfg: NetworkConfig,
    realm: RealmEndpoints | None = None,
    *,
    poesessid: str = "",
    target_url: str | None = None,
    timeout: float | None = None,
    headers: dict[str, str] | None = None,
) -> ClientBundle:
    """按当前网络档位构造一个 AsyncClient。"""
    probe_target = target_url or (realm.site if realm else "https://www.pathofexile.com")
    resolution = resolve_proxy(cfg, probe_target)

    timeout_obj = httpx.Timeout(
        timeout if timeout is not None else cfg.read_timeout,
        connect=cfg.connect_timeout,
        read=timeout if timeout is not None else cfg.read_timeout,
        write=cfg.connect_timeout,
        pool=cfg.connect_timeout,
    )
    client = httpx.AsyncClient(
        transport=_transport(cfg, resolution.proxy_url),
        timeout=timeout_obj,
        headers=headers or build_headers(cfg, realm, poesessid=poesessid),
        follow_redirects=True,
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
    )
    log.debug("httpx 客户端就绪：mode=%s source=%s", resolution.mode, resolution.source)
    return ClientBundle(client=client, resolution=resolution, created_at=time.time())


def prepare_url(cfg: NetworkConfig, url: str) -> str:
    return normalize_url(url, normalize_localhost=cfg.normalize_localhost)


# --------------------------------------------------------------------------- 诊断
@dataclass
class ProbeResult:
    name: str
    url: str
    ok: bool
    status: int | None
    latency_ms: float | None
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "url": self.url,
            "ok": self.ok,
            "status": self.status,
            "latency_ms": round(self.latency_ms, 1) if self.latency_ms is not None else None,
            "error": self.error,
        }


async def probe_endpoint(
    cfg: NetworkConfig,
    name: str,
    url: str,
    realm: RealmEndpoints | None = None,
    *,
    timeout: float = 8.0,
) -> ProbeResult:
    """单点测速：HEAD 不被支持时退回 GET。"""
    bundle = make_client(cfg, realm, target_url=url, timeout=timeout)
    started = time.perf_counter()
    try:
        try:
            resp = await bundle.client.get(prepare_url(cfg, url))
        except httpx.HTTPError:
            raise
        elapsed = (time.perf_counter() - started) * 1000
        ok = resp.status_code < 500
        return ProbeResult(name, url, ok, resp.status_code, elapsed)
    except Exception as exc:
        elapsed = (time.perf_counter() - started) * 1000
        return ProbeResult(name, url, False, None, elapsed, f"{type(exc).__name__}: {exc}")
    finally:
        await bundle.aclose()


async def run_diagnostics(cfg: NetworkConfig, realm: RealmEndpoints) -> dict[str, Any]:
    """一键测速诊断面板的数据源。"""
    resolution = resolve_proxy(cfg, realm.site)
    targets = [
        ("官方站点", realm.site),
        ("市集静态数据", realm.data_static),
        ("词缀数据", realm.data_stats),
        ("poe2scout 行情", "https://poe2scout.com/api/items/currency"),
        ("poe2db 编年史", "https://poe2db.tw/us/"),
    ]
    results = await asyncio.gather(
        *(probe_endpoint(cfg, name, url, realm) for name, url in targets),
        return_exceptions=True,
    )
    probes: list[dict[str, Any]] = []
    for item, (name, url) in zip(results, targets, strict=True):
        if isinstance(item, ProbeResult):
            probes.append(item.as_dict())
        else:
            probes.append(
                ProbeResult(name, url, False, None, None, f"内部错误：{item}").as_dict()
            )

    healthy = [p for p in probes if p["ok"]]
    return {
        "resolution": resolution.as_dict(),
        "probes": probes,
        "healthy": len(healthy),
        "total": len(probes),
        "verdict": _verdict(resolution, probes),
    }


def _verdict(resolution: ProxyResolution, probes: list[dict[str, Any]]) -> str:
    official = next((p for p in probes if p["name"] == "官方站点"), None)
    if official and official["ok"]:
        lat = official.get("latency_ms") or 0
        if lat and lat > 2500:
            return f"可连通但延迟偏高（{lat:.0f}ms），建议换代理档位或检查加速器节点。"
        return f"官方站点连通正常（{lat:.0f}ms，{resolution.source}）。"
    if resolution.is_direct:
        return "官方站点直连失败：建议切换为「跟随系统代理」或在「独立指定端口」里填写加速器端口。"
    return f"经由 {resolution.proxy_url} 访问官方站点失败：请确认代理/加速器是否在运行、端口是否正确。"
