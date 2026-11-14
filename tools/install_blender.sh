#!/usr/bin/env bash
# 安装官方 Blender（macOS arm64 便携版）到 tools/blender/Blender.app
# 无需登录、无需系统安装权限；只在工作区内解压/复制。
# 用法: bash tools/install_blender.sh [版本] [架构]
#   bash tools/install_blender.sh 4.5.9 macos-arm64
set -euo pipefail

VERSION="${1:-4.5.9}"
ARCH="${2:-macos-arm64}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DL_DIR="$ROOT/.cache/downloads"
DMG="$DL_DIR/blender-$VERSION-$ARCH.dmg"
MNT="$ROOT/.cache/blender-mnt"
DEST="$ROOT/tools/blender"
URL="https://download.blender.org/release/Blender${VERSION%.*}/blender-$VERSION-$ARCH.dmg"

echo "[install_blender] version=$VERSION arch=$ARCH"
echo "[install_blender] url=$URL"
mkdir -p "$DL_DIR" "$DEST"

if [ ! -f "$DMG" ]; then
  echo "[install_blender] downloading -> $DMG"
  curl -fL --retry 3 --max-time 3600 -o "$DMG" "$URL"
fi

echo "[install_blender] sha256: $(shasum -a 256 "$DMG" | awk '{print $1}')  ($DMG)"

# 官方 sha256（若官方发布 .sha256 清单则比对，缺失时打印警告）
SHA_URL="https://download.blender.org/release/Blender${VERSION%.*}/blender-$VERSION.sha256"
if curl -fsL --max-time 60 -o "$DL_DIR/blender-$VERSION.sha256" "$SHA_URL" 2>/dev/null; then
  EXPECTED="$(grep -E "blender-$VERSION-$ARCH\.dmg" "$DL_DIR/blender-$VERSION.sha256" | awk '{print $1}' | head -1 || true)"
  ACTUAL="$(shasum -a 256 "$DMG" | awk '{print $1}')"
  if [ -n "${EXPECTED:-}" ] && [ "$EXPECTED" = "$ACTUAL" ]; then
    echo "[install_blender] sha256 与官方清单一致: $ACTUAL"
  else
    echo "[install_blender] WARN: 官方 sha256 清单未比对成功 (expected=${EXPECTED:-none} actual=$ACTUAL)"
  fi
else
  echo "[install_blender] WARN: 官方 sha256 清单不可用，已记录本地 sha256"
fi

# 挂载点必须放在工作区内，避免沙箱拒绝写入 /Volumes
mkdir -p "$MNT"
if ! mount | grep -q "on $MNT "; then
  hdiutil attach -nobrowse -readonly -mountpoint "$MNT" "$DMG"
fi
cleanup() {
  if mount | grep -q "on $MNT "; then
    hdiutil detach "$MNT" -quiet || true
  fi
}
trap cleanup EXIT

APP_SRC="$MNT/Blender.app"
[ -d "$APP_SRC" ] || APP_SRC="$(find "$MNT" -maxdepth 2 -name 'Blender.app' -print -quit)"
[ -n "$APP_SRC" ] && [ -d "$APP_SRC" ] || { echo "[install_blender] ERROR: dmg 内未找到 Blender.app" >&2; exit 1; }

echo "[install_blender] copying $APP_SRC -> $DEST/"
rm -rf "$DEST/Blender.app"
# ditto 保留符号链接/权限（比 cp -R 更适合 .app）
ditto "$APP_SRC" "$DEST/Blender.app"

# 去掉隔离属性，并自签名以通过 macOS 本地校验；失败不致命
xattr -dr com.apple.quarantine "$DEST/Blender.app" 2>/dev/null || true
codesign --force --deep --sign - "$DEST/Blender.app" 2>/dev/null || true

BIN="$DEST/Blender.app/Contents/MacOS/Blender"
chmod +x "$BIN" 2>/dev/null || true
echo "[install_blender] verify:"
"$BIN" -b --version 2>&1 | head -5
echo "[install_blender] done. bin=$BIN"
