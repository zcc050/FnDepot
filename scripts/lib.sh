#!/bin/bash
# Shared helpers for apps/*/build.sh. Bash + curl + python3 only.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/net_env.sh
. "${ROOT}/scripts/net_env.sh"

parse_arch() {  # parse_arch "$@" -> sets ARCH (x86 default, --arch arm)
    ARCH=x86
    while [ $# -gt 0 ]; do
        case "$1" in
            --arch) ARCH="${2:?--arch 需要 x86|arm}"; shift 2 ;;
            *) echo "未知参数: $1" >&2; exit 2 ;;
        esac
    done
    case "${ARCH}" in x86|arm) ;; *) echo "arch 只能是 x86 或 arm" >&2; exit 2 ;; esac
}

is_arm() { [ "${ARCH}" = "arm" ]; }

cache_dir() { echo "${HOME}/.cache/fndepot/$1"; }

# 固定打包工具版本：fnpack 1.2.3 直接 build（不需要 fnOS 开发者证书，产出与社区源一致）。
# 新版 fnpack（如 1.3.3）默认要求证书、只能 --nosign；这里锁 1.2.3 以对齐 FnDepot 生态。
FNPACK_VERSION="${FNPACK_VERSION:-1.2.3}"
FNPACK_URL="${FNPACK_URL:-https://static2.fnnas.com/fnpack/fnpack-${FNPACK_VERSION}-linux-amd64}"

# 构建临时目录：fnpack 会把整个 src 拷到临时目录再打包（ds-bot src 1.5G -> 数 GB 临时空间）。
# 原来落在 /tmp，而 /tmp 与 / 同分区（63G）：根分区被别的进程吃掉余量时构建必然 ENOSPC
# （2026-12-14 04:17 与 16:17 两轮全部 FAIL，整机重启清空 /tmp 后才自愈）。
# 改到 /vol1/1000/fnos/fndepot-tmp（TB 级余量），打包结束即清理，不留副本。
FNDEPOT_TMP="${FNDEPOT_TMP:-/vol1/1000/fnos/fndepot-tmp}"
fndepot_tmpdir() { mkdir -p "$FNDEPOT_TMP" 2>/dev/null || true; printf '%s\n' "$FNDEPOT_TMP"; }

# 清掉本工具产生的临时副本：一个 src 拷进去就是 0.6~1.5G，留着白占共享盘，下一轮还会再拷一份。
# 只删 fnpack*/fnsmoke*/fnpreview* 前缀，不碰目录里的其它东西。
fndepot_tmp_clean() {  # fndepot_tmp_clean [dir]
    local d="${1:-$FNDEPOT_TMP}"
    [ -d "$d" ] || return 0
    find "$d" -mindepth 1 -maxdepth 1 \
        \( -name 'fnpack*' -o -name 'fnsmoke*' -o -name 'fnpreview*' \) \
        -exec rm -rf {} + 2>/dev/null || true
}

fnpack_bin() {  # 打印固定版本 fnpack 的可执行路径（首次下载到缓存），失败返回空
    local dir bin
    dir="$(cache_dir "fnpack-${FNPACK_VERSION}")"
    bin="${dir}/fnpack"
    if [ -x "$bin" ]; then printf '%s\n' "$bin"; return 0; fi
    mkdir -p "$dir" || return 1
    if curl -fsSL --retry 3 --connect-timeout 30 -m 300 "$FNPACK_URL" -o "${bin}.tmp" 2>/dev/null; then
        chmod +x "${bin}.tmp" && mv -f "${bin}.tmp" "$bin"
    fi
    [ -x "$bin" ] && printf '%s\n' "$bin"
}

# 取 GitHub token：环境变量优先，其次 git credential store。
# cron 里没有 GITHUB_TOKEN，匿名调用 api.github.com 会被限流成 403，
# 直接表现为「取不到上游版本」——所以必须回落到 credential store。
gh_token() {
    local tok="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
    if [ -z "$tok" ]; then
        tok="$(printf 'protocol=https\nhost=github.com\n\n' \
            | GIT_TERMINAL_PROMPT=0 git -C "${ROOT}" credential fill 2>/dev/null \
            | sed -n 's/^password=//p' | head -1)"
    fi
    printf '%s' "$tok"
}

