#!/bin/bash
# 打包 Antumi 网页版（Docker）
#
# 上游 flyhero/antumi 只有 Electron 桌面版（AppImage），没有服务端/网页版。
# 这个包把 Electron 桌面跑在容器里（Xvfb + x11vnc + noVNC），
# 入口是一个带认证的网关，浏览器打开就是完整界面。
#
# 与旧实现（0.22.4-3）的关键差别：
#   * 不再在宿主侧解 deb 手拷 .so —— 那套做法漏了 libvncclient.so.1，x11vnc 一启动就报
#     cannot open shared object file（SECURITY.md M2），且 `apt-get download ... || true`
#     把失败吞掉了（M3）。现在运行时依赖由 Dockerfile 的 apt-get 负责。
#   * 不再把 websockify / noVNC 随包带走，镜像里 apt 装。
#   * 镜像构建需要 docker 权限；没有权限时本脚本只做静态校验并给出离线导入指引，
#     不会假装构建成功。
#
# 用法: bash apps/antumi/build.sh [--arch x86] [--no-image]
#   --no-image  跳过镜像构建（只准备载荷与静态校验）
set -euo pipefail
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/lib.sh"

# ── 归档属主归一（0:0/root），防止把构建机的 NAS 本机账号名打进包里 ──
# fnpack 1.2.3 用归档头记录每个文件的宿主 UID/GID 与用户名/组名：以 ds-bot 这类
# NAS 本机账号构建时，fpk 的外层 tar 头与内层 app.tgz 头都会写成 ds-bot（用户明确
# 要求包内不得出现本机账号名）。解决办法是构建时套一层 user namespace，把自身映射
# 成 root(0)，fnpack 读到的属主即 root/root 0:0，与官方工具产出一致、跨机通用。
fnpack_build_clean() {  # fnpack_build_clean <app>
    local app="$1"
    local src="${ROOT}/apps/$app/src"
    local fb
    fb="$(fnpack_bin || true)"
    rm -f "${src}/${app}.fpk"
    if unshare -r --map-root-user true 2>/dev/null && [ -n "$fb" ]; then
        echo "  fnpack build (pinned，userns→root：归档属主归一 root/root 0:0)"
        ( cd "$src" && unshare -r --map-root-user "$fb" build -d . ) | tail -2 || true
        if [ ! -f "${src}/${app}.fpk" ]; then
            ( cd "$src" && unshare -r --map-root-user "$fb" build -d . --nosign ) | tail -2 || true
        fi
    else
        echo "  WARN: 无 user namespace，回退普通构建（下面仍会校验属主名，含本机账号名即失败）" >&2
        fnpack_build "$app"
    fi
    [ -f "${src}/${app}.fpk" ] || { echo "fnpack 未产出 ${app}.fpk" >&2; exit 1; }
}

# 校验归档头里不含构建机本机账号名；含则失败（禁止把本机账号带进可分发包）。
verify_archive_owner() {  # verify_archive_owner <fpk>
    python3 - "$1" "$(id -un)" <<'PY'
import sys, tarfile
fpk, me = sys.argv[1], sys.argv[2]
bad = []
with tarfile.open(fpk) as t:
    for m in t:
        if m.uname == me or m.gname == me:
            bad.append((m.name, m.uname, m.gname))
    with tarfile.open(fileobj=t.extractfile('app.tgz'), mode='r|gz') as a:
        for m in a:
            if m.uname == me or m.gname == me:
                bad.append(('app.tgz:' + m.name, m.uname, m.gname))
if bad:
    print('  归档头部含本机账号名，禁止发布:', sorted(bad)[:5]); sys.exit(1)
print('  归档属主校验通过（不含本机账号名 %s）' % me)
PY
}

