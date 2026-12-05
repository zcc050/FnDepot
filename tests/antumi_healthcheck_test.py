#!/usr/bin/env python3
"""健康检查脚本的行为回归 —— 真的起一条最小网关，让 healthcheck.sh 去打它。

为什么要有这一层：`healthcheck.sh` 的判定逻辑（尤其 P1-4 的 RFB 握手断言）
不可能靠静态 grep 证明。这里用一个假的 gate 复现各种真实故障：

  正常          → /healthz ok、未认证 302、登录 302、/vnc.html 200、WS 101 + RFB 帧
  x11vnc 死了   → WS 101 之后什么都不发（旧实现会在这里判 healthy，假阳性）
  websockify 死 → 根本不回 101
  口令不匹配    → 登录 401
  未认证可读    → /vnc.html 直接 200（认证形同虚设）

运行：python3 tests/antumi_healthcheck_test.py
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

REPO = Path(__file__).resolve().parents[1]
HEALTHCHECK = REPO / "apps" / "antumi" / "src" / "app" / "docker" / "healthcheck.sh"

PASSWORD = "StrongPass123"
SID = "dGhpc2lzYXBpbnRva2VuMTIz"
RFB_HELLO = b"RFB 003.008\n"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FakeGate:
    """最小 gate：只实现 healthcheck.sh 会打到的四个路径。"""

    def __init__(self, *, rfb: bool = True, upgrade_ok: bool = True,
                 unauthenticated_static: bool = False, password: str = PASSWORD):
        self.rfb = rfb
        self.upgrade_ok = upgrade_ok
        self.unauthenticated_static = unauthenticated_static
        self.password = password
        self.requests: list[dict] = []
        self.port = free_port()
        self._srv = ThreadingHTTPServer(("127.0.0.1", self.port), self._handler())
        self._srv.daemon_threads = True
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    def _handler(gate):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # 静音
                pass

            def _cookie_ok(self) -> bool:
                raw = self.headers.get("Cookie") or ""
                return f"antumi_session={SID}" in raw

            def do_GET(self):
                gate.requests.append({"path": self.path,
                                      "headers": dict(self.headers)})
                if self.path == "/healthz":
                    body = json.dumps({"ok": True, "service": "antumi-gate"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path.startswith("/websockify"):
                    if not self._cookie_ok():
                        self.send_response(401)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if not gate.upgrade_ok:
                        # websockify 死掉：连 101 都不给
                        self.send_response(502)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(101)
                    self.send_header("Upgrade", "websocket")
                    self.send_header("Connection", "Upgrade")
                    self.end_headers()
                    self.wfile.flush()
                    if gate.rfb:
                        payload = RFB_HELLO
                        self.wfile.write(bytes([0x82, len(payload)]) + payload)
                        self.wfile.flush()
                    self.close_connection = True
                    return

                if self.path.startswith("/vnc.html"):
                    if gate.unauthenticated_static or self._cookie_ok():
                        body = b"<!doctype html><title>noVNC</title>"
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_response(302)
                    self.send_header("Location", "/login")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                gate.requests.append({"path": self.path,
                                      "headers": dict(self.headers)})
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", "replace")
                form = parse_qs(raw)
                # 复刻 gate 的 P1-6：没有 Origin 也没有 Sec-Fetch-Site 就是 403
                origin = self.headers.get("Origin")
                site = self.headers.get("Sec-Fetch-Site")
                if not origin and site not in ("same-origin", "none"):
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if form.get("password", [""])[0] != gate.password:
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(302)
                self.send_header("Location", "/vnc.html")
                self.send_header("Set-Cookie",
                                 f"antumi_session={SID}; Path=/; HttpOnly; SameSite=Lax")
                self.send_header("Content-Length", "0")
                self.end_headers()

        return Handler


class HealthcheckTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="antumi-hc-"))
        self.data = self.root / "data"
        (self.data / "secrets").mkdir(parents=True)
        self.pw_file = self.data / "secrets" / "web_password"
        self.pw_file.write_text(PASSWORD)
        self.pw_file.chmod(0o600)

        # healthcheck 第 5 步要连 x11vnc 端口：起一个只 listen 的 socket 骗过去
        self.vnc = socket.socket()
        self.vnc.bind(("127.0.0.1", 0))
        self.vnc.listen(5)
        self.vnc_port = self.vnc.getsockname()[1]
        self.addCleanup(self.vnc.close)

        # 第 5 步还要 pgrep 到主进程：给一个假 pgrep，避免依赖机器上真有没有进程
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.bin / "pgrep").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "pgrep").chmod(0o755)

        self.gate: FakeGate | None = None

    def tearDown(self) -> None:
        if self.gate is not None:
            self.gate.close()

    def start_gate(self, **kwargs) -> FakeGate:
        self.gate = FakeGate(**kwargs)
        return self.gate

    def run_healthcheck(self) -> subprocess.CompletedProcess:
        assert self.gate is not None
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.root),
            "ANTUMI_GATE_PORT": str(self.gate.port),
            "ANTUMI_VNC_PORT": str(self.vnc_port),
            "ANTUMI_DATA_DIR": str(self.data),
        }
        return subprocess.run(["bash", str(HEALTHCHECK)],
                              env=env, capture_output=True, text=True, timeout=90)


class TestHealthyPath(HealthcheckTestBase):
    def test_reports_healthy(self):
        self.start_gate(rfb=True)
        r = self.run_healthcheck()
        self.assertEqual(r.returncode, 0, f"stdout={r.stdout!r} stderr={r.stderr!r}")
        self.assertIn("healthy", r.stdout)

    def test_login_carries_origin(self):
        """gate 拒绝无 Origin 的 POST（P1-6），健康检查必须按浏览器行为发。"""
        gate = self.start_gate(rfb=True)
        r = self.run_healthcheck()
        self.assertEqual(r.returncode, 0, r.stderr)
        posts = [q for q in gate.requests if q["path"] == "/login"]
        self.assertTrue(posts, "健康检查没有 POST /login")
        self.assertEqual(posts[0]["headers"].get("Origin"),
                         f"http://127.0.0.1:{gate.port}")


class TestRfbIsRequired(HealthcheckTestBase):
    """P1-4：101 之后没有 RFB 帧 → 必须判不健康。

    websockify 在真正连上 x11vnc 之前就会回 101，所以「拿到 101」证明不了
    x11vnc 活着。旧实现只断言 101，x11vnc 死了也判 healthy（假阳性）。
    """

    def test_101_without_rfb_is_unhealthy(self):
        self.start_gate(rfb=False)
        r = self.run_healthcheck()
        self.assertNotEqual(r.returncode, 0, "101 之后没有 RFB 帧却判健康")
        self.assertRegex(r.stderr, "RFB")

    def test_no_101_is_unhealthy(self):
        self.start_gate(upgrade_ok=False)
        r = self.run_healthcheck()
        self.assertNotEqual(r.returncode, 0, "连 101 都没有却判健康")


class TestOtherFailures(HealthcheckTestBase):
    def test_unauthenticated_static_is_unhealthy(self):
        """未认证就能读到 /vnc.html → 认证没在拦 → 不健康。"""
        self.start_gate(unauthenticated_static=True)
        r = self.run_healthcheck()
        self.assertNotEqual(r.returncode, 0)

    def test_wrong_password_is_unhealthy(self):
        self.pw_file.write_text("WrongPassword99")
        self.start_gate(password=PASSWORD)
        r = self.run_healthcheck()
        self.assertNotEqual(r.returncode, 0)

    def test_readable_password_file_required(self):
        """容器以 uid 1000 运行：口令文件读不到就必须判不健康（P0-1 的症状）。"""
        self.pw_file.chmod(0o000)
        self.start_gate()
        r = self.run_healthcheck()
        # 以 root 运行时 root 仍能读，所以只在当前账号真读不到时才断言
        if not os.access(self.pw_file, os.R_OK):
            self.assertNotEqual(r.returncode, 0)
        else:
            self.skipTest("当前账号（root）无视 0000 权限，这一步在本机测不出来")

    def test_dead_gate_is_unhealthy(self):
        self.start_gate()
        self.gate.close()
        r = self.run_healthcheck()
        self.assertNotEqual(r.returncode, 0)
        self.gate = None


if __name__ == "__main__":
    unittest.main(verbosity=2)