gh_json() {  # gh_json <api-path>  (token optional)
    local tok; tok="$(gh_token)"
    if [ -n "${tok}" ]; then
        curl -fsSL --retry 3 --connect-timeout 30 -H "Authorization: Bearer ${tok}" -H "Accept: application/vnd.github+json" "https://api.github.com/$1"
    else
        curl -fsSL --retry 3 --connect-timeout 30 -H "Accept: application/vnd.github+json" "https://api.github.com/$1"
    fi
}

# latest_release <owner/repo> [stable|any] -> "<tag> <published_at>"
# "stable" skips tags containing a pre-release word (nightly/beta/rc/alpha/preview).
latest_release() {
    gh_json "repos/$1/releases?per_page=30" | python3 -c '
import json, re, sys
want = sys.argv[1] if len(sys.argv) > 1 else "stable"
bad = re.compile(r"(nightly|alpha|beta|preview|rc)", re.I)
pat = sys.argv[2] if len(sys.argv) > 2 else ""
for r in json.load(sys.stdin):
    tag = r["tag_name"]
    if r.get("draft"): continue
    if want == "stable" and (r.get("prerelease") or bad.search(tag)): continue
    if pat and not re.match(pat, tag): continue
    print(tag, r["published_at"]); break
' "$2" "${3:-}"
}

# gh_asset_meta <owner/repo> <tag> <asset-name> -> "<id> sha256:<hex>"（取不到则空）
gh_asset_meta() {
    gh_json "repos/$1/releases/tags/$2" 2>/dev/null | python3 -c '
import json, sys
name = sys.argv[1]
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
for a in d.get("assets", []):
    if a.get("name") == name:
        print(a["id"], a.get("digest") or "")
        break
' "$3"
}

# gh_api_download <owner/repo> <tag> <asset> <dest>
# 走 api.github.com 的资产端点（302 → release-assets.githubusercontent.com，S3 支持 Range），
# 用 aria2c 8 连接 + sha256 校验：235MB 的包从「几小时/中途断流」降到 1~2 分钟，校验不过自动重下。
gh_api_download() {
    local ownerrepo="$1" tag="$2" name="$3" dest="$4"
    local meta id digest tok dir base
    meta="$(gh_asset_meta "$ownerrepo" "$tag" "$name")" || return 1
    [ -n "$meta" ] || return 1
    id="${meta%% *}"; digest="${meta#* }"
    [ -n "$id" ] || return 1
    command -v aria2c >/dev/null 2>&1 || return 1
    tok="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
    dir="$(dirname "$dest")"; base="$(basename "$dest")"
    mkdir -p "$dir"
    rm -f "${dest}.aria2"
    local -a args=(-x8 -s8 -k1M --max-connection-per-server=8 --min-split-size=1M
                   --allow-overwrite=true --auto-file-renaming=false --continue=true
                   --file-allocation=none --summary-interval=0 --console-log-level=warn
                   -d "$dir" -o "$base")
    [ -n "${FNDEPOT_PROXY:-}" ] && args+=(--all-proxy="$FNDEPOT_PROXY")
    [ -n "$tok" ] && args+=(--header="Authorization: Bearer $tok")
    args+=(--header="Accept: application/octet-stream")
    [ -n "$digest" ] && args+=(--check-integrity=true "--checksum=sha-256=${digest#sha256:}")
    echo "  aria2c 8 连接（API 资产端点${digest:+，sha256 校验}）" >&2
    if aria2c "${args[@]}" "https://api.github.com/repos/${ownerrepo}/releases/assets/${id}" >/dev/null 2>&1; then
        [ -s "$dest" ] && return 0
    fi
    return 1
}

