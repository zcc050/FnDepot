# AgentHub（fnOS 原生包）

自托管多 Harness 工作台，支持会话任务、第三方 API、委派图和 Git 工作树审阅。上游 [zcc050/agenthub](https://github.com/zcc050/agenthub)，MIT。本包基于 `v0.13.0` 构建，支持 x86，内置官方 Node 24.22.3 与 npm。

## 使用

- 默认 Web 端口 `4700`，安装与设置向导可修改。首次启动的访问令牌在 `$TRIM_PKGVAR/data/auth.key`，桌面入口可换取 HttpOnly Cookie。
- 会话、CLI 和工作区保存在 `$TRIM_PKGVAR/data`，升级和卸载脚本保留该目录。
- 工作树与变更审阅需要应用用户 PATH 中可运行的系统 Git，并需要仓库位于允许的工作区根。缺少 Git 时服务继续启动，工作树操作返回 `GIT_UNAVAILABLE`。

## 构建与验证

```bash
bash apps/agenthub/build.sh --arch x86
FPK="apps/agenthub/dist/$(python3 -I -c "import json;print(json.load(open('apps/agenthub/dist/x86.json'))['file'])" 2>/dev/null || echo agenthub-0.13.0-1-x86.fpk)"
python3 -I scripts/verify_fpk.py "$FPK"
bash scripts/smoke.sh agenthub 18197 "$FPK"
bash apps/agenthub/test.sh "$FPK"
```

构建产物与校验信息保存在 `dist/`。打包使用官方 Node 归档及其 SHA-256 清单，运行时许可随包保留。飞牛实机安装已验证（0.8.1-2 在 4700 端口通过健康检查）；FN Connect 与 Lucky 反代待验证。
