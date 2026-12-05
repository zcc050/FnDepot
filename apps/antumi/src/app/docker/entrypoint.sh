#!/usr/bin/env bash
# Antumi 容器入口：Xvfb → x11vnc → Electron → websockify → gate
#
# 分层与监听面：
#   gate       0.0.0.0:6778   容器唯一对外端口，负责登录/静态页/WS 鉴权
#   websockify 127.0.0.1:6779 只回环，被 gate 反向代理
#   x11vnc     127.0.0.1:5901 只回环，被 websockify 连接
#   Xvfb       :99           无 TCP 监听（-nolisten tcp）
#   CDP        127.0.0.1:9222 只回环，仅供容器内验收用，可用 ANTUMI_CDP=0 关闭
#
# 任何一步起不来都必须立刻非零退出，并清掉本次拉起的子进程。
set -Eeuo pipefail

APP_DIR="${ANTUMI_APP_DIR:-/opt/antumi}"
APP_BIN="${APP_DIR}/antumi"
DATA_DIR="${ANTUMI_DATA_DIR:-/data}"
SECRET_DIR="${DATA_DIR}/secrets"
PASS_FILE="${SECRET_DIR}/web_password"
NOVNC_WEB="${NOVNC_WEB:-/usr/share/novnc}"

DISPLAY_NUM="${ANTUMI_DISPLAY:-99}"
export DISPLAY=":${DISPLAY_NUM}"
SCREEN_GEOMETRY="${ANTUMI_GEOMETRY:-1920x1080x24}"

VNC_PORT="${ANTUMI_VNC_PORT:-5901}"
WS_PORT="${ANTUMI_WS_PORT:-6779}"
GATE_PORT="${ANTUMI_GATE_PORT:-6778}"
CDP_PORT="${ANTUMI_CDP_PORT:-9222}"
ENABLE_CDP="${ANTUMI_CDP:-1}"

ELECTRON_EXTRA="${ANTUMI_ELECTRON_ARGS:-}"

XVFB_PID=""
VNC_PID=""
ELECTRON_PID=""
WS_PID=""
GATE_PID=""
STARTED=0

