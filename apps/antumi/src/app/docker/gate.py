#!/usr/bin/env python3
"""Antumi 网页入口网关（容器内唯一对外监听的进程）。

为什么需要这一层
----------------
noVNC 的静态页和 RFB 的 WebSocket 通道在 websockify 里走的是两条完全不同的代码路径：
静态页经过 `do_GET()`，而 WebSocket 升级走 `handle_upgrade()`，**不经过 `do_GET()`**。
所以 websockify 自带的 `--web-auth` 只保护静态页，RFB 通道仍然裸奔。
本网关把两者收进同一个 handler：静态资源、登录表单、`/healthz`、
以及 WebSocket 升级，全部先过同一份会话校验，未认证一律拒绝。

架构
----
    client ──▶ gate.py :6778 ──(静态页/登录/健康检查，自带)
                            └──(WebSocket 升级，认证后 TCP 透传)──▶ websockify :6779 ──▶ x11vnc :5901

gate.py 只做 HTTP 语义与鉴权，**不解析 WebSocket 帧**；认证通过后把原始升级请求
原样转发给回环上的 websockify，再做双向字节流透传。这样既不依赖 websockify 的内部
类结构（0.9/0.10/0.13 都能用），也不会在网关里引入帧解析的 bug。

口令来源只有一处：`--password-file`。不进 URL、不进环境变量、不进日志、不进源码。
"""

from __future__ import annotations

import argparse
import functools
import hmac
import http.cookies
import http.server
import json
import os
import re
import secrets
import select
import socket
import sys
import threading
import time
from urllib.parse import unquote_plus

SESSION_COOKIE = "antumi_session"
SESSION_TTL = 12 * 3600
MIN_PASSWORD_LEN = 8
MAX_LOGIN_BODY = 4096
SPLICE_IDLE_TIMEOUT = 3600.0

# 明确拒绝的弱口令（含旧实现里那个硬编码兜底口令 antumi123）
WEAK_PASSWORDS = {
    "antumi123", "password", "passw0rd", "12345678", "123456789",
    "admin123", "antumi", "changeme", "qwerty123", "11111111",
    "00000000", "adminadmin",
}


def read_password(path: str) -> str:
    """读口令文件。任何不合规都直接抛错——绝不降级到内置默认值。"""
    with open(path, "r", encoding="utf-8") as f:
        pw = f.read().strip()
    if not pw:
        raise ValueError(f"口令文件为空: {path}")
    if len(pw) < MIN_PASSWORD_LEN:
        raise ValueError(f"口令长度不足 {MIN_PASSWORD_LEN} 位")
    if pw.lower() in WEAK_PASSWORDS:
        raise ValueError("口令在弱口令黑名单里，拒绝启动")
    return pw


