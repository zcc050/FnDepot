#!/usr/bin/env python3
"""把 compose 模板渲染成飞牛可用的 docker-compose.yaml。

只做占位符替换，不做 YAML 重新序列化（保守、可 diff）。替换项：
  __OPC_VERSION__  pip 安装的 opc-agent 版本（本次打包的上游版本）
  __OLLAMA_TAG__   ollama 官方镜像 tag
  __PORT__         默认对外端口（wizard 里的 launcher_port 默认值）
  __VAR_DIR__      应用数据目录（/var/apps/opc-agent/var）

用法: render_compose.py <in.yaml> <out.yaml> <opc_version> <ollama_tag> <port> <var_dir>
"""
import sys


def main() -> int:
    if len(sys.argv) != 7:
        print(__doc__, file=sys.stderr)
        return 2
    src, dst, ver, ollama_tag, port, var_dir = sys.argv[1:7]
    text = open(src, encoding="utf-8").read()
    for key, val in (
        ("__OPC_VERSION__", ver),
        ("__OLLAMA_TAG__", ollama_tag),
        ("__PORT__", port),
        ("__VAR_DIR__", var_dir.rstrip("/")),
    ):
        if key not in text:
            print(f"模板里没有占位符 {key}", file=sys.stderr)
            return 1
        text = text.replace(key, val)
    if "__" in text.replace("__pycache__", ""):
        # 只提示，不阻断：注释里出现双下划线属正常
        print("WARN 渲染后仍有双下划线，确认不是漏掉的占位符", file=sys.stderr)
    open(dst, "w", encoding="utf-8").write(text)
    print(f"  compose -> {dst} (opc-agent {ver}, ollama {ollama_tag}, port {port})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
