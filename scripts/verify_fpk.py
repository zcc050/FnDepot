#!/usr/bin/env python3
"""校验 fpk 安装包是否符合 docs/PACKAGING.md 的契约。

用法:
    python3 scripts/verify_fpk.py apps/magpie/dist/magpie-0.1.4261-x86.fpk

检查项（任一失败则退出码 1）:
  1. fpk 是有效的 tar.gz，且根目录含 manifest / app.tgz / cmd / config / ui
  2. manifest 为 key = value 纯文本，必需字段齐全
  3. platform ∈ {x86, arm, loongarch, risc-v, all}，且与文件名里的架构一致
  4. manifest.checksum == md5(app.tgz)，且 version == 文件名里的版本
  5. desktop_applaunchname 以 appname 开头（fnpack 的硬校验）
  6. cmd/ 下必需脚本存在且可执行（755）
  7. ui/config、config/*.json、wizard/* JSON 可解析；ui/config 的 .url key 与桌面入口一致
  8. ICON.PNG / ICON_256.PNG 是 PNG 且尺寸合规
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile

REQUIRED_FIELDS = [
    "appname", "version", "display_name", "desc", "platform", "source",
    "maintainer", "maintainer_url", "distributor", "distributor_url",
    "os_min_version", "desktop_uidir", "desktop_applaunchname",
    "service_port", "checkport", "ctl_stop",
]
PLATFORMS = {"x86", "arm", "loongarch", "risc-v", "all"}
CMD_SCRIPTS = [
    "main", "install_init", "install_callback", "config_init", "config_callback",
    "uninstall_init", "uninstall_callback", "upgrade_init", "upgrade_callback",
]
errors: list[str] = []


# 例外白名单：极少数上游设计上必须在容器里挂 docker.sock 去拉起子容器。
# 只按应用名精确放行，且每条都要写明理由；其余应用一律照旧拦截。
DOCKER_SOCK_ALLOW = {
    "rakazo": (
        "沙箱 supervisor 通过 docker.sock 在本机拉起 rakazo/computer 容器"
        "（上游默认 SANDBOX_PROVIDER=docker）；去掉该挂载则本机沙箱不可用"
    ),
}


def fail(msg: str) -> None:
    errors.append(msg)


def parse_manifest(text: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            fail(f"manifest 行格式不合法: {raw!r}")
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip()
    return data


def png_size(blob: bytes) -> tuple[int, int] | None:
    if len(blob) < 24 or blob[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = struct.unpack(">II", blob[16:24])
    return w, h


def main(path: str) -> int:
    if not os.path.isfile(path):
        print(f"没有这个文件: {path}", file=sys.stderr)
        return 2
    name = os.path.basename(path)
    # app 非贪婪、ver 以数字开头：兼容打包修订号（t3code-0.1.9-1-x86.fpk）与含连字符的 appname
    m = re.match(r"^(?P<app>[a-z][a-z0-9._-]*?)-(?P<ver>[0-9][0-9A-Za-z.\-]*)-(?P<arch>x86|arm|loongarch|risc-v)\.fpk$", name)
    if not m:
        fail(f"文件名不符合 <app>-<version>-<arch>.fpk: {name}")

    try:
        outer = tarfile.open(path, "r:gz")
    except (tarfile.TarError, OSError) as exc:
        print(f"不是有效 tar.gz: {exc}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="verify-fpk.") as tmp:
        outer.extractall(tmp)
        members = set(os.listdir(tmp))
        for need in ("manifest", "app.tgz", "cmd", "config"):
            if need not in members:
                fail(f"缺少 {need}")

        man_path = os.path.join(tmp, "manifest")
        if not os.path.isfile(man_path):
            print("\n".join(errors), file=sys.stderr)
            return 1
        man = parse_manifest(open(man_path, encoding="utf-8").read())
        for key in REQUIRED_FIELDS:
            if key not in man:
                fail(f"manifest 缺少字段: {key}")

        if man.get("platform") not in PLATFORMS:
            fail(f"platform 非法: {man.get('platform')!r}（只允许 {sorted(PLATFORMS)}）")
        if m and man.get("platform") not in ("all", None) and man.get("platform") != m.group("arch"):
            fail(f"manifest platform={man.get('platform')} 与文件名架构 {m.group('arch')} 不一致")
        if m and man.get("version") != m.group("ver"):
            fail(f"manifest version={man.get('version')} 与文件名版本 {m.group('ver')} 不一致")
        if m and man.get("appname") != m.group("app"):
            fail(f"manifest appname={man.get('appname')} 与文件名 {m.group('app')} 不一致")

        launch = man.get("desktop_applaunchname", "")
        if man.get("appname") and not launch.startswith(man["appname"] + "."):
            fail(f"desktop_applaunchname 必须以 {man['appname']}. 开头（fnpack 硬校验）")

        app_tgz = os.path.join(tmp, "app.tgz")
        if os.path.isfile(app_tgz):
            md5 = hashlib.md5(open(app_tgz, "rb").read()).hexdigest()
            if man.get("checksum") != md5:
                fail(f"checksum 不匹配: manifest={man.get('checksum')} 实际={md5}")

        cmd_dir = os.path.join(tmp, "cmd")
        if os.path.isdir(cmd_dir):
            for script in CMD_SCRIPTS:
                p = os.path.join(cmd_dir, script)
                if not os.path.isfile(p):
                    fail(f"cmd/{script} 缺失")
                    continue
                mode = os.stat(p).st_mode
                if mode & 0o111 == 0:
                    fail(f"cmd/{script} 没有可执行位（当前 {oct(mode & 0o777)}）")

        # ui/config 在 app.tgz 里（fnpack 把 ui/ 与 server/ 一起压进 app.tgz）
        app_root = os.path.join(tmp, "_app")
        app_tgz = os.path.join(tmp, "app.tgz")
        if os.path.isfile(app_tgz):
            os.makedirs(app_root, exist_ok=True)
            try:
                with tarfile.open(app_tgz, "r:gz") as inner:
                    inner.extractall(app_root)
            except (tarfile.TarError, OSError) as exc:
                fail(f"app.tgz 解包失败: {exc}")

        def locate(rel: str) -> str | None:
            for base in (app_root, tmp):
                cand = os.path.join(base, rel)
                if os.path.isfile(cand):
                    return cand
            return None

        for rel in ("ui/config", "config/privilege", "config/resource"):
            p = locate(rel)
            if p is None:
                fail(f"{rel} 缺失")
                continue
            if not os.path.isfile(p):
                fail(f"{rel} 缺失")
                continue
            try:
                data = json.loads(open(p, encoding="utf-8").read())
            except json.JSONDecodeError as exc:
                fail(f"{rel} 不是合法 JSON: {exc}")
                continue
            if rel == "ui/config":
                urls = data.get(".url")
                if not isinstance(urls, dict) or not urls:
                    fail("ui/config 缺少 .url")
                else:
                    for key in urls:
                        if man.get("appname") and not key.startswith(man["appname"] + "."):
                            fail(f"ui/config .url key {key} 必须以 {man['appname']}. 开头")

        # ---- Docker 应用额外校验（M4）----
        # 只有 config/resource 声明了 docker-project 才触发，不影响普通应用。
        # 远程 image 是 fnOS 现有 docker-project 的合法用法（例如 varin），
        # 因此只要求 compose 自洽。带 build 时才要求对应 Dockerfile。
        res_path = locate("config/resource")
        if res_path:
            try:
                res = json.loads(open(res_path, encoding="utf-8").read())
            except json.JSONDecodeError:
                res = {}
            docker_project = (res or {}).get("docker-project")
            if docker_project is not None:
                if not isinstance(docker_project, dict):
                    fail("config/resource 的 docker-project 必须是对象")
                    projects = []
                else:
                    projects = docker_project.get("projects")
                    if not isinstance(projects, list) or not projects:
                        fail("config/resource 的 docker-project.projects 必须是非空数组")
                        projects = []
                for proj in projects:
                    if not isinstance(proj, dict):
                        fail(f"docker-project.projects 元素必须是对象: {proj!r}")
                        continue
                    pname = proj.get("name") or ""
                    rel = proj.get("path") or ""
                    if not pname:
                        fail("docker-project.projects 缺少 name")
                    if not rel:
                        fail(f"docker-project[{pname}] 缺少 path")
                        continue
                    # 项目目录必须留在 app.tgz 根内，避免路径穿越到校验临时目录之外。
                    if os.path.isabs(rel) or ".." in os.path.normpath(rel).split(os.sep):
                        fail(f"docker-project[{pname}] 的 path 非法: {rel}")
                        continue
                    proj_dir = os.path.normpath(os.path.join(app_root, rel))
                    try:
                        inside = os.path.commonpath((os.path.abspath(app_root),
                                                     os.path.abspath(proj_dir))) == os.path.abspath(app_root)
                    except ValueError:
                        inside = False
                    if not inside:
                        fail(f"docker-project[{pname}] 的 path 越出 app.tgz: {rel}")
                        continue
                    if not os.path.isdir(proj_dir):
                        fail(f"docker-project[{pname}] 的 path={rel} 在 app.tgz 里不存在")
                        continue
                    compose = os.path.join(proj_dir, "docker-compose.yaml")
                    if not os.path.isfile(compose):
                        fail(f"docker-project[{pname}] 缺少 docker-compose.yaml")
                        continue
                    body = open(compose, encoding="utf-8").read()
                    code = "\n".join(
                        ln.split(" #")[0] for ln in body.splitlines()
                        if not ln.lstrip().startswith("#"))
                    if not re.search(r"(?m)^services:\s*$", code):
                        fail(f"docker-project[{pname}] 的 compose 没有 services:")
                    else:
                        service_block = code.split("\nnetworks:", 1)[0]
                        if not re.search(r"(?m)^\s{2}[A-Za-z0-9_.-]+:\s*$", service_block):
                            fail(f"docker-project[{pname}] 的 compose 没有 service 定义")
                    rules = [
                        (r"(?m)^\s*privileged:\s*true", "不得使用 privileged"),
                        (r"/var/run/docker\.sock", "不得挂载 docker.sock"),
                        (r"(?m)^\s*network_mode:\s*host", "不得使用 host 网络"),
                    ]
                    _app = man.get("appname", "")
                    if _app in DOCKER_SOCK_ALLOW:
                        rules = [r for r in rules if "docker.sock" not in r[1]]
                        print(f"注意：{_app} 按白名单允许挂载 docker.sock（{DOCKER_SOCK_ALLOW[_app]}）",
                              file=sys.stderr)
                    for bad, why in rules:
                        if re.search(bad, code):
                            fail(f"docker-project[{pname}] 违反安全基线：{why}")
                    # 有 build 时必须有可用的 Dockerfile。没有 build 时允许
                    # fnOS 从 registry 拉取 image，这与 varin 等已发布应用一致。
                    img = re.search(r"(?m)^\s+image:\s*(\S+)", code)
                    has_build = re.search(r"(?m)^\s+build:\s*(?:$|[.\"'])", code) is not None
                    if has_build:
                        dockerfile_name = "Dockerfile"
                        dockerfile_match = re.search(r"(?m)^\s+dockerfile:\s*([^\s#]+)", code)
                        if dockerfile_match:
                            dockerfile_name = dockerfile_match.group(1).strip("\"'")
                        dockerfile = os.path.normpath(os.path.join(proj_dir, dockerfile_name))
                        if not os.path.isfile(dockerfile):
                            fail(f"docker-project[{pname}] 缺少 build 指向的 Dockerfile: {dockerfile_name}")
                    elif not img:
                        fail(f"docker-project[{pname}] 既没有 build 也没有 image")
                    # 有 Docker CLI 时让 Compose 做一次纯配置解析。该命令不连接
                    # daemon，缺少 CLI 的打包环境仍可进行其余结构校验。
                    if shutil.which("docker"):
                        try:
                            parsed = subprocess.run(
                                ["docker", "compose", "-f", compose, "config", "--quiet"],
                                capture_output=True, text=True, timeout=30,
                            )
                        except (OSError, subprocess.TimeoutExpired) as exc:
                            fail(f"docker-project[{pname}] compose 解析失败: {exc}")
                        else:
                            if parsed.returncode != 0:
                                detail = (parsed.stderr or parsed.stdout).strip().splitlines()
                                fail(f"docker-project[{pname}] compose 解析失败: "
                                     f"{detail[-1] if detail else '未知错误'}")

        wiz_dir = os.path.join(tmp, "wizard")
        if os.path.isdir(wiz_dir):
            for f in os.listdir(wiz_dir):
                p = os.path.join(wiz_dir, f)
                if os.path.isfile(p):
                    try:
                        json.loads(open(p, encoding="utf-8").read())
                    except json.JSONDecodeError as exc:
                        fail(f"wizard/{f} 不是合法 JSON: {exc}")

        for icon, expect in (("ICON.PNG", (111, 111)), ("ICON_256.PNG", (256, 256))):
            p = os.path.join(tmp, icon)
            if not os.path.isfile(p):
                fail(f"{icon} 缺失")
                continue
            size = png_size(open(p, "rb").read(64))
            if size is None:
                fail(f"{icon} 不是 PNG")
            elif icon == "ICON_256.PNG" and size != expect:
                fail(f"{icon} 尺寸 {size[0]}x{size[1]}，期望 256x256")
            elif icon == "ICON.PNG" and size[0] != size[1]:
                fail(f"{icon} 不是正方形: {size[0]}x{size[1]}")

    if errors:
        print(f"FAIL {name}")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(f"OK   {name}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