class SessionStore:
    """内存会话表。进程重启即失效（用户重新登录一次）。"""

    def __init__(self, ttl: int = SESSION_TTL) -> None:
        self._ttl = ttl
        self._data: dict[str, float] = {}
        self._lock = threading.Lock()

    def issue(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._data[token] = time.time() + self._ttl
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self._lock:
            exp = self._data.get(token)
            if exp is None:
                return False
            if exp < time.time():
                self._data.pop(token, None)
                return False
        return True

    def revoke(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._data.pop(token, None)

    def count(self) -> int:
        with self._lock:
            return len(self._data)


class LoginLimiter:
    """按来源 IP 限速，挡在线爆破。"""

    # P2：_fails 按 IP 记账且无上限 —— 大量源 IP 的爆破可以把内存撑爆。
    # 这里给上限，并在每次记账时清扫过期条目 / 按最早命中淘汰。
    MAX_TRACKED = 4096

    def __init__(self, max_failures: int = 5, window: float = 60.0) -> None:
        self._max = max_failures
        self._window = window
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _sweep(self) -> None:
        """丢掉已过期的 IP；仍超上限时按最早一次命中淘汰。调用方须持锁。"""
        now = time.time()
        for ip in [ip for ip, hits in self._fails.items()
                   if not hits or now - hits[-1] >= self._window]:
            self._fails.pop(ip, None)
        overflow = len(self._fails) - self.MAX_TRACKED
        if overflow > 0:
            for ip in sorted(self._fails, key=lambda k: self._fails[k][-1])[:overflow]:
                self._fails.pop(ip, None)

    def tracked(self) -> int:
        with self._lock:
            return len(self._fails)

    def _prune(self, ip: str) -> list[float]:
        now = time.time()
        hits = [t for t in self._fails.get(ip, []) if now - t < self._window]
        if hits:
            self._fails[ip] = hits
        else:
            self._fails.pop(ip, None)
        return hits

    def blocked(self, ip: str) -> bool:
        with self._lock:
            return len(self._prune(ip)) >= self._max

    def fail(self, ip: str) -> None:
        with self._lock:
            self._prune(ip)
            self._fails.setdefault(ip, []).append(time.time())
            if len(self._fails) > self.MAX_TRACKED:
                self._sweep()

    def reset(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)


LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Antumi 登录</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#0f1115;color:#e6e8ee;font:15px/1.6 -apple-system,"Segoe UI",system-ui,sans-serif}
.card{width:min(92vw,360px);padding:28px 26px;border-radius:14px;background:#171a21;
border:1px solid #262b36;box-shadow:0 18px 48px rgba(0,0,0,.45)}
h1{margin:0 0 6px;font-size:19px;font-weight:600;letter-spacing:.2px}
p.hint{margin:0 0 20px;color:#8b93a5;font-size:13px}
label{display:block;font-size:13px;color:#a8b0c0;margin-bottom:6px}
input{width:100%;padding:11px 12px;border-radius:9px;border:1px solid #2f3644;
background:#0f1115;color:#e6e8ee;font-size:15px;outline:none}
input:focus{border-color:#4b6cf5}
button{margin-top:18px;width:100%;padding:11px;border:0;border-radius:9px;
background:#4b6cf5;color:#fff;font-size:15px;font-weight:600;cursor:pointer}
button:hover{background:#3f5de0}
.err{margin:0 0 16px;padding:9px 11px;border-radius:8px;background:#3a1d22;
color:#ffb4be;font-size:13px;border:1px solid #5a2a31}
</style></head><body>
<form class="card" method="POST" action="/login">
  <h1>Antumi</h1>
  <p class="hint">请输入安装时设置的访问口令</p>
  __ERR__
  <label for="password">访问口令</label>
  <input id="password" name="password" type="password" autocomplete="current-password"
         autofocus required>
  <button type="submit">进入桌面</button>
</form></body></html>
"""


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;")
        .replace(">", "&gt;").replace('"', "&quot;")
    )


def login_page(error: str = "") -> bytes:
    block = f'<p class="err">{_esc(error)}</p>' if error else ""
    return LOGIN_HTML.replace("__ERR__", block).encode("utf-8")


def _is_ws_upgrade(headers) -> bool:
    upgrade = (headers.get("Upgrade") or "").lower()
    connection = (headers.get("Connection") or "").lower()
    return upgrade == "websocket" and "upgrade" in connection


class GateHandler(http.server.SimpleHTTPRequestHandler):
    """静态页 + 登录 + 健康检查 + WebSocket 透传，统一鉴权。"""

    server_version = "antumi-gate/1.0"
    sys_version = ""

    def __init__(self, request, client_address, server):
        super().__init__(request, client_address, server, directory=server.web_root)

    # ---------- 工具 ----------
    def client_ip(self) -> str:
        return self.client_address[0] if self.client_address else "?"

    def _path(self) -> str:
        return self.path.split("?", 1)[0]

    def _cookie_token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(raw)
        except http.cookies.CookieError:
            return None
        morsel = jar.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def is_authed(self) -> bool:
        return self.server.sessions.valid(self._cookie_token())

    def _send(self, code: int, body: bytes, ctype: str,
              extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # 必须是 same-origin，不能是 no-referrer：no-referrer 会让浏览器把同源表单
        # POST 的 Origin 发成字符串 "null"（Chrome 131 实测），而 _same_origin_post
        # 需要拿真实 Origin 比 Host。same-origin 对本站资源仍不发 Referer，安全等价。
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _redirect(self, location: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _same_origin_post(self) -> bool:
        """挡掉跨站直接 POST 登录（CSRF / 口令探测）。

        P1-6：旧实现在没有 Origin 头时直接 return True —— 非浏览器客户端本来就不发
        Origin，这层防护对它们形同虚设。现在的判定顺序：
          1) 有 Origin：netloc 必须等于 Host（严格同源）；
          2) 没有 Origin：看 Sec-Fetch-Site，浏览器会带；same-origin / none 放行，
             same-site / cross-site 拒绝；
          3) 两个都没有：拒绝（宁可让脚本显式带上 Origin，也不静默放行）。
        健康检查脚本按浏览器行为发请求（带 Origin），因此不受影响。
        """
        origin = self.headers.get("Origin")
        host = (self.headers.get("Host") or "").lower()
        site = (self.headers.get("Sec-Fetch-Site") or "").lower()

        if origin is None:
            # 完全没有 Origin：不是浏览器发的表单（curl/脚本），只有浏览器才会
            # 写 Sec-Fetch-Site，所以有它且同源才放行。
            return site in ("same-origin", "none")

        if origin.lower() == "null":
            # Origin: null 是真实浏览器的常态，不是"没有来源"：
            #   - 响应带 Referrer-Policy: no-referrer 时，同源表单 POST 会发 null
            #     （Chrome 131 实测）；
            #   - http:// + 非 localhost（局域网 IP 访问）不是安全上下文，Chrome
            #     既不发送真实 Origin 也不发 Sec-Fetch-*，只能看到 null。
            # 旧实现拿 urlsplit("null").netloc 去比 Host，得到 "" != "host" → 403，
            # 于是任何真实浏览器用户都永远登不进去；而 healthcheck.sh 显式发
            # `-H "Origin: ${BASE}"`，所以一直"假通过"。
            # 能拿到 Sec-Fetch-Site 时优先信它（浏览器强制写入，页面脚本改不了）：
            # cross-site / same-site 一律拒绝；same-origin / none 放行。
            if site:
                return site in ("same-origin", "none")
            # 拿不到 Sec-Fetch-Site（http + 非 localhost 不是安全上下文）时只能放行。
            # 代价：sandboxed iframe / data: URL 的跨站表单也会发 null 且无
            # Sec-Fetch-Site，登录请求因此不能靠这层挡 CSRF。接受该代价——登录只有
            # 一个口令字段，攻击者仍需知道口令，且 LoginLimiter（5 次/60 秒）兜住爆破。
            return True

        try:
            from urllib.parse import urlsplit
            return urlsplit(origin).netloc.lower() == host
        except Exception:
            return False

    def list_directory(self, path):
        """不提供目录列表（避免把 noVNC 的目录结构暴露出去）。"""
        self._send(403, b"forbidden\n", "text/plain; charset=utf-8")
        return None

    # ---------- GET / HEAD ----------
    def do_GET(self):
        path = self._path()

        if path == "/healthz":
            body = json.dumps({"ok": True, "service": "antumi-gate"}).encode()
            return self._send(200, body, "application/json")

        if _is_ws_upgrade(self.headers):
            if not self.is_authed():
                return self._send(401, b"unauthorized: login required\n",
                                  "text/plain; charset=utf-8")
            return self._splice_websocket()

        if path == "/login":
            return self._send(200, login_page(), "text/html; charset=utf-8")

        if path == "/logout":
            self.server.sessions.revoke(self._cookie_token())
            return self._redirect("/login", {
                "Set-Cookie": f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax",
            })

        if not self.is_authed():
            return self._redirect("/login")

        if path in ("/", "/index.html"):
            return self._redirect("/vnc.html")

        try:
            return super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            return None

    def do_HEAD(self):
        if not self.is_authed():
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        try:
            return super().do_HEAD()
        except (BrokenPipeError, ConnectionResetError):
            return None

    # ---------- POST（登录） ----------
    def do_POST(self):
        if self._path() != "/login":
            return self._send(405, b"method not allowed\n", "text/plain; charset=utf-8")

        ip = self.client_ip()
        if self.server.limiter.blocked(ip):
            return self._send(429, login_page("尝试过于频繁，请稍后再试"),
                              "text/html; charset=utf-8", {"Retry-After": "60"})

        if not self._same_origin_post():
            return self._send(403, login_page("来源不合法"), "text/html; charset=utf-8")

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_LOGIN_BODY:
            return self._send(400, login_page("请求无效"), "text/html; charset=utf-8")

        raw = self.rfile.read(length).decode("utf-8", "replace")
        m = re.search(r"(?:^|&)password=([^&]*)", raw)
        supplied = unquote_plus(m.group(1)) if m else ""

        if not hmac.compare_digest(supplied.encode(), self.server.current_password().encode()):
            self.server.limiter.fail(ip)
            return self._send(401, login_page("口令错误"), "text/html; charset=utf-8")

        self.server.limiter.reset(ip)
        token = self.server.sessions.issue()
        cookie = (f"{SESSION_COOKIE}={token}; Path=/; Max-Age={SESSION_TTL}; "
                  "HttpOnly; SameSite=Lax")
        return self._redirect("/vnc.html", {"Set-Cookie": cookie})

    # ---------- WebSocket 透传 ----------
    def _splice_websocket(self):
        """把已认证的升级请求原样转给回环 websockify，之后做双向字节透传。"""
        try:
            backend = socket.create_connection(self.server.backend, timeout=10)
        except OSError as exc:
            self.log_message("backend connect failed: %s", exc.__class__.__name__)
            return self._send(502, b"upstream unavailable\n", "text/plain; charset=utf-8")

        try:
            lines = [self.requestline]
            items = self.headers.raw_items() if hasattr(self.headers, "raw_items") \
                else self.headers.items()
            for k, v in items:
                lines.append(f"{k}: {v}")
            head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")
            backend.sendall(head)
        except OSError:
            backend.close()
            return self._send(502, b"upstream unavailable\n", "text/plain; charset=utf-8")

        # 之后这个连接由我们自己接管，别让 BaseHTTPRequestHandler 再写任何东西
        self.close_connection = True
        client = self.connection
        try:
            client.settimeout(None)
        except OSError:
            pass
        self._relay(client, backend)

    def _relay(self, client: socket.socket, backend: socket.socket) -> None:
        """双向字节透传。

        客户端侧必须经由 self.rfile 读：http.server 解析请求头时会把整块 recv 的数据
        都读进自己的 BufferedReader，WebSocket 的第一帧很可能就躺在那里。直接对裸
        socket 做 recv 会丢掉这批字节，客户端会一直等不到握手应答。
        """
        pending = self._drain_rfile()
        if pending:
            try:
                backend.sendall(pending)
            except OSError:
                self._close_pair(client, backend)
                return

        last = time.time()
        try:
            while True:
                if time.time() - last > SPLICE_IDLE_TIMEOUT:
                    break
                readable, _, errored = select.select([client, backend], [], [client, backend], 30.0)
                if errored:
                    break
                if not readable:
                    continue
                last = time.time()
                for src in readable:
                    if src is client:
                        chunk = self._read_client()
                        dst = backend
                    else:
                        chunk = src.recv(65536)
                        dst = client
                    if not chunk:
                        return
                    dst.sendall(chunk)
        except (OSError, ValueError):
            return
        finally:
            self._close_pair(client, backend)

    def _drain_rfile(self) -> bytes:
        """把 http.server 已经预读进缓冲的字节全部取出来（不阻塞）。

        BufferedReader 在非阻塞 raw 上 read1 返回 b"" 表示"暂时没有更多"，
        所以这里临时切非阻塞、读到空为止、再切回阻塞。
        """
        sock = self.connection
        out = []
        try:
            was_blocking = sock.gettimeout()
            sock.setblocking(False)
        except OSError:
            return b""
        try:
            while True:
                chunk = self.rfile.read1(65536)
                if not chunk:
                    break
                out.append(chunk)
        except (OSError, ValueError, BlockingIOError):
            pass
        finally:
            try:
                sock.settimeout(was_blocking)
            except OSError:
                pass
        return b"".join(out)

    def _read_client(self) -> bytes:
        """从客户端读一块。优先取缓冲，缓冲空了再读裸 socket。"""
        buffered = self._drain_rfile()
        if buffered:
            return buffered
        try:
            return self.connection.recv(65536)
        except OSError:
            return b""

    @staticmethod
    def _close_pair(client: socket.socket, backend: socket.socket) -> None:
        for sock in (backend, client):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        try:
            backend.close()
        except OSError:
            pass

    # ---------- 日志：绝不落口令/查询串/头 ----------
    def log_message(self, fmt, *args):
        try:
            msg = fmt % args
        except Exception:
            msg = str(fmt)
        msg = msg.split("?", 1)[0]
        sys.stderr.write("%s - %s\n" % (self.client_ip(), msg))
        sys.stderr.flush()

    def log_error(self, fmt, *args):
        self.log_message(fmt, *args)


class GateServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler_cls, *, web_root: str, password: str,
                 backend: tuple[str, int], password_file: str | None = None):
        self.web_root = web_root
        self.password = password
        self.password_file = password_file
        self.backend = backend
        self.sessions = SessionStore()
        self.limiter = LoginLimiter()
        self._pw_lock = threading.Lock()
        self._pw_key: tuple[int, int] | None = None
        super().__init__(addr, handler_cls)

    def current_password(self) -> str:
        """取当前口令：文件变了就重读。

        为什么不在启动时读死：改口令由 config_callback 落文件，而它常常拿不到
        docker 权限（不能重启容器）。重读让新口令在用户下一次登录时就生效。
        文件被改成不合规内容时保留旧口令并记一行警告 —— 一次坏写入不该把所有人锁在门外。
        """
        path = self.password_file
        if not path:
            return self.password
        try:
            st = os.stat(path)
        except OSError:
            return self.password
        key = (st.st_mtime_ns, st.st_size)
        with self._pw_lock:
            if key != self._pw_key:
                try:
                    pw = read_password(path)
                except (OSError, ValueError) as exc:
                    sys.stderr.write(f"[gate] 口令文件不可用，继续用旧口令: {exc}\n")
                    sys.stderr.flush()
                else:
                    self.password = pw
                self._pw_key = key
        return self.password


def build_server(password: str, web_root: str, listen_host: str = "0.0.0.0",
                listen_port: int = 6778, backend_host: str = "127.0.0.1",
                backend_port: int = 6779, password_file: str | None = None) -> GateServer:
    """构造（不启动）网关服务端。离线单测直接调这个。"""
    return GateServer((listen_host, listen_port), GateHandler,
                      web_root=web_root, password=password,
                      backend=(backend_host, backend_port),
                      password_file=password_file)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Antumi 网页入口网关")
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--web", default="/usr/share/novnc")
    ap.add_argument("--listen-host", default="0.0.0.0")
    ap.add_argument("--listen-port", type=int, default=6778)
    ap.add_argument("--backend-host", default="127.0.0.1")
    ap.add_argument("--backend-port", type=int, default=6779)
    args = ap.parse_args(argv)

    try:
        password = read_password(args.password_file)
    except (OSError, ValueError) as exc:
        print(f"[gate] 拒绝启动: {exc}", file=sys.stderr)
        return 2

    if not os.path.isfile(os.path.join(args.web, "vnc.html")):
        print(f"[gate] 拒绝启动: {args.web} 下没有 vnc.html", file=sys.stderr)
        return 2

    server = build_server(password, args.web, args.listen_host, args.listen_port,
                          args.backend_host, args.backend_port,
                          password_file=args.password_file)
    print(f"[gate] listening on {args.listen_host}:{args.listen_port} "
          f"-> {args.backend_host}:{args.backend_port} (auth: session cookie)",
          file=sys.stderr)
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
