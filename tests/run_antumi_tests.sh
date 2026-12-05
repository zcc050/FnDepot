#!/usr/bin/env bash
# Antumi 0.22.4-4 候选包的全部离线回归。
#
# 这六层都不需要 docker 守护进程、不需要 X11、不需要 websockify：
#   gate        真起 HTTP 服务、真发请求，验证认证保护静态页与 WebSocket
#   lifecycle   真跑 cmd/ 脚本，把 docker 换成可控假实现，验证退出码与副作用
#   package     静态断言包结构与配置（is_docker / docker-project / compose 基线）
#   healthcheck 起假 gate（可开关 RFB 帧）真跑 healthcheck.sh，验证不再 101 假通过
#   verify      合成 fpk 跑 scripts/verify_fpk.py，验证 M4 的 docker-project 校验
#   smoke       验证 M5 的冲烟守卫（生产路径隔离、同名容器拒绝）
#
# 用法：bash tests/run_antumi_tests.sh
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "${HERE}/.." || exit 1

FAILED=0

run() {
    local name="$1"; shift
    echo
    echo "===== ${name} ====="
    "$@"
    local rc=$?
    if [ "${rc}" -eq 0 ]; then
        echo "----- ${name}: PASS (exit 0)"
    else
        echo "----- ${name}: FAIL (exit ${rc})"
        FAILED=1
    fi
    return 0
}

run "gate"      python3 tests/antumi_gate_test.py
run "lifecycle" python3 tests/antumi_lifecycle_test.py
run "package"   python3 tests/antumi_package_test.py
run "healthcheck" python3 tests/antumi_healthcheck_test.py
run "verify"    python3 tests/verify_fpk_test.py
run "smoke"     python3 tests/smoke_docker_test.py

echo
if [ "${FAILED}" -eq 0 ]; then
    echo "ALL PASS"
    exit 0
fi
echo "SOME TESTS FAILED"
exit 1
