#!/usr/bin/env bash
# ===================================================================
#  打源码包（无需 GitHub / 无需联网即可在 Windows 上本地打包）
#
#  产物：release/PoE2AuxStation-source-win-build.zip
#  用法：解压到 Windows → 双击 build_windows.bat → 2 分钟出 exe
# ===================================================================
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"

VERSION=$(grep -m1 '^version' pyproject.toml | cut -d'"' -f2)
mkdir -p release
OUT="release/PoE2AuxStation-${VERSION}-source-win-build.zip"
STAGE="$(mktemp -d)"

echo "[1/4] 收集源码 …"
git archive --format=tar HEAD | (cd "$STAGE" && tar xf -)

# git archive 不含未跟踪文件，这几个是打包必需的
for f in build_windows.bat 使用说明.md; do
    [ -f "$ROOT/$f" ] && cp "$ROOT/$f" "$STAGE/" || true
done

echo "[2/4] 检查关键文件 …"
MISSING=0
for f in poe2aux.spec requirements.txt pyproject.toml scripts/entry.py \
         scripts/build_exe.py scripts/make_icon.py src/poe2aux/__main__.py \
         src/poe2aux/catalog/seed/items.json src/poe2aux/server/static/index.html; do
    if [ ! -e "$STAGE/$f" ]; then
        echo "  [缺失] $f"
        MISSING=1
    fi
done
[ "$MISSING" = "1" ] && { echo "[error] 源码包不完整，已中止"; exit 1; }

echo "[3/4] 压缩 …"
rm -f "$OUT"
(cd "$STAGE" && zip -r -9 "$ROOT/$OUT" . >/dev/null)

echo "[4/4] 完成：$OUT  ($(du -h "$OUT" | cut -f1))"
rm -rf "$STAGE"
echo
echo "把 zip 拷到 Windows 机器上解压："
echo "  1. 装 Python 3.12（勾选 Add to PATH）"
echo "  2. 双击 build_windows.bat"
echo "  3. 产物在 dist\\PoE2AuxStation\\，整个文件夹压缩即绿色版"