# fnpack 1.2.3 会按构建环境改写 config/privilege 里的 username/groupname（实测会被写成
# 构建机上的账号名，如 antumi/antumi），这正是"包内写入本机账号名"的第二个来源。
# 这里把成品 fpk 里的 config/privilege 归一为**应用专用名 <app>/<app>**（fnOS 官方也
# 支持省略时按 appname 生成；显式写 appname 确定、跨机可装、不含任何本机账号），
# 同时把仓库源里的 privilege 还原，避免构建污染源码。
force_privilege_identity() {  # force_privilege_identity <fpk> <app>
    local fpk="$1" app="$2"
    python3 - "$fpk" "$app" <<'PY'
import sys, tarfile, io, os, re, hashlib
fpk, app = sys.argv[1], sys.argv[2]
canon = ('{\n    "defaults": {\n        "run-as": "package"\n    },\n'
         '    "username": "%s",\n    "groupname": "%s"\n}' % (app, app)).encode()

def rewrap(members, gz=True):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as o:
        for name, mode, isdir, mtime, data in members:
            ti = tarfile.TarInfo(name)
            ti.mode = mode; ti.uid = 0; ti.gid = 0; ti.uname = 'root'; ti.gname = 'root'; ti.mtime = mtime
            if isdir:
                ti.type = tarfile.DIRTYPE; ti.size = 0; o.addfile(ti)
            else:
                ti.type = tarfile.REGTYPE; ti.size = len(data); o.addfile(ti, io.BytesIO(data))
    return buf.getvalue()

def read_members(fp=None, raw=None):
    out = []
    t = tarfile.open(fp) if fp else tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz')
    with t:
        for m in t:
            out.append((m.name, m.mode, m.isdir(), m.mtime,
                        None if m.isdir() else t.extractfile(m).read()))
    return out

outer = read_members(fp=fpk)
new_priv = None
for i, (name, mode, isdir, mtime, data) in enumerate(outer):
    if name == 'app.tgz':
        # app.tgz 内部也带一份 config/privilege，一并归一，并重算其 md5
        inner = read_members(raw=data)
        inner = [(n, md, d, mt, (canon if n == 'config/privilege' else bd)) for (n, md, d, mt, bd) in inner]
        new_inner = rewrap(inner)
        new_md5 = hashlib.md5(new_inner).hexdigest()
        outer[i] = (name, mode, isdir, mtime, new_inner)
    elif name == 'config/privilege':
        outer[i] = (name, mode, isdir, mtime, canon)
    elif name == 'manifest':
        txt = data.decode('utf-8')
        txt = re.sub(r'(?m)^checksum\s*=.*$', 'checksum              = ' + new_md5, txt)
        outer[i] = (name, mode, isdir, mtime, txt.encode('utf-8'))

tmp = fpk + '.tmp'
open(tmp, 'wb').write(rewrap(outer))
os.replace(tmp, fpk)
print('  privilege 已归一为 %s/%s（外层+app.tgz），app.tgz md5=%s' % (app, app, new_md5))
PY
    # 还原仓库源 privilege，避免 fnpack 的改写污染源码
    cat > "${ROOT}/apps/$app/src/config/privilege" <<EOF
{
    "defaults": {
        "run-as": "package"
    },
    "username": "$app",
    "groupname": "$app"
}
EOF
}

# 先摘掉本脚本自己的参数，再交给 parse_arch（它只认 --arch，遇到别的会直接退出）
BUILD_IMAGE=1
LIB_ARGS=()
for arg in "$@"; do
    case "$arg" in
        --no-image) BUILD_IMAGE=0 ;;
        *) LIB_ARGS+=("$arg") ;;
    esac
done
parse_arch "${LIB_ARGS[@]}"

if is_arm; then
    echo "antumi 上游只提供 x86_64 桌面包，不支持 arm" >&2
    exit 1
fi

APP=antumi
SRC="${ROOT}/apps/${APP}/src"
SERVER="${SRC}/app/server"
DOCKER_DIR="${SRC}/app/docker"
CACHE="$(cache_dir "$APP")"
mkdir -p "${SERVER}" "${CACHE}"

read -r VER PUBLISHED TAG <<<"$(app_version "$APP")"
[ -n "${TAG:-}" ] || { echo "取不到 antumi 最新稳定版" >&2; exit 1; }
PKG_VER="$(pkg_version "$APP" "$VER")"
echo "antumi ${VER} (${ARCH}) -> package ${PKG_VER}"

