"""生成应用图标 assets/icon.ico —— 蓝白金配色，与托盘图标同源。

托盘图标是运行时用 Pillow 画出来的（不依赖字体），但打包成 .exe 时
任务栏/资源管理器/开始菜单都需要一个真实的 .ico 文件。这里复用同一套
几何画法，离线生成多尺寸 ico，避免在仓库里塞二进制资源。

用法::

    python scripts/make_icon.py          # 生成 assets/icon.ico
"""

from __future__ import annotations

import sys
from pathlib import Path

# Windows 控制台默认 GBK/cp1252，print 中文会抛 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:
        pass

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "assets"
OUT_ICO = OUT_DIR / "icon.ico"
OUT_PNG = OUT_DIR / "icon.png"

# 蓝白金配色（与 server/static/app.css 的主题一致）
NAVY = (17, 34, 64, 255)
GOLD = (232, 185, 97, 255)
BLUE = (95, 168, 255, 255)

SIZES = (16, 24, 32, 48, 64, 128, 256)


def draw(size: int):
    """按目标尺寸绘制图标（几何图形，不依赖任何字体文件）。"""
    from PIL import Image, ImageDraw

    ss = 4  # 超采样倍数，避免小尺寸下边缘发毛
    big = size * ss
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    pad = int(big * 0.045)
    # 深蓝圆底 + 金色描边
    d.ellipse([pad, pad, big - pad, big - pad], fill=NAVY, outline=GOLD, width=max(1, int(big * 0.045)))

    cx, cy = big / 2, big / 2
    # 「P」
    d.rectangle(
        [cx - big * 0.20, cy - big * 0.23, cx - big * 0.12, cy + big * 0.23],
        fill=BLUE,
    )
    d.ellipse(
        [cx - big * 0.22, cy - big * 0.25, cx + big * 0.06, cy + big * 0.03],
        outline=BLUE,
        width=max(1, int(big * 0.078)),
    )
    # 「2」
    w = max(1, int(big * 0.062))
    d.line([cx + big * 0.09, cy + big * 0.06, cx + big * 0.23, cy + big * 0.06], fill=GOLD, width=w)
    d.line([cx + big * 0.23, cy + big * 0.06, cx + big * 0.23, cy + big * 0.22], fill=GOLD, width=w)
    d.line([cx + big * 0.23, cy + big * 0.22, cx + big * 0.09, cy + big * 0.22], fill=GOLD, width=w)

    return img.resize((size, size), Image.LANCZOS)


def main() -> int:
    try:
        from PIL import Image
    except ImportError:
        print("需要 Pillow：pip install pillow", file=sys.stderr)
        return 1

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    images = [draw(s) for s in SIZES]

    images[-1].save(OUT_PNG, "PNG")
    images[-1].save(
        OUT_ICO,
        "ICO",
        sizes=[(s, s) for s in SIZES],
    )
    print(f"已生成 {OUT_ICO} ({OUT_ICO.stat().st_size:,} 字节)")
    print(f"已生成 {OUT_PNG}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
