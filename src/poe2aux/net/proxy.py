"""代理解析：四档热切换 + Windows 系统代理读取 + PAC + 本地加速器端口探测。

四档：
  smart   智能兼容 —— 先试系统代理，再探测本机常见加速器端口（UU 7897/网易/Clash/V2Ray），
                     都不通则直连；全程不需要 TUN/虚拟网卡。
  system  跟随 Windows 系统代理（HTTP / SOCKS5 / PAC 自动脚本）
  manual  独立指定端口
  ipv4    强制 IPv4 直连（不走任何代理）
"""

from __future__ import annotations

import ipaddress
import socket
import sys
from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse

from ..core.config import NetworkConfig
from ..core.logging_setup import get_logger

log = get_logger(__name__)

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


@dataclass(frozen=True)
class ProxyResolution:
    """一次代理解析的结果。"""

    mode: str
    proxy_url: str | None
    source: str
    """来源描述，用于诊断面板展示（system/pac/probe:7897/manual/direct）。"""

    detail: str = ""

    @property
    def is_direct(self) -> bool:
        return not self.proxy_url

    def as_dict(self) -> dict[str, str | None]:
        return {
            "mode": self.mode,
            "proxy_url": self.proxy_url,
            "source": self.source,
            "detail": self.detail,
        }


# --------------------------------------------------------------------------- 工具
def normalize_url(url: str, *, normalize_localhost: bool = True) -> str:
    """localhost -> 127.0.0.1，消除部分系统上 ::1 优先导致的连接卡顿。"""
    if not url:
        return url
    if not normalize_localhost:
        return url
    try:
        parts = urlparse(url if "//" in url else f"//{url}")
    except ValueError:
        return url
    host = (parts.hostname or "").lower()
    if host not in {"localhost", "::1"}:
        return url
    netloc = "127.0.0.1"
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    if parts.username:
        cred = parts.username
        if parts.password:
            cred = f"{cred}:{parts.password}"
        netloc = f"{cred}@{netloc}"
    rebuilt = urlunparse((parts.scheme, netloc, parts.path, parts.params, parts.query, parts.fragment))
    return rebuilt.lstrip("/") if not parts.scheme and url and not url.startswith("//") else rebuilt


