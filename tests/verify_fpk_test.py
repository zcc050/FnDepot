#!/usr/bin/env python3
"""scripts/verify_fpk.py 的回归测试（含 M4：docker-project 校验）。

每个用例现场合成一个最小合法 fpk，再施加一处破坏，断言 verify 的退出码与
**唯一**错误行。要求「只有一条错误」是刻意的：如果一处破坏顺带引发别的报错，
说明用例本身没隔离干净，那种退出码不能当证据（上一轮 M4 就栽在这上面）。

运行：python3 tests/verify_fpk_test.py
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
VERIFY = REPO / "scripts" / "verify_fpk.py"
APPNAME = "testapp"
VERSION = "1.0.0-1"

GOOD_COMPOSE = """\
services:
  testapp:
    build:
      context: .
      dockerfile: Dockerfile
    image: testapp-web:1.0.0-1
    container_name: testapp
    init: true
    stop_grace_period: "20s"
    restart: unless-stopped
    user: "1000:1000"
    read_only: true
    tmpfs:
      - /tmp:mode=1777,size=512m
    ports:
      - "6778:6778"
    volumes:
      - /vol1/@appdata/testapp/app:/opt/testapp:ro
      - /vol1/@appdata/testapp/data:/data
    networks:
      - trim-default

networks:
  trim-default:
    external: true
