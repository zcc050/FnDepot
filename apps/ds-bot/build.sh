#!/bin/bash
# 打包 DS Bot：上游 Fei2411/DS-Bot 是 dsh 插件（npm 包 ds-bot），NAS 上唯一官方部署路径是
# 自带 Node 的 Docker 镜像。这里改成原生包：Node 运行时 + 定版 dsh + 已装好插件的
# DSH_HOME 模板全部打进 app/server，首次启动不联网（只有调模型 API 才需要）。
# 用法: bash apps/ds-bot/build.sh [--arch x86|arm]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"

APP=ds-bot
SRC="${ROOT}/apps/${APP}/src"
CACHE="$(cache_dir ${APP})"

# ds-bot 对 dsh 内部包声明了 peer 依赖，版本必须与所装 dsh 成对，否则启动即崩。
# 0.4.x 起 ds-bot 的 peer 扩到 12 个（新增 schemastery / dsh-fs-patch / dsh-ptc-runtime /
# dsh-sandbox-policy / dsh-tool-executor-ptc / dsh-tool-executor-native），且 computer-use
# 走动态 import('@deepseek-ai/dsh-computer-use') 与平台 provider 包——这些在 rc.1 里没有，
# 装上就是「computer use 一开就报 missing」。所以这里钉 rc.5（ds-bot 0.4.x 官方 pin）。
DSH_VERSION="${DSH_VERSION:-0.2.2-rc.5}"
DSBOT_BUNDLE_CUA_NATIVE="${DSBOT_BUNDLE_CUA_NATIVE:-0}"
case "$DSBOT_BUNDLE_CUA_NATIVE" in 0|1) ;; *) echo "DSBOT_BUNDLE_CUA_NATIVE 只能是 0 或 1" >&2; exit 2 ;; esac
NODE_VERSION="${NODE_VERSION:-24.22.3}"
PNPM_VERSION="${PNPM_VERSION:-10.14.0}"
# 国内直连 npmjs 慢，默认走镜像；要发官方源就 NPM_REGISTRY=https://registry.npmjs.org/
NPM_REGISTRY="${NPM_REGISTRY:-https://registry.npmmirror.com/}"

NODEBASE="https://registry.npmmirror.com/-/binary/node"
NODESLUG="linux-x64"; is_arm && NODESLUG="linux-arm64"
NODE_ARCHIVE="node-v${NODE_VERSION}-${NODESLUG}.tar.xz"

# ── 上游版本：取 npm 上的最新稳定版 ──
REPO_JSON="$(curl -fsSL --retry 3 --connect-timeout 30 "${NPM_REGISTRY}ds-bot")"
read -r VER PUBLISHED <<<"$(printf '%s' "$REPO_JSON" | python3 -c '
import json, sys
d = json.load(sys.stdin)
import os
v = os.environ.get("DSBOT_VERSION") or d["dist-tags"]["latest"]
if v not in d["versions"]: raise SystemExit("requested DS Bot version not found")
print(v, d.get("time", {}).get(v, ""))
')"
[ -n "${VER:-}" ] || { echo "取不到 ds-bot 最新版本" >&2; exit 1; }
PKG_VER="$(pkg_version "$APP" "$VER")"
echo "ds-bot ${VER} (${ARCH}) -> package ${PKG_VER}  [dsh ${DSH_VERSION}, node ${NODE_VERSION}]"

rm -rf "${SRC}/app/server"
S="${SRC}/app/server"
mkdir -p "${S}/bin" "${S}/ds-bot"

