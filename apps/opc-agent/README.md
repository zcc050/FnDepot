# OPC Agent

把本机装好的多个 AI Agent CLI 收进一个 IM 界面：通讯录里每个 Agent 是一个联系人，可单聊，也可拉群按人分派任务。

- 上游项目：[catex-lab/opc-agent](https://github.com/catex-lab/opc-agent)（MIT）
- 本包由 [FnDepot](https://github.com/zcc050/FnDepot) 打包，非上游官方发行
- 上游是 **Electron 桌面应用**，本包把它当 **Web 应用**跑在 NAS 上（不装 Electron、不用 noVNC）

## 这个包做了什么

上游的目录里同时有 `electron/`（桌面壳）和 `server/index.ts`（Express，前端由同一进程托管）。
本包只用后者，所以做了三件事：

| 步骤 | 做法 |
| --- | --- |
| 前端 | `vite build` → `dist/`，由 server 直接托管 |
| 后端 | `esbuild server/index.ts` 打成单文件 `server.cjs`（`packages: external`，依赖走 node_modules），用 `start.cjs` 显式调用 `startServer()` |
| 运行时 | 包内自带 **Node 22.20**（上游用 `node:sqlite`，要求 ≥22）+ 生产依赖，装完不需要联网 |

服务进程只绑 `127.0.0.1:<端口+1>`（上游强制回环，并校验 Host/Origin 必须是回环名），
前面由 `proxy.mjs` 在 `0.0.0.0:<端口>` 做反代：
它把 `Host`/`Origin` 改写成回环，并把响应头里 CSP 的 `frame-ancestors 'none'` 改成 `*` ——
**不改这一步，飞牛桌面里的 iframe 会被浏览器直接拒绝渲染**。

## 装完怎么用

1. 在应用中心打开 OPC Agent（默认端口 23081）。
2. 首次打开是**空通讯录**：这个应用本身不含模型，只负责把你 NAS 上已经装好的 Agent CLI
   （Claude Code、Codex、Gemini、OpenCode、Cursor 等十余种）接进界面。
3. 在「设置 → Agent」里按提示接入；接入方式有官方 SDK 直连、ACP、CLI 白名单探测三类。

> NAS 上通常一个 Agent CLI 都没有。想真的用起来，需要先在其中装一个（例如
> `npm i -g @openai/codex` 或 `@anthropic-ai/claude-code` 并完成登录），
> 本包只提供界面与编排，不带也不代为登录任何 CLI。

## 数据位置

| 内容 | 路径 |
| --- | --- |
| 数据库（会话、消息、知识库、项目） | `/vol1/@appdata/opc-agent/data/chat.db` |
| 头像等图片 | `/vol1/@appdata/opc-agent/data/images/` |
| 日志 | `/vol1/@appdata/opc-agent/logs/opc-agent.log` |

卸载时选「保留数据」可留下会话与知识库，重装直接复用。

## 已知取舍

- **放宽了 `frame-ancestors`**：上游是 `'none'`（只允许自己在顶层窗口打开），本包改成 `*` 以便在飞牛桌面里以 iframe 呈现。
  代价是任意网页都能嵌入它 —— 与 [t3code] 当初的处理相同。仅在可信的 NAS 网页环境使用，不要把它直接暴露到公网。
- 端口只对 `0.0.0.0` 暴露反代，内部服务始终在回环上；直连 `<端口+1>` 会被 Host 校验挡回 403。
- 终端面板走非 PTY 路径（`OPC_TERMINAL_NO_PTY=1`），避免 `node-pty` 原生模块在 NAS 上加载失败拖垮启动。
- 只发 x86（上游 Release 只有 x64）。
- 包体积约 **436MB**：主要是 Claude Code / Codex 的 CLI 二进制与 Node 运行时；已删掉用不到的 musl 版（省约 390MB）。

[t3code]: https://github.com/pingdotgg/t3code