# ---------- 0. 静态校验：没有 docker 也必须能做完 ----------
echo "== 静态校验 =="
for f in "${DOCKER_DIR}/Dockerfile" "${DOCKER_DIR}/docker-compose.yaml" \
         "${DOCKER_DIR}/gate.py" "${DOCKER_DIR}/entrypoint.sh" "${DOCKER_DIR}/healthcheck.sh"; do
    [ -f "$f" ] || { echo "缺少必需文件: $f" >&2; exit 1; }
done
bash -n "${DOCKER_DIR}/entrypoint.sh" || { echo "entrypoint.sh 语法错误" >&2; exit 1; }
bash -n "${DOCKER_DIR}/healthcheck.sh" || { echo "healthcheck.sh 语法错误" >&2; exit 1; }
python3 - "${DOCKER_DIR}/gate.py" "${CACHE}/gate.pyc" <<'PY' || { echo "gate.py 编译失败" >&2; exit 1; }
import py_compile, sys
py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)
PY
if command -v docker >/dev/null 2>&1; then
    if ! docker compose -f "${DOCKER_DIR}/docker-compose.yaml" config >/dev/null 2>"${CACHE}/compose-config.err"; then
        echo "compose 文件解析失败：" >&2
        cat "${CACHE}/compose-config.err" >&2
        exit 1
    fi
    echo "  compose config OK"
else
    echo "  WARN 没有 docker CLI，跳过 compose 解析校验"
fi

# 载荷完整性校验：Dockerfile 依赖 compose 里写死的入口路径
grep -q 'ENTRYPOINT \["/usr/local/bin/antumi-entrypoint"\]' "${DOCKER_DIR}/Dockerfile" \
    || { echo "Dockerfile 的 ENTRYPOINT 与 compose 期望不一致" >&2; exit 1; }
grep -q 'read_only: true' "${DOCKER_DIR}/docker-compose.yaml" \
    || { echo "compose 缺少 read_only: true" >&2; exit 1; }
if grep -vE '^[[:space:]]*#' "${DOCKER_DIR}/docker-compose.yaml" \
    | grep -q 'privileged: true\|/var/run/docker.sock\|network_mode: *host'; then
    echo "compose 出现禁止项（privileged / docker.sock / host network）" >&2
    exit 1
fi
echo "  安全基线检查通过"

# ---------- 1. Antumi AppImage（载荷，随包带走） ----------
APPIMAGE="Antumi-${VER}-linux-x86_64.AppImage"
EXPECTED_SHA="e95ae89717d78e189dd3e592adafc50a96c452e7e1b72fae079b0b68dd5ec152"
if [ -f "${CACHE}/${APPIMAGE}" ]; then
    actual="$(sha256sum "${CACHE}/${APPIMAGE}" | awk '{print $1}')"
    if [ "${actual}" != "${EXPECTED_SHA}" ]; then
        echo "AppImage 哈希不符：期望 ${EXPECTED_SHA}，实际 ${actual}" >&2
        exit 1
    fi
    echo "  AppImage 哈希核对通过"
else
    download "https://github.com/flyhero/antumi/releases/download/${TAG}/${APPIMAGE}" "${CACHE}/${APPIMAGE}"
    actual="$(sha256sum "${CACHE}/${APPIMAGE}" | awk '{print $1}')"
    [ "${actual}" = "${EXPECTED_SHA}" ] || {
        echo "下载后哈希不符：期望 ${EXPECTED_SHA}，实际 ${actual}" >&2
        exit 1
    }
fi
cp -f "${CACHE}/${APPIMAGE}" "${SERVER}/antumi.AppImage"
chmod 755 "${SERVER}/antumi.AppImage"

# ---------- 2. 图标 ----------
ICON_DIR="${CACHE}/icon-${VER}"
if [ ! -s "${ICON_DIR}/antumi.png" ]; then
    rm -rf "${ICON_DIR}"; mkdir -p "${ICON_DIR}"
    ( cd "${ICON_DIR}" && "${SERVER}/antumi.AppImage" --appimage-extract 'usr/share/icons' >/dev/null 2>&1 || true )
    png="$(find "${ICON_DIR}" -name 'antumi.png' -size +20k | sort -r | head -1 || true)"
    [ -n "$png" ] && cp -f "$png" "${ICON_DIR}/antumi.png"
