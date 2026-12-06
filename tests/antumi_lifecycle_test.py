#!/usr/bin/env python3
"""Antumi 生命周期脚本的行为回归。

不是静态 grep，而是真的执行 apps/antumi/src/cmd/ 下的脚本，
把 `docker` 换成可控的假实现，看脚本在各种场景下的退出码与副作用。

这一版对齐 P0/P1 修复后的语义：

  P0-1  口令文件与数据目录必须交给 uid 1000，且**不递归** chown
  P0-2  start/stop/restart 不再 compose up/down（容器归飞牛 docker-project 管），
        stop_app/restart_app 只对 antumi 这一个容器发 docker stop/restart
  P1-3  升级失败必须回滚载荷与 image_ref，旧载荷在容器确认可用前不删
  P0-3  安装阶段把「首次启动需要外网」写进 TRIM_TEMP_LOGFILE
  M5    status 不能只凭"容器存在"就报成功
  卸载默认保留数据

运行：python3 tests/antumi_lifecycle_test.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CMD = REPO / "apps" / "antumi" / "src" / "cmd"
IMAGE_TAG = "antumi-web:0.22.4-6"
OLD_IMAGE_TAG = "antumi-web:0.22.4-3"


def _fake_image_id(tag: str) -> str:
    """与 FAKE_DOCKER 里的 image_id() 保持一致：tag -> 稳定镜像 ID。"""
    import hashlib
    if not tag:
        return ""
    return "sha256:" + hashlib.sha256(tag.encode()).hexdigest()

FAKE_DOCKER = '''#!/usr/bin/env python3
"""假的 docker CLI：状态全放在 $FAKE_DOCKER_STATE/state.json 里。"""
import hashlib
import json
import os
import sys
from pathlib import Path

state_dir = Path(os.environ["FAKE_DOCKER_STATE"])
state_dir.mkdir(parents=True, exist_ok=True)
state_file = state_dir / "state.json"
log_file = state_dir / "calls.log"


def load():
    if state_file.exists():
        return json.loads(state_file.read_text())
    return {"running": False, "health": "none", "exit_code": 0,
            "exists": False, "images": [], "container_image": ""}


def image_id(tag):
    """镜像 tag -> 稳定的镜像 ID。真实 docker 里 ID 与 tag 是两回事：
    重新 build 同一个 tag，ID 会变；这正是「容器还在旧镜像上」能被发现的原因。"""
    return "sha256:" + hashlib.sha256(tag.encode()).hexdigest()


def save(st):
    state_file.write_text(json.dumps(st))


def note(argv):
    with log_file.open("a") as f:
        f.write(json.dumps(argv) + "\\n")


def main(argv):
    note(argv)
    if not argv:
        return 1
    cmd = argv[0]
    st = load()

    # 模拟"守护进程不可达"
    if os.environ.get("FAKE_DOCKER_NO_DAEMON") == "1" and cmd in (
            "info", "compose", "inspect", "logs", "stop", "restart"):
        sys.stderr.write("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
                         "Is the docker daemon running?\\n")
        return 1

    if cmd == "info":
        return 0

    if cmd == "compose":
        if "up" in argv:
            if os.environ.get("FAKE_COMPOSE_UP_FAIL") == "1":
                sys.stderr.write("Error response from daemon: pull access denied\\n")
                return 1
            # 平台按 compose 重建容器 = 新建容器，容器用的是 compose 里写的镜像。
            # 用 FAKE_COMPOSE_IMAGE 指定，缺省用 state 里已经存在的最新 tag。
            img = os.environ.get("FAKE_COMPOSE_IMAGE", "")
            if not img:
                imgs = st.get("images") or []
                img = imgs[-1] if imgs else ""
            st.update({"running": True, "exists": True,
                       "container_image": image_id(img) if img else "",
                       "health": os.environ.get("FAKE_HEALTH", "healthy")})
            save(st)
            return 0
        if "down" in argv:
            st.update({"running": False, "exists": False, "health": "none"})
            save(st)
            return 0
        return 0

    if cmd in ("stop", "restart"):
        if not st.get("exists"):
            sys.stderr.write("Error response from daemon: No such container\\n")
            return 1
        if cmd == "stop":
            if os.environ.get("FAKE_STOP_FAIL") == "1":
                return 1
            st.update({"running": False, "health": "none"})
        else:
            if os.environ.get("FAKE_RESTART_FAIL") == "1":
                return 1
            st.update({"running": True,
                       "health": os.environ.get("FAKE_HEALTH", "healthy")})
        save(st)
        return 0

    if cmd == "inspect":
        if "-f" in argv:
            fmt = argv[argv.index("-f") + 1]
            if not st.get("exists"):
                sys.stderr.write("Error: No such object\\n")
                return 1
            if "State.Running" in fmt:
                print("true" if st["running"] else "false")
                return 0
            if "State.Health" in fmt:
                # FAKE_HEALTH_AUTO=1：starting 读两次后自己变 healthy，
                # 模拟真实容器在 start_period 内完成初始化。
                if os.environ.get("FAKE_HEALTH_AUTO") == "1" and st.get("health") == "starting":
                    n = st.get("health_reads", 0) + 1
                    st["health_reads"] = n
                    if n >= 2:
                        st["health"] = "healthy"
                    save(st)
                print(st.get("health", "none"))
                return 0
            if "State.ExitCode" in fmt:
                print(st.get("exit_code", 0))
                return 0
            if "{{.Image}}" in fmt:
                # 容器**实际**在跑的镜像 ID。注意 stop/restart 不会改它 ——
                # 真实 docker 也是这样，restart 复用 Config.Image。
                print(st.get("container_image", ""))
                return 0
            print("")
            return 0
        if not st.get("exists"):
            sys.stderr.write("Error: No such object\\n")
            return 1
        print("[]")
        return 0

    if cmd == "logs":
        print("[fake] container logs")
        return 0

    if cmd == "image":
        if len(argv) >= 2 and argv[1] == "inspect":
            # `image inspect [-f FMT] <tag>`：tag 是最后一个非选项参数
            positional = []
            skip = False
            for a in argv[2:]:
                if skip:
                    skip = False
                    continue
                if a == "-f":
                    skip = True
                    continue
                if a.startswith("-"):
                    continue
                positional.append(a)
            tag = positional[-1] if positional else ""
            if tag not in st.get("images", []):
                sys.stderr.write("Error: No such image: %s\\n" % tag)
                return 1
            if "-f" in argv:
                fmt = argv[argv.index("-f") + 1]
                if "{{.Id}}" in fmt:
                    print(image_id(tag))
                    return 0
                print("")
                return 0
            print("[]")
            return 0
        return 1

    if cmd == "build":
        if os.environ.get("FAKE_BUILD_FAIL") == "1":
            sys.stderr.write("Error: build failed (simulated)\\n")
            return 1
        tag = ""
        if "-t" in argv:
            tag = argv[argv.index("-t") + 1]
        if tag:
            st.setdefault("images", [])
            if tag not in st["images"]:
                st["images"].append(tag)
            save(st)
        return 0

    # 未实现的子命令必须非零：否则「没实现」会被当成「执行成功」，
    # 测试就变成装饰。新增命令要显式实现。
    sys.stderr.write("fake-docker: unsupported command %r\\n" % (argv,))
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

FAKE_CHOWN = '''#!/bin/sh
# 假 chown：真实安装回调以 root 运行，测试跑在普通账号下没有 chown 权限。
# 这里记下每一次调用，用来验证"口令文件/数据目录交给了 1000:1000，且没有递归"。
if [ -n "${FAKE_CHOWN_LOG:-}" ]; then
    printf '%s\\n' "$*" >>"${FAKE_CHOWN_LOG}"
fi
exit 0
'''

# 直接调用 common 里某个函数的入口（stop_app / restart_app 不在 main 的 case 里）
CALL_FN = '''#!/bin/bash
set -euo pipefail
source "$(dirname "$0")/common"
"$@"
'''


class LifecycleTestBase(unittest.TestCase):
    """每个用例一套独立沙箱：TRIM_APPDEST / TRIM_PKGVAR 全在临时目录里。"""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="antumi-life-"))
        self.addCleanup(shutil.rmtree, self.root, True)

        self.appdest = self.root / "appdest"
        self.pkgvar = self.root / "pkgvar"
        self.appdest.mkdir()
        self.pkgvar.mkdir()

        # 包里会带过去的 compose / Dockerfile 与载荷。
        # Dockerfile 必须有：ensure_image() 缺它会拒绝构建，这是有意的硬约束。
        docker_src = REPO / "apps" / "antumi" / "src" / "app" / "docker"
        (self.appdest / "docker").mkdir()
        for name in ("docker-compose.yaml", "Dockerfile"):
            shutil.copy(docker_src / name, self.appdest / "docker" / name)

        self.app_dir = self.pkgvar / "app"
        self.app_dir.mkdir()
        payload = self.app_dir / "antumi"
        payload.write_text("#!/bin/sh\nexit 0\n")
        payload.chmod(0o755)

        # cmd 脚本单独放一个目录（生产布局 /var/apps/<app>/cmd）
        self.cmd_dir = self.root / "cmd"
        shutil.copytree(CMD, self.cmd_dir)
        (self.cmd_dir / "call_fn").write_text(CALL_FN)
        (self.cmd_dir / "call_fn").chmod(0o755)

        # 假 docker
        self.bin = self.root / "bin"
        self.bin.mkdir()
        docker = self.bin / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)

        # 假 chown（见 FAKE_CHOWN 注释）
        fake_chown = self.bin / "chown"
        fake_chown.write_text(FAKE_CHOWN)
        fake_chown.chmod(0o755)

        self.chown_log = self.root / "chown.log"
        self.state = self.root / "state"
        self.state.mkdir()

        self.temp_log = self.root / "install.log"
        self.temp_log.write_text("")

    def env(self, **extra) -> dict:
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.root),
            "TRIM_APPDEST": str(self.appdest),
            "TRIM_PKGVAR": str(self.pkgvar),
            "TRIM_TEMP_LOGFILE": str(self.temp_log),
            "FAKE_DOCKER_STATE": str(self.state),
            "FAKE_CHOWN_LOG": str(self.chown_log),
            # 安装预检的探测超时压到 1 秒：测试不该为了「连不上」等 6 秒 ×2
            "ANTUMI_PROBE_TIMEOUT": "1",
        }
        env.update(extra)
        return env

    def run_script(self, name: str, *args, **extra) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.cmd_dir / name), *args],
            env=self.env(**extra), capture_output=True, text=True, timeout=120,
        )

    def call_fn(self, *args, **extra) -> subprocess.CompletedProcess:
        """调 common 里的函数，例如 call_fn("stop_app")。"""
        return self.run_script("call_fn", *args, **extra)

    def write_password(self, pw: str = "StrongPass123") -> Path:
        secrets = self.pkgvar / "data" / "secrets"
        secrets.mkdir(parents=True, exist_ok=True)
        path = secrets / "web_password"
        path.write_text(pw)
        path.chmod(0o600)
        return path

    def preset_container(self, running=True, health="healthy", exists=True,
                         images=None, container_image=None) -> None:
        """预置容器状态。images 默认空 —— 要测「镜像不存在就构建」就不能顺手塞镜像。

        注意：这个 helper 会**整体覆盖** state.json，所以先写它再 preset_image。

        container_image：容器**实际**在跑的镜像 tag。默认与 images 的最后一个一致
        （即「容器和本地镜像对得上」）；要模拟「升级后容器仍挂旧镜像」，
        传旧 tag 即可。
        """
        imgs = list(images or [])
        if container_image is None:
            container_image = imgs[-1] if imgs else ""
        (self.state / "state.json").write_text(json.dumps(
            {"running": running, "health": health, "exit_code": 0,
             "exists": exists, "images": imgs,
             "container_image": _fake_image_id(container_image)}))

    def preset_image(self, tag: str = IMAGE_TAG) -> None:
        """只改 images，保留容器状态（覆盖会清掉容器，测不出升级路径）。"""
        f = self.state / "state.json"
        st = json.loads(f.read_text()) if f.exists() else {
            "running": False, "health": "none", "exit_code": 0, "exists": False}
        st["images"] = [tag]
        f.write_text(json.dumps(st))

    def docker_state(self) -> dict:
        f = self.state / "state.json"
        return json.loads(f.read_text()) if f.exists() else {}

    def make_fake_appimage(self, ok: bool = True) -> Path:
        """造一个假的 --appimage-extract：成功时解出 squashfs-root/antumi。"""
        path = self.root / "fake.AppImage"
        if ok:
            path.write_text(textwrap.dedent("""\
                #!/bin/bash
                mkdir -p squashfs-root
                printf '#!/bin/sh\\nexit 0\\n' > squashfs-root/antumi
                chmod +x squashfs-root/antumi
                exit 0
                """))
        else:
            path.write_text(textwrap.dedent("""\
                #!/bin/bash
                echo "extract failed" >&2
                exit 1
                """))
        path.chmod(0o755)
        return path

    def place_appimage(self, ok: bool = True) -> None:
        self.make_fake_appimage(ok)
        (self.appdest / "server").mkdir(parents=True, exist_ok=True)
        target = self.appdest / "server" / "antumi.AppImage"
        shutil.copy(self.root / "fake.AppImage", target)
        target.chmod(0o755)

    def run_fake_docker(self, *args, **extra):
        """直接调用假 docker CLI，用于预置状态。"""
        env = self.env(**extra)
        return subprocess.run([str(self.bin / "docker"), *args],
                              capture_output=True, text=True, env=env)

    def docker_calls(self) -> list:
        f = self.state / "calls.log"
        if not f.exists():
            return []
        return [json.loads(line) for line in f.read_text().splitlines() if line.strip()]

    def chowns(self) -> list[str]:
        if not self.chown_log.exists():
            return []
        return self.chown_log.read_text().splitlines()

    def lifecycle_log(self) -> str:
        f = self.pkgvar / "logs" / "lifecycle.log"
        return f.read_text() if f.exists() else ""

    def all_logs(self) -> str:
        parts = [self.temp_log.read_text(), self.lifecycle_log()]
        return "\n".join(parts)


class TestPlatformOwnsLifecycle(LifecycleTestBase):
    """P0-2：容器生命周期归飞牛应用中心，main 的 start/stop/restart 不得碰 docker。

    应用声明了 docker-project，平台自己按 compose 管容器。脚本再叠一次
    compose up/down 就是双管，`--remove-orphans` 还可能清掉同项目里别人的容器。
    这一组钉死：那三个动作是纯 no-op，一次 docker 调用都不产生。
    """

    def test_start_is_noop(self):
        self.place_appimage()
        self.write_password()
        r = self.run_script("main", "start")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.docker_calls(), [], "start 不该产生任何 docker 调用")

    def test_stop_is_noop(self):
        self.preset_container()
        r = self.run_script("main", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.docker_calls(), [], "stop 不该产生任何 docker 调用")

    def test_restart_is_noop(self):
        self.preset_container()
        r = self.run_script("main", "restart")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.docker_calls(), [], "restart 不该产生任何 docker 调用")

    def test_no_compose_or_down_anywhere(self):
        self.preset_container()
        for action in ("start", "stop", "restart"):
            self.run_script("main", action)
        calls = self.docker_calls()
        for c in calls:
            self.assertNotIn("compose", c, f"{action} 仍在用 compose: {c}")
            self.assertNotIn("--remove-orphans", c, f"{action} 带 --remove-orphans: {c}")
            self.assertNotIn("down", c, f"{action} 仍在 down: {c}")

    def test_status_healthy_is_zero(self):
        self.preset_container(running=True, health="healthy")
        r = self.run_script("main", "status")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_status_running_unhealthy_is_4(self):
        self.preset_container(running=True, health="unhealthy")
        r = self.run_script("main", "status")
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)

    def test_status_not_running_is_3(self):
        self.preset_container(running=False, exists=False)
        r = self.run_script("main", "status")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_status_daemon_down_is_3(self):
        self.preset_container()
        r = self.run_script("main", "status", FAKE_DOCKER_NO_DAEMON="1")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_unknown_action_is_nonzero(self):
        r = self.run_script("main", "bogus")
        self.assertNotEqual(r.returncode, 0)


class TestStopRestartTouchOneContainer(LifecycleTestBase):
    """stop_app / restart_app 只对 antumi 这一个容器发 docker stop/restart。

    这是升级、卸载、改口令三条路共用的动作，所以单独钉住：
    不得 down 项目、不得 remove-orphans、不得 prune、不得 pkill。
    """

    def test_stop_uses_docker_stop(self):
        self.preset_container(running=True)
        r = self.call_fn("stop_app")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.docker_calls()
        self.assertIn(["stop", "--time", "25", "antumi"], calls, calls)
        self.assertEqual([c for c in calls if c and c[0] == "compose"], [])

    def test_stop_sets_container_stopped(self):
        self.preset_container(running=True)
        self.call_fn("stop_app")
        self.assertFalse(self.docker_state().get("running"))

    def test_stop_when_absent_is_zero_and_noop(self):
        self.preset_container(running=False, exists=False)
        r = self.call_fn("stop_app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c for c in self.docker_calls() if c and c[0] == "stop"], [])

    def test_stop_daemon_down_is_nonzero(self):
        self.preset_container(running=True)
        r = self.call_fn("stop_app", FAKE_DOCKER_NO_DAEMON="1")
        self.assertNotEqual(r.returncode, 0, "连不上守护进程却报 stop 成功")

    def test_restart_uses_docker_restart(self):
        self.preset_container(running=True)
        r = self.call_fn("restart_app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(["restart", "--time", "25", "antumi"], self.docker_calls())

    def test_restart_when_absent_is_zero(self):
        self.preset_container(exists=False, running=False)
        r = self.call_fn("restart_app")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_no_prune_or_orphans(self):
        self.preset_container(running=True)
        self.call_fn("stop_app")
        self.call_fn("restart_app")
        for c in self.docker_calls():
            joined = " ".join(c)
            self.assertNotIn("prune", joined)
            self.assertNotIn("--remove-orphans", joined)
            self.assertNotIn("rm", c)


class TestPasswordOwnership(LifecycleTestBase):
    """P0-1：口令文件必须交给 uid 1000。

    安装回调以 root 跑（app.json install_type=root）。旧实现在 ensure_data_dirs
    之后写口令，只 chmod 600 不 chown → 文件是 root:root，容器里的 gate 以 uid 1000
    open() 直接 PermissionError，容器永远起不来、健康检查也恒 unhealthy。
    """

    def install(self, password="StrongPass123", **extra):
        self.place_appimage()
        return self.run_script("install_callback", web_password=password, **extra)

    def test_password_file_chowned_to_1000(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        target = str(self.pkgvar / "data" / "secrets" / "web_password")
        self.assertIn(f"1000:1000 {target}", self.chowns(),
                      f"口令文件没交给 1000：{self.chowns()}")

    def test_secrets_dir_chowned(self):
        self.install()
        secret_dir = str(self.pkgvar / "data" / "secrets")
        self.assertIn(f"1000:1000 {secret_dir}", self.chowns())

    def test_data_dirs_chowned(self):
        self.install()
        data_dir = str(self.pkgvar / "data")
        self.assertIn(f"1000:1000 {data_dir}", self.chowns())
        self.assertIn(f"1000:1000 {data_dir}/home", self.chowns())

    def test_chown_is_not_recursive(self):
        """不递归：既有数据本来属于 1000，-R 会覆盖用户自己调过的属主且很慢。"""
        self.install()
        for line in self.chowns():
            self.assertNotIn("-R", line, f"出现了递归 chown：{line}")
            self.assertNotIn("-r", line.split()[0], f"出现了递归 chown：{line}")

    def test_password_file_mode_is_600(self):
        self.install()
        path = self.pkgvar / "data" / "secrets" / "web_password"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_log_states_owner(self):
        self.install()
        self.assertIn("1000:1000", self.lifecycle_log())

    def test_weak_password_rejected(self):
        r = self.install(password="password")
        self.assertNotEqual(r.returncode, 0, "弱口令不该通过")
        self.assertFalse((self.pkgvar / "data" / "secrets" / "web_password").exists())

    def test_short_password_rejected(self):
        r = self.install(password="short")
        self.assertNotEqual(r.returncode, 0, "短口令不该通过")

    def test_empty_password_without_existing_file_fails(self):
        self.place_appimage()
        r = self.run_script("install_callback", web_password="")
        self.assertNotEqual(r.returncode, 0)


class TestInstallPrereqs(LifecycleTestBase):
    """P0-3：首次启动依赖外网这件事，必须在安装阶段就写进日志窗口。"""

    def install(self, **extra):
        self.place_appimage()
        extra.setdefault("web_password", "StrongPass123")
        return self.run_script("install_callback", **extra)

    def test_unreachable_apt_source_is_warned(self):
        # 192.0.2.1 是 TEST-NET-1，必然不可达；探测超时压到 1 秒，测试不必等 6 秒 ×2
        r = self.install(ANTUMI_APT_MIRROR="192.0.2.1", ANTUMI_PROBE_TIMEOUT="1")
        self.assertEqual(r.returncode, 0, f"预检不该阻断安装: {r.stderr}")
        self.assertIn("首次启动需要外网", self.lifecycle_log())

    def test_existing_image_skips_warning(self):
        self.preset_image()
        r = self.install(ANTUMI_PROBE_TIMEOUT="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.lifecycle_log()
        self.assertIn("已在本地", log)
        self.assertNotIn("首次启动需要外网", log)

    def test_build_failure_does_not_block_install(self):
        r = self.install(FAKE_BUILD_FAIL="1")
        self.assertEqual(r.returncode, 0, f"没有 docker 权限不该挡住安装: {r.stderr}")

    def test_build_passes_apt_mirror_arg(self):
        r = self.install(ANTUMI_APT_MIRROR="mirrors.tencentyun.com")
        self.assertEqual(r.returncode, 0, r.stderr)
        builds = [c for c in self.docker_calls() if c and c[0] == "build"]
        self.assertEqual(len(builds), 1, builds)
        self.assertIn("APT_MIRROR=mirrors.tencentyun.com", builds[0])

    def test_install_builds_tag_of_package_version(self):
        self.install()
        builds = [c for c in self.docker_calls() if c and c[0] == "build"]
        self.assertEqual(len(builds), 1, builds)
        self.assertIn(IMAGE_TAG, builds[0])

    def test_install_does_not_start_container(self):
        """安装只准备宿主侧，容器由平台首次启动创建。"""
        self.install()
        calls = self.docker_calls()
        self.assertEqual([c for c in calls if c and c[0] == "compose"], [])


class TestUpgradeRollback(LifecycleTestBase):
    """P1-3：升级失败要把载荷与 image_ref 回滚，旧载荷在确认可用前不删。"""

    def upgrade(self, **extra):
        self.place_appimage(ok=True)
        return self.run_script("upgrade_callback", **extra)

    def setup_old_state(self) -> None:
        """旧版本已装好：载荷里有 old-marker，image_ref 指向旧 tag。"""
        (self.app_dir / "old-marker").write_text("old")
        self.write_password()
        (self.pkgvar / "data").mkdir(parents=True, exist_ok=True)
        (self.pkgvar / "data" / "image_ref").write_text(OLD_IMAGE_TAG + "\n")

    def image_ref(self) -> str:
        return (self.pkgvar / "data" / "image_ref").read_text().strip()

    def test_build_failure_rolls_back(self):
        self.setup_old_state()
        self.preset_container(running=True, images=[])
        r = self.upgrade(FAKE_BUILD_FAIL="1")
        self.assertNotEqual(r.returncode, 0, "构建失败却报升级成功")
        self.assertTrue((self.app_dir / "old-marker").exists(), "旧载荷没被换回来")
        self.assertFalse((self.pkgvar / "app.old").exists(), "回滚后不该留着 .old")
        self.assertEqual(self.image_ref(), OLD_IMAGE_TAG, "image_ref 没回滚")

    def test_build_failure_rollback_restart_failure_still_nonzero(self):
        """回滚路径要重启旧容器；连重启都失败也必须非零退出，不能吞掉。"""
        self.setup_old_state()
        self.preset_container(running=True, images=[])
        r = self.upgrade(FAKE_BUILD_FAIL="1", FAKE_RESTART_FAIL="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((self.app_dir / "old-marker").exists())
        self.assertEqual(self.image_ref(), OLD_IMAGE_TAG)

    def test_unhealthy_rolls_back(self):
        """容器已经在新镜像上、但起不来 —— 这才是要回滚的那种失败。"""
        self.setup_old_state()
        self.preset_container(running=True, images=[IMAGE_TAG])
        r = self.upgrade(FAKE_HEALTH="unhealthy", ANTUMI_START_TIMEOUT="1")
        self.assertNotEqual(r.returncode, 0, "容器没就绪却报升级成功")
        # 回滚会把 app.old 移回 app/，所以这里断言的是「旧载荷内容回到了 app/」，
        # 不是「app.old 还在」（那是回滚失败的形态）。
        self.assertTrue((self.app_dir / "old-marker").exists(), "旧载荷没被换回来")
        self.assertFalse((self.pkgvar / "app.old").exists(), "回滚完成后不该留着 .old")

    def test_success_removes_old_backup(self):
        self.setup_old_state()
        self.preset_container(running=True, images=[IMAGE_TAG])
        r = self.upgrade(FAKE_HEALTH="healthy")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.pkgvar / "app.old").exists(), "成功后应删掉旧载荷备份")
        self.assertTrue((self.app_dir / "antumi").exists())

    def test_docker_unavailable_keeps_old_backup(self):
        self.setup_old_state()
        r = self.upgrade(FAKE_DOCKER_NO_DAEMON="1")
        self.assertEqual(r.returncode, 0, f"没有 docker 权限不该阻断升级: {r.stderr}")
        self.assertTrue((self.pkgvar / "app.old").exists(),
                        "没能验证容器可用时必须留着旧载荷")
        self.assertIn("保留", self.lifecycle_log())

    def test_extract_failure_keeps_old_payload(self):
        self.setup_old_state()
        self.make_fake_appimage(ok=False)
        (self.appdest / "server").mkdir(parents=True, exist_ok=True)
        bad = self.appdest / "server" / "antumi.AppImage"
        shutil.copy(self.root / "fake.AppImage", bad)
        bad.chmod(0o755)
        r = self.run_script("upgrade_callback")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((self.app_dir / "old-marker").exists())

    def test_upgrade_builds_new_tag_not_old(self):
        self.setup_old_state()
        self.preset_container(running=True, images=[])
        self.upgrade(FAKE_HEALTH="healthy")
        builds = [c for c in self.docker_calls() if c and c[0] == "build"]
        self.assertEqual(len(builds), 1, builds)
        self.assertIn(IMAGE_TAG, builds[0])
        self.assertNotIn(OLD_IMAGE_TAG, builds[0])


class TestStaleImageIsDetected(LifecycleTestBase):
    """升级后容器仍挂在旧镜像上 —— 这是「宣布成功但安全修复没生效」的那条路。

    `docker restart` 复用容器已存的 Config.Image，不会换镜像；旧镜像里的
    gate.py / healthcheck.sh 会把自己判成 healthy。所以「restart 成功 + healthy」
    不能当作升级成功。这里锁死四件事：
      1. 这种状态下 upgrade_callback 不得宣称成功（不得删旧载荷）；
      2. 它不得 restart（restart 换不掉镜像，只会让旧代码假通过）；
      3. 升级**结束后的真实状态**是「容器已停止」，status 返回 3，日志措辞必须与之相符；
      4. 容器真的在新镜像上时，upgrade_callback 才 finalize。
    """

    def setup_old_state(self) -> None:
        (self.app_dir / "old-marker").write_text("old")
        self.write_password()
        (self.pkgvar / "data").mkdir(parents=True, exist_ok=True)
        (self.pkgvar / "data" / "image_ref").write_text(OLD_IMAGE_TAG + "\n")

    def upgrade(self, **extra):
        self.place_appimage(ok=True)
        return self.run_script("upgrade_callback", **extra)

    def test_stale_container_keeps_old_payload(self):
        """核心用例：新镜像已建好、容器仍是旧镜像 → 不许 finalize。"""
        self.setup_old_state()
        # 本地同时有旧 tag 与新 tag（ensure_image 命中已有的新 tag，不会真 build），
        # 但容器实际跑的是旧 tag 的镜像 ID。
        self.preset_container(running=True, images=[OLD_IMAGE_TAG, IMAGE_TAG],
                              container_image=OLD_IMAGE_TAG)
        r = self.upgrade(FAKE_HEALTH="healthy")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.pkgvar / "app.old").exists(),
                        "容器还在旧镜像上，旧载荷绝不能删（删了就没退路）")
        self.assertTrue((self.pkgvar / "app.old" / "old-marker").exists(),
                        "旧载荷必须完整留在 app.old 里，不能只是留个空壳")
        log = self.lifecycle_log()
        self.assertIn("仍挂在旧镜像", log, f"日志必须写明版本落后，实际：{log}")
        self.assertIn("启动应用", log, "必须告诉用户怎么让它生效")

    def test_stale_container_does_not_restart(self):
        """不许用 docker restart 假装升级：restart 换不掉镜像。"""
        self.setup_old_state()
        self.preset_container(running=True, images=[OLD_IMAGE_TAG, IMAGE_TAG],
                              container_image=OLD_IMAGE_TAG)
        self.upgrade(FAKE_HEALTH="healthy")
        restarts = [c for c in self.docker_calls() if c and c[0] == "restart"]
        self.assertEqual(restarts, [], "容器落后时不该 restart（换不掉镜像，只会假通过）")

    def test_status_after_upgrade_is_3_not_5(self):
        """真实时序：先 upgrade_callback，再 main status。

        升级回调开头就 stop_app，分支 1 又不 restart —— 所以升级结束后容器**是停的**，
        status 只能是 3。之前那条 test_stale_container_status_is_5 单独预置
        running=True 直接跑 status，测的是人工构造的状态，不是升级后的真实状态，
        于是日志里「status 返回 5」这句指引和用户实际看到的 3 对不上。
        """
        self.setup_old_state()
        self.preset_container(running=True, images=[OLD_IMAGE_TAG, IMAGE_TAG],
                              container_image=OLD_IMAGE_TAG)
        r = self.upgrade(FAKE_HEALTH="healthy")
        self.assertEqual(r.returncode, 0, r.stderr)

        log_after_upgrade = self.lifecycle_log()
        self.assertNotIn(
            "status 返回 5", log_after_upgrade,
            "升级后容器是停的，status 只会是 3；日志不能承诺一个此刻不存在的状态")
        self.assertNotIn(
            "status 返回5", log_after_upgrade.replace(" ", ""),
            "同上（容忍空格写法）")

        r2 = self.run_script("main", "status")
        self.assertEqual(
            r2.returncode, 3,
            f"升级后容器已停止，status 必须是 3（未运行），实际 {r2.returncode}\n{r2.stderr}")

    def test_stale_container_status_is_5(self):
        """5 仍然要保留：它是「平台只 start 没 recreate」的唯一信号。

        注意这与升级流程不是同一个场景 —— 这里是「平台自己把旧容器拉起来了」。
        """
        self.preset_container(running=True, health="healthy",
                              images=[OLD_IMAGE_TAG, IMAGE_TAG],
                              container_image=OLD_IMAGE_TAG)
        self.write_password()
        r = self.run_script("main", "status")
        self.assertEqual(r.returncode, 5,
                         f"镜像落后应返回 5，实际 {r.returncode}\n{r.stderr}")
        self.assertIn("旧镜像", self.lifecycle_log())

    def test_current_container_status_is_0(self):
        """对照组：容器真在新镜像上时 status 还是 0（别把正常状态也报成 5）。"""
        self.preset_container(running=True, health="healthy",
                              images=[IMAGE_TAG], container_image=IMAGE_TAG)
        self.write_password()
        r = self.run_script("main", "status")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_current_container_finalizes(self):
        """容器已在新镜像上（平台重建过）→ 可以删旧载荷。"""
        self.setup_old_state()
        self.preset_container(running=True, images=[IMAGE_TAG],
                              container_image=IMAGE_TAG)
        r = self.upgrade(FAKE_HEALTH="healthy")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.pkgvar / "app.old").exists(),
                         "容器已在新镜像上并 healthy，旧载荷该清掉了")
        self.assertIn("容器已在", self.lifecycle_log())

    def test_absent_container_reports_pending(self):
        """容器不存在（平台还没建/正在重建）→ 报待平台创建，不谎报成功也不回滚。"""
        self.setup_old_state()
        self.preset_container(exists=False, images=[])
        r = self.upgrade()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("待平台", self.lifecycle_log())
        self.assertTrue((self.pkgvar / "app.old").exists())


class TestConfigCallback(LifecycleTestBase):
    def test_config_restarts_running_container(self):
        self.preset_container(running=True)
        self.write_password("OldPassw0rd")
        r = self.run_script("config_callback", web_password="NewPassw0rd")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(["restart", "--time", "25", "antumi"], self.docker_calls())
        self.assertEqual(
            (self.pkgvar / "data" / "secrets" / "web_password").read_text(),
            "NewPassw0rd")

    def test_config_without_docker_still_writes_file(self):
        self.write_password("OldPassw0rd")
        r = self.run_script("config_callback", web_password="NewPassw0rd",
                            FAKE_DOCKER_NO_DAEMON="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            (self.pkgvar / "data" / "secrets" / "web_password").read_text(),
            "NewPassw0rd")


class TestUninstall(LifecycleTestBase):
    def test_keeps_data_by_default(self):
        self.preset_container(running=True)
        self.write_password()
        r = self.run_script("uninstall_callback")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.pkgvar.exists(), "默认不该删数据目录")
        self.assertIn(["stop", "--time", "25", "antumi"], self.docker_calls())

    def test_deletes_data_when_chosen(self):
        self.preset_container(running=True)
        r = self.run_script("uninstall_callback", wizard_delete_data="true")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.pkgvar.exists())

    def test_uninstall_does_not_down_project(self):
        self.preset_container(running=True)
        self.run_script("uninstall_callback")
        self.assertEqual([c for c in self.docker_calls() if c and c[0] == "compose"], [])


class TestNoSecretsLeakInLogs(LifecycleTestBase):
    def test_password_absent_from_logs(self):
        pw = "Secr3tOnlyHere"
        self.place_appimage()
        out = self.run_script("install_callback", web_password=pw)
        self.assertEqual(out.returncode, 0, out.stderr)
        blob = self.all_logs() + out.stdout + out.stderr
        self.assertNotIn(pw, blob, "口令出现在日志/输出里")


if __name__ == "__main__":
    unittest.main(verbosity=2)