download() {  # download <url> <dest-file>; cached, resumable, retried
    local url="$1" dest="$2" i
    if [ -s "$dest" ]; then echo "  cached $(basename "$dest")"; return 0; fi
    mkdir -p "$(dirname "$dest")"
    # GitHub Release 资产优先走 API 端点 + aria2c 多连接（内容正确且快），失败再退回 curl/镜像
    if [[ "$url" =~ ^https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/([^/]+)$ ]]; then
        local repo_="${BASH_REMATCH[1]}" tag_="${BASH_REMATCH[2]}" asset_="${BASH_REMATCH[3]}"
        if gh_api_download "$repo_" "$tag_" "$asset_" "$dest"; then
            echo "  ok via api+aria2c $(basename "$dest")"; return 0
        fi
        echo "  WARN api+aria2c 失败，退回 curl/镜像" >&2
    fi
    echo "  downloading $(basename "$dest")"
    # 无人值守环境里 github.com:443 会间歇不通：续传 + 多轮退避重试；
    # 直连连续失败后自动切镜像（GH_MIRROR，默认 gh-proxy.com），大包别再干等
    local try_url
    for i in 1 2 3 4 5; do
        try_url="$url"
        # 只有 github.com 的地址才走 gh-proxy 镜像；给 nodejs.org 之类拼前缀只会 404
        case "$url" in
            https://github.com/*)
                if [ "$i" -ge 3 ] && [ -n "${GH_MIRROR:-https://gh-proxy.com/}" ]; then
                    try_url="${GH_MIRROR:-https://gh-proxy.com/}${url}"
                    echo "  改用镜像下载" >&2
                fi
                ;;
        esac
        if curl -fsSL --http1.1 --retry 2 --retry-all-errors --retry-delay 3 \
                 --connect-timeout 20 --max-time 1800 -C - \
                 -o "$dest.part" "$try_url"; then
            mv "$dest.part" "$dest"
            return 0
        fi
        echo "  下载失败（第 $i 轮），$((i * 5))s 后重试" >&2
        sleep $((i * 5))
    done
    echo "  下载失败：$url" >&2
    return 1
}

set_manifest() {  # set_manifest <src-dir> <key> <value> [key value ...]
    local src="$1"; shift
    python3 - "$src/manifest" "$@" <<'EOF'
import sys
path, pairs = sys.argv[1], sys.argv[2:]
kv = dict(zip(pairs[::2], pairs[1::2]))
lines, seen = [], set()
for line in open(path, encoding="utf-8"):
    k = line.split("=")[0].strip()
    if k in kv:
        line, seen = f"{k:<22}= {kv[k]}\n", seen | {k}
    lines.append(line)
missing = [k for k in kv if k not in seen]
if missing:
    sys.exit(f"manifest 缺少字段: {missing}")
open(path, "w", encoding="utf-8").writelines(lines)
EOF
}

