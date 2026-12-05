#!/usr/bin/env python3
"""scripts/smoke.sh 的 Docker 分支回归（M5）。

这里**不启动容器**（本机没有 docker.sock 权限），只验证两件在启动前就该拦住的事：

1. 冲烟把 compose 的宿主路径改写到沙箱后，若仍残留 `/vol1/@app` 绝对路径，
   必须立刻拒绝 —— 否则会挂上生产数据卷。
2. 若同名容器已存在，必须拒绝 —— 否则 `compose down` 会把生产容器删掉。

这两条都在任何 docker 写操作之前执行，因此可以离线验证。真正的
「容器 healthy + 应用进程在场 + 登录后页面内容特征」只能在有 docker 的机器上跑，
见 README 的未验证项。

运行：python3 tests/smoke_docker_test.py
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SMOKE = REPO / "scripts" / "smoke.sh"
APPNAME = "smoketest"
VERSION = "1.0.0-1"

CMD_SCRIPTS = [
    "main", "install_init", "install_callback", "config_init", "config_callback",
    "uninstall_init", "uninstall_callback", "upgrade_init", "upgrade_callback",
]


def make_png(width: int, height: int) -> bytes:
    raw = b"".join(b"\x00" + b"\x7f\x7f\x7f" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def build_fpk(work: Path, compose: str) -> Path:
    if work.exists():
        shutil.rmtree(work)
    app = work / "_app"
    (app / "docker").mkdir(parents=True)
    (app / "docker" / "docker-compose.yaml").write_text(compose, encoding="utf-8")
    (app / "ui").mkdir()
    (app / "ui" / "config").write_text(json.dumps({
        ".url": {f"{APPNAME}.Application": {
            "title": "Smoke", "type": "iframe", "protocol": "http",
            "port": "${launcher_port}", "url": "/",
        }},
    }), encoding="utf-8")

    app_tgz = work / "app.tgz"
    with tarfile.open(app_tgz, "w:gz") as t:
        for entry in sorted(os.listdir(app)):
            t.add(app / entry, arcname=entry)
    checksum = hashlib.md5(app_tgz.read_bytes()).hexdigest()

    (work / "manifest").write_text(
        f"appname = {APPNAME}\nversion = {VERSION}\nchecksum = {checksum}\n",
        encoding="utf-8")
    cmd = work / "cmd"
    cmd.mkdir()
    for name in CMD_SCRIPTS:
        p = cmd / name
        p.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
    config = work / "config"
    config.mkdir()
    (config / "resource").write_text(
        json.dumps({"docker-project": {"projects": [{"name": APPNAME, "path": "docker"}]}}),
        encoding="utf-8")
    (work / "ICON.PNG").write_bytes(make_png(111, 111))
    (work / "ICON_256.PNG").write_bytes(make_png(256, 256))

    out = work / f"{APPNAME}-{VERSION}-x86.fpk"
    with tarfile.open(out, "w:gz") as t:
        for entry in sorted(os.listdir(work)):
            if entry in ("_app", out.name):
                continue
            t.add(work / entry, arcname=entry)
    return out


class SmokeDockerGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="smoke-guard."))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_smoke(self, fpk: Path, extra_env: dict | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "SMOKE_ISOLATION_ONLY": "1"}
        env.update(extra_env or {})
        return subprocess.run(
            ["bash", str(SMOKE), APPNAME, "18555", str(fpk)],
            capture_output=True, text=True, timeout=120, cwd=str(REPO), env=env,
        )

    def fake_docker_path(self, *, exists: bool) -> dict:
        """把假 docker 放到 PATH 最前。

        `docker inspect <name>` 的退出码就是「同名容器是否存在」，
        守卫必须靠它决定要不要继续 —— 用假 CLI 才能离线验证这一点。
        """
        bindir = self.tmp / "bin"
        bindir.mkdir(exist_ok=True)
        script = bindir / "docker"
        code = 0 if exists else 1
        script.write_text(
            "#!/bin/bash\n"
            'if [ "$1" = "inspect" ]; then exit %d; fi\n'
            "exit 1\n" % code, encoding="utf-8")
        script.chmod(0o755)
        return {"PATH": f"{bindir}:{os.environ['PATH']}"}

    def test_refuses_foreign_prod_path(self):
        """compose 里引用了别的应用的生产路径 → 改写不掉 → 必须拒绝。"""
        compose = (
            "services:\n"
            f"  {APPNAME}:\n"
            f"    image: {APPNAME}-web:1\n"
            f"    container_name: {APPNAME}\n"
            "    volumes:\n"
            "      - /vol1/@appdata/otherapp/data:/data\n"
            "    networks:\n"
            "      - trim-default\n"
            "networks:\n"
            "  trim-default:\n"
            "    external: true\n"
        )
        fpk = build_fpk(self.tmp / "work", compose)
        r = self.run_smoke(fpk)
        self.assertEqual(r.returncode, 1, f"应当拒绝执行: {r.stdout}{r.stderr}")
        self.assertIn("仍有生产绝对路径", r.stdout)

    def test_rewrites_own_paths_into_sandbox(self):
        """自己的生产路径必须被改写到 /tmp 沙箱，且打印出来。"""
        compose = (
            "services:\n"
            f"  {APPNAME}:\n"
            f"    image: {APPNAME}-web:1\n"
            f"    container_name: {APPNAME}\n"
            "    volumes:\n"
            f"      - /vol1/@appdata/{APPNAME}/data:/data\n"
            "    networks:\n"
            "      - trim-default\n"
            "networks:\n"
            "  trim-default:\n"
            "    external: true\n"
        )
        fpk = build_fpk(self.tmp / "work", compose)
        r = self.run_smoke(fpk)
        self.assertIn("compose 数据卷已改写到沙箱", r.stdout,
                      f"没有走到改写步骤: {r.stdout}{r.stderr}")
        self.assertNotIn("仍有生产绝对路径", r.stdout)


    def test_refuses_when_container_name_taken(self):
        """同名容器已存在 → 必须拒绝（否则 compose down 会删掉生产容器）。"""
        compose = (
            "services:\n"
            f"  {APPNAME}:\n"
            f"    image: {APPNAME}-web:1\n"
            f"    container_name: {APPNAME}\n"
            "    volumes:\n"
            f"      - /vol1/@appdata/{APPNAME}/data:/data\n"
            "    networks:\n"
            "      - trim-default\n"
            "networks:\n"
            "  trim-default:\n"
            "    external: true\n"
        )
        fpk = build_fpk(self.tmp / "work", compose)
        r = self.run_smoke(fpk, self.fake_docker_path(exists=True))
        self.assertEqual(r.returncode, 1, f"应当拒绝: {r.stdout}{r.stderr}")
        self.assertIn("已存在同名容器", r.stdout)

    def test_proceeds_when_container_name_free(self):
        compose = (
            "services:\n"
            f"  {APPNAME}:\n"
            f"    image: {APPNAME}-web:1\n"
            f"    container_name: {APPNAME}\n"
            "    volumes:\n"
            f"      - /vol1/@appdata/{APPNAME}/data:/data\n"
            "    networks:\n"
            "      - trim-default\n"
            "networks:\n"
            "  trim-default:\n"
            "    external: true\n"
        )
        fpk = build_fpk(self.tmp / "work", compose)
        r = self.run_smoke(fpk, self.fake_docker_path(exists=False))
        self.assertEqual(r.returncode, 0, f"应当继续: {r.stdout}{r.stderr}")
        self.assertIn("停在隔离检查", r.stdout)


class SmokeSourceGuardTest(unittest.TestCase):
    """结构断言：M5 要求的几条断言必须真的写在脚本里。"""

    @classmethod
    def setUpClass(cls):
        cls.src = SMOKE.read_text(encoding="utf-8")

    def test_detects_docker_app_from_package_root(self):
        """resource 在包根（不在 dest），只查 dest 会永远判成非 Docker 应用。"""
        self.assertIn('"$W/config/resource"', self.src)
        self.assertIn('"$W/dest/config/resource"', self.src)

    def test_requires_running_and_healthy(self):
        self.assertIn(".State.Running", self.src)
        self.assertIn("State.Health.Status", self.src)

    def test_checks_published_port_matches_ui_config(self):
        self.assertIn("NetworkSettings.Ports", self.src)
        self.assertIn("发布端口与 ui/config 端口", self.src)

    def test_probes_process_inside_container(self):
        self.assertIn("docker exec", self.src)
        self.assertIn("/proc/[0-9]*/exe", self.src)

    def test_asserts_page_content_not_just_200(self):
        self.assertIn("内容特征不匹配", self.src)
        self.assertIn("PROBE_GREP", self.src)

    def test_login_uses_password_file_not_argv(self):
        """口令不能出现在命令行参数里（/proc/<pid>/cmdline 可见）。"""
        self.assertIn('--data-urlencode "password@$PW_FILE"', self.src)
        self.assertNotRegex(self.src, r'--data-urlencode\s+"password=\$')

    def test_login_url_not_double_joined(self):
        """URL 已经带 /vnc.html，再拼 $URL/login 会得到 .../vnc.html/login。"""
        self.assertNotIn('"$URL/login"', self.src)
        self.assertIn('LOGIN_URL=', self.src)

    def test_refuses_existing_container(self):
        self.assertIn("已存在同名容器", self.src)
        self.assertIn("docker inspect", self.src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
