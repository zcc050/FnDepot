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
publish "$APP" "$PKG_VER" "Varin ${VER}：官方 Docker 镜像飞牛封装；换用 Varin 官方图标，compose 对齐上游(extra_hosts/stop_grace_period)。注意：Varin 前端按根 Origin 写死绝对路径，应用中心 /app/varin/ 子路径打开会白屏，请用 http://设备IP:3000 访问" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
