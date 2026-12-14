#!/bin/bash
# GitHub 出口选择（被 scripts/lib.sh 与 scripts/auto_update.sh source）。
# 实测（2026-12-14）：git ls-remote 直连 165s 后 exit 128，走本机 7890 代理 1.31s。
# 先探测再用，探测不通就彻底退回直连——代理挂了不能变成新的单点故障。
# 只 export 到当前进程，不碰任何系统或用户级代理配置。
FNDEPOT_PROXY="${FNDEPOT_PROXY:-http://192.168.1.171:7890}"
_fndepot_probe() {  # 探的是真正要用的域名，不是通用连通性
    curl -s -o /dev/null -m 8 --proxy "$FNDEPOT_PROXY" -I https://github.com/ 2>/dev/null
}
if [ -n "$FNDEPOT_PROXY" ] && { _fndepot_probe || _fndepot_probe; }; then
    export http_proxy="$FNDEPOT_PROXY"  https_proxy="$FNDEPOT_PROXY"
    export HTTP_PROXY="$FNDEPOT_PROXY"  HTTPS_PROXY="$FNDEPOT_PROXY"
    export no_proxy="localhost,127.0.0.1,::1,192.168.0.0/16"
    export NO_PROXY="localhost,127.0.0.1,::1,192.168.0.0/16"
    FNDEPOT_PROXY_ACTIVE=1
else
    FNDEPOT_PROXY=""
    FNDEPOT_PROXY_ACTIVE=0
fi