# 1. Node 运行时（nodejs.org 在本机 TLS 会断，走镜像）
NTGZ="${CACHE}/${NODE_ARCHIVE}"
download "${NODEBASE}/v${NODE_VERSION}/${NODE_ARCHIVE}" "$NTGZ"
tar -xJf "$NTGZ" -C "${CACHE}"
NBIN="${CACHE}/node-v${NODE_VERSION}-${NODESLUG}/bin/node"
[ -x "$NBIN" ] || { echo "解包后找不到 node: $NBIN" >&2; exit 1; }
cp "$NBIN" "${S}/bin/node"
chmod 755 "${S}/bin/node"
# Bundled pnpm delegates commands it does not implement (e.g. `pnpm view`) to the
# npm CLI, and dsh's plugin manager runs `npm view <pkg>` to fetch plugin metadata.
# The node tarball ships npm; copy it in or plugin install dies with
# `spawnSync npm ENOENT`. (17MB; needed for in-app plugin management.)
NODEDIST="${CACHE}/node-v${NODE_VERSION}-${NODESLUG}"
if [ -d "${NODEDIST}/lib/node_modules/npm" ]; then
    mkdir -p "${S}/lib/node_modules"
    cp -a "${NODEDIST}/lib/node_modules/npm" "${S}/lib/node_modules/npm"
    ln -sfn ../lib/node_modules/npm/bin/npm-cli.js "${S}/bin/npm"
    ln -sfn ../lib/node_modules/npm/bin/npx-cli.js "${S}/bin/npx"
else
    echo "WARN: node dist npm not found; plugin manager may fail to resolve plugins" >&2
fi

# 2. dsh 本体（含 90 个依赖）
echo "  npm install @deepseek-ai/dsh@${DSH_VERSION}"
mkdir -p "${S}"
( cd "${S}" && "${CACHE}/node-v${NODE_VERSION}-${NODESLUG}/bin/npm" init -y >/dev/null 2>&1 \
  && NPM_CONFIG_CACHE="${CACHE}/npm" "${CACHE}/node-v${NODE_VERSION}-${NODESLUG}/bin/npm" \
       install "@deepseek-ai/dsh@${DSH_VERSION}" --registry "$NPM_REGISTRY" \
       --omit=dev --no-audit --no-fund ) >/dev/null || { echo "dsh 安装失败" >&2; exit 1; }
# 2c. Polyfill AbortSignal.any/timeout AND Promise.withResolvers into the served index.html <head>. The dsh
# web client (api-gateway client.browser.js) calls AbortSignal.any for streaming RPC;
# older browsers / fnOS webviews (Chrome<116, Safari<17.4, FF<124) lack it, so actions
# like "add workspace" fail with 'AbortSignal.any is not a function'. This shim runs
# before the deferred module bundles and is a no-op on modern browsers.
IDX="${S}/node_modules/@deepseek-ai/dsh-web-frontend/dist/index.html"
if [ -f "$IDX" ]; then
python3 - "$IDX" <<'PYEOF'
import sys
p=sys.argv[1]; s=open(p,encoding='utf-8').read()
if 'data-dsh-es2024-polyfill' not in s:
    poly='<script data-dsh-es2024-polyfill>(function(){try{if(typeof AbortSignal!=="undefined"){if(typeof AbortSignal.any!=="function"){AbortSignal.any=function(list){var c=new AbortController();try{for(var i=0;i<list.length;i++){var sig=list[i];if(!sig)continue;if(sig.aborted){c.abort(sig.reason);return c.signal;}(function(s){s.addEventListener("abort",function(){c.abort(s.reason);},{once:true});})(sig);}}catch(e){}return c.signal;};}if(typeof AbortSignal.timeout!=="function"){AbortSignal.timeout=function(ms){var c=new AbortController();setTimeout(function(){try{c.abort(new DOMException("TimeoutError","TimeoutError"));}catch(e){c.abort();}},ms);return c.signal;};}}if(typeof Promise.withResolvers!=="function"){Promise.withResolvers=function(){var resolve,reject;var promise=new Promise(function(res,rej){resolve=res;reject=rej;});return {promise:promise,resolve:resolve,reject:reject};};}}catch(e){}})();</script>'
    s=s.replace('<head>','<head>'+poly,1); open(p,'w',encoding='utf-8').write(s); print('  injected ES2024 polyfills (AbortSignal.any/timeout, Promise.withResolvers)')
else:
    print('  ES2024 polyfills already present')
PYEOF
fi

