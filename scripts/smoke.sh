#!/bin/bash
# 解包 fpk 并在 /tmp 里跑一遍真实生命周期，验证装完能打开。
# 用法: bash scripts/smoke.sh <app> [port]
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"

APP="${1:?用法: smoke.sh <app> [port] [fpk]}"
PORT="${2:-18199}"
FPK="${3:-$(ls -t "${ROOT}/apps/${APP}"/dist/"${APP}"-*-x86.fpk 2>/dev/null | head -1)}"
[ -n "$FPK" ] && [ -f "$FPK" ] || { echo "没有找到 ${APP} 测试 FPK: $FPK" >&2; exit 1; }

W=$(mktemp -d "${TMPDIR:-/tmp}/fnsmoke.XXXXXX")
# 保留原退出码：stop 在沙箱里必然失败（没有 docker 权限），不这样做会把 exit 3(SKIP)
# 改写成 1(FAIL)，docker 应用就永远发不出去。
trap 'rc=$?; TRIM_APPDEST=$W/dest TRIM_PKGVAR=$W/var TRIM_PKGHOME=$W/home bash $W/cmd/main stop >/dev/null 2>&1 || true; rm -rf $W || true; exit $rc' EXIT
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

# docker 应用（config/resource 声明 docker-project）需要真的起容器才算测过；
# 本机沙箱常常没有 docker 权限，那就只做静态断言并 exit 3 ——
# 让调用方记 SKIP，而不是假装 PASS（也避免所有 docker 应用永远发不出去）。
IS_DOCKER=0
grep -q '"docker-project"' "$W/dest/config/resource" 2>/dev/null && IS_DOCKER=1
DOCKER_READY=0
if [ "$IS_DOCKER" = "1" ] && command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    DOCKER_READY=1
fi
bash "$CMD/install_init" >/dev/null 2>&1 || { echo "FAIL install_init"; exit 1; }
bash "$CMD/install_callback" >/dev/null 2>&1 || { echo "FAIL install_callback"; exit 1; }