"""

GOOD_DOCKERFILE = """\
FROM debian:bookworm-slim@sha256:311f7a192fd9a92b165a86b32fa3aae9005b11849bfb1db2d4fd784559ee464f
RUN apt-get update && apt-get install -y --no-install-recommends xvfb x11vnc \\
    && apt-get clean && rm -rf /var/lib/apt/lists/*
USER 1000:1000
EXPOSE 6778
ENTRYPOINT ["/usr/local/bin/testapp-entrypoint"]
"""

CMD_SCRIPTS = [
    "main", "install_init", "install_callback", "config_init", "config_callback",
    "uninstall_init", "uninstall_callback", "upgrade_init", "upgrade_callback",
]


def make_png(width: int, height: int) -> bytes:
    """生成一张最小合法 PNG（纯色），用于图标尺寸校验。"""
    raw = b"".join(b"\x00" + b"\x7f\x7f\x7f" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def resource_json(path: str = "docker", name: str = APPNAME) -> str:
    return json.dumps({"docker-project": {"projects": [{"name": name, "path": path}]}},
                      indent=2)


def insert_into_service(compose: str, snippet: str) -> str:
    """把 snippet 插到 service 块里（container_name 之后）。

    直接追加到文件末尾会落到 `networks:` 段下，compose 解析报的是另一个错，
    那样得到的「失败」就不是我们想验证的那条。
    """
    lines = compose.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.strip().startswith("container_name:"):
            return "".join(lines[:i + 1]) + snippet + "".join(lines[i + 1:])
    raise AssertionError("fixture 里找不到 container_name，无法注入")


class Package:
    """可反复合成 fpk 的最小安装包。"""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.app = work / "_app"
        self.compose = self.app / "docker" / "docker-compose.yaml"
        self.dockerfile = self.app / "docker" / "Dockerfile"
        self.resource = self.app / "config" / "resource"

    def build(self, *, compose: str | None = GOOD_COMPOSE,
              dockerfile: str | None = GOOD_DOCKERFILE,
              resource: str | None = None) -> Path:
        if self.work.exists():
            shutil.rmtree(self.work)
        self.app.mkdir(parents=True)

        (self.app / "config").mkdir()
        self.resource.write_text(resource if resource is not None else resource_json(),
                                 encoding="utf-8")
        (self.app / "config" / "privilege").write_text('{"is_admin": false}', encoding="utf-8")

        (self.app / "ui").mkdir()
        (self.app / "ui" / "config").write_text(json.dumps({
            ".url": {f"{APPNAME}.Application": {
                "title": "Test", "type": "iframe", "protocol": "http",
                "port": "${launcher_port}", "url": "/",
            }},
        }), encoding="utf-8")

        docker = self.app / "docker"
        docker.mkdir()
        if compose is not None:
            self.compose.write_text(compose, encoding="utf-8")
        if dockerfile is not None:
            self.dockerfile.write_text(dockerfile, encoding="utf-8")

        # 真实 fpk 的 config/ 在包根（不在 app.tgz 里），ui/config 在 app.tgz 里。
        # 这里两边都放一份，保证与真实包布局一致。
        top_config = self.work / "config"
        top_config.mkdir()
        shutil.copy2(self.resource, top_config / "resource")
        shutil.copy2(self.app / "config" / "privilege", top_config / "privilege")

        self._seal()
        return self.work / f"{APPNAME}-{VERSION}-x86.fpk"

    def _seal(self) -> None:
        """压 app.tgz、同步 checksum、重新封装外层。"""
        app_tgz = self.work / "app.tgz"
        if app_tgz.exists():
            app_tgz.unlink()
        with tarfile.open(app_tgz, "w:gz") as t:
            for entry in sorted(os.listdir(self.app)):
                t.add(self.app / entry, arcname=entry)
        checksum = hashlib.md5(app_tgz.read_bytes()).hexdigest()

        manifest = "\n".join([
            f"appname              = {APPNAME}",
            f"version              = {VERSION}",
            "display_name         = Test",
            "desc                 = test package",
            "platform             = x86",
            "source               = thirdparty",
            "maintainer           = tester",
            "maintainer_url       = https://example.com",
            "distributor          = tester",
            "distributor_url      = https://example.com",
            "os_min_version       = 1.0.0",
            "desktop_uidir        = ui",
            f"desktop_applaunchname = {APPNAME}.Application",
            "service_port         = 6778",
            "checkport            = true",
            "ctl_stop             = true",
            f"checksum             = {checksum}",
        ]) + "\n"
        (self.work / "manifest").write_text(manifest, encoding="utf-8")

        cmd = self.work / "cmd"
        if not cmd.exists():
            cmd.mkdir()
            for name in CMD_SCRIPTS:
                p = cmd / name
                p.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
                p.chmod(0o755)
        wiz = self.work / "wizard"
        if not wiz.exists():
            wiz.mkdir()
            (wiz / "install").write_text("[]", encoding="utf-8")
        (self.work / "ICON.PNG").write_bytes(make_png(111, 111))
        (self.work / "ICON_256.PNG").write_bytes(make_png(256, 256))

        out = self.work / f"{APPNAME}-{VERSION}-x86.fpk"
        if out.exists():
            out.unlink()
        with tarfile.open(out, "w:gz") as t:
            for entry in sorted(os.listdir(self.work)):
                if entry in ("_app", out.name):
                    continue
                t.add(self.work / entry, arcname=entry)


def run_verify(pkg: Path) -> tuple[int, list[str]]:
    r = subprocess.run([sys.executable, str(VERIFY), str(pkg)],
                       capture_output=True, text=True, timeout=120)
    errs = [ln.strip()[2:].strip() for ln in r.stdout.splitlines() if ln.strip().startswith("- ")]
    return r.returncode, errs


class VerifyFpkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="verify-fpk-test."))
        cls.pkg = Package(cls.tmp / "work")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def assert_only_error(self, pkg: Path, expect: str) -> None:
        code, errs = run_verify(pkg)
        self.assertEqual(code, 1, f"应当校验失败，实际 rc={code}，错误={errs}")
        self.assertEqual(len(errs), 1, f"应当只有一条错误，实际 {len(errs)}: {errs}")
        self.assertIn(expect, errs[0])

    # ---- 基线 ----
    def test_good_package_passes(self):
        code, errs = run_verify(self.pkg.build())
        self.assertEqual(code, 0, f"合法包应当通过，错误={errs}")

    def test_remote_image_without_build_passes(self):
        """varin 形态：远程 image、无 build，不能被误伤。"""
        # 注意不能用 (?s)：DOTALL 会让 `.*` 吞掉后面所有行，compose 会被削成残片。
        compose = re.sub(r"(?m)^    build:\n(?:      [^\n]*\n)+", "", GOOD_COMPOSE)
        compose = re.sub(r"(?m)^    image:.*$", "    image: ghcr.io/astrmira/varin:latest", compose)
        self.assertNotIn("build:", compose)
        code, errs = run_verify(self.pkg.build(compose=compose, dockerfile=None))
        self.assertEqual(code, 0, f"远程镜像无 build 应当通过，错误={errs}")

    def test_non_docker_package_untouched(self):
        """没声明 docker-project 的普通应用不受 Docker 校验影响。"""
        code, errs = run_verify(self.pkg.build(resource="{}", compose=None, dockerfile=None))
        self.assertEqual(code, 0, f"普通应用应当通过，错误={errs}")

    # ---- 负例：每条只应命中一个错误 ----
    def test_missing_compose(self):
        self.assert_only_error(self.pkg.build(compose=None), "缺少 docker-compose.yaml")

    def test_privileged_rejected(self):
        compose = insert_into_service(GOOD_COMPOSE, "    privileged: true\n")
        self.assert_only_error(self.pkg.build(compose=compose), "不得使用 privileged")

    def test_docker_socket_rejected(self):
        # 替换 volumes 内容，不能重复定义 key（重复 key 会让 compose 先报 YAML 错，
        # 那样命中的就不是安全基线那一条）
        compose = GOOD_COMPOSE.replace(
            "      - /vol1/@appdata/testapp/app:/opt/testapp:ro",
            "      - /var/run/docker.sock:/var/run/docker.sock")
        self.assertIn("docker.sock", compose)
        self.assert_only_error(self.pkg.build(compose=compose), "不得挂载 docker.sock")

    def test_host_network_rejected(self):
        # network_mode 与 networks 互斥，必须先把 service 里的 networks 摘掉
        compose = re.sub(r"(?m)^    networks:\n      - trim-default\n", "", GOOD_COMPOSE)
        compose = insert_into_service(compose, "    network_mode: host\n")
        self.assertNotIn("      - trim-default\n\n", compose)
        self.assert_only_error(self.pkg.build(compose=compose), "不得使用 host 网络")

    def test_invalid_compose_rejected(self):
        compose = GOOD_COMPOSE.replace("    image: testapp-web:1.0.0-1",
                                       "    image: [unclosed")
        self.assert_only_error(self.pkg.build(compose=compose), "compose 解析失败")

    def test_missing_build_dockerfile_rejected(self):
        self.assert_only_error(self.pkg.build(dockerfile=None),
                               "缺少 build 指向的 Dockerfile")

    def test_path_not_in_package_rejected(self):
        self.assert_only_error(self.pkg.build(resource=resource_json(path="nodir")),
                               "在 app.tgz 里不存在")

    def test_path_traversal_rejected(self):
        self.assert_only_error(self.pkg.build(resource=resource_json(path="../../etc")),
                               "path 非法")

    def test_absolute_path_rejected(self):
        self.assert_only_error(self.pkg.build(resource=resource_json(path="/etc")),
                               "path 非法")

    def test_empty_projects_rejected(self):
        self.assert_only_error(
            self.pkg.build(resource=json.dumps({"docker-project": {"projects": []}})),
            "必须是非空数组")

    def test_project_must_be_object(self):
        self.assert_only_error(
            self.pkg.build(resource=json.dumps({"docker-project": {"projects": ["docker"]}})),
            "元素必须是对象")


if __name__ == "__main__":
    unittest.main(verbosity=2)
