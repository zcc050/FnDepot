#!/bin/bash
# 打包 OPC Agent：上游是 PyPI 包（Python + FastAPI Web UI），自身不提供镜像，
# 按飞牛 docker 项目形态部署 ollama + opc 两个服务（详见 compose.yaml.in 顶部说明）。
# 用法: bash apps/opc-agent/build.sh [--arch x86|arm]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"

APP=opc-agent
SRC="${ROOT}/apps/${APP}/src"
[ "$ARCH" = "x86" ] || { echo "opc-agent 目前只发 x86（ollama 镜像的 arm 形态未验证）" >&2; exit 2; }

read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${VER:-}" ] || { echo "取不到 opc-agent 最新版本（PyPI 查询失败？）" >&2; exit 1; }
PKG_VER="$(pkg_version "$APP" "$VER")"
PORT="$(python3 -c "import json;print(json.load(open('${ROOT}/apps/${APP}/app.json')).get('service_port','23081'))")"
OLLAMA_TAG="${OLLAMA_TAG:-0.40.22}"
echo "opc-agent ${VER} (${ARCH}) -> package ${PKG_VER}  [ollama ${OLLAMA_TAG}, port ${PORT}]"

mkdir -p "${SRC}/app/app"
python3 "${ROOT}/apps/${APP}/render_compose.py" \
    "${ROOT}/apps/${APP}/compose.yaml.in" "${SRC}/app/app/docker-compose.yaml" \
    "$VER" "$OLLAMA_TAG" "$PORT" "/var/apps/${APP}/var" || { echo "compose 渲染失败" >&2; exit 1; }

install -m 0755 "${ROOT}/apps/${APP}/boot.sh" "${SRC}/app/app/boot.sh"
# fnpack 要求包根（src/）直接有这两个图标，缺一个就 "Required file ICON.PNG is missing"
install -m 0644 "${ROOT}/apps/${APP}/ICON.PNG" "${SRC}/ICON.PNG"
install -m 0644 "${ROOT}/apps/${APP}/ICON_256.PNG" "${SRC}/ICON_256.PNG"

# 渲染结果必须能被 compose 解析（不需要 docker daemon）
if command -v docker >/dev/null 2>&1; then
    ( cd "${SRC}/app/app" && docker compose -f docker-compose.yaml config >/dev/null ) \
        || { echo "生成的 compose 语法有问题" >&2; exit 1; }
fi

set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" \
    "首次发布：跟进上游 ${VER}。ollama ${OLLAMA_TAG} + python:3.11-slim 装 opc-agent，首次启动装依赖并自动拉取 qwen2.5:3b；对话、模型与 DeepBrain 记忆全部落 NAS 本地，不依赖云端。" \
    "$PUBLISHED"
