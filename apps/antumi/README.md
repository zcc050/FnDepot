# Antumi 远程后端（飞牛源）

把 Antumi 桌面端在这台飞牛 NAS 上「远程开发机」模式所需的环境一次准备好：预置官方后端包，检查 SSH / linger / Node，并把连接步骤讲清楚。

## 这个应用是什么

Antumi（[flyhero/antumi](https://github.com/flyhero/antumi)）是一个多 Agent 工作台，界面在**桌面端**（Windows / macOS / Linux，另有 Android / HarmonyOS 客户端）。它的远程模式按官方设计是：**桌面端通过 SSH 把后端（`backend-tunnel.mjs`）跑在远端主机上**，首次连接由桌面端自动上传后端包并安装 Node 24。

所以本应用不提供 Antumi 界面——**界面永远在桌面端**。它做三件实事：

1. 预置官方后端包（从上游 AppImage 中取出 `backend-linux-x64.tar.gz`，与桌面端使用的完全一致），便于离线/受限网络时使用；
2. 一个自检页：SSH 是否在监听、有哪些可登录的普通用户、linger 是否开启、系统 Node 版本、预置包清单；
3. 逐条写出桌面端的连接步骤与常见坑。

## 使用

1. 安装后在飞牛桌面打开「Antumi 远程后端」，按页面提示确认 SSH 已开启、给要用的账号开 linger（页面会给出可复制的 `sudo loginctl enable-linger <用户>`）。
2. 在 Antumi 桌面端「设置 → 远程服务器」新增主机：IP 为 NAS 地址，用户名用页面列出的普通用户，端口默认 22。
3. **必须使用 SSH 密钥免密登录**（官方远程模式不支持交互式密码）。
4. 首次连接会自动安装后端，约 58MB / 1~3 分钟。

## 已知限制

- 上游只发布 x86_64 桌面安装包，因此本应用仅支持 **x86** 平台（ARM 版飞牛暂无官方产物）。
- 远程模式走 SSH 隧道，不在 NAS 上监听对外端口；想要「浏览器直接打开 Antumi 界面」需要桌面端 UI 容器化（Electron + Xvfb + noVNC），本应用不做。
- 应用版本跟随上游 release；上游有变化时由飞牛源的定时任务自动重建。

## 许可

- Antumi 本身：Apache-2.0，版权归 flyhero 及贡献者所有。
- 本打包（应用描述、安装脚本、自检页）：由 zcc050 维护，随飞牛源分发。
- 上游：https://github.com/flyhero/antumi
