#!/bin/bash
# 构建 / 导出 / 导入 Antumi 网页版镜像
#
# 三种交付形态，按现场条件选：
#   1) 在线：docker build 后 push 到可访问的仓库（需要 packages 写权限，本仓库尚未证实有）
#   2) 离线：docker build + docker save 出 tar，随 FPK 或单独分发，目标侧 docker load
#   3) 纯静态：没有 docker 权限时，只能交付 Dockerfile + compose，镜像由有权限的一端构建
#
# 用法:
#   bash build-image.sh build            # 只构建
#   bash build-image.sh export <out.tar> # 构建并导出
#   bash build-image.sh load <in.tar>    # 导入离线 tar
#   bash build-image.sh verify           # 不构建，只校验上下文
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
IMAGE="${ANTUMI_IMAGE:-antumi-web:0.22.4-6}"

die() { echo "ERROR: $*" >&2; exit 1; }
need_docker() {
    command -v docker >/dev/null 2>&1 || die "没有 docker CLI"
    docker info >/dev/null 2>&1 || die "docker 守护进程不可达（当前账号不在 docker 组？）"
}

verify_context() {
    echo "== 镜像构建上下文校验 =="
    for f in Dockerfile docker-compose.yaml gate.py entrypoint.sh healthcheck.sh; do
        [ -f "${HERE}/${f}" ] || die "缺少 ${f}"
    done
    bash -n "${HERE}/entrypoint.sh" || die "entrypoint.sh 语法错误"
    bash -n "${HERE}/healthcheck.sh" || die "healthcheck.sh 语法错误"
    python3 -m py_compile "${HERE}/gate.py" || die "gate.py 编译失败"
    grep -q '^FROM public.ecr.aws/docker/library/debian:bookworm-slim@sha256:' "${HERE}/Dockerfile" \
        || die "Dockerfile 的基础镜像没有固定 digest"
    # 只看有效配置行，注释里出现的字面量不算
    if grep -vE '^[[:space:]]*#' "${HERE}/docker-compose.yaml" \
        | grep -qE 'privileged|docker\.sock|network_mode: *host'; then
        die "compose 出现禁止项（privileged / docker.sock / host network）"
    fi
    grep -q 'USER 1000:1000' "${HERE}/Dockerfile" || die "Dockerfile 没有切换到非 root 用户"
    echo "  OK"
}

case "${1:-verify}" in
    verify)
        verify_context
        ;;
    build)
        verify_context
        need_docker
        docker build -t "${IMAGE}" "${HERE}"
        echo "built ${IMAGE}"
        ;;
    export)
        OUT="${2:-${HERE}/antumi-web-0.22.4-6.tar}"
        verify_context
        need_docker
        docker build -t "${IMAGE}" "${HERE}"
        docker save "${IMAGE}" -o "${OUT}"
        echo "exported ${OUT}"
        echo "size   : $(stat -c %s "${OUT}") bytes"
        echo "sha256 : $(sha256sum "${OUT}" | awk '{print $1}')"
        ;;
    load)
        IN="${2:?用法: build-image.sh load <tar>}"
        [ -f "${IN}" ] || die "找不到 ${IN}"
        need_docker
        docker load -i "${IN}"
        echo "loaded ${IN}"
        ;;
    *)
        die "未知子命令: ${1}"
        ;;
esac