fi
if [ -s "${ICON_DIR}/antumi.png" ]; then
    ffmpeg -y -loglevel error -i "${ICON_DIR}/antumi.png" -vf scale=256:256 "${SRC}/ICON_256.PNG"
    ffmpeg -y -loglevel error -i "${ICON_DIR}/antumi.png" -vf scale=1024:1024 "${SRC}/ICON.PNG"
    cp -f "${SRC}/ICON_256.PNG" "${SRC}/app/ui/images/icon_256.png"
    cp -f "${SRC}/ICON.PNG" "${SRC}/app/ui/images/icon_1024.png"
else
    echo "WARN 取不到上游图标，沿用仓库里的 ICON.PNG" >&2
fi

# ---------- 3. 镜像 ----------
# 镜像 tag 必须等于包版本：gate.py/entrypoint.sh/healthcheck.sh 都 COPY 进镜像，
# tag 不跟着版本走，改了安全代码也不会生效。这里强制校验，防止悄悄漂移。
IMAGE_REF="antumi-web:${PKG_VER}"
COMPOSE_IMG="$(grep -m1 -E '^[[:space:]]+image:' "${DOCKER_DIR}/docker-compose.yaml" | sed 's/.*image:[[:space:]]*//' | tr -d '"'\''' )"
if [ "${COMPOSE_IMG}" != "${IMAGE_REF}" ]; then
    echo "compose 里的镜像 tag 与包版本不一致：" >&2
    echo "  compose : ${COMPOSE_IMG}" >&2
    echo "  期望    : ${IMAGE_REF}" >&2
    exit 1
fi
echo "  镜像 tag 与包版本一致: ${IMAGE_REF}"
if [ "${BUILD_IMAGE}" = "1" ]; then
    if ! docker info >/dev/null 2>&1; then
        echo "WARN 当前账号没有 docker.sock 权限，跳过镜像构建（FPK 仍可产出，镜像需在有权限处构建）" >&2
        echo "     离线导入方式见 apps/antumi/src/app/docker/build-image.sh" >&2
    else
        echo "== 构建镜像 ${IMAGE_REF} =="
        docker build -t "${IMAGE_REF}" "${DOCKER_DIR}"
        TAR="${CACHE}/antumi-web-${VER}.tar"
        docker save "${IMAGE_REF}" -o "${TAR}"
        echo "  镜像已导出: ${TAR} ($(du -h "${TAR}" | cut -f1))"
        echo "  SHA256: $(sha256sum "${TAR}" | awk '{print $1}')"
    fi
else
    echo "== 跳过镜像构建（--no-image） =="
fi

# ---------- 4. 打包 ----------
set_manifest "$SRC" version "$PKG_VER" platform "$ARCH"
# 打包前清掉不该进包的东西
rm -rf "${DOCKER_DIR}/__pycache__" "${SRC}/app/server/__pycache__" 2>/dev/null || true
find "${SRC}" -name '*.pyc' -delete 2>/dev/null || true
rmdir "${DOCKER_DIR}/image" 2>/dev/null || true
# 旧实现（0.22.4-3）把 Xvfb/x11vnc/noVNC/websockify 解包进 server/runtime 随包带走，
# 也正是漏 libvncclient.so.1 的地方。新方案由镜像 apt 装，这份残留只会让包变大，清掉。
rm -rf "${SRC}/app/server/runtime" 2>/dev/null || true

fnpack_build_clean "$APP"

FPK="${SRC}/${APP}.fpk"
[ -f "${FPK}" ] || { echo "fnpack 未产出 fpk" >&2; exit 1; }
force_privilege_identity "${FPK}" "$APP"
verify_archive_owner "${FPK}"
echo "== 产物 =="
echo "  ${FPK}"
echo "  size   : $(stat -c %s "${FPK}") bytes"
echo "  sha256 : $(sha256sum "${FPK}" | awk '{print $1}')"

echo "== 提示 =="
echo "  镜像 ${IMAGE_REF} 由包内 Dockerfile 本地构建，不依赖任何远程仓库；"
echo "  安装时 install_callback/首次 start 会自动 build（约数分钟）。"
echo "  不自动 publish（本次不发 Release、不动索引），确认后再执行 publish。"
