"""标准流兜底：打包成无控制台 exe 后 ``sys.stdout`` 可能是 ``None``。

背景
----
PyInstaller 以 ``console=False``（窗口模式）打包时，系统没有分配标准句柄，
CPython 会把 ``sys.stdout`` / ``sys.stderr`` 直接置为 ``None``。

这会让任何假设 stdout 存在的第三方库炸掉。本项目最典型的受害者是
uvicorn：它的 ``ColourizedFormatter.__init__`` 里有一句

    self.use_colors = sys.stdout.isatty()

于是窗口模式下双击 exe，界面还没出来就先崩：

    AttributeError: 'NoneType' object has no attribute 'isatty'
    ValueError: Unable to configure formatter 'default'

自检（``--check``）不启动 uvicorn，所以打包流水线一路绿灯，发到用户
手上才炸 —— 这个坑就是这么漏出去的。

对策
----
启动最早期把 ``None`` 的标准流换成指向 ``os.devnull`` 的真实文件对象：
* 具备 ``write`` / ``flush`` / ``isatty()`` / ``reconfigure()`` 全部接口，
  第三方库随便用；
* ``isatty()`` 恒为 ``False`` —— 没有控制台，本来就不该有颜色；
* 内容直接丢弃，不会污染用户的终端或文件。
"""

from __future__ import annotations

import os
import sys
from typing import Any, TextIO


class _DevNullStream:
    """最小文本流：写哪儿都不去，但接口齐全。"""

    encoding = "utf-8"
    errors = "replace"

    def write(self, data: str) -> int:
        return len(data)

    def writelines(self, lines: Any) -> None:
        for _ in lines:
            pass

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False

    def readable(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def close(self) -> None:
        return None

    def fileno(self) -> int:
        raise OSError("devnull stream has no fileno")

    def reconfigure(self, **kwargs: Any) -> None:
        return None

    @property
    def buffer(self) -> Any:
        return self


def ensure_stdio() -> None:
    """保证 ``sys.stdout`` / ``sys.stderr`` 永远不是 ``None``。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            setattr(sys, name, _DevNullStream())


def force_utf8_stdio() -> None:
    """把标准流切到 UTF-8 + errors=replace。

    Windows 控制台默认 cp1252（英文系统）或 GBK（中文系统），直接 print
    中文会抛 ``UnicodeEncodeError: 'charmap' codec can't encode characters``。
    ``errors="replace"`` 保证最坏情况只是丢字符，而不是整个程序崩掉。
    """
    ensure_stdio()
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def isatty(stream: TextIO | None) -> bool:
    """安全的 ``stream.isatty()``：stream 为 None 或没有该方法时返回 False。"""
    if stream is None:
        return False
    try:
        return bool(stream.isatty())
    except Exception:
        return False
