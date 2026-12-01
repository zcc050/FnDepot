#!/bin/bash
# 解包 fpk 并在 /tmp 里跑一遍真实生命周期，验证装完能打开。
# 用法: bash scripts/smoke.sh <app> [port]
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"

APP="${1:?用法: smoke.sh <app> [port] [fpk]}"
PORT="${2:-18199}"
FPK="${3:-$(ls -t "${ROOT}/apps/${APP}"/dist/"${APP}"-*-x86.fpk 2>/dev/null | head -1)}"
[ -n "$FPK" ] && [ -f "$FPK" ] || { echo "没有找到 ${APP} 测试 FPK: $FPK" >&2; exit 1; }

W=$(mktemp -d /tmp/fnsmoke.XXXXXX)
trap 'TRIM_APPDEST=$W/dest TRIM_PKGVAR=$W/var TRIM_PKGHOME=$W/home bash $W/cmd/main stop >/dev/null 2>&1; rm -rf $W' EXIT
mkdir -p "$W/dest" "$W/var" "$W/home"
gzip -dc "$FPK" >"$W/package.tar" 2>/dev/null
tar -xf "$W/package.tar" -C "$W"
tar -xzf "$W/app.tgz" -C "$W/dest"
# 生产布局：cmd/* 装在 /var/apps/<app>/cmd，和 $TRIM_APPDEST 是两个不同目录。
# 原来沙箱把 cmd 留在 dest 里，掩盖了「脚本不能假设自己在安装目录下」这类 bug（alma 就踩过）。
mkdir -p "$W/cmd-stage" && cp -a "$W/cmd/." "$W/cmd-stage/" && rm -rf "$W/cmd" && mv "$W/cmd-stage" "$W/cmd"
CMD="$W/cmd"

export TRIM_APPDEST="$W/dest" TRIM_PKGVAR="$W/var" TRIM_PKGHOME="$W/home" launcher_port="$PORT"
export TRIM_TEMP_LOGFILE="$W/installer.log"
# magpie 还要一个网关端口：冲烟时避开生产在用的 3425
[ "$APP" = "magpie" ] && export MAGPIE_GATEWAY_PORT="${MAGPIE_GATEWAY_PORT:-$((PORT+100))}"
# ds-bot 的 launcher 默认绑 LAN IP（dsh 拒绝 0.0.0.0），沙箱里改用 127.0.0.1 才能探测。
[ "$APP" = "ds-bot" ] && export DSBOT_BIND=127.0.0.1
echo "== ${APP} $(basename "$FPK") port ${PORT}"
bash "$CMD/install_init" >/dev/null 2>&1 || { echo "FAIL install_init"; exit 1; }
bash "$CMD/install_callback" >/dev/null 2>&1 || { echo "FAIL install_callback"; exit 1; }

bash "$CMD/main" start || { echo "FAIL start"; tail -20 "$W/var/logs/${APP}.log"; exit 1; }
if [ "$APP" = ds-bot ]; then
    RELAY_CODE=$(curl -s -o /dev/null -m 4 -w '%{http_code}' "http://127.0.0.1:${PORT}/" || true)
    case "$RELAY_CODE" in 200|302|303|401) echo "== loopback relay http=${RELAY_CODE}" ;; *) echo "FAIL loopback relay http=${RELAY_CODE}"; exit 1 ;; esac
fi

