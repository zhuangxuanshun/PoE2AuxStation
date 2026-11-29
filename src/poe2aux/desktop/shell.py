"""桌面外壳：后台跑 uvicorn，前台用 pywebview 开窗，托盘驻留。"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
import webbrowser
from typing import Any

from ..core.config import AppConfig
from ..core.logging_setup import get_logger
from ..server.app import create_app
from ..server.context import AppContext, get_context
from .single_instance import SingleInstance, activate_existing_window, trim_working_set
from .tray import TrayIcon

log = get_logger(__name__)


def find_free_port(host: str, preferred: int) -> int:
    """优先用配置端口；被占用时顺延，保证绿色版双开/残留进程不会卡死启动。"""
    for candidate in [preferred, *range(preferred + 1, preferred + 20)]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, candidate))
                return candidate
            except OSError:
                continue
    # 全部占用则让系统随便分一个
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


class ServerThread:
    """在后台线程里跑 uvicorn。"""

    def __init__(self, ctx: AppContext, host: str, port: int) -> None:
        self.ctx = ctx
        self.host = host
        self.port = port
        self._thread: threading.Thread | None = None
        self._server: Any = None
        self._started = threading.Event()
        self._error: BaseException | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self, timeout: float = 25.0) -> bool:
        import uvicorn

        # 窗口模式 exe 没有标准流，uvicorn 的 ColourizedFormatter 会直接
        # sys.stdout.isatty() 抛 AttributeError。显式关掉彩色输出，
        # 不依赖 sys.stdout 是否存在。
        from ..core.stdio import force_utf8_stdio

        force_utf8_stdio()

        app = create_app(self.ctx)
        config = uvicorn.Config(
            app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
            loop="asyncio",
            use_colors=False,
        )
        self._server = uvicorn.Server(config)

        def _run() -> None:
            try:
                self._server.run()
            except BaseException as exc:  # noqa: BLE001 - 线程里要记录任何异常
                self._error = exc
                log.exception("后端服务异常退出")
            finally:
                self._started.set()

        self._thread = threading.Thread(target=_run, name="uvicorn", daemon=True)
        self._thread.start()

        # 等端口真正可连，而不是盲等固定秒数
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._error is not None:
                return False
            if getattr(self._server, "started", False) and self._port_open():
                self._started.set()
                log.info("后端已就绪：%s", self.base_url)
                return True
            time.sleep(0.12)
        log.error("后端启动超时")
        return False

    def _port_open(self) -> bool:
        try:
            with socket.create_connection((self.host, self.port), timeout=0.6):
                return True
        except OSError:
            return False

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=8.0)
            self._thread = None


class DesktopApp:
    """蓝白金桌面壳。"""

    def __init__(self, ctx: AppContext | None = None) -> None:
        self.ctx = ctx or get_context()
        self.cfg: AppConfig = self.ctx.cfg
        self.guard = SingleInstance()
        self.server: ServerThread | None = None
        self.tray: TrayIcon | None = None
        self._window: Any = None
        self._quitting = False

    # ------------------------------------------------------------------ 运行
    def run(self) -> int:
        dcfg = self.cfg.desktop

        if dcfg.single_instance and not self.guard.acquire():
            log.info("已有实例在运行，尝试唤起其窗口")
            if not activate_existing_window("PoE2"):
                print("PoE2 辅助台已在运行中。请查看任务栏或系统托盘。")
            return 0

        host = "127.0.0.1" if dcfg.host in {"localhost", "::1"} else dcfg.host
        port = find_free_port(host, dcfg.port)
        if port != dcfg.port:
            log.info("端口 %s 被占用，改用 %s", dcfg.port, port)

        self.server = ServerThread(self.ctx, host, port)
        if not self.server.start():
            print("后端启动失败，请查看 data/logs/poe2aux.log")
            self.guard.release()
            return 1

        if dcfg.minimize_to_tray:
            self.tray = TrayIcon(
                on_show=self.show_window,
                on_quit=self.quit,
                on_toggle_overlay=self.toggle_overlay,
                on_ack_all=self.ack_all,
            )
            self.tray.start()

        try:
            self._run_webview()
        finally:
            self.shutdown()
        return 0

    def _run_webview(self) -> None:
        url = self.server.base_url if self.server else ""
        try:
            import webview
        except ImportError:
            log.warning("pywebview 不可用，改用系统浏览器打开界面")
            print(f"界面地址：{url}")
            webbrowser.open(url)
            self._wait_forever()
            return

        dcfg = self.cfg.desktop
        self._window = webview.create_window(
            "PoE2 国际服全能辅助台",
            url,
            width=dcfg.window_width,
            height=dcfg.window_height,
            min_size=(1024, 680),
            background_color="#0b1220",
            text_select=True,
            confirm_close=False,
        )
        self._window.events.closing += self._on_closing

        try:
            webview.start(debug=dcfg.open_devtools)
        except Exception:
            log.exception("pywebview 启动失败，回退到系统浏览器")
            print(f"界面地址：{url}")
            webbrowser.open(url)
            self._wait_forever()

    def _wait_forever(self) -> None:
        """无 GUI 时保持进程存活（托盘或 Ctrl+C 退出）。"""
        try:
            while not self._quitting:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass

    # ------------------------------------------------------------------ 窗口事件
    def _on_closing(self) -> bool:
        """点关闭按钮：若开了托盘则收进托盘并回收内存，而不是退出。"""
        if self._quitting or not self.cfg.desktop.minimize_to_tray or self.tray is None:
            return True
        try:
            self._window.hide()
        except Exception:
            return True
        if self.cfg.desktop.trim_memory_on_minimize:
            # 让窗口先隐藏完再回收，效果更明显
            threading.Timer(0.4, trim_working_set).start()
        if self.tray is not None:
            self.tray.notify("已最小化到托盘，监控继续运行")
        return False

    def show_window(self) -> None:
        if self._window is None:
            if self.server is not None:
                webbrowser.open(self.server.base_url)
            return
        try:
            self._window.show()
            self._window.restore()
        except Exception:
            log.debug("显示窗口失败", exc_info=True)

    def toggle_overlay(self) -> None:
        state = self.ctx.overlay.state()
        if state.get("visible"):
            self.ctx.overlay.hide()
        else:
            self.ctx.overlay.show()

    def ack_all(self) -> None:
        loop = getattr(self.ctx, "_loop", None)
        if loop is None:
            return
        asyncio.run_coroutine_threadsafe(self.ctx.monitor.acknowledge_all(), loop)

    def quit(self) -> None:
        self._quitting = True
        try:
            if self._window is not None:
                self._window.destroy()
        except Exception:
            pass
        if self._window is None:
            # 无 GUI 模式：_wait_forever 会自行退出
            return

    def shutdown(self) -> None:
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        if self.server is not None:
            self.server.stop()
            self.server = None
        self.guard.release()
        log.info("桌面外壳已退出")


def run_desktop() -> int:
    return DesktopApp().run()
