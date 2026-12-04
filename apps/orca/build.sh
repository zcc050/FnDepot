#!/bin/bash
# 打包 Orca：上游 stablyai/orca 提供无头运行时 orca-server-linux-{x64,arm64}.tar.gz（自带 node）。
# 用法: bash apps/orca/build.sh [--arch x86|arm]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"

APP=orca
SRC="${ROOT}/apps/${APP}/src"
read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${TAG:-}" ] || { echo "取不到 orca 最新稳定版" >&2; exit 1; }
SLUG="linux-x64"
is_arm && SLUG="linux-arm64"
ASSET="orca-server-${SLUG}.tar.gz"
# 上游版本（VER）与包版本（PKG_VER）分开：包内改动靠 pkg_revision 让飞牛看到升级
PKG_VER="$(pkg_version "$APP" "$VER")"
echo "orca ${VER} (${ARCH}) -> package ${PKG_VER}"

TGZ="$(cache_dir ${APP})/${ASSET}"
download "https://github.com/stablyai/orca/releases/download/${TAG}/${ASSET}" "$TGZ"
DIR="orca-server-${VER}-${SLUG}"
rm -rf "${SRC}/app/server/orca" "${SRC}/app/server/${DIR}"
mkdir -p "${SRC}/app/server"
tar -xzf "$TGZ" -C "${SRC}/app/server"
[ -d "${SRC}/app/server/${DIR}" ] || { echo "解包后没找到 ${DIR}" >&2; exit 1; }
mv "${SRC}/app/server/${DIR}" "${SRC}/app/server/orca"
chmod 755 "${SRC}/app/server/orca/bin/orca-ide"

set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" "跟进上游 ${VER}：Orca 远程运行时（Claude Code / Codex Agent 会话跑在 NAS 上，桌面与手机 App 配对连接），详见 https://github.com/stablyai/orca/releases/tag/${TAG}" "$PUBLISHED"
