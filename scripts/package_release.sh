#!/usr/bin/env bash
# ===================================================================
#  从 GitHub Actions 下载 Windows 构建产物，整理成绿色版 zip
#
#  用法：
#     ./scripts/package_release.sh              # 下载最新一次成功的构建
#     ./scripts/package_release.sh <run-id>     # 下载指定 run
#
#  产物：release/PoE2AuxStation-<版本>-win-x64.zip
#         解压后双击 PoE2AuxStation\PoE2AuxStation.exe 即可运行
#
#  说明：走 artifacts API 直连下载（比 gh run download 稳，
#        后者在慢代理下容易中途断开且不报错）。
# ===================================================================
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
REPO="${POE2AUX_REPO:-zhuangxuanshun/PoE2AuxStation}"
RUN_ID="${1:-}"
WORK="release/download"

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

if [ -z "$RUN_ID" ]; then
    echo "[2/4] 查找最新一次成功的构建 ..."
    RUN_ID=$(gh run list --repo "$REPO" --workflow build-windows.yml \
        --status success --limit 1 --json databaseId --jq '.[0].databaseId')
    if [ -z "$RUN_ID" ]; then
        echo "[error] 没有找到成功的构建。先去 Actions 页面手动触发一次。"
        exit 1
    fi
fi
echo "      run id = $RUN_ID"

ART_ID=$(gh api "repos/$REPO/actions/runs/$RUN_ID/artifacts" \
    --jq '.artifacts[] | select(.name=="PoE2AuxStation-windows-zip") | .id' | head -1)
if [ -z "$ART_ID" ]; then
    echo "[error] 没找到 PoE2AuxStation-windows-zip 产物"
    exit 1
fi

echo "[3/4] 下载产物 artifact $ART_ID （慢代理下可能需要几分钟）..."
mkdir -p "$WORK"
rm -f "$WORK/artifact.zip"
TOKEN=$(gh auth token)
curl -fL --retry 5 --retry-delay 3 --max-time 3600 \
    -H "Authorization: Bearer $TOKEN" \
    -H "Accept: application/vnd.github+json" \
    -o "$WORK/artifact.zip" \
    "https://api.github.com/repos/$REPO/actions/artifacts/$ART_ID/zip"

echo "      校验完整性 ..."
unzip -tq "$WORK/artifact.zip" >/dev/null

rm -rf "$WORK/extract"
mkdir -p "$WORK/extract"
(cd "$WORK/extract" && unzip -q "$WORK/artifact.zip")

ZIP="release/PoE2AuxStation-${VERSION}-win-x64.zip"
rm -f "$ZIP"
# CI 里已经打过一层 zip，这里再打一层会变成 zip-in-zip。
# 取 CI 产出的那个 zip，解开后重新按绿色版结构打一次。
STAGED=$(find "$WORK/extract" -maxdepth 2 -name "PoE2AuxStation-*-win-x64.zip" | head -1)
if [ -n "$STAGED" ]; then
    rm -rf "$WORK/green"
    mkdir -p "$WORK/green"
    (cd "$WORK/green" && unzip -q "$STAGED")
    (cd "$WORK/green" && zip -r -9 "$ROOT/$ZIP" PoE2AuxStation >/dev/null)
else
    (cd "$WORK/extract" && zip -r -9 "$ROOT/$ZIP" PoE2AuxStation >/dev/null)
fi

SIZE=$(du -h "$ZIP" | cut -f1)
echo "[4/4] 完成：$ZIP  ($SIZE)"
echo
echo "把 $ZIP 拷到 Windows 机器上解压，双击 PoE2AuxStation\\PoE2AuxStation.exe 即可。"
