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


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 切到 UTF-8。

    Windows 控制台默认 cp1252（英文系统）或 GBK（中文系统），
    直接 print 中文会抛 UnicodeEncodeError：
        UnicodeEncodeError: 'charmap' codec can't encode characters
    打包成 console=False 的 exe 后没有控制台，stdout 可能是个
    编码未知的管道，更容易炸。这里统一强制 UTF-8 + errors=replace，
    保证任何平台都不会因为打印中文而崩。
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="poe2aux",
        description="PoE2 国际服全能辅助台",
    )
    parser.add_argument("--server", action="store_true", help="仅启动后端（不开桌面窗口）")
    parser.add_argument("--check", action="store_true", help="运行自检后退出")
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
        )
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
