# AgentHub（飞牛 fnOS 打包）

自托管多 Harness 智能体工作台：npm 安装的 CLI 后台多开、第三方 OpenAI 兼容 API、可视化委派图、插件索引、手机 PWA。
上游 MIT：https://github.com/zcc050/agenthub

## 安装后

- 桌面图标进入，入口自动带访问令牌；默认端口 `4700`。
- 数据在 `/vol1/@appdata/agenthub`（SQLite 会话、令牌）。
- 自带 Node 24 与 npm，registry 指向 npmmirror；装 harness：`npm i -g @openai/codex` 等。

## 功能

- 会话：多 harness、多 Provider、并行队列、SSE
- 终端：PTY（script 分配 TTY）
- 文件：会话工作目录内浏览/编辑
- 审批：命令批准后执行
- 定时：按分钟周期发指令
- 统计：按 harness / 最近 14 天
- 插件：URL 安装 + registry 索引 + UI 面板

## 许可

MIT。
