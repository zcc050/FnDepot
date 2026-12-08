#!/bin/bash
# 打包 AgentHub：上游源码 + 自带 Node 运行时 + npm（harness 安装需要）
# 用法: bash apps/agenthub/build.sh [--arch x86|arm]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"
APP=agenthub
SRC="${ROOT}/apps/${APP}/src"
CACHE="$(cache_dir ${APP})"
read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${TAG:-}" ] || { echo "取不到 agenthub 版本" >&2; exit 1; }
echo "agenthub ${VER} (${ARCH}) tag=${TAG}"
ASSET="agenthub-${VER}.tar.gz"
TGZ="${CACHE}/${ASSET}"
download "https://github.com/zcc050/agenthub/archive/refs/tags/${TAG}.tar.gz" "$TGZ"
gzip -t "$TGZ" || { echo "不是有效 tar.gz" >&2; exit 1; }
NODE_VER="${NODE_VER:-24.22.3}"
if is_arm; then NSLUG="linux-arm64"; else NSLUG="linux-x64"; fi
NTGZ="${CACHE}/node-v${NODE_VER}-${NSLUG}.tar.xz"
if [ ! -s "$NTGZ" ]; then
  curl -fsSL --retry 3 --connect-timeout 30 -m 600 \
    "https://registry.npmmirror.com/-/binary/node/v${NODE_VER}/node-v${NODE_VER}-${NSLUG}.tar.xz" -o "${NTGZ}.tmp" && mv -f "${NTGZ}.tmp" "$NTGZ"
fi
[ -s "$NTGZ" ] || { echo "Node 下载失败" >&2; exit 1; }
NPM_VER="${NPM_VER:-12.2.3}"
NPMTGZ="${CACHE}/npm-${NPM_VER}.tgz"
if [ ! -s "$NPMTGZ" ]; then
  curl -fsSL --retry 3 --connect-timeout 30 -m 300 "https://registry.npmmirror.com/npm/-/npm-${NPM_VER}.tgz" -o "${NPMTGZ}.tmp" && mv -f "${NPMTGZ}.tmp" "$NPMTGZ"
fi
[ -s "$NPMTGZ" ] || { echo "npm 下载失败" >&2; exit 1; }
rm -rf "${SRC}/app/server/agenthub" "${SRC}/app/server/node-bin" "${SRC}/app/server/npm"
mkdir -p "${SRC}/app/server"
tar -xzf "$TGZ" -C "${SRC}/app/server"
TOP="$(tar -tzf "$TGZ" | sed -n "1p" | cut -d/ -f1)"
mv "${SRC}/app/server/${TOP}" "${SRC}/app/server/agenthub"
TMPN="${CACHE}/node-extract-${NODE_VER}-${NSLUG}"
rm -rf "$TMPN"; mkdir -p "$TMPN"
tar -xJf "$NTGZ" -C "$TMPN"
mv "$TMPN"/node-v*/bin/node "${SRC}/app/server/node-bin"
rm -rf "$TMPN"
mkdir -p "${SRC}/app/server/npm"
tar -xzf "$NPMTGZ" -C "${SRC}/app/server/npm" --strip-components=1
rm -rf "${SRC}/app/server/npm/man" "${SRC}/app/server/npm/docs"
PKG_VER="$(pkg_version "$APP" "$VER")"
set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" "AgentHub ${VER}：一键安装 Harness、安全插件市场、移动端工作台、任务委派与协作。" "$PUBLISHED"