def coerce_proxy_url(raw: str) -> str | None:
    """把用户随手填的 `127.0.0.1:7897` 补全为合法代理 URL。"""
    raw = (raw or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    alias = {
        "socks": "socks5",
        "socks5h": "socks5",
        "sock5": "socks5",
        "https": "http",  # 代理本身一般仍是 http CONNECT
    }
    scheme = alias.get(scheme, scheme)
    if scheme not in {"http", "socks4", "socks5"}:
        log.warning("不支持的代理协议 %s，已忽略", parsed.scheme)
        return None
    if not parsed.hostname:
        return None
    rebuilt = urlunparse((scheme, parsed.netloc, "", "", "", ""))
    return normalize_url(rebuilt)


def is_local_target(url: str) -> bool:
    """本机地址一律直连，别让代理把回环流量绕出去。"""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in _LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def tcp_open(host: str, port: int, timeout: float = 0.35) -> bool:
    """极轻量 TCP 探测：端口是否有人监听。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, socket.timeout):
        return False


# --------------------------------------------------------------------------- 系统代理
def read_windows_system_proxy() -> tuple[str | None, str | None, str]:
    """读取 Windows 系统代理设置。

    返回 (proxy_url, pac_url, detail)。非 Windows 平台返回 (None, None, 说明)。
    """
    if not sys.platform.startswith("win"):
        return None, None, "非 Windows 平台，跳过系统代理读取"
    try:
        import winreg  # type: ignore
    except ImportError:  # pragma: no cover
        return None, None, "winreg 不可用"

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            def _get(name: str):
                try:
                    return winreg.QueryValueEx(key, name)[0]
                except FileNotFoundError:
                    return None

            enabled = _get("ProxyEnable")
            server = _get("ProxyServer")
            pac = _get("AutoConfigURL")
    except OSError as exc:
        return None, None, f"读取注册表失败：{exc}"

    pac_url = str(pac).strip() if pac else None
    if not enabled or not server:
        if pac_url:
            return None, pac_url, "系统启用了 PAC 自动配置脚本"
        return None, None, "系统未启用代理"

    proxy_url = _parse_winreg_proxy_server(str(server))
    return proxy_url, pac_url, f"系统代理：{server}"


def _parse_winreg_proxy_server(server: str) -> str | None:
    """解析 ProxyServer 值：`host:port` 或 `http=h:p;socks=h:p` 两种形式。"""
    server = server.strip()
    if not server:
        return None
    if "=" not in server:
        return coerce_proxy_url(server)

    mapping: dict[str, str] = {}
    for chunk in server.replace(",", ";").split(";"):
        if "=" not in chunk:
            continue
        scheme, _, addr = chunk.partition("=")
        mapping[scheme.strip().lower()] = addr.strip()
    for prefer in ("https", "http", "socks"):
        if mapping.get(prefer):
            addr = mapping[prefer]
            if prefer == "socks":
                return coerce_proxy_url(f"socks5://{addr}")
            return coerce_proxy_url(addr)
    return None


def resolve_pac(pac_url: str, target_url: str) -> tuple[str | None, str]:
    """用 PAC 脚本为具体目标地址求解代理。"""
    try:
        from pypac import get_pac  # type: ignore
        from pypac.resolver import ProxyResolver  # type: ignore
    except ImportError:
        return None, "未安装 pypac，无法解析 PAC"
    try:
        pac = get_pac(url=pac_url, timeout=4)
        if pac is None:
            return None, f"PAC 下载失败：{pac_url}"
        resolver = ProxyResolver(pac)
        proxy = resolver.get_proxy_for_requests(target_url) or {}
        candidate = proxy.get("https") or proxy.get("http")
        if not candidate:
            return None, "PAC 判定为直连"
        return coerce_proxy_url(str(candidate)), f"PAC 命中：{candidate}"
    except Exception as exc:  # pypac 内部异常类型较杂
        return None, f"PAC 解析异常：{exc}"


# --------------------------------------------------------------------------- 主解析
def probe_local_accelerators(cfg: NetworkConfig) -> tuple[str | None, str]:
    """探测本机加速器/代理端口（UU 7897、Clash 7890、V2Ray 10809 ...）。

    先按 HTTP 代理尝试，常见 SOCKS 专用口（10808/1080）按 socks5 处理。
    """
    socks_only = {10808, 1080, 2080}
    for port in cfg.probe_ports:
        if not tcp_open("127.0.0.1", port, cfg.probe_timeout):
            continue
        scheme = "socks5" if port in socks_only else "http"
        url = f"{scheme}://127.0.0.1:{port}"
        log.info("探测到本地代理端口 %s（按 %s 使用）", port, scheme)
        return url, f"probe:{port}"
    return None, "probe:none"


def resolve_proxy(cfg: NetworkConfig, target_url: str = "https://www.pathofexile.com") -> ProxyResolution:
    """按四档模式解析出最终代理。"""
    mode = cfg.mode

    if is_local_target(target_url):
        return ProxyResolution(mode, None, "direct", "本机回环地址直连")

    if mode == "ipv4":
        return ProxyResolution(mode, None, "direct", "强制 IPv4 直连，不使用代理")

    if mode == "manual":
        proxy = coerce_proxy_url(cfg.manual_url)
        if proxy:
            return ProxyResolution(mode, proxy, "manual", f"独立指定：{proxy}")
        return ProxyResolution(mode, None, "direct", "未填写有效的手动代理地址，暂按直连")

    if mode == "system":
        proxy, pac, detail = read_windows_system_proxy()
        if proxy:
            return ProxyResolution(mode, proxy, "system", detail)
        if pac:
            pac_proxy, pac_detail = resolve_pac(pac, target_url)
            if pac_proxy:
                return ProxyResolution(mode, pac_proxy, "pac", pac_detail)
            return ProxyResolution(mode, None, "direct", pac_detail)
        return ProxyResolution(mode, None, "direct", detail)

    # smart：系统代理 -> PAC -> 本地端口探测 -> 直连
    proxy, pac, detail = read_windows_system_proxy()
    if proxy:
        return ProxyResolution(mode, proxy, "system", f"智能兼容命中系统代理（{detail}）")
    if pac:
        pac_proxy, pac_detail = resolve_pac(pac, target_url)
        if pac_proxy:
            return ProxyResolution(mode, pac_proxy, "pac", f"智能兼容命中 PAC（{pac_detail}）")
    probed, src = probe_local_accelerators(cfg)
    if probed:
        return ProxyResolution(mode, probed, src, f"智能兼容探测到本地代理：{probed}（与加速器互不冲突）")
    return ProxyResolution(mode, None, "direct", "智能兼容：未发现代理，按直连处理")
