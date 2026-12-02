#!/bin/bash
# 打包 varin：飞牛 docker 应用，运行时由应用中心按 app/docker/docker-compose.yaml 拉起
# 官方镜像 ghcr.io/astrmira/varin（公开，含 linux/amd64）。用法: bash apps/varin/build.sh [--arch x86|arm]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"
APP=varin
SRC="${ROOT}/apps/${APP}/src"
VER="${VARIN_VERSION:-0.9.58}"
PKG_VER="$(pkg_version "$APP" "$VER")"
echo "varin ${VER} (${ARCH}) -> package ${PKG_VER}"
set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" "Varin ${VER}：官方 Docker 镜像 ghcr.io/astrmira/varin 的飞牛封装；修复安装后「状态操作不支持」（补齐 service_port/checkport/ctl_stop 与 ui 端口控制）" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
