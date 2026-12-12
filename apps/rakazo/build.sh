#!/bin/bash
# 打包 Rakazo：上游 elie222/rakazo 是 TypeScript 单体（api / worker / web / postgres / docker 沙箱），
# 官方自托管路径是 infra/compose/docker-compose.standalone.yml —— 面板贴一个 compose URL 就能跑，
# 首次启动由内置 secrets 服务自己生成密钥。这里把它改成飞牛能托管的 docker 项目：
#   - 命名卷换成 /var/apps/rakazo/var/<name> 宿主目录（跟着应用数据走，便于备份）
#   - 镜像 tag 钉到本次上游稳定版，不用 latest
#   - web 端口绑 0.0.0.0:${launcher_port}
# 用法: bash apps/rakazo/build.sh [--arch x86|arm]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"

APP=rakazo
SRC="${ROOT}/apps/${APP}/src"
[ "$ARCH" = "x86" ] || { echo "rakazo 目前只发 x86（上游镜像是多架构，arm 需实机验证）" >&2; exit 2; }

read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${TAG:-}" ] || { echo "取不到 rakazo 最新版本" >&2; exit 1; }
PKG_VER="$(pkg_version "$APP" "$VER")"
PORT="$(python3 -c "import json;print(json.load(open('${ROOT}/apps/${APP}/app.json')).get('service_port','23077'))")"
echo "rakazo ${VER} (${ARCH}) -> package ${PKG_VER}  [compose tag ${TAG}, port ${PORT}]"

COMPOSE_URL="https://raw.githubusercontent.com/elie222/rakazo/${TAG}/infra/compose/docker-compose.standalone.yml"
COMPOSE_SRC="$(cache_dir ${APP})/docker-compose.standalone.${TAG}.yml"

# 下载上游 compose（带重试 + 镜像兜底，github 出口不稳）
if [ ! -s "$COMPOSE_SRC" ]; then
    mkdir -p "$(dirname "$COMPOSE_SRC")"
    ok=0
    for i in 1 2 3; do
        url="$COMPOSE_URL"
        [ "$i" -ge 2 ] && url="https://gh-proxy.com/${COMPOSE_URL}"
        if curl -fsSL --connect-timeout 20 --max-time 120 -o "${COMPOSE_SRC}.tmp" "$url"; then
            mv "${COMPOSE_SRC}.tmp" "$COMPOSE_SRC"; ok=1; break
        fi
        echo "  下载 compose 失败（第 $i 轮），重试" >&2
        sleep 3
    done
    [ "$ok" = "1" ] || { echo "取不到上游 compose: $COMPOSE_URL" >&2; exit 1; }
fi

mkdir -p "${SRC}/app/app"
python3 "${ROOT}/apps/${APP}/patch_compose.py" \
    "$COMPOSE_SRC" "${SRC}/app/app/docker-compose.yaml" \
    "$TAG" "$PORT" "/var/apps/${APP}/var" || { echo "compose 改写失败" >&2; exit 1; }

# 改写结果必须能被 compose 解析（不需要 docker daemon）
if command -v docker >/dev/null 2>&1; then
    ( cd "${SRC}/app/app" && docker compose -f docker-compose.yaml config >/dev/null ) \
        || { echo "生成的 compose 语法有问题" >&2; exit 1; }
fi

set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" \
    "首次发布：跟进上游 ${VER}（compose tag ${TAG}）。以飞牛 docker 项目方式部署 api / worker / web / postgres / 沙箱 supervisor，数据与密钥落在应用数据目录；首次启动会拉取镜像并自行生成密钥。模型需在安装后在应用内配置。" \
    "$PUBLISHED"