fnpack_build() {  # fnpack_build <app> -> builds src, leaves <app>.fpk in src
    local app="$1"
    local src="${ROOT}/apps/$app/src"
    local tdir; tdir="$(fndepot_tmpdir)"
    chmod 755 "${src}"/cmd/*
    rm -f "${src}/${app}.fpk"
    local fb; fb="$(fnpack_bin || true)"
    if [ -n "$fb" ]; then
        echo "  fnpack build (pinned ${FNPACK_VERSION}, tmp=${tdir})"
        ( cd "$src" && TMPDIR="$tdir" "$fb" build -d . ) | tail -2 || true
    else
        echo "  WARN: pinned fnpack ${FNPACK_VERSION} unavailable; using system fnpack" >&2
        ( cd "$src" && TMPDIR="$tdir" fnpack build -d . ) | tail -2 || true
    fi
    if [ ! -f "${src}/${app}.fpk" ]; then
        # 兜底：固定版本或系统 fnpack 未产出时，再用系统 fnpack --nosign 试一次
        # （内容与签名版一致，自定义源安装不受影响）。
        echo "  WARN: ${app}.fpk missing after build; retrying system fnpack --nosign" >&2
        ( cd "$src" && TMPDIR="$tdir" fnpack build -d . --nosign ) | tail -2 || true
    fi
    if [ ! -f "${src}/${app}.fpk" ]; then
        echo "fnpack 没有产出 ${app}.fpk" >&2
        fndepot_tmp_clean "$tdir"
        exit 1
    fi
    # 成功路径同样清：临时副本和 fpk 差不多大，不清下一轮就没空间了
    fndepot_tmp_clean "$tdir"
}

publish() {  # publish <app> <version> <changelog> <updated_at>
    local app="$1" ver="$2" changelog="$3" updated="$4"
    local src="${ROOT}/apps/$app/src" dist="${ROOT}/apps/$app/dist"
    mkdir -p "$dist"
    local name="${app}-${ver}-${ARCH}.fpk"
    mv "${src}/${app}.fpk" "${dist}/${name}"
    APP="$app" VER="$ver" ARCH="$ARCH" NAME="$name" CHANGELOG="$changelog" UPDATED="$updated" DIST="$dist" \
        python3 - <<'EOF'
import hashlib, json, os
d = os.environ
p = os.path.join(d["DIST"], d["NAME"])
meta = {"version": d["VER"], "arch": d["ARCH"], "file": d["NAME"], "size": os.path.getsize(p),
        "sha256": hashlib.sha256(open(p, "rb").read()).hexdigest(),
        "updated_at": d["UPDATED"], "os_min_version": "1.0.0", "changelog": d["CHANGELOG"]}
with open(os.path.join(d["DIST"], d["ARCH"] + ".json"), "w", encoding="utf-8") as f:
    json.dump(meta, f, ensure_ascii=False, indent=2); f.write("\n")
print(f"  -> {p} ({meta['size']} bytes, sha256 {meta['sha256'][:12]}…)")
EOF
}

# ── 上游版本：唯一事实源（build.sh 与 check_updates.py 共用，别在别处硬编码） ──
app_release_repo() {  # app_release_repo <app> -> owner/repo
    case "${1:-}" in
        magpie)      echo "yetone/magpie-releases" ;;
        t3code)      echo "pingdotgg/t3code" ;;
        ekko-studio) echo "EKKOLearnAI/ekko-studio" ;;
        alma)        echo "yetone/alma-releases" ;;
        ds-bot)      echo "Fei-Craft/DS-Bot" ;;
        rakazo)      echo "elie222/rakazo" ;;
        antumi)      echo "flyhero/antumi" ;;
        agenthub)    echo "zcc050/agenthub" ;;
        codexhost)   echo "BytePioneer-AI/codex-host" ;;
        opc-agent)   echo "catex-lab/opc-agent" ;;
        *) return 1 ;;
    esac
}

# 可选钩子：某些仓库的 release 混着别的产品线 tag（如 mobile-v*），可用正则圈定该应用的 tag。
# 当前没有应用需要，保留钩子便于以后新增。
app_tag_filter() {  # app_tag_filter <app> -> 正则 或 空
    case "${1:-}" in
        # 上游同一仓库混有移动端 tag（mobile-v*），只认桌面端 vX.Y.Z
        antumi) echo '^v[0-9]+\.[0-9]+\.[0-9]+$' ;;
        # rakazo 仓库另有 android 等非版本 tag，只认 vX.Y.Z
        rakazo) echo '^v[0-9]+\.[0-9]+\.[0-9]+$' ;;
        *) return 1 ;;
    esac
}

# 只在 PyPI 发布、没有 GitHub Release 的上游（opc-agent 就是：仓库只有 tag，没有 release 资产）
app_pypi_project() {  # app_pypi_project <app> -> PyPI 项目名（目前没有应用走这条路）
    case "${1:-}" in
        *) return 1 ;;
    esac
}

pypi_version() {  # pypi_version <project> -> "<version> <upload_time>"
    curl -fsSL --retry 3 --connect-timeout 30 "https://pypi.org/pypi/$1/json" \
      | python3 -c '
import json, sys
d = json.load(sys.stdin)
ver = (d.get("info") or {}).get("version") or ""
ts = ""
for u in d.get("urls") or []:
    if u.get("upload_time_iso_8601"):
        ts = u["upload_time_iso_8601"]
print(ver, ts)
'
}

app_pin_version() {  # 可选：apps/<app>/PIN_VERSION 一行锁定上游版本（如 0.4.2948）
    local f="${ROOT}/apps/${1:?app_pin_version 需要 app}/PIN_VERSION"
    [ -f "$f" ] || return 0
    local v; v="$(tr -d ' \t\r\n' <"$f")"
    case "$v" in ''|'#'*) return 0 ;; esac
    printf '%s\n' "$v"
}

app_version() {  # app_version <app> -> "<version> <published_at> <tag>"
    local app="${1:?app_version 需要 app}" repo tag pub project pin
    # 有 PIN_VERSION 文件就用它：build.sh、auto_update.sh、check_updates.py 全走这里，
    # 不会出现「构建用 pin、比较用最新」互相打架。
    pin="$(app_pin_version "$app" 2>/dev/null || true)"
    if [ -n "${pin:-}" ]; then
        printf '%s %s %s\n' "$pin" "" "v${pin}"
        return 0
    fi
    if project="$(app_pypi_project "$app" 2>/dev/null)" && [ -n "${project:-}" ]; then
        local pver pts
        read -r pver pts <<<"$(pypi_version "$project" 2>/dev/null || true)"
        [ -n "${pver:-}" ] || return 1
        printf '%s %s %s\n' "$pver" "${pts:-}" "v${pver}"
        return 0
    fi
    repo="$(app_release_repo "$app")" || return 1
    local pat=""
    pat="$(app_tag_filter "$app" 2>/dev/null || true)"
    read -r tag pub <<<"$(latest_release "$repo" stable "$pat")"
    [ -n "${tag:-}" ] || return 1
    printf '%s %s %s\n' "${tag#v}" "${pub:-}" "$tag"
}

# 打包修订号：上游版本没变、但包内容需要更新时用（飞牛只认 version 变化才提示升级）。
# app.json 写 "pkg_revision": 1 -> 包版本 0.1.9-1；并写 "pkg_revision_base": "0.1.9"
# 记录该修订号所属的上游版本。上游版本一变（如 0.4.5 -> 0.4.6），旧 -N 自动失效、
# 版本从无后缀重新开始（即“大版本更新后 -N 重置/取消”），避免 0.4.5-17 -> 0.4.6-18 这种跨版本累加。
app_pkg_revision() {  # app_pkg_revision <app> -> "1" 或空
    local app="${1:?app_pkg_revision 需要 app}" f="${ROOT}/apps/${1}/app.json"
    [ -f "$f" ] || return 0
    python3 -c "import json,sys;v=json.load(open('$f',encoding='utf-8')).get('pkg_revision');print(v if v not in (None,'') else '')" 2>/dev/null
}

app_pkg_revision_base() {  # app_pkg_revision_base <app> -> 该 pkg_revision 归属的上游版本，或空
    local f="${ROOT}/apps/${1:?app_pkg_revision_base 需要 app}/app.json"
    [ -f "$f" ] || return 0
    python3 -c "import json;v=json.load(open('$f',encoding='utf-8')).get('pkg_revision_base');print(v if v not in (None,'') else '')" 2>/dev/null
}

pkg_version() {  # pkg_version <app> <upstream-version> -> "0.1.9-1" / "0.1.9"
    local app="${1:?}" up="${2:?}" rev base
    rev="$(app_pkg_revision "$app")"
    base="$(app_pkg_revision_base "$app")"
    # 声明的 -N 只对 pkg_revision_base 这个上游版本有效；上游版本变化即重置（去掉 -N）。
    if [ -n "$base" ] && [ "$up" != "$base" ]; then rev=""; fi
    if [ -n "$rev" ]; then printf '%s-%s\n' "$up" "$rev"; else printf '%s\n' "$up"; fi
}

# 直接执行时提供 CLI：bash scripts/lib.sh {version|repo} <app>
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    case "${1:-}" in
        version) shift; app_version "${1:?app}" ;;
        repo)    shift; app_release_repo "${1:?app}" ;;
        pkg-version) shift; pkg_version "${1:?app}" "${2:?upstream version}" ;;
        *) echo "usage: lib.sh {version|repo} <app>" >&2; exit 2 ;;
    esac
    exit $?
fi
