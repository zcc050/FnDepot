#!/usr/bin/env python3
"""Antumi 0.22.4-4 打包产物静态回归。

这一层不启动任何进程，只断言"包的结构与配置本身"符合 Docker 应用的要求，
专门用来挡住 SECURITY.md 里那些「结构合法但其实不是 Docker 应用」的情况。

运行：python3 tests/antumi_package_test.py
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "apps" / "antumi"
SRC = APP / "src"
DOCKER = SRC / "app" / "docker"


def read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def code_lines(text: str) -> str:
    """去掉整行注释与行内注释，只留有效配置。

    注释里出现 `privileged`、`apt-get download` 这类字面量是在解释"为什么不用"，
    不该被当成违规命中。
    """
    out = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        # 去掉行内注释（保留引号内的 # 太复杂，配置里基本没有）
        idx = line.find(" #")
        out.append(line[:idx] if idx > 0 else line)
    return "\n".join(out)


class TestAppMetadata(unittest.TestCase):
    def setUp(self):
        self.meta = read_json(APP / "app.json")

    def test_is_docker_true(self):
        """B1：必须是 Docker 应用，否则应用中心不会按 docker-project 处理。"""
        self.assertIs(self.meta.get("is_docker"), True)

    def test_pkg_revision_4(self):
        self.assertEqual(self.meta.get("pkg_revision"), 4)

    def test_platform_x86_only(self):
        self.assertEqual(self.meta.get("platform"), ["x86"])

    def test_service_port_matches_manifest(self):
        manifest = read_text(SRC / "manifest")
        m = re.search(r"^service_port\s*=\s*(\d+)$", manifest, re.M)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), str(self.meta["service_port"]))

    def test_no_dangling_previews_or_readme(self):
        """M1：引用的文件必须真的存在。"""
        for p in self.meta.get("previews", []):
            self.assertTrue((APP / p).is_file(), f"previews 指向不存在的文件: {p}")
        if self.meta.get("readme"):
            self.assertTrue((APP / self.meta["readme"]).is_file(),
                            f"readme 指向不存在的文件: {self.meta['readme']}")

    def test_manifest_version(self):
        manifest = read_text(SRC / "manifest")
        m = re.search(r"^version\s*=\s*(\S+)$", manifest, re.M)
        self.assertEqual(m.group(1), "0.22.4-4")


class TestDockerProject(unittest.TestCase):
    def setUp(self):
        self.resource = read_json(SRC / "config" / "resource")
        self.compose_path = DOCKER / "docker-compose.yaml"
        self.compose_raw = read_text(self.compose_path)
        self.compose = code_lines(self.compose_raw)

    def test_resource_declares_docker_project(self):
        """B2：docker-project 声明，path 必须指向真实存在的目录。"""
        self.assertIn("docker-project", self.resource)
        projects = self.resource["docker-project"]["projects"]
        self.assertTrue(projects)
        for proj in projects:
            self.assertEqual(proj["name"], "antumi")
            target = SRC / "app" / proj["path"]
            self.assertTrue(target.is_dir(), f"docker-project path 不存在: {target}")

    def test_dockerfile_and_compose_exist(self):
        """B3：镜像定义与组合文件必须在包里。"""
        self.assertTrue((DOCKER / "Dockerfile").is_file())
        self.assertTrue(self.compose_path.is_file())

    def test_compose_parses(self):
        """用 docker compose config 真解析一次（不需要守护进程）。"""
        if not shutil_which("docker"):
            self.skipTest("没有 docker CLI")
        r = subprocess.run(
            ["docker", "compose", "-f", str(self.compose_path), "config"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, f"compose 解析失败: {r.stderr}")

    def test_no_privileged(self):
        self.assertNotRegex(self.compose, r"(?m)^\s*privileged:\s*true")

    def test_no_docker_socket(self):
        """H5：绝不能挂宿主 docker.sock（等于把宿主 root 交出去）。"""
        self.assertNotIn("/var/run/docker.sock", self.compose)

    def test_no_host_network(self):
        self.assertNotRegex(self.compose, r"(?m)^\s*network_mode:\s*host")

    def test_non_root_user(self):
        self.assertRegex(self.compose, r'(?m)^\s*user:\s*"?1000:1000"?')

    def test_single_published_port(self):
        """只暴露 gate 一个端口；VNC/CDP 都在容器内回环。"""
        ports = re.findall(r"(?m)^\s*-\s*\"?[\d${}:.a-z_-]+:(\d+)\"?\s*$", self.compose)
        self.assertEqual(len(ports), 1, f"应只映射一个端口，实际: {ports}")
        self.assertEqual(ports[0], "6778")

    def test_no_vnc_or_cdp_published(self):
        for port in ("5901", "5900", "6779", "9222"):
            self.assertNotIn(f":{port}", self.compose.split("ports:")[1].split("environment:")[0]
                             if "ports:" in self.compose else "")

    def test_restart_and_stop_grace(self):
        self.assertIn("restart: unless-stopped", self.compose)
        self.assertRegex(self.compose, r"stop_grace_period")

    def test_read_only_rootfs(self):
        self.assertRegex(self.compose, r"(?m)^\s*read_only:\s*true")

    def test_password_not_in_environment(self):
        """H2：口令不能走环境变量（docker inspect / /proc/<pid>/environ 都能读到）。"""
        self.assertNotIn("ANTUMI_WEB_PASSWORD", self.compose)

    def test_password_not_in_compose_at_all(self):
        self.assertNotRegex(self.compose, r"(?i)password\s*[:=]\s*\S")


class TestDockerfile(unittest.TestCase):
    def setUp(self):
        self.text_raw = read_text(DOCKER / "Dockerfile")
        self.text = code_lines(self.text_raw)

    def test_base_image_pinned_by_digest(self):
        m = re.search(r"(?m)^FROM\s+(\S+)", self.text)
        self.assertIsNotNone(m)
        self.assertIn("@sha256:", m.group(1), "基础镜像必须固定 digest")

    def test_ends_as_non_root(self):
        self.assertIn("USER 1000:1000", self.text)
        last_user = [l for l in self.text.splitlines() if l.startswith("USER ")]
        self.assertEqual(last_user[-1].strip(), "USER 1000:1000")

    def test_no_apt_silent_failure(self):
        """M3：不允许 `apt-get ... || true` 把失败吞掉。"""
        for line in self.text.splitlines():
            if "apt-get" in line and not line.strip().startswith("#"):
                self.assertNotIn("|| true", line, f"apt-get 行不能吞错: {line}")

    def test_installs_x11vnc_with_deps_via_apt(self):
        """M2：x11vnc 及其依赖由 apt 装，不手工拷 .so。"""
        self.assertIn("x11vnc", self.text)
        self.assertIn("xvf" + "b", self.text.lower())
        self.assertNotIn("apt-get download", self.text)

    def test_healthcheck_declared(self):
        self.assertIn("HEALTHCHECK", self.text)
        self.assertIn("antumi-healthcheck", self.text)

    def test_entrypoint_declared(self):
        self.assertIn('ENTRYPOINT ["/usr/local/bin/antumi-entrypoint"]', self.text)

    def test_only_one_exposed_port(self):
        exposed = re.findall(r"(?m)^EXPOSE\s+(\d+)", self.text)
        self.assertEqual(exposed, ["6778"])


class TestLifecycleScripts(unittest.TestCase):
    CMD = SRC / "cmd"

    def setUp(self):
        self.common = read_text(self.CMD / "common")

    def test_all_scripts_syntax_ok(self):
        for name in ("common", "main", "install_callback", "upgrade_callback",
                     "uninstall_callback", "config_callback",
                     "install_init", "upgrade_init", "uninstall_init", "config_init"):
            with self.subTest(script=name):
                r = subprocess.run(["bash", "-n", str(self.CMD / name)],
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, f"{name} 语法错误: {r.stderr}")

    def test_scripts_executable(self):
        for name in ("main", "install_callback", "upgrade_callback",
                     "uninstall_callback", "config_callback"):
            mode = (self.CMD / name).stat().st_mode
            self.assertTrue(mode & stat.S_IXUSR, f"{name} 不可执行")

    def test_stop_app_defined_in_common(self):
        """H4：callbacks source 的是 common，stop_app 必须在 common 里定义。"""
        self.assertRegex(self.common, r"(?m)^stop_app\(\)")

    def test_callbacks_do_not_call_undefined_functions(self):
        """H4：callback 里调用的自定义函数必须在 common 或自身里定义。"""
        defined = set(re.findall(r"(?m)^([a-zA-Z_][a-zA-Z0-9_]*)\(\)", self.common))
        for name in ("install_callback", "upgrade_callback",
                     "uninstall_callback", "config_callback"):
            body = read_text(self.CMD / name)
            own = set(re.findall(r"(?m)^([a-zA-Z_][a-zA-Z0-9_]*)\(\)", body))
            called = set(re.findall(r"(?m)^\s*(?:if\s+)?([a-z_][a-z0-9_]*)"
                                    r"(?:\s|$)", body))
            builtin_ok = {
                "exit", "log_msg", "log_fail", "printf", "echo", "mkdir", "chmod",
                "chown", "rm", "mv", "cp", "cd", "source", "local", "return",
                "command", "docker", "compose", "dirname", "set", "case", "esac",
                "fi", "then", "else", "for", "while", "do", "done", "if", "read",
                "test", "trap", "date", "sleep", "grep", "awk", "sed", "cat",
                "stat", "basename", "mktemp", "printf", "seq", "tail", "head",
                "curl", "pgrep", "python3", "xdotool", "x11vnc", "Xvfb", "xargs",
                "true", "false", "unset", "export", "shift", "eval", "wait",
                "kill", "exec", "umask", "sha256sum", "du", "fnpack_build",
                "set_manifest", "publish",
            }
            unknown = called - defined - own - builtin_ok
            # 允许 xxx_callback 之外的辅助函数名，但必须不是明显未定义的 stop_app 类
            self.assertFalse(unknown & {"stop_app", "start_app", "status_app"},
                             f"{name} 调用了未定义函数: {unknown & {'stop_app','start_app','status_app'}}")

    def test_no_hardcoded_fallback_password(self):
        """H1：旧实现的兜底口令必须消失，且没有新的内置默认口令。"""
        for name in ("common", "main", "install_callback", "upgrade_callback",
                     "uninstall_callback", "config_callback"):
            body = read_text(self.CMD / name)
            self.assertNotIn('pw="antumi123"', body, f"{name} 仍有旧兜底口令")
            # 形如 pw="xxxx" 的赋值都不允许（口令必须来自向导）
            self.assertNotRegex(body, r'(?m)^\s*(pw|password|PASS)\s*=\s*"[^"$]+"',
                                 f"{name} 里出现硬编码口令赋值")

    def test_password_file_mode_600(self):
        self.assertIn("chmod 600", self.common)
        self.assertIn("umask 077", self.common)

    def test_password_never_echoed(self):
        """口令不得被 echo/printf 到 stdout/stderr。"""
        for name in ("common", "main", "install_callback", "upgrade_callback",
                     "uninstall_callback", "config_callback"):
            for line in code_lines(read_text(self.CMD / name)).splitlines():
                if not re.search(r"\b(echo|printf)\b", line):
                    continue
                if not re.search(r"\$\{?(pw|web_password|PASS_FILE|PASS)\b", line):
                    continue
                # 允许把口令写进文件（> / >> 到 PASS_FILE）；不允许打到终端/日志
                self.assertRegex(
                    line, r">\s*\"?\$\{?(PASS_FILE|LOG_FILE)\b",
                    f"{name} 把口令输出到了 stdout/stderr: {line.strip()}")

    def test_status_failure_returns_nonzero(self):
        """B4 的现行形态：status 判失败必须非零，不能用 exit 0 掩盖。

        （start 已不再自管容器，启动失败不再由它承担；等健康失败现在发生在
        upgrade_callback —— 见下面 test_upgrade_failure_rolls_back_payload。）
        """
        main = code_lines(read_text(self.CMD / "main"))
        self.assertIn("return 3", main)
        self.assertIn("return 4", main)
        self.assertIn("exit $?", main)

    def test_upgrade_failure_rolls_back_payload(self):
        up = code_lines(read_text(self.CMD / "upgrade_callback"))
        self.assertRegex(up, r"rollback_and_exit\(\)\s*\{", "升级失败没有回滚入口")
        m = re.search(r"rollback_and_exit\(\) \{(.*?)^\}", up, re.S | re.M)
        self.assertIsNotNone(m)
        self.assertIn("rollback_payload", m.group(1), "回滚函数没有换回旧载荷")
        self.assertIn("restart_app", m.group(1), "回滚后没有把旧版本重启回去")
        self.assertIn("exit 1", m.group(1), "回滚后必须非零退出")
        # 等待健康失败必须走回滚，不能只打日志
        self.assertRegex(up, r"if ! wait_healthy; then\s*\n\s*rollback_and_exit")

    def test_no_broad_pkill(self):
        """不能宽泛 pkill，会误杀同机其它进程。"""
        for name in ("common", "main", "install_callback", "upgrade_callback",
                     "uninstall_callback", "config_callback"):
            body = read_text(self.CMD / name)
            self.assertNotIn("pkill", body, f"{name} 出现宽泛 pkill")
            self.assertNotIn("killall", body, f"{name} 出现 killall")

    def test_upgrade_failure_nonzero_and_rollback(self):
        """H3：升级失败要非零，且载荷替换失败能回滚。"""
        up = read_text(self.CMD / "upgrade_callback")
        self.assertIn("exit 1", up)
        self.assertNotRegex(up, r'解包失败"\s*$')
        self.assertIn("回滚", self.common)
        self.assertIn('mv "${backup}" "${target}"', self.common)

    def test_uninstall_keeps_data_by_default(self):
        un = read_text(self.CMD / "uninstall_callback")
        self.assertIn('${wizard_delete_data:-false}', un)
        self.assertRegex(un, r'= "true" \]')

    def test_no_appimage_apprun_path(self):
        """B5：不再用 AppRun（APPDIR 反推依赖 $1，会解析成 /antumi）。"""
        main = read_text(self.CMD / "main")
        self.assertNotIn("AppRun", main)


class TestWizard(unittest.TestCase):
    def test_install_requires_strong_password(self):
        w = read_json(SRC / "wizard" / "install")
        items = w[0]["items"]
        pw = [i for i in items if i.get("field") == "web_password"]
        self.assertEqual(len(pw), 1, "安装向导必须有一个 web_password 项")
        item = pw[0]
        rules = item["rules"]
        self.assertTrue(any(r.get("required") for r in rules), "口令必须必填")
        patterns = [r.get("pattern", "") for r in rules]
        self.assertTrue(any("8," in p for p in patterns), f"口令必须至少 8 位: {patterns}")
        self.assertNotIn("留空", item.get("label", ""))

    def test_no_auto_generated_password_text(self):
        raw = read_text(SRC / "wizard" / "install")
        self.assertNotIn("自动生成", raw)

    def test_uninstall_defaults_to_keep(self):
        w = read_json(SRC / "wizard" / "uninstall")
        item = [i for i in w[0]["items"] if i.get("field") == "wizard_delete_data"][0]
        self.assertEqual(item["initValue"], "false")

    def test_ui_config_no_password_in_url(self):
        """H2：桌面入口 URL 不能带口令。"""
        cfg = read_json(SRC / "app" / "ui" / "config")
        for key, val in cfg[".url"].items():
            url = val.get("url", "")
            self.assertNotIn("password", url.lower(), f"{key} 的 URL 含口令参数")


class TestNoSecretsInTree(unittest.TestCase):
    def test_no_password_like_literals_in_docker_dir(self):
        for p in DOCKER.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix in (".pyc",):
                continue
            body = p.read_text(encoding="utf-8", errors="ignore")
            if "antumi123" not in body:
                continue
            # 只允许作为弱口令黑名单的成员出现（那是防御，不是使用）
            for line in body.splitlines():
                if "antumi123" not in line:
                    continue
                self.assertRegex(
                    line, r'^\s*"antumi123"\s*[,}]|WEAK_PASSWORDS|弱口令|黑名单',
                    f"{p} 把旧兜底口令当成实际口令使用: {line.strip()}")

    def test_no_private_key_material(self):
        for p in list(APP.rglob("*")) + list((REPO / "tests").glob("antumi*")):
            if not p.is_file() or p.suffix in (".fpk", ".AppImage", ".png", ".PNG", ".pyc"):
                continue
            try:
                body = p.read_text(encoding="utf-8", errors="ignore")
            except (OSError, UnicodeDecodeError):
                continue
            self.assertNotIn("BEGIN " + "RSA PRIVATE KEY", body, f"{p} 含私钥")
            self.assertNotIn("BEGIN " + "OPENSSH PRIVATE KEY", body, f"{p} 含私钥")


class TestImageIsReachable(unittest.TestCase):
    """镜像必须真的能拿到：要么本地构建，要么仓库里确实存在。

    这一组对应的是「compose 写了一个从来没人推送过的 ghcr.io 镜像」这类缺陷——
    `docker compose config` 会通过，verify_fpk.py 也会通过，但容器永远起不来。
    """

    def setUp(self):
        self.compose = read_text(DOCKER / "docker-compose.yaml")
        self.body = code_lines(self.compose)

    def test_compose_has_build_or_local_image(self):
        """不能只靠远程 image: 一个来源；必须有 build: 或本地 tag。"""
        has_build = re.search(r"^\s+build:", self.body, re.M) is not None
        image = re.search(r"^\s+image:\s*(\S+)", self.body, re.M)
        self.assertIsNotNone(image, "compose 没有 image:")
        ref = image.group(1).strip('"\'')
        self.assertTrue(
            has_build or "/" not in ref,
            f"镜像 {ref} 来自远程仓库，但 compose 没有 build: —— "
            f"若该仓库不存在此 tag，容器永远起不来")

    def test_image_tag_matches_package_version(self):
        """镜像 tag 必须等于包版本：gate.py/entrypoint.sh 是 COPY 进镜像的，
        tag 不跟着版本走，改了安全代码也不会生效。"""
        manifest = read_text(SRC / "manifest")
        m = re.search(r"^version\s*=\s*(\S+)", manifest, re.M)
        self.assertIsNotNone(m, "manifest 没有 version")
        version = m.group(1).strip()
        image = re.search(r"^\s+image:\s*(\S+)", self.body, re.M)
        ref = image.group(1).strip('"\'')
        tag = ref.rsplit(":", 1)[-1] if ":" in ref.rsplit("/", 1)[-1] else ""
        self.assertEqual(tag, version,
                         f"compose 镜像 tag={tag!r} 与包版本 {version!r} 不一致")

    def test_common_image_tag_matches_package_version(self):
        """common 里的 IMAGE_TAG 必须与包版本一致（ensure_image 用它建镜像）。"""
        manifest = read_text(SRC / "manifest")
        version = re.search(r"^version\s*=\s*(\S+)", manifest, re.M).group(1).strip()
        common = read_text(SRC / "cmd" / "common")
        m = re.search(r'^IMAGE_TAG="([^"]+)"', common, re.M)
        self.assertIsNotNone(m, "common 没有 IMAGE_TAG")
        self.assertTrue(m.group(1).endswith(":" + version),
                        f"common IMAGE_TAG={m.group(1)!r} 与包版本 {version!r} 不一致")

    def test_no_undeclared_remote_registry_without_build(self):
        """ghcr.io / docker.io 这类远程引用必须伴随 build:，否则要能证明 tag 存在。"""
        # assertNotRegex 不会传 flags，必须把 (?m) 写进模式里，否则 ^ 只匹配串首
        self.assertNotRegex(
            self.body, r"(?m)^\s+image:\s*[^\s]*ghcr\.io",
            "compose 引用了 ghcr.io 镜像；本仓库没有任何推送镜像的流水线，"
            "该 tag 大概率不存在，应改为本地 build")


class TestStartDoesNotFightThePlatform(unittest.TestCase):
    """P0-2：start/stop/restart 不许再动 compose —— 容器归飞牛 docker-project 管。

    旧实现自己 `compose up -d --no-build` / `compose down --remove-orphans`，
    与平台抢同一份 compose 项目；`--remove-orphans` 还可能清掉同项目里别人的容器。
    现在只有 status（幂等查询），stop_app/restart_app 只对自己的容器发
    docker stop / docker restart。
    """

    def setUp(self):
        self.main = read_text(SRC / "cmd" / "main")
        self.common = read_text(SRC / "cmd" / "common")
        self.main_code = code_lines(self.main)
        # 去掉双引号字符串：log_msg 的提示语里会写「本脚本不做 compose up/down」，
        # 那是解释，不是调用。
        self.main_bare = re.sub(r'"[^"\n]*"', '""', self.main_code)
        self.common_code = code_lines(self.common)

    def test_main_has_no_compose(self):
        for pat, why in (
            (r"compose\s+up", "main 仍在 compose up（与平台抢管理权）"),
            (r"compose\s+down", "main 仍在 compose down（与平台抢管理权）"),
            (r"--remove-orphans", "仍带 --remove-orphans（会清掉同项目里别的容器）"),
            (r"--no-build", "main 仍在拼 up 参数"),
        ):
            self.assertNotRegex(self.main_bare, pat, why)

    def test_main_start_stop_restart_exit_zero(self):
        """三个动作直接交给平台，脚本只输出一行说明并成功退出。"""
        m = re.search(r"start\|stop\|restart\)(.*?);;", self.main_bare, re.S)
        self.assertIsNotNone(m, "main 的 case 里没有 start|stop|restart 分支")
        block = m.group(1)
        self.assertIn("exit 0", block, "start/stop/restart 分支没有 exit 0")
        self.assertNotRegex(block, r"compose|docker\s", "该分支仍调用了 compose/docker")

    def test_stop_app_uses_docker_stop_not_compose(self):
        m = re.search(r"^stop_app\(\) \{(.*?)^\}", self.common_code, re.S | re.M)
        self.assertIsNotNone(m, "common 没有 stop_app()")
        body = m.group(1)
        self.assertIn("docker stop", body, "stop_app 没有用 docker stop")
        self.assertNotRegex(body, r"compose\s+down", "stop_app 仍在 compose down")
        self.assertNotIn("--remove-orphans", body)

    def test_restart_app_uses_docker_restart(self):
        m = re.search(r"^restart_app\(\) \{(.*?)^\}", self.common_code, re.S | re.M)
        self.assertIsNotNone(m, "common 没有 restart_app()")
        self.assertIn("docker restart", m.group(1))

    def test_health_state_helper_exists(self):
        self.assertIsNotNone(
            re.search(r"^health_state\(\)", self.common, re.M),
            "common 未定义 health_state()")

    def test_all_called_helpers_are_defined(self):
        """main 里用到的自定义函数，必须在 main 或 common 里有定义。"""
        defined = set(re.findall(r"^([a-z_][a-z0-9_]*)\(\)", self.common, re.M))
        defined |= set(re.findall(r"^([a-z_][a-z0-9_]*)\(\)", self.main, re.M))
        called = set(re.findall(r"(?:^|[\s;&|(])([a-z_][a-z0-9_]*)\s", self.main_code, re.M))
        builtin = {
            "if", "then", "else", "elif", "fi", "for", "do", "done", "while",
            "case", "esac", "return", "exit", "local", "export", "source",
            "set", "shift", "echo", "printf", "sleep", "command", "test",
            "read", "cd", "wait", "true", "false", "trap", "exec",
        }
        unknown = {c for c in called if c not in defined and c not in builtin
                   and not c.startswith("_") and len(c) > 3}
        suspicious = {c for c in unknown
                      if "_" in c and not c.startswith(("docker_", "is_"))}
        self.assertFalse(suspicious, f"main 调用了未定义的函数: {sorted(suspicious)}")


class TestPasswordOwnershipContract(unittest.TestCase):
    """P0-1：口令落盘之后必须交给 uid 1000，否则容器里的 gate 读不到。

    安装回调以 root 跑；旧实现只 chmod 600 不 chown → root:root 0600 →
    gate.py 的 open() PermissionError → 容器 exit 2 → 无限重启。
    """

    def setUp(self):
        self.common = read_text(SRC / "cmd" / "common")
        self.code = code_lines(self.common)
        self.dockerfile = read_text(DOCKER / "Dockerfile")

    def test_password_file_is_chowned(self):
        m = re.search(r"^write_password_file\(\) \{(.*?)^\}", self.code, re.S | re.M)
        self.assertIsNotNone(m, "common 没有 write_password_file()")
        body = m.group(1)
        self.assertIn('ensure_owner_1000 "${PASS_FILE}"', body,
                      "写口令后没有把文件交给 uid 1000")

    def test_secrets_dir_is_chowned(self):
        m = re.search(r"^ensure_data_dirs\(\) \{(.*?)^\}", self.code, re.S | re.M)
        self.assertIsNotNone(m, "common 没有 ensure_data_dirs()")
        self.assertIn('ensure_owner_1000 "${SECRET_DIR}"', m.group(1),
                      "secrets 目录没有交给 uid 1000（gate 连 stat 都做不到）")

    def test_no_recursive_chown_of_data_dir(self):
        """不递归：-R 会覆盖用户自己调过的属主，也会在大目录上很慢。"""
        self.assertNotRegex(self.code, r"chown\s+-R\s+1000:1000\s+\"?\$\{?DATA_DIR",
                            "仍在对整个数据目录递归 chown")

    def test_install_checks_owner_before_declaring_success(self):
        """chown 失败必须报错，不能只 chmod 就当成功。"""
        m = re.search(r"^ensure_owner_1000\(\) \{(.*?)^\}", self.code, re.S | re.M)
        self.assertIsNotNone(m, "common 没有 ensure_owner_1000()")
        body = m.group(1)
        self.assertIn("return 1", body, "ensure_owner_1000 失败时没有返回非零")


class TestFixedPort(unittest.TestCase):
    """P1-1 / P1-2：端口固定 6778，向导不再提供可改项。

    向导改一半、平台检查的还是 6778，只会得到「检查通过但打不开」。
    """

    def test_manifest_service_port_is_6778(self):
        m = re.search(r"^service_port\s*=\s*(\d+)$", read_text(SRC / "manifest"), re.M)
        self.assertEqual(m.group(1), "6778")

    def test_ui_config_port_is_fixed(self):
        cfg = read_json(SRC / "app" / "ui" / "config")
        self.assertEqual(cfg[".url"]["antumi.Application"]["port"], "6778",
                         "ui/config 的 port 必须写死 6778")

    def test_compose_publishes_fixed_port(self):
        body = code_lines(read_text(DOCKER / "docker-compose.yaml"))
        self.assertRegex(body, r'(?m)^\s+-\s*"?6778:6778"?\s*$')
        self.assertNotIn("${launcher_port", body, "compose 仍在用 launcher_port 变量")

    def test_wizard_has_no_port_field(self):
        for name in ("install", "config"):
            raw = read_text(SRC / "wizard" / name)
            self.assertNotIn("launcher_port", raw, f"wizard/{name} 仍有端口字段")
            self.assertNotIn("launcher_port", raw)

    def test_scripts_do_not_read_launcher_port(self):
        for name in ("common", "main", "install_init", "install_callback"):
            body = code_lines(read_text(SRC / "cmd" / name))
            self.assertNotIn("launcher_port", body, f"cmd/{name} 仍读 launcher_port")


class TestHealthcheckRfbAssertion(unittest.TestCase):
    """P1-4：拿到 101 就判健康是假阳性。

    websockify 在连上 x11vnc 之前就会回 101，x11vnc 死掉时同样可能 101。
    必须继续读一帧，断言收到 VNC 的 RFB 握手前缀。
    """

    def setUp(self):
        self.hc = read_text(DOCKER / "healthcheck.sh")

    def test_asserts_rfb_handshake(self):
        self.assertIn("RFB 003.", self.hc,
                      "healthcheck 没有断言 RFB 握手，x11vnc 死了也会判健康")

    def test_login_post_carries_origin(self):
        """gate 现在拒绝无 Origin 的 POST，健康检查要按浏览器行为发。"""
        self.assertRegex(self.hc, r'-H\s+"Origin: \$\{BASE\}"')

    def test_still_requires_101(self):
        self.assertIn(" 101 ", self.hc)


class TestUpgradeDetectsStaleImage(unittest.TestCase):
    """升级后容器仍挂旧镜像 —— 静态契约层。

    行为层在 tests/antumi_lifecycle_test.py::TestStaleImageIsDetected。
    这里锁死「结构上不能退回去」：一旦有人把 restart+healthy 当升级成功，
    这一层会先红。
    """

    def setUp(self):
        self.common = code_lines(read_text(SRC / "cmd" / "common"))
        self.upgrade = code_lines(read_text(SRC / "cmd" / "upgrade_callback"))
        self.main = code_lines(read_text(SRC / "cmd" / "main"))

    def test_common_provides_image_comparison(self):
        self.assertIn("image_is_current()", self.common,
                      "common 没有 image_is_current()，无法发现「容器还在旧镜像上」")
        m = re.search(r"image_is_current\(\)\s*\{(.*?)\n\}", self.common, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn("{{.Id}}", self.common, "没有取镜像 ID")
        self.assertIn("{{.Image}}", self.common, "没有取容器实际镜像 ID")
        self.assertRegex(body, r"return\s+1", "落后时没有返回 1")

    def test_upgrade_checks_image_before_finalize(self):
        idx_check = self.upgrade.find("image_is_current")
        idx_final = self.upgrade.find("finalize_payload")
        self.assertNotEqual(idx_check, -1,
                            "upgrade_callback 没比对镜像 ID，restart+healthy 会被当成升级成功")
        self.assertNotEqual(idx_final, -1)
        self.assertLess(idx_check, idx_final,
                        "必须先比对镜像再 finalize，否则会先删掉退路")

    def test_upgrade_does_not_restart_when_stale(self):
        """落后分支里不得出现 restart_app —— restart 换不掉镜像，只会假通过。"""
        m = re.search(r"image_is_current \|\| _rc=\$?(.*?)\n    esac", self.upgrade, re.S)
        self.assertIsNotNone(m, "没有 image_is_current 的分支结构")
        body = m.group(1)
        # 取「落后」那一支（case 1) 到 ;; 之间）
        m2 = re.search(r"\n\s*1\)(.*?);;", body, re.S)
        self.assertIsNotNone(m2, "没有处理「镜像落后」的分支")
        stale = m2.group(1)
        self.assertNotIn("restart_app", stale,
                         "镜像落后时不该 restart（换不掉镜像，只会假通过）")
        self.assertNotIn("finalize_payload", stale,
                         "镜像落后时不该删旧载荷（删了就没退路）")

    def test_status_reports_stale_image(self):
        self.assertIn("image_is_current", self.main,
                      "status 没比对镜像，「跑的不是这一版」会被报成 0")
        self.assertIn("return 5", self.main, "status 没有专门的「版本落后」返回码")

    def test_stale_branch_wording_matches_real_state(self):
        """落后分支的日志不能承诺「status 返回 5」。

        升级回调开头就 stop_app，分支 1 又不 restart —— 升级结束后容器是**停的**，
        status 只会返回 3。日志若写「等 status 变 5」，用户照着找会看到「已停止」，
        不知道下一步该干什么，等于把唯一能救他的那句话写错了。
        """
        m = re.search(r"image_is_current \|\| _rc=\$?(.*?)\n    esac", self.upgrade, re.S)
        self.assertIsNotNone(m, "没有 image_is_current 的分支结构")
        m2 = re.search(r"\n\s*1\)(.*?);;", m.group(1), re.S)
        self.assertIsNotNone(m2, "没有处理「镜像落后」的分支")
        stale = m2.group(1)
        self.assertNotIn(
            "status 返回 5", stale,
            "落后分支承诺了「status 返回 5」，但升级后容器已停止，status 实际是 3")
        self.assertIn("启动应用", stale,
                      "落后分支没告诉用户该点「启动应用」（升级后容器是停的，没有「重启」可点）")


class TestGateCsrfContract(unittest.TestCase):
    """P1-6：无 Origin 的 POST 不能放行。"""

    def setUp(self):
        self.gate = code_lines(read_text(DOCKER / "gate.py"))

    def test_no_blanket_true_for_missing_origin(self):
        m = re.search(r"def _same_origin_post\(self\)(.*?)(?:\n    def |\nclass )",
                      self.gate, re.S)
        self.assertIsNotNone(m, "gate.py 没有 _same_origin_post()")
        body = m.group(1)
        self.assertIn("Sec-Fetch-Site", body, "无 Origin 时没有按 Sec-Fetch-Site 判定")
        self.assertNotRegex(body, r"return True\s*$",
                            "结尾仍无条件 return True（无 Origin 就放行）")

    def test_limiter_has_bound(self):
        self.assertIn("MAX_TRACKED", self.gate, "限速表没有上限，可被大量源 IP 撑爆")


class TestAptMirrorIsOverridable(unittest.TestCase):
    """P0-3：apt 源必须可覆盖，否则国内默认源慢到装不上。"""

    def setUp(self):
        self.df = read_text(DOCKER / "Dockerfile")

    def test_dockerfile_has_apt_mirror_arg(self):
        self.assertRegex(self.df, r"(?m)^ARG APT_MIRROR=",
                         "Dockerfile 没有 APT_MIRROR 构建参数")
        self.assertIn("${APT_MIRROR}", self.df, "ARG 定义了却没有真正替换源")

    def test_common_passes_build_arg(self):
        body = read_text(SRC / "cmd" / "common")
        self.assertIn('--build-arg "APT_MIRROR=', body,
                      "ensure_image 没有把 APT_MIRROR 传给 docker build")

    def test_install_warns_about_network(self):
        body = read_text(SRC / "cmd" / "common")
        self.assertIn("首次启动需要外网", body, "缺少外网依赖的明确提示")
        self.assertIn("check_build_prereqs", read_text(SRC / "cmd" / "install_callback"),
                      "安装回调没有做外网预检")


class TestScriptsFailFast(unittest.TestCase):
    """P2：所有 cmd 脚本都要 set -euo pipefail。

    只 `-uo pipefail` 时中间步骤失败会继续跑 —— 这正是 0.22.4-3 假通过的土壤。
    """

    def test_all_cmd_scripts_use_errexit(self):
        for p in sorted((SRC / "cmd").iterdir()):
            if p.name == "common" or not p.is_file():
                continue
            body = p.read_text(encoding="utf-8")
            if "#!/" not in body.splitlines()[0]:
                continue
            self.assertRegex(body, r"(?m)^set -euo pipefail",
                             f"{p.name} 没有 set -euo pipefail")


class TestReadmeMatchesImplementation(unittest.TestCase):
    """P1-5：README 不能写实现里没有的东西。"""

    def setUp(self):
        self.readme = read_text(APP / "README.md")
        self.compose = read_text(DOCKER / "docker-compose.yaml")

    def test_no_ghcr_claim(self):
        self.assertNotIn("GHCR", self.readme)
        self.assertNotIn("ghcr.io", self.readme)
        self.assertNotIn("ghcr.io", self.compose)

    def test_no_bogus_log_path(self):
        self.assertNotIn("entrypoint.log", self.readme,
                         "entrypoint.sh 从不写 entrypoint.log")

    def test_no_wizard_cdp_claim(self):
        self.assertNotIn("可在向导里关掉", self.readme,
                         "三份向导都没有 CDP 开关")
        self.assertIn("ANTUMI_CDP", self.readme, "应说明 CDP 实际由环境变量控制")

    def test_states_first_start_needs_network(self):
        self.assertIn("首次安装", self.readme)
        self.assertIn("195MB", self.readme, "要写清下载量级")

    def test_states_port_is_fixed(self):
        self.assertIn("固定 6778", self.readme)

    def test_status_code_table_matches_reality(self):
        """README 的 status 码表必须与真实行为一致。

        升级后容器是停的（升级回调开头 stop_app），status 是 3 而不是 5。
        README 若把 5 写成「升级后你会看到的状态」，用户会照着找一个不存在的东西。
        """
        self.assertIn("| 3 |", self.readme, "码表缺 3")
        self.assertIn("| 5 |", self.readme, "码表缺 5")
        # 3 那一行必须说明升级后看到它是正常的
        row3 = [l for l in self.readme.splitlines() if l.startswith("| 3 |")]
        self.assertEqual(len(row3), 1, f"3 的行数异常：{row3}")
        self.assertIn("正常", row3[0],
                      f"3 那一行没说明「升级后看到这个是正常的」：{row3[0]}")
        # 5 那一行必须说清是「容器在跑但镜像落后」
        row5 = [l for l in self.readme.splitlines() if l.startswith("| 5 |")]
        self.assertEqual(len(row5), 1, f"5 的行数异常：{row5}")
        self.assertIn("旧镜像", row5[0], f"5 那一行没说清含义：{row5[0]}")
        # 必须明确「升级后更可能是 3 而不是 5」
        self.assertIn("更可能是 **3**", self.readme,
                      "README 没写清升级后更可能是 3 而不是 5")

    def test_build_image_tag_matches_version(self):
        body = read_text(DOCKER / "build-image.sh")
        manifest = read_text(SRC / "manifest")
        version = re.search(r"^version\s*=\s*(\S+)", manifest, re.M).group(1).strip()
        self.assertIn(f"antumi-web:{version}", body,
                      f"build-image.sh 的默认 tag 与包版本 {version} 不一致")
        self.assertNotIn("ghcr.io", body)


class TestNoBareExecRedirection(unittest.TestCase):
    """裸 `exec` 的重定向作用于当前 shell，`2>/dev/null` 会把 stderr 永久掐掉。

    entrypoint.sh 的 wait_port 里原本写的是 `exec 3<&- 3>&- 2>/dev/null || true`。
    `exec` 不带命令时不做进程替换，重定向直接改的是 shell 自己的 fd 表 ——
    于是整个入口脚本的 stderr 从那一刻起接到 /dev/null，后面所有 log/die 全部消失。

    这个缺陷只在真实运行时才暴露：日志里最后一行是「starting x11vnc」，
    之后 Electron、CDP、websockify、gate 全都起成功了却没有任何输出，
    而任何一步失败也会同样静默 —— 容器「看起来卡住」，实际是瞎了。
    """

    TARGETS = [DOCKER / "entrypoint.sh", DOCKER / "healthcheck.sh"]

    def test_no_redirect_on_bare_exec(self):
        for path in self.TARGETS:
            if not path.is_file():
                continue
            for lineno, line in enumerate(read_text(path).splitlines(), 1):
                stripped = line.strip()
                if not stripped.startswith("exec "):
                    continue
                # 带命令的 exec 是进程替换，重定向只影响新进程，是安全的
                # （如 `exec python3 "$@" 2>/dev/null`）；不带命令才是改本 shell。
                body = stripped[len("exec "):]
                # 允许 `|| true` / `&& cmd` 这类尾随短路，其余 token 必须是
                # fd 号或重定向符，才算「不带命令的 exec」。
                toks = [t for t in re.split(r"\s*(?:\|\||&&)\s*", body) if t]
                head = toks[0].split() if toks else []
                is_bare = bool(head) and all(
                    tok[0].isdigit() or tok.startswith(("<", ">")) for tok in head
                )
                if not is_bare:
                    continue
                self.assertNotIn(
                    "2>/dev/null", stripped,
                    f"{path.name}:{lineno} 裸 exec 带 2>/dev/null，"
                    f"会把整个脚本的 stderr 永久接到 /dev/null，"
                    f"之后的 log/die 全部静默：{stripped}")

    def test_wait_port_keeps_stderr(self):
        """wait_port 是最先跑的一批函数，它一旦掐掉 stderr，后面全瞎。

        只看裸 exec 行（`(exec 3<>... ) 2>/dev/null` 是子 shell，安全；
        注释里解释「为什么不能这么写」也不算违规）。
        """
        body = read_text(DOCKER / "entrypoint.sh")
        m = re.search(r"wait_port\(\)\s*\{(.*?)\n\}", body, re.S)
        self.assertIsNotNone(m, "entrypoint.sh 里找不到 wait_port")
        for line in m.group(1).splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or not stripped.startswith("exec "):
                continue
            self.assertNotIn("2>/dev/null", stripped,
                             f"wait_port 内的裸 exec 带 2>/dev/null：{stripped}")


class TestHealthcheckRuntimeDeps(unittest.TestCase):
    """健康检查用到的命令，镜像里必须真的装了。"""

    def setUp(self):
        self.dockerfile = code_lines(read_text(DOCKER / "Dockerfile"))
        self.healthcheck = read_text(DOCKER / "healthcheck.sh")

    def test_pgrep_requires_procps(self):
        """healthcheck 用 pgrep，Debian slim 默认没有 procps → 恒 unhealthy。"""
        if "pgrep" not in self.healthcheck:
            self.skipTest("healthcheck 不再使用 pgrep")
        self.assertRegex(
            self.dockerfile, r"\bprocps\b",
            "healthcheck.sh 用了 pgrep，但 Dockerfile 没装 procps，"
            "健康检查会永远失败")

    def test_curl_installed(self):
        if "curl" not in self.healthcheck:
            self.skipTest("healthcheck 不再使用 curl")
        self.assertRegex(self.dockerfile, r"\bcurl\b", "healthcheck 用了 curl 但没装")

    def test_python3_installed(self):
        """gate.py 与 healthcheck 的 WS 断言都靠 python3。"""
        self.assertRegex(self.dockerfile, r"\bpython3\b", "镜像缺 python3")

    def test_healthcheck_script_copied(self):
        self.assertIn("antumi-healthcheck", self.dockerfile)
        # HEALTHCHECK 用反斜杠续行，指令与 CMD 不在同一行，必须跨行匹配
        self.assertIsNotNone(
            re.search(r"HEALTHCHECK\b.*?antumi-healthcheck", self.dockerfile, re.S),
            "Dockerfile 的 HEALTHCHECK 没指向 antumi-healthcheck")


def shutil_which(cmd: str) -> bool:
    return any((Path(d) / cmd).is_file() and os.access(Path(d) / cmd, os.X_OK)
               for d in os.environ.get("PATH", "").split(os.pathsep) if d)


if __name__ == "__main__":
    unittest.main(verbosity=2)
