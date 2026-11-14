#!/usr/bin/env bash
# 安装 Vengi vengi-voxconvert（macOS arm64 官方 GitHub Release）到 tools/vengi/
# 无需登录；只在工作区内下载/解压。用法:
#   bash tools/install_vengi.sh [版本]
# 默认版本 v0.6.0（2026-09-19 发布）。
set -euo pipefail

VERSION="${1:-0.6.0}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DL_DIR="$ROOT/.cache/downloads"
DEST="$ROOT/tools/vengi"
ASSET="mac-voxconvert.zip"
URL="https://github.com/vengi-voxel/vengi/releases/download/v${VERSION}/${ASSET}"
ZIP="$DL_DIR/mac-voxconvert-v${VERSION}.zip"

echo "[install_vengi] version=$VERSION"
echo "[install_vengi] url=$URL"
mkdir -p "$DL_DIR" "$DEST"

if [ ! -f "$ZIP" ]; then
  echo "[install_vengi] downloading -> $ZIP"
  curl -fL --retry 3 --max-time 1800 -o "$ZIP" "$URL"
fi
echo "[install_vengi] sha256: $(shasum -a 256 "$ZIP" | awk '{print $1}')  ($ZIP)"

unzip -oq "$ZIP" -d "$DEST"
BIN="$DEST/voxconvert/vengi-voxconvert.app/Contents/MacOS/vengi-voxconvert"
if [ ! -f "$BIN" ]; then
  BIN="$(find "$DEST" -name 'vengi-voxconvert' -type f -perm -u+x -print -quit)"
fi
[ -n "$BIN" ] && [ -f "$BIN" ] || { echo "[install_vengi] ERROR: 解压后未找到 voxconvert 可执行文件" >&2; exit 1; }

chmod +x "$BIN"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true

echo "[install_vengi] verify:"
"$BIN" --version 2>&1 | tail -1
echo "[install_vengi] done. bin=$BIN"
