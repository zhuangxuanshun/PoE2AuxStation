"""命令行入口。

用法::

    poe2aux                 # 桌面模式（pywebview 窗口 + 托盘）
    poe2aux --server        # 仅后端，用浏览器访问
    poe2aux --check         # 自检：模块导入 + 词库 + 网络解析
    poe2aux --port 8732     # 指定端口
"""

from __future__ import annotations

import argparse
import sys

from .core.stdio import force_utf8_stdio


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 切到 UTF-8。

    Windows 控制台默认 cp1252（英文系统）或 GBK（中文系统），
    直接 print 中文会抛 UnicodeEncodeError：
        UnicodeEncodeError: 'charmap' codec can't encode characters
    打包成 console=False 的 exe 后没有控制台，stdout 可能是个
    编码未知的管道，更容易炸。这里统一强制 UTF-8 + errors=replace，
    保证任何平台都不会因为打印中文而崩。
    """
    force_utf8_stdio()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="poe2aux",
        description="PoE2 国际服全能辅助台",
    )
    parser.add_argument("--server", action="store_true", help="仅启动后端（不开桌面窗口）")
    parser.add_argument("--check", action="store_true", help="运行自检后退出")
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="冒烟测试：真实启动后端并请求几个接口，确认冻结后能跑（打包流水线用）",
    )
    parser.add_argument("--host", default="", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=0, help="监听端口（默认 8731）")
    parser.add_argument("--open", action="store_true", help="--server 模式下自动打开浏览器")
    parser.add_argument("--log-level", default="", help="日志级别 DEBUG/INFO/WARNING")
    parser.add_argument("--version", action="store_true", help="显示版本后退出")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    args = _parse_args(argv)

    if args.version:
        print("PoE2 国际服全能辅助台 1.0.0")
        return 0

    from .core.config import get_store
    from .core.logging_setup import setup_logging

    store = get_store()
    patch: dict = {}
    if args.host:
        patch.setdefault("desktop", {})["host"] = args.host
    if args.port:
        patch.setdefault("desktop", {})["port"] = args.port
    if args.log_level:
        patch["log_level"] = args.log_level.upper()
    if patch:
        store.update(patch)

    setup_logging(store.config.log_level)

    if args.check:
        from .selfcheck import run_selfcheck

        return run_selfcheck()

    if args.smoke:
        return _run_smoke()

    if args.server:
        return _run_server(open_browser=args.open)

    from .desktop.shell import run_desktop

    return run_desktop()


def _run_server(*, open_browser: bool = False) -> int:
    import threading
    import webbrowser

    import uvicorn

    from .core.config import get_config
    from .desktop.shell import find_free_port
    from .server.app import create_app
    from .server.context import get_context

    cfg = get_config()
    host = "127.0.0.1" if cfg.desktop.host in {"localhost", "::1"} else cfg.desktop.host
    port = find_free_port(host, cfg.desktop.port)
    url = f"http://{host}:{port}"

    print(f"PoE2 辅助台后端已启动：{url}")
    print("按 Ctrl+C 停止。")
    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    try:
        uvicorn.run(
            create_app(get_context()),
            host=host,
            port=port,
            log_level=cfg.log_level.lower(),
            access_log=False,
            use_colors=False,
        )
    except KeyboardInterrupt:
        pass
    return 0


def _run_smoke() -> int:
    """冒烟测试：真正把后端跑起来并打几个接口。

    自检（``--check``）只做静态检查，不会启动 uvicorn，
    所以「双击 exe 直接崩」这类问题自检是查不出来的 ——
    2026-11-29 那版窗口模式 exe 就是自检全绿、用户双击即崩。

    这个命令专门覆盖那条路径：起服务 → 打 /api/status → 打首页 HTML
    → 关服务。任何一步失败都返回非 0，让 CI 直接失败。
    """
    import time

    import httpx

    from .core.config import get_config
    from .desktop.shell import find_free_port
    from .server.app import create_app
    from .server.context import get_context

    cfg = get_config()
    host = "127.0.0.1"
    port = find_free_port(host, cfg.desktop.port + 60)
    base = f"http://{host}:{port}"

    # 复用桌面外壳的 ServerThread：它已经处理了「等端口真正可连」
    from .desktop.shell import ServerThread

    server = ServerThread(get_context(), host, port)
    if not server.start(timeout=30.0):
        print("[FAIL] 后端启动失败", file=sys.stderr)
        return 1

    failures = 0
    try:
        with httpx.Client(timeout=15.0) as client:
            checks = [
                # (名称, URL, 响应里必须出现的关键字)
                ("GET /api/status", f"{base}/api/status", "monitor"),
                ("GET /api/meta", f"{base}/api/meta", "realms"),
                ("GET /api/config", f"{base}/api/config", "trade"),
                ("GET / (首页 HTML)", f"{base}/", "PoE2"),
            ]
            for name, url, expect in checks:
                try:
                    resp = client.get(url)
                    ok = resp.status_code == 200 and expect in resp.text
                    mark = "[ OK ]" if ok else "[FAIL]"
                    print(f"  {mark} {name} — HTTP {resp.status_code}")
                    if not ok:
                        failures += 1
                except Exception as exc:
                    print(f"  [FAIL] {name} — {type(exc).__name__}: {exc}")
                    failures += 1
    finally:
        server.stop()

    if failures:
        print(f"[FAIL] 冒烟测试 {failures} 项未通过", file=sys.stderr)
        return 1
    print("[ OK ] 冒烟测试全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
