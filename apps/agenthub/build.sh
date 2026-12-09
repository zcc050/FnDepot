#!/bin/bash
# Prepare a local FPK only: never call publish() or update the source index.
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"
parse_arch "$@"
[ "$ARCH" = x86 ] || { printf 'AgentHub 当前仅验证 x86\n' >&2; exit 2; }
[ "$FNPACK_VERSION" = 1.2.3 ] || { printf '本包固定使用 fnpack 1.2.3\n' >&2; exit 2; }
FB="$(fnpack_bin)"
[ -x "$FB" ] || exit 1

APP=agenthub
VER="${AGENTHUB_VERSION:-0.8.1}"
[[ "$VER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { printf '无效的上游版本\n' >&2; exit 2; }
PKG_VER="$(pkg_version "$APP" "$VER")"
NODE_VERSION=24.22.3
SRC="${ROOT}/apps/${APP}/src"
DIST="${ROOT}/apps/${APP}/dist"
CACHE="$(cache_dir "$APP")"
mkdir -p "$CACHE" "$DIST"
WORK="$(mktemp -d "${CACHE}/build.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/node" "$WORK/upstream" "$WORK/download"

# Official Node archive, verified even when reusing the existing cache.
NODE_ARCHIVE="node-v${NODE_VERSION}-linux-x64.tar.xz"
NODE_URL="https://nodejs.org/dist/v${NODE_VERSION}"
if [ ! -s "${CACHE}/${NODE_ARCHIVE}" ]; then
    curl -fSL --retry 2 --connect-timeout 20 --max-time 300 \
        "${NODE_URL}/${NODE_ARCHIVE}" -o "$WORK/download/$NODE_ARCHIVE"
    mv "$WORK/download/$NODE_ARCHIVE" "${CACHE}/${NODE_ARCHIVE}"
fi
NODE_SUMS="${CACHE}/node-v${NODE_VERSION}-SHASUMS256.txt"
if [ ! -s "$NODE_SUMS" ]; then
    curl -fsSL --retry 2 --retry-all-errors --connect-timeout 20 --max-time 120 \
        "${NODE_URL}/SHASUMS256.txt" -o "$WORK/download/SHASUMS256.txt"
    mv "$WORK/download/SHASUMS256.txt" "$NODE_SUMS"
fi
python3 -I - "${CACHE}/${NODE_ARCHIVE}" "$NODE_SUMS" "$WORK/node" <<'PY'
import hashlib, pathlib, sys, tarfile
archive, sums, target = map(pathlib.Path, sys.argv[1:])
expected = {name.lstrip('*'): sha for sha, name in (line.split() for line in sums.read_text().splitlines())}
if hashlib.sha256(archive.read_bytes()).hexdigest() != expected[archive.name]:
    raise SystemExit('Node SHA256 mismatch; remove the cached archive and retry')
with tarfile.open(archive) as t:
    try:
        t.extractall(target, filter='data')
    except TypeError:  # Python < 3.11.4 has no extraction filters
        t.extractall(target)
PY

UPSTREAM_URL="https://codeload.github.com/zcc050/agenthub/tar.gz/refs/tags/v${VER}"
if [ -n "${AGENTHUB_SOURCE:-}" ]; then
    UPSTREAM="$(realpath "$AGENTHUB_SOURCE")"
    SOURCE_NOTE="local: ${UPSTREAM}; commit=$(git -C "$UPSTREAM" rev-parse HEAD)"
    [ -z "$(git -C "$UPSTREAM" status --porcelain -- server.mjs server public plugins package.json registry.json LICENSE README.md)" ] \
        || { printf '本地运行时源码有未提交改动，拒绝混入构建\n' >&2; exit 1; }
else
    ARCHIVE="${CACHE}/agenthub-${VER}.tar.gz"
    if [ ! -s "$ARCHIVE" ]; then
        curl -fSL --retry 2 --connect-timeout 20 --max-time 120 "$UPSTREAM_URL" \
            -o "$WORK/download/upstream.tar.gz" || {
                printf '上游下载失败；可显式设置 AGENTHUB_SOURCE=/path/to/clean/clone 重试\n' >&2; exit 1;
            }
        mv "$WORK/download/upstream.tar.gz" "$ARCHIVE"
    fi
    python3 -I - "$ARCHIVE" "$WORK/upstream" <<'PY'
import sys, tarfile
with tarfile.open(sys.argv[1]) as t:
    try:
        t.extractall(sys.argv[2], filter='data')
    except TypeError:  # Python < 3.11.4 has no extraction filters
        t.extractall(sys.argv[2])
PY
    UPSTREAM="$WORK/upstream/agenthub-${VER}"
    SOURCE_NOTE="${UPSTREAM_URL}; sha256=$(sha256sum "$ARCHIVE" | cut -d ' ' -f1)"
fi
python3 -I - "$UPSTREAM/package.json" "$VER" <<'PY'
import json, sys
p = json.load(open(sys.argv[1]))
if p['name'] != 'agenthub' or p['version'] != sys.argv[2]:
    raise SystemExit('AgentHub source version mismatch')
if p.get('dependencies'):
    raise SystemExit('New runtime dependencies require a packaging review')
PY

S="${SRC}/app/server"
rm -rf "$S"
mkdir -p "$S/bin" "$S/lib/node_modules" "$S/licenses" "$S/agenthub"
NODE_DIST="$WORK/node/node-v${NODE_VERSION}-linux-x64"
cp "$NODE_DIST/bin/node" "$S/bin/node"
cp -a "$NODE_DIST/lib/node_modules/npm" "$S/lib/node_modules/npm"
ln -s ../lib/node_modules/npm/bin/npm-cli.js "$S/bin/npm"
ln -s ../lib/node_modules/npm/bin/npx-cli.js "$S/bin/npx"
cp "$NODE_DIST/LICENSE" "$S/licenses/Node-LICENSE"
for entry in server.mjs server public plugins package.json registry.json LICENSE README.md; do
    cp -a "$UPSTREAM/$entry" "$S/agenthub/"
done
printf 'AgentHub %s\nNode %s (official linux-x64; npm included)\nSource: %s\n' \
    "$VER" "$NODE_VERSION" "$SOURCE_NOTE" > "$S/BUILD-INFO.txt"
chmod 755 "$S/bin/node"
# cmd scripts must already be executable. Calling chmod on files owned by
# another account fails under a shared-ownership checkout (ACL grants write,
# not ownership), so verify the contract instead of forcing the mode.
for f in "${SRC}"/cmd/*; do
    [ -x "$f" ] || { printf 'cmd 脚本缺少可执行位：%s\n' "$f" >&2; exit 1; }
done
"$S/bin/node" --input-type=module -e 'import { DatabaseSync } from "node:sqlite"; new DatabaseSync(":memory:").close()'
set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
# Use the pinned binary directly: fnpack_build may fall back to system 1.3.3.
rm -f "${SRC}/${APP}.fpk"
(cd "$SRC" && "$FB" build -d .)
[ -f "${SRC}/${APP}.fpk" ] || { printf 'fnpack 没有产出 agenthub.fpk\n' >&2; exit 1; }
FILE="${APP}-${PKG_VER}-${ARCH}.fpk"
mv "${SRC}/${APP}.fpk" "${DIST}/${FILE}"
python3 -I - "$DIST" "$FILE" "$PKG_VER" "$SOURCE_NOTE" <<'PY'
import datetime, hashlib, json, pathlib, sys
dist, name, version, source = sys.argv[1:]
p = pathlib.Path(dist) / name
meta = dict(version=version, arch='x86', file=name, size=p.stat().st_size,
            sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
            updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            os_min_version='1.0.0',
            changelog=f'AgentHub {version}，内置官方 Node 24.22.3 与 npm；默认 0.0.0.0:4700，令牌保存在 data/auth.key。',
            source=source, node_version='24.22.3',
            requires_system_git=(pathlib.Path(dist).parent / 'src/app/server/agenthub/server/worktrees.mjs').exists())
(pathlib.Path(dist) / 'x86.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n')
print(json.dumps(meta, ensure_ascii=False, indent=2))
PY
printf '仅完成本地构建；没有发布 Release 或改写 fnpack.json。\n'
