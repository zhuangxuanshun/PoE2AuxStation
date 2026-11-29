"""一键打包成绿色解压即用的 Windows .exe。

用法（在 Windows 上执行）::

    python scripts/build_exe.py              # onedir（推荐）：dist/PoE2AuxStation/
    python scripts/build_exe.py --onefile    # 单文件 exe
    python scripts/build_exe.py --clean      # 先清 build/dist 再打包
    python scripts/build_exe.py --no-icon    # 跳过图标生成（图标已存在时）

产物说明
--------
* ``dist/PoE2AuxStation/`` —— **绿色版**：整个文件夹拷到任何 Windows 机器
  双击 ``PoE2AuxStation.exe`` 即可运行，不需要安装、不写注册表。
  配置/缓存/日志都落在同级 ``data/`` 目录，拷走即走。
* ``dist/PoE2AuxStation.exe`` —— 单文件版（``--onefile``），
  双击运行时会自解压到 ``%TEMP%``，首次启动略慢。

在非 Windows 平台（macOS / Linux）上本脚本会**交叉打包出 Windows exe**
（PyInstaller 不支持跨平台，但 Windows 目标可在 macOS 上用 Wine 产出，
成功率与 Windows 原生打包不同，故默认只在 Windows 上执行）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

# Windows 控制台默认是 GBK/cp1252，直接 print 中文会抛
# UnicodeEncodeError。强制切到 UTF-8，否则脚本在 Windows 上第一步就崩。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:
        pass

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "poe2aux.spec"
ICON = ROOT / "assets" / "icon.ico"


def _run(cmd: list[str], **kw) -> int:
    print(f"\n$ {' '.join(cmd)}")
    return subprocess.call(cmd, **kw)


def ensure_icon(skip: bool) -> None:
    if skip and ICON.exists():
        print(f"[skip] 使用已有图标 {ICON}")
        return
    script = ROOT / "scripts" / "make_icon.py"
    if not script.exists():
        print("[warn] 找不到 make_icon.py，跳过图标生成")
        return
    print("[1/4] 生成应用图标 …")
    rc = _run([sys.executable, str(script)])
    if rc != 0:
        print("[warn] 图标生成失败，继续打包（将使用默认图标）")


def check_deps() -> bool:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("[error] 未安装 PyInstaller。请先执行：pip install pyinstaller")
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="打包 PoE2 辅助台为绿色版 .exe")
    ap.add_argument("--onefile", action="store_true", help="打成单个 exe（默认 onedir 目录版）")
    ap.add_argument("--clean", action="store_true", help="打包前清空 build/ 与 dist/")
    ap.add_argument("--no-icon", action="store_true", help="不重新生成图标")
    ap.add_argument("--no-upx", action="store_true", help="禁用 UPX 压缩（杀毒软件误报时可开）")
    ap.add_argument(
        "--force",
        action="store_true",
        help="非交互模式：跳过 Windows 平台确认（CI / 交叉打包用）",
    )
    args = ap.parse_args()

    if not check_deps():
        return 1

    if sys.platform != "win32":
        print(
            "[warn] 当前不是 Windows。PyInstaller 不支持跨平台打包，\n"
            "       本脚本应在 Windows 上运行以产出可用的 .exe。\n"
            "       仍要继续吗？（生成的产物无法在本机运行）"
        )
        if not args.force:
            # stdin 可能为 None（CI / 重定向场景），isatty 会抛 AttributeError
            try:
                interactive = sys.stdin is not None and sys.stdin.isatty()
            except Exception:
                interactive = False
            if not interactive or input("继续? [y/N] ").strip().lower() not in {"y", "yes"}:
                return 1
        else:
            print("       --force 已指定，继续。")

    ensure_icon(args.no_icon)

    if args.clean:
        print("[2/4] 清理 build/ 与 dist/ …")
        for d in ("build", "dist"):
            p = ROOT / d
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        str(SPEC),
        "--noconfirm",
        "--clean",
        "--distpath",
        str(ROOT / "dist"),
        "--workpath",
        str(ROOT / "build"),
    ]
    if args.onefile:
        cmd.append("--onefile")
    # 注意：给 .spec 传 --noupx 会被 PyInstaller 拒绝
    # （"makespec options not valid when a .spec file is given"），
    # 所以改用环境变量，由 spec 内部读取。
    env = dict(os.environ)
    if args.no_upx:
        env["POE2AUX_NO_UPX"] = "1"
    if os.environ.get("PYTHONWARNINGS"):
        cmd.append("--log-level=WARN")

    print("[3/4] 执行 PyInstaller …")
    rc = _run(cmd, cwd=str(ROOT), env=env)
    if rc != 0:
        print(f"\n[error] 打包失败（退出码 {rc}）。")
        print("        常见原因：缺少 Windows 专用依赖（pywin32），或杀毒软件拦截。")
        print("        可尝试：pip install pywin32 后重新打包。")
        return rc

    print("[4/4] 打包完成")
    _report()
    return 0


def _report() -> None:
    dist = ROOT / "dist"
    exe = dist / "PoE2AuxStation.exe"
    folder = dist / "PoE2AuxStation"
    print("\n" + "=" * 60)
    if folder.exists() and folder.is_dir():
        size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
        print(f"绿色版目录：{folder}")
        print(f"总大小：{size / 1024 / 1024:.1f} MB")
        print("用法：把整个 PoE2AuxStation 文件夹拷到目标机器，")
        print("      双击 PoE2AuxStation.exe 即可运行（无需安装、无需 Python）。")
    if exe.exists():
        print(f"单文件版：{exe}（{exe.stat().st_size / 1024 / 1024:.1f} MB）")
    print("=" * 60)


if __name__ == "__main__":
    raise SystemExit(main())