if [ "$IS_DOCKER" = "1" ] && [ "$DOCKER_READY" = "0" ]; then
    echo "== SKIP container start：docker daemon 不可用（沙箱无权限），改做静态校验"
    compose_file="$W/dest/app/docker-compose.yaml"
    [ -f "$compose_file" ] || { echo "FAIL 缺 app/docker-compose.yaml"; exit 1; }
    if command -v docker >/dev/null 2>&1; then
        docker compose -f "$compose_file" config --quiet >/dev/null 2>&1 \
            || { echo "FAIL compose 解析失败"; docker compose -f "$compose_file" config 2>&1 | tail -5; exit 1; }
        echo "== compose 解析通过"
    else
        echo "== 跳过 compose 解析（没有 docker CLI）"
    fi
    if grep -q 'boot\.sh' "$compose_file" 2>/dev/null; then
        boot="$W/dest/app/boot.sh"
        [ -f "$boot" ] || { echo "FAIL compose 引用了 ./boot.sh，但包里没有 app/boot.sh"; exit 1; }
        sh -n "$boot" || { echo "FAIL boot.sh 语法错误"; exit 1; }
        echo "== boot.sh 语法通过"
    else
        echo "== compose 未引用 boot.sh，跳过"
    fi
    for f in "$CMD"/*; do
        case "$(basename "$f")" in
            common|main|install_init|install_callback|config_init|config_callback|uninstall_init|uninstall_callback|upgrade_init|upgrade_callback)
                bash -n "$f" || { echo "FAIL $(basename "$f") 语法错误"; exit 1; } ;;
        esac
    done
    echo "== cmd/* 语法通过"
    # 数据目录由 install_init 校验过了（它失败这里根本到不了），不再重复断言：
    # 各应用的目录布局不同，写死某个子目录名只会把别的应用判红。
    echo "== SKIP 冒烟结论：本机无 docker 权限，容器未启动；需真机安装验证"
    exit 3
fi

bash "$CMD/main" start || { echo "FAIL start"; tail -20 "$W/var/logs/${APP}.log"; exit 1; }
if [ "$APP" = ds-bot ] && [ "${DSBOT_BIND:-}" != "127.0.0.1" ]; then
    RELAY_CODE=$(curl -s -o /dev/null -m 4 -w '%{http_code}' "http://127.0.0.1:${PORT}/" || true)
    RELAY_LOC=$(curl -s -o /dev/null -m 6 -D - "http://127.0.0.1:${PORT}/" | tr -d '\r' | awk -F': ' 'tolower($1)=="location"{print $2}')
    case "$RELAY_CODE" in 302) ;; *) echo "FAIL loopback relay first-open http=${RELAY_CODE} (want 302 to token)"; exit 1 ;; esac
    case "$RELAY_LOC" in
        "?token="*) echo "== loopback relay 302 -> relative tokenized entry (mount-safe)" ;;
        "/?token="*) echo "FAIL relay redirect is root-absolute, escapes /app/<name>/ mount: ${RELAY_LOC}"; exit 1 ;;
        *) echo "FAIL relay redirect lacks token: ${RELAY_LOC}"; exit 1 ;;
    esac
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

# Alma 的 Web 前端是 WASM（desktop-native 编译到浏览器）：HTTP 200 测不出前端 panic
# （设置→网络搜索→打开 Google 设置、Herdr→军团→添加项目 会直接让 Go 程序 panic 退出）。
# 有 chromium + node(>=22) 就真点一遍；KNOWN 表里的上游已知 bug 只报 KNOWN 不拦发布，
# 新的 panic 判 FAIL。缺依赖就明确 SKIP，不假装测过。
if [ "$APP" = alma ]; then
    # arm 包是在 qemu-user 里跑 server，再套一层无头浏览器冒烟不稳，跳过（x86 才跑）。
    if [ -z "${QEMU_LD_PREFIX:-}" ] && command -v chromium >/dev/null 2>&1 && command -v node >/dev/null 2>&1 \
        && node -e 'process.exit(typeof WebSocket === "function" ? 0 : 1)' 2>/dev/null; then
        echo "== alma UI 冒烟（headless chromium）"
        TMPDIR=/tmp node "$ROOT/tests/alma_ui_smoke.js" "$URL" --api="http://127.0.0.1:$((PORT + 1))" --shots="$W" \
            || { echo "FAIL alma UI 冒烟"; tail -40 "$W/var/logs/${APP}.log"; exit 1; }
    else
        echo "== SKIP alma UI 冒烟（qemu arm 包，或缺 chromium / node >= 22）"
    fi
fi
if [ "$APP" = ds-bot ] && [ "${DSBOT_BIND:-}" != "127.0.0.1" ]; then
    JW="$W/cj-relay"; rm -f "$JW"
    curl -s -c "$JW" -b "$JW" -L -o /dev/null -m 10 "http://127.0.0.1:${PORT}/" || true
    RCODE=$(curl -s -b "$JW" -o /dev/null -w '%{http_code}' -m 8 "http://127.0.0.1:${PORT}/")
    [ "$RCODE" = 200 ] || { echo "FAIL desktop entry after redirect http=$RCODE"; exit 1; }
    echo "== desktop entry reaches 200 through relay"
fi
if [ "$APP" = ds-bot ] && [ "${DSBOT_BIND:-}" = "127.0.0.1" ]; then
    # Sandbox pins dsh to loopback, so exercise the desktop relay explicitly:
    # relay must turn a bare "/" into 302 -> ?token=..., and the tokenized
    # first open must end at 200 with dsh's own cookie.
    RL_PORT=$((PORT+2))
    RL_TOKEN=$(grep -o 'dsh web: https\?://[^ ]*[?&]token=[[:alnum:]_-]\{16,\}' "$W/var/logs/${APP}.log" | tail -1 | sed 's/.*token=//')
    [ -n "$RL_TOKEN" ] || { echo "FAIL no launch token for relay test"; exit 1; }
    # LAN address must also reach the real relay (main binds it on 0.0.0.0:PORT).
    LANIP=$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1);exit}}')
    if [ -n "$LANIP" ]; then
        LBC=$(curl -s -o /dev/null -m 4 -w '%{http_code}' "http://$LANIP:${PORT}/" || true)
        [ "$LBC" = 302 ] || { echo "FAIL LAN bare / on $LANIP:${PORT} http=$LBC (want 302)"; exit 1; }
        echo "== LAN bare / 302->token OK ($LANIP:${PORT})"
    fi
    bash "$CMD/relay" "$RL_PORT" 127.0.0.1 "$((PORT+1))" "$RL_TOKEN" >>"$W/relay-test.log" 2>&1 &
    RL_PID=$!
    RL_OK=0
    for _ in $(seq 1 40); do
        sleep 0.25
        RL_CODE=$(curl -s -o /dev/null -m 3 -w '%{http_code}' "http://127.0.0.1:${RL_PORT}/" || true)
        [ "$RL_CODE" = 302 ] && { RL_OK=1; break; }
    done
    if [ "$RL_OK" != 1 ]; then echo "FAIL relay first open http=${RL_CODE:-000} (want 302)"; kill $RL_PID 2>/dev/null; exit 1; fi
    RL_LOC=$(curl -s -o /dev/null -m 5 -D - "http://127.0.0.1:${RL_PORT}/" | tr -d '\r' | awk -F': ' 'tolower($1)=="location"{print $2}')
    case "$RL_LOC" in
        "?token="*) : ;;
        "/?token="*) echo "FAIL relay redirect is root-absolute (escapes /app/<name>/ mount): $RL_LOC"; kill $RL_PID 2>/dev/null; exit 1 ;;
        *) echo "FAIL relay redirect lacks token: $RL_LOC"; kill $RL_PID 2>/dev/null; exit 1 ;;
    esac
    RJ="$W/cj-relay"; rm -f "$RJ"
    curl -s -c "$RJ" -b "$RJ" -L -o /dev/null -m 10 "http://127.0.0.1:${RL_PORT}/" || true
    RL_FINAL=$(curl -s -b "$RJ" -o /dev/null -w '%{http_code}' -m 8 "http://127.0.0.1:${RL_PORT}/" || true)
    [ "$RL_FINAL" = 200 ] || { echo "FAIL relay authenticated entry http=$RL_FINAL"; kill $RL_PID 2>/dev/null; exit 1; }
    # Stale/foreign cookie must not dead-end at 401 (the real-world symptom).
    RL_STALE=$(curl -s -o /dev/null -w '%{http_code}' -H 'Cookie: dsh-auth-bogus=d4.x.y' "http://127.0.0.1:${RL_PORT}/" || true)
    [ "$RL_STALE" = 302 ] || { echo "FAIL relay with stale cookie http=$RL_STALE (want 302)"; kill $RL_PID 2>/dev/null; exit 1; }
    # A root URL carrying a STALE ?token= (fnOS/FN-Connect remote replays one) must
    # also 302 to the current token, not dead-end at dsh's 401.
    RL_WTOK=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${RL_PORT}/?token=STALE_TOKEN_OLD" || true)
    [ "$RL_WTOK" = 302 ] || { echo "FAIL relay stale-token-in-url http=$RL_WTOK (want 302)"; kill $RL_PID 2>/dev/null; exit 1; }
    # The stale cookie must be cleared so one follow lands on 200, not 401 again.
    RSJ="$W/cj-stale"; rm -f "$RSJ"
    curl -s -c "$RSJ" -b "$RSJ" -L -o /dev/null -m 10 -H 'Cookie: dsh-auth-bogus=d4.x.y' "http://127.0.0.1:${RL_PORT}/" || true
    RL_STALE_FINAL=$(curl -s -b "$RSJ" -o /dev/null -w '%{http_code}' -m 8 -H 'Cookie: dsh-auth-bogus=d4.x.y' "http://127.0.0.1:${RL_PORT}/" || true)
    [ "$RL_STALE_FINAL" = 200 ] || { echo "FAIL stale cookie follow final=$RL_STALE_FINAL (want 200)"; kill $RL_PID 2>/dev/null; exit 1; }
    # Repeated open with a valid cookie must stay 200 with no redirect loop.
    RL_AGAIN=$(curl -s -b "$RJ" -o /dev/null -w '%{num_redirects} %{http_code}' "http://127.0.0.1:${RL_PORT}/" || true)
    kill $RL_PID 2>/dev/null
    [ "$RL_AGAIN" = "0 200" ] || { echo "FAIL relay valid-cookie reopen '$RL_AGAIN'"; exit 1; }
    echo "== desktop relay 302->token->200 OK (stale cookie also redirected, no loop)"
fi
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
