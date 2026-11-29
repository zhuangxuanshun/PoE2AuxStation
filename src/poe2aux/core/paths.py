"""运行期路径解析 —— 兼容源码运行与 PyInstaller 绿色解压运行。

绿色版约定：所有可写数据（配置 / 缓存 / 日志）都落在 .exe 同级的 ``data/`` 目录，
解压即用、拷走即走，不写注册表、不写 AppData。
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path

APP_NAME = "PoE2AuxStation"


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包环境中。"""
    return getattr(sys, "frozen", False)


@lru_cache(maxsize=1)
def bundle_dir() -> Path:
    """只读资源根目录（打包后为 _MEIPASS 解包目录）。"""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    # src/poe2aux/core/paths.py -> src/poe2aux
    return Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def app_root() -> Path:
    """可写数据根目录。

    - 打包后：.exe 所在目录（绿色版）
    - 源码运行：仓库根目录
    """
    env = os.environ.get("POE2AUX_HOME")
    if env:
        return Path(env).expanduser().resolve()
    if is_frozen():
        return Path(sys.executable).resolve().parent
    # src/poe2aux/core/paths.py -> 仓库根
    return Path(__file__).resolve().parents[3]


def data_dir() -> Path:
    return _ensure(app_root() / "data")


def cache_dir() -> Path:
    return _ensure(data_dir() / "cache")


def catalog_cache_dir() -> Path:
    return _ensure(cache_dir() / "catalog")


def log_dir() -> Path:
    return _ensure(data_dir() / "logs")


def config_path() -> Path:
    return data_dir() / "config.json"


def rules_path() -> Path:
    return data_dir() / "rules.json"


def seen_path() -> Path:
    """已阅/已提醒去重记录。"""
    return data_dir() / "seen.json"


def static_dir() -> Path:
    """前端静态资源目录（只读）。"""
    return bundle_dir() / "server" / "static"


def seed_dir() -> Path:
    """内置种子词库目录（只读，离线兜底）。"""
    return bundle_dir() / "catalog" / "seed"


def _ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def single_instance_mutex_name() -> str:
    return f"Global\\{APP_NAME}-SingleInstance"