# 端口与路径由 cmd/main 在启动后写入 ui/config（magpie 带 key，t3code 带配对令牌），启动后再读。
URL=$(PORT="$PORT" python3 -c 'import json,os,sys;d=json.load(open(sys.argv[1]));e=list(d[".url"].values())[0];p=str(e["port"]).replace("${launcher_port}",os.environ["PORT"]);print(e.get("protocol","http")+"://127.0.0.1:"+p+e.get("url","/"))' "$W/dest/ui/config")
DISPLAY_URL="${URL%%[?#]*}"
echo "== ui/config -> ${DISPLAY_URL}"
# dsh 系应用（ds-bot）用一次性 ?token= 换 cookie 后才放行首页，直接 GET 只会拿到 401；
# 从启动日志里取出 token 链接先换 cookie，再按 200 判定。
if [ "$APP" = ds-bot ]; then
    TOKEN_URL=$(python3 - "$W/var/logs/${APP}.log" <<'PYEOF'
import pathlib, re, sys
text = re.sub(r"\x1b\[[0-9;]*m", "", pathlib.Path(sys.argv[1]).read_text(errors="replace"))
# 只认 dsh 自己那行 web URL：日志里别的 token= 可能是插件凭据或模型 key。
urls = re.findall(r"dsh web: (https?://[^\s]*\?token=\S+)", text)
print(urls[-1] if urls else "")
PYEOF
)
    [ -n "$TOKEN_URL" ] || { echo "FAIL no DS Bot launch token"; exit 1; }
    # 桌面 iframe 打开 ui/config 的 url 时不自带凭据，所以 main 必须把本次启动的 token
    # 写进入口，否则从飞牛桌面点进来只会停在 401。这一步之前不在冒烟范围内，
    # 回写失效也能 PASS，等于白测。
    ENTRY_URL=$(python3 -c 'import json,sys;print(list(json.load(open(sys.argv[1]))[".url"].values())[0].get("url",""))' "$W/dest/ui/config")
    LOG_TOKEN="${TOKEN_URL##*token=}"
    case "$ENTRY_URL" in
        "/?token="*) ;;
        *) echo "FAIL ui/config 入口没带 token（url=$ENTRY_URL）"; exit 1 ;;
    esac
    [ "${ENTRY_URL#/?token=}" = "$LOG_TOKEN" ] \
        || { echo "FAIL ui/config 入口 token 与本次启动 token 不一致"; exit 1; }
    curl -fsS -c "$W/cj" -b "$W/cj" -o /dev/null --max-time 8 "$TOKEN_URL" \
        || { echo "FAIL DS Bot browser authentication"; exit 1; }
fi

code=000
for _ in $(seq 1 40); do
    code=$(curl -sSL -c "$W/cj" -b "$W/cj" -o /dev/null -w '%{http_code}' --max-time 8 "$URL" || true)
    [ "$code" = 200 ] && break
    sleep 2
done
bash "$CMD/main" status >/dev/null 2>&1; st=$?
echo "== http=${code} status_rc=${st}"
if [ "$st" != "0" ]; then echo "FAIL status_rc=$st"; tail -30 "$W/var/logs/${APP}.log"; exit 1; fi
case "$code" in
    200) : ;;
    *) echo "FAIL http=$code"; tail -30 "$W/var/logs/${APP}.log"; exit 1 ;;
esac
bash "$CMD/main" stop
if [ "$APP" = ds-bot ]; then
    [ ! -f "$W/var/ds-bot-relay.pid" ] || { echo "FAIL relay pidfile remains after stop"; exit 1; }
    ! ss -ltn | grep -q "127.0.0.1:${PORT} " || { echo "FAIL loopback relay port ${PORT} still listening"; exit 1; }
fi
[ "$APP" != t3code ] || echo "== NOTE T3 Code: HTTP only; browser pairing is not verified"
# 停了就不能继续对外发布一个已经失效的凭据。
if [ "$APP" = ds-bot ]; then
    STOPPED_URL=$(python3 -c 'import json,sys;print(list(json.load(open(sys.argv[1]))[".url"].values())[0].get("url",""))' "$W/dest/ui/config")
    [ "$STOPPED_URL" = "/" ] || { echo "FAIL 停机后入口 token 未复位（url=$STOPPED_URL）"; exit 1; }
fi
sleep 2
case "$APP" in
    alma) CHECK_PORTS="$PORT $((PORT+1))" ;;
    magpie) CHECK_PORTS="$PORT ${MAGPIE_GATEWAY_PORT}" ;;
    *) CHECK_PORTS="$PORT" ;;
esac
for check_port in $CHECK_PORTS; do
    if ss -tln | grep -q ":${check_port} "; then echo "FAIL 端口 ${check_port} 未释放"; exit 1; fi
done
echo "== PASS ${APP}"
