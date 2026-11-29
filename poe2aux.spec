# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置 —— 生成绿色解压即用的 PoE2AuxStation.exe。

设计要点
--------
1. **绿色版（portable）**：所有可写数据落在 ``.exe`` 同级的 ``data/``，
   拷走即走，不写注册表、不写 AppData。见 ``poe2aux/core/paths.py``。
2. **单文件 + onedir 双模式**：
   * ``--onedir``（默认）→ ``dist/PoE2AuxStation/`` 整个文件夹拷走就能用，
     启动最快、托盘/浮窗 DLL 冲突最少，是推荐的绿色版形态。
   * ``--onefile`` → 单个 exe，需要自解压到临时目录，启动慢一点。
3. **无控制台窗口**（``console=False``）：桌面应用不弹黑框。
4. 隐藏导入：pywebview 的后端、OpenCC 的词典、httpx 的传输层等都是动态加载，
   PyInstaller 静态分析扫不到，必须显式列出。
5. 排除用不到的重型库，显著减小体积（``torch`` 之类会拖到 GB 级）。
"""

import os
import sys
from pathlib import Path

# PyInstaller spec 里的 __file__ 指向 spec 文件所在目录
SPEC_DIR = Path(SPECPATH).resolve()  # noqa: F821
ROOT = SPEC_DIR
SRC = ROOT / "src"
PKG = SRC / "poe2aux"

sys.path.insert(0, str(SRC))

# --------------------------------------------------------------------------- 数据文件
# 目标目录必须与 poe2aux/core/paths.py 的解析规则严格一致：
#   bundle_dir() = sys._MEIPASS（onedir 下即 _internal/）
#   static_dir() = bundle_dir()/"server"/"static"
#   seed_dir()   = bundle_dir()/"catalog"/"seed"
# 所以资源要平铺到 _internal/ 下，**不能**再套一层 poe2aux/。
datas = [
    # 前端静态资源
    (str(PKG / "server" / "static"), "server/static"),
    # 内置种子词库（离线兜底）
    (str(PKG / "catalog" / "seed"), "catalog/seed"),
]

# 应用图标（.ico 多尺寸，Windows 任务栏/资源管理器/开始菜单共用）
icon_path = ROOT / "assets" / "icon.ico"
icon = str(icon_path) if icon_path.exists() else None

# --------------------------------------------------------------------------- 隐藏导入
hiddenimports = [
    # uvicorn 协议实现
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    # SSE
    "sse_starlette",
    # pywebview 的各平台后端（运行时按平台挑一个）
    "webview.platforms.edgechromium",
    "webview.platforms.mshtml",
    "webview.platforms.pyqt",
    "webview.platforms.pygtk",
    "webview.platforms.winstorms",
    # OpenCC 词典（繁简转换的实质数据）
    "opencc",
    "opencc.t2s",
    "opencc.s2t",
    "opencc.tw2sp",
    "opencc.t2tw",
    # httpx / websocket 传输层
    "httpx._transports.default",
    "httpcore._backends.sync",
    "httpcore._backends.anyio",
    "httpx_ws",
    "websockets",
    "websockets.client",
    "websockets.legacy.client",
    # 代理
    "socksio",
    "python_socks",
    "python_socks.async_.asyncio",
    "pypac.parser",
    "pypac.resolver",
    # 桌面
    "pystray",
    "pystray._win32",
    "PIL",
    "PIL.Image",
    "PIL.ImageDraw",
    # 打包期会被平台裁掉，但 Windows 上仍需显式声明
    "win32api",
    "win32con",
    "win32gui",
    "win32hotkey",
    "win32process",
    # 剪贴板读写（热键 Ctrl+C 复制游戏物品）——运行时动态 import，
    # 静态分析扫不到，必须显式声明，否则冻结后热键直接崩
    "win32clipboard",
    "win32con",
    "winsound",
    "ctypes.wintypes",
]

# --------------------------------------------------------------------------- 排除库
# 这些库体积大且用不到，排除后能省下几百 MB
excludes = [
    "tkinter",
    "matplotlib",
    "numpy.distutils",
    "pytest",
    "pytest_asyncio",
    "IPython",
    "notebook",
    "jupyter",
    "jupyter_client",
    "jupyter_core",
    "tornado",
    "sqlalchemy",
    "alembic",
    "celery",
    "zmq",
    "torch",
    "torchvision",
    "torchaudio",
    "tensorflow",
    "tensorflow_cpu",
    "jax",
    "transformers",
    "scipy",
    "pandas",
    "cv2",
    "sklearn",
    "librosa",
    "sounddevice",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "wx",
    "toga",
    "django",
    "flask",
    "boto3",
    "botocore",
    "PIL.ImageQt",
    "PIL.ImageShow",
]

# --------------------------------------------------------------------------- Analysis
a = Analysis(
    # 专用打包入口：绝对导入进入包内，保证 __main__.py 的相对导入可用
    [str(ROOT / "scripts" / "entry.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

# UPX 压缩可通过环境变量关闭（杀毒软件误报时）：
#     set POE2AUX_NO_UPX=1 && python scripts\build_exe.py
# 注意：给 .spec 传 --noupx 会被 PyInstaller 拒绝
#     "makespec options not valid when a .spec file is given"，
# 所以开关只能放在这里。
use_upx = not os.environ.get("POE2AUX_NO_UPX")

# --------------------------------------------------------------------------- EXE
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PoE2AuxStation",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=use_upx,
    upx_exclude=["vcruntime140.dll", "python3*.dll", "api-ms-win-crt-*.dll"],
    console=False,          # 桌面应用：不弹黑色控制台
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
    version="assets/version_info.txt" if (ROOT / "assets" / "version_info.txt").exists() else None,
)

# --------------------------------------------------------------------------- COLLECT
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=use_upx,
    upx_exclude=["vcruntime140.dll", "python3*.dll", "api-ms-win-crt-*.dll"],
    name="PoE2AuxStation",
)
