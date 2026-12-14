# OPC Agent

纯本地 AI Agent：对话、模型与长期记忆全部留在 NAS 上，不依赖任何云端账号。

- 上游项目：[Deepleaper/opc-agent](https://github.com/Deepleaper/opc-agent)（PyPI 包 `opc-agent`）
- 本包由 [FnDepot](https://github.com/zcc050/FnDepot) 打包，非上游官方发行
- 许可证：**BSL-1.1**（Business Source License 1.1，上游 `LICENSE`；PyPI 元数据里写的 Apache-2.0 与仓库 LICENSE 不一致，以仓库 LICENSE 为准）

## 这个包做了什么

上游是「Python + FastAPI 的本地 Web UI」加一个外部 Ollama 推理服务，本身没有官方镜像。
本包按飞牛 docker 项目部署两个服务：

| 服务 | 镜像 | 作用 |
| --- | --- | --- |
| `ollama` | `ollama/ollama:0.40.22` | 本地模型运行时，模型落 `/vol1/@appdata/opc-agent/var/ollama` |
| `opc` | `python:3.11-slim` | 首次启动 `pip install opc-agent`，然后起 Web UI（容器内 3000） |

`opc` 用 `network_mode: service:ollama` 与 ollama 共享网络命名空间：上游把 Ollama 地址写死为
`http://localhost:11434`（`opc/core/ollama.py`），只有共享命名空间才能不改源码跑通。

## 装完怎么用

1. 在应用中心打开 OPC Agent（默认端口 23081）。
2. **首次启动需要等一会儿**：拉取 ollama 镜像、安装 Python 依赖（1–3 分钟），随后后台拉取默认模型
   `qwen2.5:3b`（约 2GB）。这段期间页面能打开，但对话会提示模型不可用。
3. 模型就绪后在「模型」页确认当前模型，即可开始对话。

想换模型：在页面「模型」里拉取并设为当前模型（`qwen2.5:7b` 之类更大模型在本机 CPU 上会明显变慢）。
也可以在容器里手动操作：

```bash
docker exec -it $(docker ps --filter name=opc-agent-ollama -q) ollama list
docker exec -it $(docker ps --filter name=opc-agent-ollama -q) ollama pull qwen2.5:7b
```

## 资源与限制

- 只发 x86；ollama 镜像本身支持多架构，但 arm 形态没有实机验证过。
- 纯 CPU 推理：3B 模型可用（本项目默认），7B 以上会很慢。内存建议 ≥8GB 可用。
- 端口 11434 **不对宿主暴露**，只有同一 docker 网络里的 opc 能访问；需要本机访问时用上面的 `docker exec`。

## 数据位置

| 内容 | 路径 |
| --- | --- |
| 会话记录 / DeepBrain 记忆库 / 配置 | `/vol1/@appdata/opc-agent/var/opc`（容器内 `~/.opc`） |
| 已下载模型 | `/vol1/@appdata/opc-agent/var/ollama` |
| Agent 工作目录 | `/vol1/@appdata/opc-agent/var/workspace` |
| Python 依赖（复用，避免每次重装） | `/vol1/@appdata/opc-agent/var/tools` |

卸载时选择「保留数据」可以留下模型与记忆库，重装后直接复用。

## 常见问题

- **页面能开但对话报模型不可用**：模型还在下载，或 ollama 容器没起来。看
  `/vol1/@appdata/opc-agent/logs/opc-agent.log` 与 `docker compose -f /vol1/@appcenter/opc-agent/app/docker-compose.yaml ps`。
- **首次 `pip install` 失败**：容器内默认用清华 PyPI 镜像；若 NAS 出网受限，需要先修好网络再重启应用。
- **端口冲突**：安装时换一个端口，或在「设置」里改，会自动重建容器。
