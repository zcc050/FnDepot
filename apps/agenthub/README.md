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

## 0.5.2 更新

- 一屏四入口移动底栏（会话/任务/Agent 安装/插件市场）+ 桌面侧栏，主题化组件与空/错误态。
- Agent 一键安装：固定白名单（Codex / Claude Code / Gemini CLI / Continue CLI），私有 npm prefix、SSE 进度、`--version` 校验、单飞与卸载。
- 插件市场：24 条目录（harness / provider / tool / ui），来源/许可证/权限/风险可见，两阶段确认；OpenCode 因上游归属待复核保持 review-required。
- 协作：任务 DAG、循环检测、优先级队列、父子状态聚合、`/api/tasks` 关系视图。
- 安全：拒绝客户端覆盖包名/params/prefix/registry，legacy URL 安装默认 403，出站 URL 防内网与元数据，审批命令脱敏。
- 测试：119 个单元/契约断言 + 20 项 HTTP 端到端全通过。
