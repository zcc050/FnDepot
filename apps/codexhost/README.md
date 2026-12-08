# CodexHost（飞牛 fnOS 打包）

把 [BytePioneer-AI/codex-host](https://github.com/BytePioneer-AI/codex-host) 的官方 Linux 自包含归档
打成飞牛应用中心可安装的 `.fpk`。运行形态是 **`codexhost web`（浏览器 Web 控制台）**，**自带 Node 运行时**，
不依赖系统 Node，也不需要官方 ChatGPT 桌面程序。

## 使用

- 安装后在应用中心打开 **CodexHost** 图标即可（默认端口 `4630`，安装向导里可改）。
  Web 监听 `0.0.0.0`（与其他 Web 应用一致），反代（Lucky / FN Connect）可访问。
  codexhost 区分「本机令牌」与「web pair 远程令牌」：relay 转发前会去掉 `X-Forwarded-* / Origin / Referer`，
  让反代请求按本机访问处理，因此本机令牌在 Lucky 等反代下也有效；代价是登记端口 4630 在可信网络内等同于免登录入口，不要直接暴露公网。
- 已登记端口由包内 `relay.mjs` 监听（`0.0.0.0:4630`），转发到 codexhost 本体（`127.0.0.1:4631`）；
  上游返回 401 时 relay 会清掉过期 cookie 并 302 到 `?token=<当前令牌>`（相对路径），
  所以桌面入口、FN Connect、Lucky 反代都能直接打开，不会停在 401/白屏。
- 数据目录：`/vol1/@apphome/codexhost`（`.codexhost/` 下的会话、账号、日志等）。
  卸载时可选是否一并删除。

## 能力与前提

- 自带 Web 控制台可直接打开；但要真正驱动编码 Agent，需要设备上装好对应的 CLI
  （官方 Codex 需要 `codex >= 0.161.0`；也可接 Claude Code、Antigravity、Grok、Pi 等），
  或配置模型中转。没装 CLI 时 Web 仍可启动，只是对应 Agent 入口不可用。
- 侧栏内置浏览器/截图等依赖 Playwright 的能力需要额外浏览器运行时，未打包浏览器时该类功能不可用。
- 多机 Mesh / 远程 SSH 需要目标端配合，不作为本包默认能力。

## Harness 安装（npm 镜像）

- 包内自带 **npm 12.2.3**（归档只带 node），并把 registry 指到 `https://registry.npmmirror.com`；
  npm 缓存/全局前缀在 `/vol1/@appdata/codexhost/npm-{cache,global}`，`codex` 装好后自动进 PATH。
- 首次安装官方 Codex CLI 需从镜像拉约 150MB 平台包，耗时数分钟；装完在 CodexHost 里重新点安装/诊断。

## 打包说明

- 上游资产：`codexhost-<ver>-linux-x64.tar.gz`（GitHub Release，自带 `runtime/node`）。
- `build.sh` 拉取该资产 → 解压到 `src/app/server/codexhost/` → `fnpack build` → 写 `dist/`。
- 生命周期脚本：`cmd/main` 用 `codexhost web --host 127.0.0.1 --port $launcher_port` 启动，
  `codexhost stop` 停止；启动后从 `$HOME/.codexhost/web/auth.json` 读取访问令牌回写桌面入口。

## 许可

上游为 **LGPL-3.0-only**。本仓库仅做 fnOS 原生打包，不修改上游业务代码；
分发包含上游 `LICENSE`、`THIRD_PARTY_NOTICES.txt` 与 `licenses/`，版权归上游作者所有。