# 2b. primitives 是浏览器 bootstrap 的 seed，不需要服务端补装。
# computer-use registry 由 rc.5 的 cua-bundle 提供；原生桌面 driver 仅按需装，
# NAS 通常无桌面，不把“包安装成功”冒充 computer-use 可用。
if [ "${DSBOT_BUNDLE_CUA_NATIVE:-0}" = 1 ]; then
    NPM_CONFIG_CACHE="${CACHE}/npm" "${CACHE}/node-v${NODE_VERSION}-${NODESLUG}/bin/npm" \
        install --prefix "${S}" --save-exact \
        "@deepseek-ai/dsh-experimental-computer-use-cua-driver-native@${DSH_VERSION}" \
        --registry "$NPM_REGISTRY" --omit=dev --no-audit --no-fund
fi

# 3. dsh 的插件管理会直接调 pnpm，别指望 NAS 上装过
echo "  bundling pnpm ${PNPM_VERSION}"
NPM_CONFIG_CACHE="${CACHE}/npm" "${CACHE}/node-v${NODE_VERSION}-${NODESLUG}/bin/npm" \
    install --global --prefix "$S" "pnpm@${PNPM_VERSION}" --registry "$NPM_REGISTRY" \
    --omit=dev --no-audit --no-fund >/dev/null || { echo "pnpm 安装失败" >&2; exit 1; }

cat > "${S}/bin/dsh" <<'EOF'
#!/bin/bash
BIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "${BIN_DIR}/.." && pwd)"
export PATH="${BIN_DIR}:${PATH}"
exec "${BIN_DIR}/node" "${APP_DIR}/node_modules/@deepseek-ai/dsh/lib/bin.js" "$@"
EOF
chmod 755 "${S}/bin/dsh"

# 4. 插件 tarball + 预先装好插件的 DSH_HOME 模板（等价于上游 Dockerfile 的构建阶段）
echo "  pack ds-bot@${VER}"
NPM_CONFIG_CACHE="${CACHE}/npm" "${CACHE}/node-v${NODE_VERSION}-${NODESLUG}/bin/npm" \
    pack "ds-bot@${VER}" --registry "$NPM_REGISTRY" --pack-destination "${S}/ds-bot" >/dev/null
mv "${S}/ds-bot"/ds-bot-*.tgz "${S}/ds-bot/ds-bot.tgz"

echo "  seeding DSH_HOME template"
rm -rf "${CACHE}/dsh-template"
DSH_HOME="${CACHE}/dsh-template" PATH="${S}/bin:${PATH}" \
    "${S}/bin/dsh" plugin --profile web add "${S}/ds-bot/ds-bot.tgz" >/dev/null 2>&1 \
    || { echo "插件装载失败" >&2; exit 1; }
[ -d "${CACHE}/dsh-template/profiles/web" ] || { echo "profile 目录没生成" >&2; exit 1; }
# pnpm 的操作日志对运行没用，纯占体积
find "${CACHE}/dsh-template" -type d -name 'operation-*' -exec rm -rf {} + 2>/dev/null || true
# 4b. 稳定的 profile-relative tarball 路径；launcher 管理 symlink，换卷也不失效。
python3 - "${CACHE}/dsh-template/profiles/web" <<'PYEOF'
import pathlib, re, sys
prof = pathlib.Path(sys.argv[1])
for name in ("package.json", "pnpm-lock.yaml"):
    p = prof / name
    text = p.read_text(encoding="utf-8")
    text, count = re.subn(r"file:\S*?ds-bot[.]tgz", "file:.fndepot/ds-bot.tgz", text)
    if not count:
        raise SystemExit(f"missing managed ds-bot dependency in {p}")
    p.write_text(text, encoding="utf-8")
    print("  relocated", name, count)
PYEOF

cp -a "${CACHE}/dsh-template" "${S}/dsh-template"

chmod -R u+rwX,go+rX "${S}/bin" "${S}/ds-bot" "${S}/dsh-template" 2>/dev/null || true
chmod -R 755 "${SRC}/cmd"

set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" \
    "修复离线安装与升级迁移；跟进上游 ${VER}（dsh ${DSH_VERSION}，Node ${NODE_VERSION}）。浏览器前端已实测加载；设置模型 Key 后才能调用 Bot。飞牛远程 Host 只从本机应用中心入口读取并精确授权，仍需实机验证 FN Connect。" \
    "$PUBLISHED"
