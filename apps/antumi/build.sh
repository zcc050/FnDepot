#!/bin/bash
# 打包 Antumi 远程后端：上游 flyhero/antumi 只有桌面安装包，后端包（linux-backend）在其 AppImage 里。
# 本应用把它取出来预置到 NAS 上，并提供一个「连接说明 + 自检」页。用法: bash apps/antumi/build.sh [--arch x86]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"
[ "$ARCH" = "x86" ] || { echo "antumi 上游只发布 x86_64 安装包，暂不支持 ${ARCH}" >&2; exit 1; }

APP=antumi
SRC="${ROOT}/apps/${APP}/src"
read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${TAG:-}" ] || { echo "取不到 antumi 最新版" >&2; exit 1; }
PKG_VER="$(pkg_version "$APP" "$VER")"
echo "antumi ${VER} (${ARCH}) -> package ${PKG_VER}"

APPIMG="Antumi-${VER}-linux-x86_64.AppImage"
BIN="$(cache_dir ${APP})/${APPIMG}"
download "https://github.com/flyhero/antumi/releases/download/${TAG}/${APPIMG}" "$BIN"
chmod +x "$BIN"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/antumi-build.XXXX")"
trap 'rm -rf "$WORK"' EXIT
( cd "$WORK" && "$BIN" --appimage-extract 'resources/linux-backend/*' >/dev/null 2>&1 ) || { echo "AppImage 解包失败" >&2; exit 1; }
TARBALL="$(find "$WORK/squashfs-root/resources/linux-backend" -name 'backend-linux-x64.tar.gz' | head -1)"
[ -f "$TARBALL" ] || { echo "AppImage 里没找到 backend-linux-x64.tar.gz" >&2; exit 1; }

rm -rf "${SRC}/app/server"; mkdir -p "${SRC}/app/server"
cp -f "$TARBALL" "${SRC}/app/server/"
echo "  后端包 $(du -h "$TARBALL" | cut -f1)"

# 图标：AppImage 的 .DirIcon 是软链，需要按目标路径一起解出来
mkdir -p "$WORK/icons"
( cd "$WORK/icons" && "$BIN" --appimage-extract 'usr/share/icons' >/dev/null 2>&1 ) || true
ICON_SRC="$(find "$WORK/icons/squashfs-root/usr/share/icons" -name '*.png' 2>/dev/null | sort -r | head -1 || true)"
[ -n "$ICON_SRC" ] || ICON_SRC="$WORK/icons/squashfs-root/.DirIcon"
if [ -f "$ICON_SRC" ] && command -v ffmpeg >/dev/null 2>&1; then
    ffmpeg -y -loglevel error -i "$ICON_SRC" -vf scale=512:512:flags=lanczos "${SRC}/ICON.PNG"
    ffmpeg -y -loglevel error -i "$ICON_SRC" -vf scale=256:256:flags=lanczos "${SRC}/ICON_256.PNG"
    ffmpeg -y -loglevel error -i "$ICON_SRC" -vf scale=256:256:flags=lanczos "${SRC}/app/ui/images/icon_256.png"
    ffmpeg -y -loglevel error -i "$ICON_SRC" -vf scale=64:64:flags=lanczos "${SRC}/app/ui/images/icon_64.png"
    cp -f "${SRC}/ICON.PNG" "${ROOT}/apps/${APP}/ICON.PNG"
    cp -f "${SRC}/ICON_256.PNG" "${ROOT}/apps/${APP}/ICON_256.PNG"
    echo "  图标 <- $(basename "$ICON_SRC")"
else
    echo "  WARN 没拿到图标" >&2; exit 1
fi

set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" "跟进上游 ${VER}：为 Antumi 桌面端的 SSH 远程模式预置官方后端包，并提供连接说明与自检页（SSH / linger / Node），详见 https://github.com/flyhero/antumi/releases/tag/${TAG}" "$PUBLISHED"
