#!/bin/bash
# 打包 OPC Agent（catex-lab/opc-agent）。
#
# 上游是 Electron 桌面应用，但内置 server/index.ts（Express，同进程托管前端），
# 所以按 Web 形态打包，不起 Electron、不用 noVNC：
#   vite build 前端 → dist/
#   esbuild 把 server 打成单文件 CJS（packages=external，依赖从 node_modules 解析）
#   生产依赖 + 包内 node 22 运行时
# cmd/main 起两个进程：server 只绑 127.0.0.1，反代 proxy.mjs 对外并在响应头放宽 CSP。
#
# 用法: bash apps/opc-agent/build.sh [--arch x86|arm]
#       SKIP_BUILD=1 复用已组装的 src/app（只重打 fpk）；FORCE_NPM=1 强制重装依赖
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"

APP=opc-agent
SRC="${ROOT}/apps/${APP}/src"
[ "$ARCH" = "x86" ] || { echo "opc-agent 目前只发 x86（上游 release 只提供 x64）" >&2; exit 2; }

read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${VER:-}" ] || { echo "取不到 opc-agent 最新版本" >&2; exit 1; }
PKG_VER="$(pkg_version "$APP" "$VER")"
PORT="$(python3 -c "import json;print(json.load(open('${ROOT}/apps/${APP}/app.json')).get('service_port','23081'))")"
NODE_VER="${NODE_VER:-22.20.0}"
CACHE="$(cache_dir "${APP}")"
WORK="${CACHE}/build-${VER}"
TGZ="${CACHE}/opc-agent-${VER}.tar.gz"
NODE_TGZ="${CACHE}/node-v${NODE_VER}-linux-x64.tar.gz"

echo "opc-agent ${VER} (${ARCH}) -> package ${PKG_VER}  [node ${NODE_VER}, port ${PORT}]"
# 本机 7890 代理对 github 有效，但对 nodejs.org / npmmirror 反而是 SSL 断连：
# GitHub 相关保留代理，npm 与 node 下载显式 env -u 掉代理变量。

if [ "${SKIP_BUILD:-0}" = "1" ] && [ -f "${SRC}/app/server.cjs" ] && [ -x "${SRC}/app/runtime/bin/node" ]; then
    echo "  复用已组装的 src/app（SKIP_BUILD=1）"
else
    # 1) 源码（codeload tar.gz 比 clone 省，且能走 github 镜像兜底）
    if [ ! -d "$WORK" ] || [ "${FORCE_FETCH:-0}" = "1" ]; then
        download "https://codeload.github.com/catex-lab/opc-agent/tar.gz/refs/tags/${TAG}" "$TGZ"
        rm -rf "$WORK"
        mkdir -p "$WORK"
        tar -xzf "$TGZ" -C "$WORK" --strip-components=1
    fi

    # 2) 构建期依赖（vite / esbuild）——注意 NODE_ENV=production 会让 npm 跳过 devDeps
    if [ ! -d "${WORK}/node_modules" ] || [ "${FORCE_NPM:-0}" = "1" ]; then
        ( cd "$WORK" && env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY NODE_ENV=development npm ci --ignore-scripts --include=dev --no-audit --no-fund ) \
            || { echo "构建期依赖安装失败" >&2; exit 1; }
    fi

    # 3) 前端
    ( cd "$WORK" && NODE_ENV=production ./node_modules/.bin/vite build ) \
        || { echo "前端构建失败" >&2; exit 1; }
    [ -f "${WORK}/dist/index.html" ] || { echo "前端产物缺 dist/index.html" >&2; exit 1; }

    # 4) server 单文件（CJS）
    ( cd "$WORK" && ./node_modules/.bin/esbuild server/index.ts --bundle --platform=node \
        --target=node22 --format=cjs --packages=external \
        --outfile=build-out/server.cjs --log-level=error ) \
        || { echo "server bundle 失败" >&2; exit 1; }

    # 5) 运行时依赖（生产）
    mkdir -p "${SRC}/app"
    cp "${WORK}/package.json" "${WORK}/package-lock.json" "${SRC}/app/"
    if [ ! -d "${SRC}/app/node_modules" ] || [ "${FORCE_NPM:-0}" = "1" ]; then
        rm -rf "${SRC}/app/node_modules"
        ( cd "${SRC}/app" && env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY NODE_ENV=production npm ci --omit=dev --ignore-scripts --no-audit --no-fund ) \
            || { echo "运行时依赖安装失败" >&2; exit 1; }
    fi
    # 飞牛是 glibc 发行版，musl 版 Claude CLI（约 390MB）永远用不到
    rm -rf "${SRC}/app/node_modules/@anthropic-ai/claude-agent-sdk-linux-x64-musl"

    # 6) 产物入包
    rm -rf "${SRC}/app/dist"
    cp -a "${WORK}/dist" "${SRC}/app/dist"
    cp "${WORK}/build-out/server.cjs" "${SRC}/app/server.cjs"
    cp "${ROOT}/apps/${APP}/start.cjs" "${SRC}/app/start.cjs"
    cp "${ROOT}/apps/${APP}/proxy.mjs" "${SRC}/app/proxy.mjs"
    chmod 755 "${SRC}/app/start.cjs"

    # 7) 包内 node 运行时（必须放 app/ 下：fnpack 只把 app/ 的内容装到安装根）
    if [ ! -f "$NODE_TGZ" ]; then
        # download 是 shell 函数，不能套 env；用变量前缀清空代理（对函数内的 curl 生效）
        NO_PROXY="*" http_proxy= https_proxy= HTTP_PROXY= HTTPS_PROXY= \
            download "https://nodejs.org/dist/v${NODE_VER}/node-v${NODE_VER}-linux-x64.tar.gz" "$NODE_TGZ"
    fi
    rm -rf "${SRC}/app/runtime"
    mkdir -p "${SRC}/app/runtime"
    tar -xzf "$NODE_TGZ" -C "${SRC}/app/runtime" --strip-components=1
    "${SRC}/app/runtime/bin/node" -v >/dev/null || { echo "包内 node 不可执行" >&2; exit 1; }
fi

# 8) 图标（fnpack 要求包根直接有这两个）
install -m 0644 "${ROOT}/apps/${APP}/ICON.PNG" "${SRC}/ICON.PNG"
install -m 0644 "${ROOT}/apps/${APP}/ICON_256.PNG" "${SRC}/ICON_256.PNG"

set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" \
    "跟进上游 ${VER}：Electron 桌面版改成的 Web 版（vite 前端 + esbuild 打的 server 单文件 + 生产依赖 + 包内 node ${NODE_VER}）。服务只绑回环，由反代对外并在响应头放宽 frame-ancestors，飞牛桌面里可直接用 iframe 打开；对话、账号与知识库全部落本机。" \
    "$PUBLISHED"
