#!/usr/bin/env python3
"""Antumi 网关离线回归测试。

覆盖 SECURITY.md 里「认证须保护静态入口与 WebSocket」这一条的真实行为，
不是静态断言——每个用例都起真服务、发真请求、看真响应。

运行：python3 tests/antumi_gate_test.py
无需 docker / websockify / X11。
"""

from __future__ import annotations

import http.client
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GATE_DIR = REPO / "apps" / "antumi" / "src" / "app" / "docker"
sys.path.insert(0, str(GATE_DIR))

import gate  # noqa: E402

GOOD_PASSWORD = "Nv7#pQ2xLm9tRw4"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeBackend:
    """冒充回环上的 websockify：接受连接后回 101，然后原样回显。"""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.requests: list[str] = []
        self.payloads: list[bytes] = []
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, _, trailing = data.partition(b"\r\n\r\n")
            self.requests.append(head.decode("latin-1"))
            if trailing:
                self.payloads.append(trailing)
            conn.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\n"
                b"Upgrade: websocket\r\n"
                b"Connection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: fake-accept-value\r\n\r\n"
            )
            # 回显一小段，证明字节真的双向流动
            conn.sendall(b"RFB 003.008\n")
            # 继续把客户端后续帧收集起来，供"预读字节是否丢失"的用例断言
            conn.settimeout(3.0)
            while True:
                try:
                    more = conn.recv(4096)
                except (socket.timeout, OSError):
                    break
                if not more:
                    break
                self.payloads.append(more)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass


class GateTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.web_root = tempfile.mkdtemp(prefix="antumi-web-")
        (Path(cls.web_root) / "vnc.html").write_text(
            "<!doctype html><title>noVNC</title><script>RFB</script>", encoding="utf-8"
        )
        (Path(cls.web_root) / "app" ).mkdir()
        (Path(cls.web_root) / "app" / "ui.js").write_text("/*novnc*/", encoding="utf-8")
        (Path(cls.web_root) / "secret.txt").write_text("private", encoding="utf-8")

        cls.backend = FakeBackend()
        cls.port = free_port()
        cls.server = gate.build_server(
            password=GOOD_PASSWORD,
            web_root=cls.web_root,
            listen_host="127.0.0.1",
            listen_port=cls.port,
            backend_host="127.0.0.1",
            backend_port=cls.backend.port,
        )
        cls._thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls._thread.start()
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.backend.close()

    def request(self, method: str, path: str, body: bytes | None = None,
                headers: dict[str, str] | None = None):
        """发一条请求。

        POST 默认补上 Origin —— 真实浏览器一定会带，而 gate 现在拒绝既没有 Origin
        也没有 Sec-Fetch-Site 的 POST（P1-6）。要测那条拒绝路径，显式传
        headers={"Origin": ...} 或 omit_origin=True。
        """
        hdrs = dict(headers or {})
        if method == "POST" and "Origin" not in hdrs:
            hdrs["Origin"] = f"http://127.0.0.1:{self.port}"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def login(self) -> str:
        body = f"password={GOOD_PASSWORD}".encode()
        resp, _ = self.request("POST", "/login", body=body,
                               headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(resp.status, 302, "正确口令应 302")
        cookie = resp.getheader("Set-Cookie") or ""
        self.assertIn(gate.SESSION_COOKIE, cookie)
        return cookie.split(";", 1)[0]


class TestPasswordPolicy(GateTestBase):
    def _write(self, content: str) -> str:
        fd, path = tempfile.mkstemp(prefix="pw-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        self.addCleanup(os.unlink, path)
        return path

    def test_rejects_old_hardcoded_fallback(self):
        """旧实现 common:51 的兜底口令必须被明确拒绝。"""
        with self.assertRaises(ValueError):
            gate.read_password(self._write("antumi123"))

    def test_rejects_short(self):
        with self.assertRaises(ValueError):
            gate.read_password(self._write("Ab1!"))

    def test_rejects_empty(self):
        with self.assertRaises(ValueError):
            gate.read_password(self._write("   \n"))

    def test_accepts_strong(self):
        self.assertEqual(gate.read_password(self._write(GOOD_PASSWORD)), GOOD_PASSWORD)


class TestUnauthenticated(GateTestBase):
    def test_healthz_open(self):
        resp, data = self.request("GET", "/healthz")
        self.assertEqual(resp.status, 200)
        self.assertIn(b'"ok": true', data.replace(b'"ok":true', b'"ok": true'))

    def test_login_page_open(self):
        resp, data = self.request("GET", "/login")
        self.assertEqual(resp.status, 200)
        self.assertIn(b'name="password"', data)
        self.assertNotIn(GOOD_PASSWORD.encode(), data)

    def test_static_redirects_to_login(self):
        for path in ("/vnc.html", "/app/ui.js", "/secret.txt", "/", "/index.html"):
            with self.subTest(path=path):
                resp, _ = self.request("GET", path)
                self.assertEqual(resp.status, 302, f"{path} 未认证时应 302 到登录页")
                self.assertEqual(resp.getheader("Location"), "/login")

    def test_head_blocked(self):
        resp, _ = self.request("HEAD", "/vnc.html")
        self.assertEqual(resp.status, 401)

    def test_directory_listing_disabled(self):
        cookie = self.login()
        resp, _ = self.request("GET", "/app/", headers={"Cookie": cookie})
        self.assertEqual(resp.status, 403, "不应提供目录列表")

    def test_websocket_upgrade_rejected(self):
        """核心用例：没有会话的 WS 升级必须 401，不能落到后端。"""
        before = len(self.backend.requests)
        headers = {
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        resp, data = self.request("GET", "/websockify", headers=headers)
        self.assertEqual(resp.status, 401)
        self.assertIn(b"unauthorized", data)
        self.assertEqual(len(self.backend.requests), before, "未认证请求不应到达后端")


class TestLoginFlow(GateTestBase):
    def test_wrong_password_401(self):
        resp, data = self.request("POST", "/login", body=b"password=WrongPass123")
        self.assertEqual(resp.status, 401)
        self.assertIn("口令错误".encode(), data)

    def test_empty_password_400(self):
        resp, _ = self.request("POST", "/login", body=b"")
        self.assertEqual(resp.status, 400)

    def test_oversized_body_400(self):
        resp, _ = self.request("POST", "/login", body=b"password=" + b"x" * 5000)
        self.assertEqual(resp.status, 400)

    def test_cross_origin_post_403(self):
        resp, _ = self.request(
            "POST", "/login", body=f"password={GOOD_PASSWORD}".encode(),
            headers={"Origin": "http://evil.example.com", "Host": "127.0.0.1"},
        )
        self.assertEqual(resp.status, 403)

    def test_get_on_login_post_405(self):
        resp, _ = self.request("POST", "/vnc.html", body=b"x=1")
        self.assertEqual(resp.status, 405)

    def test_cookie_flags(self):
        body = f"password={GOOD_PASSWORD}".encode()
        resp, _ = self.request("POST", "/login", body=body)
        cookie = resp.getheader("Set-Cookie") or ""
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn(GOOD_PASSWORD, cookie, "口令绝不能出现在 Cookie 里")

    def test_rate_limit_after_failures(self):
        ip = "127.0.0.1"
        for _ in range(gate.LoginLimiter()._max):
            self.request("POST", "/login", body=b"password=Nope123456")
        resp, data = self.request("POST", "/login", body=b"password=Nope123456")
        self.assertEqual(resp.status, 429)
        self.assertIn("频繁".encode(), data)
        # 清掉限速状态，避免影响同进程其他用例
        self.server.limiter.reset(ip)

    def test_logout_revokes(self):
        cookie = self.login()
        resp, _ = self.request("GET", "/logout", headers={"Cookie": cookie})
        self.assertEqual(resp.status, 302)
        resp, _ = self.request("GET", "/vnc.html", headers={"Cookie": cookie})
        self.assertEqual(resp.status, 302, "注销后会话应失效")


class TestAuthenticated(GateTestBase):
    def test_static_served(self):
        cookie = self.login()
        resp, data = self.request("GET", "/vnc.html", headers={"Cookie": cookie})
        self.assertEqual(resp.status, 200)
        self.assertIn(b"noVNC", data)

    def test_root_redirects_to_vnc(self):
        cookie = self.login()
        resp, _ = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(resp.status, 302)
        self.assertEqual(resp.getheader("Location"), "/vnc.html")

    def test_forged_cookie_rejected(self):
        resp, _ = self.request("GET", "/vnc.html",
                               headers={"Cookie": f"{gate.SESSION_COOKIE}=forged"})
        self.assertEqual(resp.status, 302)

    def test_websocket_upgrade_succeeds(self):
        """核心用例：带会话的 WS 升级必须 101，且字节能双向透传。"""
        cookie = self.login()
        headers = {
            "Cookie": cookie,
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=8)
        try:
            req = ["GET /websockify HTTP/1.1", "Host: 127.0.0.1"]
            req += [f"{k}: {v}" for k, v in headers.items()]
            sock.sendall(("\r\n".join(req) + "\r\n\r\n").encode("latin-1"))
            buf = b""
            deadline = time.time() + 8
            while b"RFB 003.008" not in buf and time.time() < deadline:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
            self.assertIn(b"101", buf.split(b"\r\n", 1)[0], "应返回 101 Switching Protocols")
            self.assertIn(b"RFB 003.008", buf, "后端字节应透传回客户端")
        finally:
            sock.close()

    def test_backend_receives_original_upgrade(self):
        cookie = self.login()
        headers = {
            "Cookie": cookie,
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=8)
        try:
            req = ["GET /websockify HTTP/1.1", "Host: 127.0.0.1"]
            req += [f"{k}: {v}" for k, v in headers.items()]
            sock.sendall(("\r\n".join(req) + "\r\n\r\n").encode("latin-1"))
            time.sleep(0.4)
            self.assertTrue(self.backend.requests, "后端应收到升级请求")
            last = self.backend.requests[-1]
            self.assertIn("Upgrade: websocket", last.replace("upgrade:", "Upgrade:"))
            self.assertIn("/websockify", last)
        finally:
            sock.close()


class TestPipelinedFrame(GateTestBase):
    """http.server 解析请求头时会把整块 recv 的数据读进 BufferedReader，
    WebSocket 的首帧很可能就躺在里面。透传必须把这批预读字节转发给后端，
    否则客户端会一直等不到握手应答（这正是最容易漏掉的一类 bug）。"""

    def test_first_frame_in_same_packet_reaches_backend(self):
        cookie = self.login()
        before = len(self.backend.payloads)
        headers = {
            "Cookie": cookie,
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        first_frame = b"\x81\x85" + b"\x00\x00\x00\x00" + b"FRAME"
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=8)
        try:
            req = ["GET /websockify HTTP/1.1", "Host: 127.0.0.1"]
            req += [f"{k}: {v}" for k, v in headers.items()]
            # 头部与首帧放在同一个 sendall 里：一次 write，一个 TCP 段
            sock.sendall(("\r\n".join(req) + "\r\n\r\n").encode("latin-1") + first_frame)

            buf = b""
            deadline = time.time() + 8
            while b"RFB 003.008" not in buf and time.time() < deadline:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
            self.assertIn(b"RFB 003.008", buf, "后端字节应透传回客户端")

            deadline = time.time() + 5
            got = b""
            while time.time() < deadline:
                got = b"".join(self.backend.payloads[before:])
                if b"FRAME" in got:
                    break
                time.sleep(0.05)
            self.assertIn(b"FRAME", got,
                          "同包发送的首帧被丢掉了：预读缓冲没有转发给后端")
        finally:
            sock.close()

    def test_frame_after_upgrade_reaches_backend(self):
        cookie = self.login()
        before = len(self.backend.payloads)
        headers = {
            "Cookie": cookie,
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=8)
        try:
            req = ["GET /websockify HTTP/1.1", "Host: 127.0.0.1"]
            req += [f"{k}: {v}" for k, v in headers.items()]
            sock.sendall(("\r\n".join(req) + "\r\n\r\n").encode("latin-1"))
            time.sleep(0.3)
            sock.sendall(b"\x81\x85\x00\x00\x00\x00LATER")

            deadline = time.time() + 5
            got = b""
            while time.time() < deadline:
                got = b"".join(self.backend.payloads[before:])
                if b"LATER" in got:
                    break
                time.sleep(0.05)
            self.assertIn(b"LATER", got, "握手后的帧没有透传到后端")
        finally:
            sock.close()


class TestLogging(GateTestBase):
    def test_query_string_not_logged(self):
        """口令/查询串不得进日志（旧实现把 password 拼在 URL 上）。"""
        import io
        from contextlib import redirect_stderr

        buf = io.StringIO()
        with redirect_stderr(buf):
            self.request("GET", "/vnc.html?password=ShouldNotAppear123")
        self.assertNotIn("ShouldNotAppear123", buf.getvalue())


class TestCrossOriginPost(GateTestBase):
    """P1-6：无 Origin 时按 Sec-Fetch-Site 判定，两者都没有就拒绝。

    旧实现无 Origin 直接 return True —— 任何非浏览器客户端（curl/python）都能绕过
    这层 CSRF 防护去试探口令，所以这条必须用负例钉住。
    """

    def post(self, path: str, body: bytes, headers: dict[str, str]):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        conn.request("POST", path, body=body,
                     headers={"Content-Type": "application/x-www-form-urlencoded", **headers})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp

    def test_no_origin_no_sec_fetch_site_rejected(self) -> None:
        """既没有 Origin 也没有 Sec-Fetch-Site → 403（不再静默放行）。"""
        body = f"password={GOOD_PASSWORD}".encode()
        resp = self.post("/login", body, {"Host": f"127.0.0.1:{self.port}"})
        self.assertEqual(resp.status, 403)

    def test_no_origin_but_same_origin_sec_fetch_site_allowed(self) -> None:
        """有 Sec-Fetch-Site: same-origin（浏览器同源表单）→ 放行。"""
        body = f"password={GOOD_PASSWORD}".encode()
        resp = self.post("/login", body, {
            "Host": f"127.0.0.1:{self.port}",
            "Sec-Fetch-Site": "same-origin",
        })
        self.assertEqual(resp.status, 302)

    def test_no_origin_but_cross_site_sec_fetch_site_rejected(self) -> None:
        body = f"password={GOOD_PASSWORD}".encode()
        resp = self.post("/login", body, {
            "Host": f"127.0.0.1:{self.port}",
            "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(resp.status, 403)

    # ---- Origin: null（真实浏览器的实际行为，2026-12-05 真机发现）----
    #
    # 真实浏览器行为（Chrome 131 真机实测，2026-12-05）：
    #   1) 响应带 `Referrer-Policy: no-referrer` 时，同源表单 POST 的 Origin
    #      是字符串 "null"，不是缺省、也不是真实源；
    #   2) http:// + 非 localhost（例如用局域网 IP 打开）不是安全上下文，
    #      Chrome 根本不发 Sec-Fetch-* 头。
    # 旧实现拿 urlsplit("null").netloc 去比 Host，得到 "" != "host" → 403，
    # 于是任何真实浏览器用户都永远登不进去；而 healthcheck.sh 显式发
    # `-H "Origin: ${BASE}"`，所以一直"假通过"。
    # 现在的策略：_send() 用 `Referrer-Policy: same-origin`（从源头不产生 null），
    # 同时 _same_origin_post() 保留 "null" 兜底（插件/反代/旧版本仍可能造成 null）。
    # 下面几条把两种真机行为都钉死，防止再退回按 netloc 比较。

    def test_origin_null_same_origin_sec_fetch_site_allowed(self) -> None:
        """Origin: null + Sec-Fetch-Site: same-origin → 放行（真实浏览器登录路径）。"""
        body = f"password={GOOD_PASSWORD}".encode()
        resp = self.post("/login", body, {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": "null",
            "Sec-Fetch-Site": "same-origin",
        })
        self.assertEqual(resp.status, 302, "Origin: null 的同源表单被误拒，真实浏览器无法登录")

    def test_origin_null_cross_site_rejected(self) -> None:
        """Origin: null + Sec-Fetch-Site: cross-site → 403（跨站表单仍要挡住）。"""
        body = f"password={GOOD_PASSWORD}".encode()
        resp = self.post("/login", body, {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": "null",
            "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(resp.status, 403)

    def test_origin_null_without_sec_fetch_site_allowed(self) -> None:
        """Origin: null 且没有 Sec-Fetch-Site → 放行（局域网 IP 访问的真实形态）。

        http:// + 非 localhost 不是安全上下文，Chrome 不发 Sec-Fetch-*，于是
        真实用户的请求长这样：Origin: "null"，没有任何 Sec-Fetch-Site。
        这一条曾经被我判成"非浏览器客户端"，实测是真浏览器的常态。
        """
        body = f"password={GOOD_PASSWORD}".encode()
        resp = self.post("/login", body, {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": "null",
        })
        self.assertEqual(resp.status, 302,
                         "局域网 IP 访问时 Origin 为 null 且无 Sec-Fetch-Site，被误拒")

    def test_no_origin_no_sec_fetch_site_still_rejected(self) -> None:
        """既无 Origin 也无 Sec-Fetch-Site → 403（curl/脚本仍被挡住）。"""
        body = f"password={GOOD_PASSWORD}".encode()
        resp = self.post("/login", body, {"Host": f"127.0.0.1:{self.port}"})
        self.assertEqual(resp.status, 403)

    def test_referrer_policy_is_same_origin(self) -> None:
        """响应头必须是 same-origin：no-referrer 会让真实浏览器把 Origin 发成 null。"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        conn.request("GET", "/login")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.getheader("Referrer-Policy"), "same-origin")


if __name__ == "__main__":
    unittest.main(verbosity=2)
