# Varin (fnOS 飞牛版)

[Varin](https://github.com/Astrmira/Varin) 的开源 AI Agent Harness 飞牛封装。运行时使用官方 Docker 镜像 `ghcr.io/astrmira/varin`（公开、含 linux/amd64），Web UI 端口 `3000`，安装时设置访问密码。

- 首次安装会拉取镜像（较大），请耐心等待。
- 数据卷：`/vol1/@appdata/varin/{data,workspaces,ssh}`。
- 远程访问经飞牛代理，WebSocket/子路径行为需按实际设备验证。
