#!/usr/bin/env python3
"""把上游 infra/compose/docker-compose.standalone.yml 改成飞牛可用的 compose。

只做四类纯文本改写，不做 YAML 重新序列化（保持上游注释与结构，便于比对）：
  1) 命名卷 -> 宿主目录挂载（/var/apps/rakazo/var/<name>），并把文件末尾的 volumes: 定义删掉
  2) 镜像 tag 默认值由 latest 钉到本次打包的上游版本
  3) web 端口默认绑定改成 0.0.0.0 + 飞牛服务端口
  4) 顶部加一行来源说明（哪次打包、基于哪个 tag）

用法: patch_compose.py <in.yml> <out.yml> <tag> <service_port> <var_dir>
"""
import re
import sys

VOLUMES = [
    "pgdata", "appdata", "webassets", "ingress", "secrets",
    "secrets-postgres", "secrets-migrate", "secrets-api",
    "secrets-worker", "secrets-web", "secrets-supervisor",
    "tailscale-ingress-state", "tailscale-state",
]


def main() -> int:
    src, dst, tag, port, var_dir = sys.argv[1:6]
    text = open(src, encoding="utf-8").read()
    notes = []
    unmapped = []

    # 1) 命名卷挂载 -> 宿主目录
    for vol in VOLUMES:
        pattern = re.compile(r"(?m)^(\s*- )" + re.escape(vol) + r"(:)")
        text, n = pattern.subn(r"\1" + var_dir + "/" + vol + r"\2", text)
        if n:
            notes.append(f"{vol} x{n}")
        else:
            unmapped.append(vol)

    # 2) 删掉末尾的顶层 volumes: 定义块（已全部换成宿主目录）
    lines = text.splitlines(keepends=True)
    out, skipping = [], False
    for line in lines:
        if re.match(r"^volumes:\s*$", line):
            skipping = True
            continue
        if skipping:
            if re.match(r"^\S", line):  # 遇到下一个顶层键
                skipping = False
            else:
                continue
        out.append(line)
    text = "".join(out)

    # 3) 镜像 tag 钉版本
    text, n = re.subn(r"\$\{RAKAZO_IMAGE_TAG:-latest\}", "${RAKAZO_IMAGE_TAG:-" + tag + "}", text)
    notes.append(f"image tag x{n}")
    text, n = re.subn(r"\$\{RAKAZO_COMPUTER_IMAGE_TAG:-latest\}", "${RAKAZO_COMPUTER_IMAGE_TAG:-" + tag + "}", text)
    notes.append(f"computer tag x{n}")

    # 4) web 端口默认值
    text, n = re.subn(
        r"\$\{RAKAZO_WEB_BIND:-127\.0\.0\.1\}:\$\{RAKAZO_WEB_PORT:-5173\}:5173",
        "${RAKAZO_WEB_BIND:-0.0.0.0}:${RAKAZO_WEB_PORT:-" + port + "}:5173",
        text,
    )
    notes.append(f"web ports x{n}")

    header = (
        "# 由 FnDepot apps/rakazo/patch_compose.py 生成，来源：\n"
        f"#   https://github.com/elie222/rakazo/blob/{tag}/infra/compose/docker-compose.standalone.yml\n"
        "# 改动：命名卷换成 " + var_dir + "/<name> 宿主目录；镜像 tag 钉到 " + tag + "；\n"
        "#       web 端口默认 " + port + "（0.0.0.0）。其余行与上游一致。\n"
    )
    open(dst, "w", encoding="utf-8").write(header + text)
    print("volumes:", ", ".join(notes))
    if unmapped:
        print("WARN 上游没有出现的卷（忽略）:", " ".join(unmapped))
    return 0


if __name__ == "__main__":
    sys.exit(main())