log() { printf '%s [entrypoint] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() { log "FATAL: $*"; exit 1; }

cleanup() {
  local rc=$?
  if [ "${STARTED}" = "1" ]; then
    log "shutting down (rc=${rc})"
  fi
  for pid in "${GATE_PID}" "${WS_PID}" "${ELECTRON_PID}" "${VNC_PID}" "${XVFB_PID}"; do
    [ -n "${pid}" ] || continue
    kill -TERM "${pid}" 2>/dev/null || true
  done
  # 只等自己拉起的 PID，不做宽泛 pkill
  for pid in "${GATE_PID}" "${WS_PID}" "${ELECTRON_PID}" "${VNC_PID}" "${XVFB_PID}"; do
    [ -n "${pid}" ] || continue
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      kill -0 "${pid}" 2>/dev/null || break
      sleep 0.2
    done
    kill -KILL "${pid}" 2>/dev/null || true
  done
  exit "${rc}"
}
trap cleanup EXIT INT TERM

wait_port() { # host port timeout_seconds
  local host="$1" port="$2" deadline=$(( SECONDS + $3 ))
  while [ "${SECONDS}" -lt "${deadline}" ]; do
    if (exec 3<>"/dev/tcp/${host}/${port}") 2>/dev/null; then
      # 注意：这里绝对不能写 `2>/dev/null`——exec 不带命令时重定向作用于当前 shell
      # 本身，会把整个进程的 stderr 永久接到 /dev/null，之后所有 log/die 全部消失。
      exec 3<&- 3>&- || true
      return 0
    fi
    sleep 0.2
  done
  return 1
}

# ---------- 0. 前置检查 ----------
[ -x "${APP_BIN}" ] || die "Electron 主程序不存在或不可执行: ${APP_BIN}"
[ -f "${NOVNC_WEB}/vnc.html" ] || die "noVNC 静态资源缺失: ${NOVNC_WEB}/vnc.html"

# 口令从环境变量落到 0600 文件，然后立刻从环境里清掉：
#   * 文件是唯一读取源（gate 用 --password-file）
#   * 清掉环境变量，避免子进程继承、避免被 /proc/<pid>/environ 读到
mkdir -p "${SECRET_DIR}"
chmod 700 "${SECRET_DIR}"
if [ -n "${ANTUMI_WEB_PASSWORD:-}" ]; then
  umask 077
  printf '%s' "${ANTUMI_WEB_PASSWORD}" > "${PASS_FILE}"
  unset ANTUMI_WEB_PASSWORD
  log "口令已写入 ${PASS_FILE}（0600），环境变量已清除"
fi
[ -f "${PASS_FILE}" ] || die "口令文件不存在: ${PASS_FILE}（安装时应由 fnOS 向导写入）"
if [ "$(stat -c '%a' "${PASS_FILE}")" != "600" ]; then
  log "口令文件权限不是 600，修正为 600"
  chmod 600 "${PASS_FILE}"
fi
if [ ! -s "${PASS_FILE}" ]; then
  die "口令文件为空: ${PASS_FILE}"
fi

mkdir -p "${DATA_DIR}/home" "${DATA_DIR}/config" "${DATA_DIR}/cache" "${DATA_DIR}/logs"
export HOME="${DATA_DIR}/home"
export XDG_CONFIG_HOME="${DATA_DIR}/config"
export XDG_CACHE_HOME="${DATA_DIR}/cache"
export XDG_DATA_HOME="${DATA_DIR}/home/.local/share"
export TMPDIR="${DATA_DIR}/tmp"
mkdir -p "${TMPDIR}"

# ---------- 1. Xvfb ----------
log "starting Xvfb ${DISPLAY} ${SCREEN_GEOMETRY}"
Xvfb "${DISPLAY}" -screen 0 "${SCREEN_GEOMETRY}" -nolisten tcp -noreset \
  >"${DATA_DIR}/logs/xvfb.log" 2>&1 &
XVFB_PID=$!
STARTED=1
sleep 0.5
kill -0 "${XVFB_PID}" 2>/dev/null || die "Xvfb 启动后立即退出，见 ${DATA_DIR}/logs/xvfb.log"
[ -S "/tmp/.X11-unix/X${DISPLAY_NUM}" ] || die "X socket 未就绪: /tmp/.X11-unix/X${DISPLAY_NUM}"

# ---------- 2. x11vnc（只回环，口令由 gate 负责，RFB 不再二次设密） ----------
log "starting x11vnc on 127.0.0.1:${VNC_PORT} (localhost only)"
x11vnc -display "${DISPLAY}" -rfbport "${VNC_PORT}" -localhost -nopw \
  -forever -shared -noxdamage -repeat -nolookup -nossl -quiet \
  >"${DATA_DIR}/logs/x11vnc.log" 2>&1 &
VNC_PID=$!
if ! wait_port 127.0.0.1 "${VNC_PORT}" 20; then
  log "x11vnc 未在 20s 内监听 ${VNC_PORT}，末尾日志："
  tail -n 20 "${DATA_DIR}/logs/x11vnc.log" >&2 || true
  die "x11vnc 启动失败"
fi

# ---------- 3. Electron（非 root，禁沙箱需明示） ----------
ELECTRON_ARGS=(--no-sandbox --disable-gpu --disable-dev-shm-usage
               --disable-software-rasterizer --disable-features=UseOzonePlatform)
if [ "${ENABLE_CDP}" = "1" ]; then
  ELECTRON_ARGS+=("--remote-debugging-address=127.0.0.1"
                  "--remote-debugging-port=${CDP_PORT}")
fi
# shellcheck disable=SC2206
if [ -n "${ELECTRON_EXTRA}" ]; then
  ELECTRON_ARGS+=(${ELECTRON_EXTRA})
fi

log "starting Electron as uid=$(id -u) gid=$(id -g)"
# AppRun 里 `BIN="$APPDIR/antumi"`，且 APPDIR 反推依赖 $1，直接执行真实二进制最稳
"${APP_BIN}" "${ELECTRON_ARGS[@]}" \
  >"${DATA_DIR}/logs/electron.log" 2>&1 &
ELECTRON_PID=$!
sleep 3
kill -0 "${ELECTRON_PID}" 2>/dev/null || {
  log "Electron 启动后立即退出，末尾日志："
  tail -n 40 "${DATA_DIR}/logs/electron.log" >&2 || true
  die "Electron 启动失败"
}

# 等一个真实窗口出现（不是只看进程活着）
window_ready=0
for _ in $(seq 1 40); do
  if command -v xdotool >/dev/null 2>&1; then
    if [ -n "$(xdotool search --onlyvisible --name '.' 2>/dev/null | head -n 1)" ]; then
      window_ready=1
      break
    fi
  else
    window_ready=1
    break
  fi
  sleep 0.5
done
[ "${window_ready}" = "1" ] || {
  log "40 次轮询内未出现可见窗口，末尾日志："
  tail -n 40 "${DATA_DIR}/logs/electron.log" >&2 || true
  die "Electron 桌面未渲染出窗口"
}
log "Electron window is up"

if [ "${ENABLE_CDP}" = "1" ]; then
  if wait_port 127.0.0.1 "${CDP_PORT}" 15; then
    log "CDP ready on 127.0.0.1:${CDP_PORT}"
  else
    log "WARN CDP 未在 127.0.0.1:${CDP_PORT} 监听（不影响网页访问，验收层③将不可用）"
  fi
fi

# ---------- 4. websockify（只回环，给 gate 用） ----------
log "starting websockify on 127.0.0.1:${WS_PORT}"
python3 -m websockify --web "${NOVNC_WEB}" --heartbeat 30 \
  "127.0.0.1:${WS_PORT}" "127.0.0.1:${VNC_PORT}" \
  >"${DATA_DIR}/logs/websockify.log" 2>&1 &
WS_PID=$!
if ! wait_port 127.0.0.1 "${WS_PORT}" 20; then
  log "websockify 未在 20s 内监听 ${WS_PORT}，末尾日志："
  tail -n 20 "${DATA_DIR}/logs/websockify.log" >&2 || true
  die "websockify 启动失败"
fi

# ---------- 5. gate（唯一对外端口） ----------
log "starting gate on 0.0.0.0:${GATE_PORT} -> 127.0.0.1:${WS_PORT}"
python3 /usr/local/bin/antumi-gate.py \
  --password-file "${PASS_FILE}" \
  --web "${NOVNC_WEB}" \
  --listen-host 0.0.0.0 --listen-port "${GATE_PORT}" \
  --backend-host 127.0.0.1 --backend-port "${WS_PORT}" \
  >"${DATA_DIR}/logs/gate.log" 2>&1 &
GATE_PID=$!
if ! wait_port 127.0.0.1 "${GATE_PORT}" 20; then
  log "gate 未在 20s 内监听 ${GATE_PORT}，末尾日志："
  tail -n 20 "${DATA_DIR}/logs/gate.log" >&2 || true
  die "gate 启动失败"
fi

if ! curl -fsS --max-time 5 "http://127.0.0.1:${GATE_PORT}/healthz" >/dev/null; then
  die "gate /healthz 未通过"
fi
log "all layers up: gate :${GATE_PORT} -> ws :${WS_PORT} -> vnc :${VNC_PORT} -> X ${DISPLAY}"

# ---------- 6. 监督：任一关键进程退出即整体退出 ----------
while :; do
  for pair in "electron:${ELECTRON_PID}" "gate:${GATE_PID}" \
              "websockify:${WS_PID}" "x11vnc:${VNC_PID}" "xvfb:${XVFB_PID}"; do
    name="${pair%%:*}"
    pid="${pair##*:}"
    if ! kill -0 "${pid}" 2>/dev/null; then
      log "FATAL: ${name} (pid ${pid}) 已退出，容器退出"
      exit 1
    fi
  done
  sleep 5
done
