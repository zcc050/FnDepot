#!/bin/bash
# 打包短剧猫（ShortDramaCat）——短剧盒（ShortDramaBox）的无头蜂巢服务端。
# 上游 kiroswu/hongguo-shortdramabox 的 Release 直接提供 Linux 单文件静态二进制
# （自带 Web 前端与运行时，不依赖 glibc/Node/容器），x86_64 与 aarch64 各一份。
# 用法: bash apps/shortdramacat/build.sh [--arch x86|arm]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"

APP=shortdramacat
SRC="${ROOT}/apps/${APP}/src"
read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${TAG:-}" ] || { echo "取不到 shortdramacat 最新版本" >&2; exit 1; }
# 上游更新快，可选 PIN_VERSION 锁住一个已验证的版本
if [ -n "${PIN_VERSION:-}" ]; then
    VER="$PIN_VERSION"; TAG="v${PIN_VERSION}"; PUBLISHED="$(date -Iseconds)"
    echo "  pinned to ${VER}"
fi
PKG_VER="$(pkg_version "$APP" "$VER")"
if is_arm; then
    ASSET="ShortDramaCat-v${VER}-aarch64-linux"
else
    ASSET="ShortDramaCat-v${VER}-x86_64-linux"
fi
echo "shortdramacat ${VER} (${ARCH}) -> package ${PKG_VER}  [${ASSET}]"

BIN="$(cache_dir ${APP})/${ASSET}"
download "https://github.com/kiroswu/hongguo-shortdramabox/releases/download/${TAG}/${ASSET}" "$BIN"
[ -s "$BIN" ] || { echo "下载失败: ${ASSET}" >&2; exit 1; }

rm -rf "${SRC}/app/server"
mkdir -p "${SRC}/app/server"
install -m 755 "$BIN" "${SRC}/app/server/shortDramaCat"
printf '%s\n' "$VER" > "${SRC}/app/server/VERSION"
# 本机（x86_64）构建时顺手自检：二进制能跑、版本对得上；arm 包在 x86 构建机上跑不了，跳过
if [ "$ARCH" = x86 ]; then
    GOT="$("${SRC}/app/server/shortDramaCat" --version 2>&1 | head -1)"
    case "$GOT" in *"$VER"*) ;; *) echo "短剧猫二进制版本自检失败: ${GOT}" >&2; exit 1 ;; esac
fi

set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" \
    "首次发布：跟进上游 ${VER} 的 ShortDramaCat（短剧猫）无头蜂巢服务端，自带 Web 前端与运行时的单文件二进制；在 NAS 后台运行，局域网浏览器直接看剧，默认端口 23093，数据存于应用数据目录。" \
    "$PUBLISHED"
