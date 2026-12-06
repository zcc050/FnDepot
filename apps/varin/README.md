# Varin (fnOS 飞牛版)

[Varin](https://github.com/Astrmira/Varin) 的开源 AI Agent Harness 飞牛封装。运行时使用官方 Docker 镜像 `ghcr.io/astrmira/varin`（公开、含 linux/amd64），Web UI 端口 `3000`，安装时设置访问密码。

- 首次安装会拉取镜像（较大），请耐心等待。
- 数据卷：`/vol1/@appdata/varin/{data,workspaces,ssh}`。
- 远程访问经飞牛代理，WebSocket/子路径行为需按实际设备验证。


## 0.9.58-4 安装修订
默认镜像标签固定为已验证存在的 0.9.58，避免 latest 漂移；挂载路径跟随 TRIM_PKGVAR。仅调整本应用三个目录属主，失败明确返回非零、不再吞错、不递归 chown。未删除旧 varin-test 项目；尚未完成 fnOS 真机重装验收。
