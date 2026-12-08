#!/bin/bash
# 打包 CodexHost：上游 Release 直接提供自包含的 Linux 归档（自带 Node 运行时，x64/arm64），
# 解压到 app/server/codexhost 后由 cmd/main 以 `codexhost web` 形态启动；不依赖系统 Node。
# 用法: bash apps/codexhost/build.sh [--arch x86|arm]
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"

APP=codexhost
SRC="${ROOT}/apps/${APP}/src"
CACHE="$(cache_dir ${APP})"

read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${TAG:-}" ] || { echo "取不到 codexhost 最新版本" >&2; exit 1; }
echo "codexhost ${VER} (${ARCH}) tag=${TAG}"

SLUG="linux-x64"; is_arm && SLUG="linux-arm64"
ASSET="codexhost-${VER}-${SLUG}.tar.gz"
BASE="https://github.com/BytePioneer-AI/codex-host/releases/download/${TAG}"
TGZ="${CACHE}/${ASSET}"
download "${BASE}/${ASSET}" "$TGZ"

# 校验确实是 gzip tar（防止把 HTML/JSON 错误页当包继续解压）
if ! gzip -t "$TGZ" 2>/dev/null; then echo "下载的不是有效 gzip: $TGZ" >&2; exit 1; fi
TOP="$(tar -tzf "$TGZ" | sed -n "1p" | cut -d/ -f1)"
[ -n "$TOP" ] || { echo "空归档: $TGZ" >&2; exit 1; }

rm -rf "${SRC}/app/server/codexhost"
mkdir -p "${SRC}/app/server"
tar -xzf "$TGZ" -C "${SRC}/app/server"
mv "${SRC}/app/server/${TOP}" "${SRC}/app/server/codexhost"

PKG_VER="$(pkg_version "$APP" "$VER")"
set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
fnpack_build "$APP"
publish "$APP" "$PKG_VER" "首发 CodexHost ${VER}：Codex 级多 Agent 编码工作台，Web 形态自带 Node 运行时。详见 https://github.com/BytePioneer-AI/codex-host/releases/tag/${TAG}" "$PUBLISHED"
