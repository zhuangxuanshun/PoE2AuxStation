#!/usr/bin/env bash
# ===================================================================
#  从 GitHub Actions 下载 Windows 构建产物并压缩成绿色版 zip
#
#  用法：
#     ./scripts/package_release.sh              # 下载最新一次构建
#     ./scripts/package_release.sh <run-id>     # 下载指定 run
#
#  产物：release/PoE2AuxStation-<版本>-win-x64.zip
#         解压后双击 PoE2AuxStation\PoE2AuxStation.exe 即可运行
# ===================================================================
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
REPO="${POE2AUX_REPO:-zhuangxuanshun/PoE2AuxStation}"
RUN_ID="${1:-}"

if ! command -v gh >/dev/null 2>&1; then
    echo "[error] 需要 gh CLI：brew install gh && gh auth login"
    exit 1
fi

if ! gh auth status >/dev/null 2>&1; then
    echo "[error] 请先执行 gh auth login"
    exit 1
fi

VERSION=$(grep -m1 '^version' pyproject.toml | cut -d'"' -f2)
echo "[1/4] 仓库：$REPO   版本：$VERSION"

mkdir -p release
ZIP="release/PoE2AuxStation-${VERSION}-win-x64.zip"

if [ -n "$RUN_ID" ]; then
    echo "[2/4] 使用指定的 run：$RUN_ID"
    gh run download "$RUN_ID" \
        --repo "$REPO" \
        --name PoE2AuxStation-windows \
        --dir release/download
else
    echo "[2/4] 查找最新一次成功的构建 ..."
    RUN_ID=$(gh run list --repo "$REPO" --workflow build-windows.yml \
        --status success --limit 1 --json databaseId --jq '.[0].databaseId')
    if [ -z "$RUN_ID" ]; then
        echo "[error] 没有找到成功的构建。先去 Actions 页面手动触发一次。"
        exit 1
    fi
    echo "      run id = $RUN_ID"
    gh run download "$RUN_ID" \
        --repo "$REPO" \
        --name PoE2AuxStation-windows \
        --dir release/download
fi

echo "[3/4] 压缩成绿色版 zip ..."
rm -f "$ZIP"
cd release/download
zip -r -9 "../$(basename "$ZIP")" PoE2AuxStation >/dev/null
cd "$ROOT"

SIZE=$(du -h "$ZIP" | cut -f1)
echo "[4/4] 完成：$ZIP  ($SIZE)"
echo
echo "把 $ZIP 拷到 Windows 机器上解压，双击 PoE2AuxStation\\PoE2AuxStation.exe 即可。"
