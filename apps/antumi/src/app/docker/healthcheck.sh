#!/usr/bin/env bash
# Antumi 容器健康检查：覆盖 网关 → websockify → x11vnc → Electron 整条桌面链路。
#
# 只判 HTTP 200 是不够的（这正是旧实现假通过的根因）。这里逐层验证：
#   1) gate /healthz 返回 ok
#   2) 未带会话访问 /vnc.html 会被重定向到 /login（证明认证真的在拦）
#   3) 登录接口能拿到会话，随后 /vnc.html 返回 200 且内容含 noVNC 标记
#   4) 用会话发起 WebSocket 升级，能拿到后端返回的 101（证明 RFB 通道真的通）
#   5) 容器内 x11vnc 端口可连、Electron 进程还活着
#
# 口令全程不出现在命令行参数里：经临时文件交给 curl 的 --data-urlencode name@file，
# 否则同容器内任何进程都能从 /proc/<pid>/cmdline 读到它。
set -uo pipefail

GATE_PORT="${ANTUMI_GATE_PORT:-6778}"
VNC_PORT="${ANTUMI_VNC_PORT:-5901}"
PASS_FILE="${ANTUMI_DATA_DIR:-/data}/secrets/web_password"
BASE="http://127.0.0.1:${GATE_PORT}"

JAR="$(mktemp)"
PW_TMP="$(mktemp)"
trap 'rm -f "${JAR}" "${PW_TMP}"' EXIT
chmod 600 "${JAR}" "${PW_TMP}"

fail() { echo "unhealthy: $*" >&2; exit 1; }

# 1) 健康检查端点
curl -fsS --max-time 5 "${BASE}/healthz" 2>/dev/null | grep -q '"ok": *true' \
  || fail "gate /healthz 不可用"

# 2) 未认证访问必须被挡
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "${BASE}/vnc.html" 2>/dev/null)
[ "${code}" = "302" ] || fail "未认证访问 /vnc.html 期望 302，实际 ${code}"

# 3) 登录 + 静态页内容特征
[ -r "${PASS_FILE}" ] || fail "口令文件不可读: ${PASS_FILE}"
tr -d '\r\n' <"${PASS_FILE}" >"${PW_TMP}"
[ -s "${PW_TMP}" ] || fail "口令文件为空: ${PASS_FILE}"
# 登录要带 Origin：gate 现在拒绝没有 Origin 也没有 Sec-Fetch-Site 的 POST（P1-6），
# 这里按浏览器行为发，而不是为了让检查通过去放宽 gate。
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 \
  -H "Origin: ${BASE}" -c "${JAR}" \
  --data-urlencode "password@${PW_TMP}" "${BASE}/login" 2>/dev/null)
[ "${code}" = "302" ] || fail "登录期望 302，实际 ${code}"

body=$(curl -fsS --max-time 8 -b "${JAR}" "${BASE}/vnc.html" 2>/dev/null) \
  || fail "带会话访问 /vnc.html 失败"
printf '%s' "${body}" | grep -qi 'novnc\|rfb\|vnc' \
  || fail "/vnc.html 内容不含 noVNC 标记（疑似拿到错误页）"

# 4) WebSocket 升级必须真的拿到后端 101。
#    用 python3 发原始请求，而不是 curl：curl 的 upgrade 语义在不同版本上不一致，
#    而且这里要断言的是「gate 透传到 websockify、且 RFB 握手真的回来了」。
SID=$(awk '$6 == "antumi_session" {print $7}' "${JAR}" 2>/dev/null | tail -n 1)
[ -n "${SID}" ] || fail "登录后没拿到会话 cookie"

ANTUMI_HC_PORT="${GATE_PORT}" ANTUMI_HC_SID="${SID}" python3 - <<'PY' || fail "WebSocket 升级未拿到 101，或 101 之后没收到 RFB 握手（x11vnc 可能已死）"
import os, socket, sys, time

port = int(os.environ["ANTUMI_HC_PORT"])
sid = os.environ["ANTUMI_HC_SID"]
req = (
    "GET /websockify HTTP/1.1\r\n"
    f"Host: 127.0.0.1:{port}\r\n"
    f"Cookie: antumi_session={sid}\r\n"
    "Connection: Upgrade\r\n"
    "Upgrade: websocket\r\n"
    "Sec-WebSocket-Version: 13\r\n"
    "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
    "\r\n"
)
try:
    sock = socket.create_connection(("127.0.0.1", port), timeout=8)
except OSError as exc:
    print(f"connect failed: {exc}", file=sys.stderr)
    sys.exit(1)

try:
    sock.sendall(req.encode("latin-1"))
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk

    head, _, rest = buf.partition(b"\r\n\r\n")
    line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    if " 101 " not in f" {line} ":
        print(f"unexpected status line: {line}", file=sys.stderr)
        sys.exit(1)

    # 101 只说明 upgrade 被接受：websockify 在连上后端之前就会回 101，
    # x11vnc 已经死掉时也可能拿到 101。继续读一帧，必须看到 x11vnc 的
    # RFB 握手前缀（websockify 会把它包成 WS 二进制帧）。
    deadline = time.time() + 8.0
    seen = rest
    while b"RFB 003." not in seen and time.time() < deadline:
        try:
            sock.settimeout(max(0.1, deadline - time.time()))
            chunk = sock.recv(4096)
        except OSError:
            chunk = b""
        if not chunk:
            break
        seen += chunk
    if b"RFB 003." not in seen:
        print(f"got 101 but no RFB handshake ({len(seen)} bytes)", file=sys.stderr)
        sys.exit(1)
finally:
    try:
        sock.close()
    except OSError:
        pass

sys.exit(0)
sys.exit(0)
PY

# 5) 容器内各层进程
if ! (exec 3<>"/dev/tcp/127.0.0.1/${VNC_PORT}") 2>/dev/null; then
  fail "x11vnc ${VNC_PORT} 不可连"
fi
pgrep -f '/opt/antumi/antumi' >/dev/null 2>&1 || fail "Electron 进程不存在"

echo "healthy"
exit 0
