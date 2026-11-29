"""PyInstaller 打包入口。

为什么单独写一个入口，而不是直接打包 ``poe2aux/__main__.py``：
``__main__.py`` 内部用的是**相对导入**（``from .core.config import ...``），
被 PyInstaller 当成顶层脚本执行时没有父包，相对导入会直接报
``attempted relative import with no known parent package``。

这个文件用**绝对导入**进入包内，PyInstaller 以它为入口时包上下文完整，
``__main__.py`` 里的相对导入也能正常工作。
"""

from __future__ import annotations

import multiprocessing
import sys


def _freeze_support() -> None:
    """Windows 下打包成 exe 后，子进程必须走 freeze_support，否则会重复启动整个 App。"""
    if getattr(sys, "frozen", False):
        multiprocessing.freeze_support()


def main() -> int:
    _freeze_support()

    # 必须在任何第三方库被导入之前兜住标准流。
    # console=False 打包时 sys.stdout/stderr 是 None，
    # uvicorn 的 ColourizedFormatter 会直接 sys.stdout.isatty() 崩掉。
    from poe2aux.core.stdio import force_utf8_stdio

    force_utf8_stdio()

    from poe2aux.__main__ import main as _main

    return _main()


if __name__ == "__main__":
    sys.exit(main())
