# 维护手册（接手必读）

本仓库是飞牛 fnOS 的第三方应用源（FnDepot 格式 v2）。打包契约见 `docs/PACKAGING.md`；
本文只讲**日常怎么维护**、以及这台构建机（飞牛 NAS，ds-bot 账号）的特殊限制。

## 1. 目录与角色

| 路径 | 作用 |
|---|---|
| `apps/<app>/app.json` | 商店元数据；`pkg_revision` / `pkg_revision_base` 控制同上游版本的重新打包号 |
| `apps/<app>/build.sh` | 拉上游 + 铺运行时 + `fnpack build` + 写 `dist/*.json` |
| `apps/<app>/src/` | fpk 工程（manifest / cmd / app / config / wizard），`src/app/server/` 是运行时，**不进 git** |
| `apps/<app>/dist/` | 产物（fpk + `<arch>.json`），**不进 git**，只用于发 Release |
| `scripts/lib.sh` | 上游仓库映射、版本号规则、下载（含 gh-proxy 镜像）、fnpack 锁定、publish |
| `scripts/auto_update.sh` | 无人值守流水线（检查→构建→校验→冒烟→索引→提交→发版）；**依赖 `git push`** |
| `scripts/api_publish.py` | **本机可用**的发布通道（REST API：提交 / 发 Release / 更索引） |
| `fnpack.json` | 源索引，由 `scripts/build_index.py` 生成，**不要手改** |

## 2. 版本号规则（`scripts/lib.sh` 自动执行）

- `version` = `<上游点分版本>` 或 `<上游点分版本>-<pkg_revision>`。
- `pkg_revision_base` 记录该修订号所属的上游版本；上游版本一变，`-N` 自动失效、从无后缀重新开始。
- 只改包内内容（脚本、图标、CSP 补丁…）而上游没动：把 `app.json` 的 `pkg_revision` +1。
- 飞牛只认 `version` 字符串变化才提示升级。

## 3. 一次发版的标准动作

```bash
cd <本仓库>
# 令牌通过环境/安全密钥库注入；授权仓库须包含 zcc050/FnDepot，权限为 Contents: Read and write。
# 不要将令牌写入仓库或聊天。

# 0) 看谁落后
python3 scripts/check_updates.py

# 1) 构建（幂等，上游产物缓存在 ~/.cache/fndepot/<app>/）
bash apps/<app>/build.sh              # 或 --arch arm

# 2) 结构校验 + 冒烟（真启动、真 HTTP）
python3 scripts/verify_fpk.py apps/<app>/dist/<file>.fpk
bash scripts/smoke.sh <app> 181xx apps/<app>/dist/<file>.fpk

# 3) 提交代码改动（有的话）
python3 scripts/api_publish.py commit -m "feat(<app>): ..." apps/<app>/app.json apps/<app>/src/cmd/...

# 4) 发 Release（先传资产）
python3 scripts/api_publish.py release --app <app>

# 5) 最后更索引
python3 scripts/api_publish.py index -m "chore(index): <app> <ver>"
```

顺序必须"先 Release、后索引"：索引里一旦出现某版本，下载地址就必须已经能 200。

## 4. 这台构建机的限制（重要）

1. **github.com:443 直连不通**，`git clone/push`、`gh` 都用不了。
   可用：`api.github.com`、`codeload.github.com`、`uploads.github.com`；大文件下载走 `gh-proxy.com`
   镜像（`scripts/lib.sh` 的 `download` 已内置 5 轮退避 + 自动切镜像）。
   → 所以发布用 `scripts/api_publish.py`，不要指望 `auto_update.sh` 的 git push 段。
   → 拉仓库：`curl -L https://codeload.github.com/zcc050/FnDepot/tar.gz/refs/heads/main | tar xz`
2. **细粒度令牌须选中本仓库，并授权 Contents: Read and write**，同一权限覆盖代码、Release 与附件上传；
   不存在另需开启的独立 Releases 权限。公开仓库能读、账号角色 `admin: true` 都不能证明令牌写权限。
   遇到 `403 Resource not accessible by personal access token`，先核对 Repository access，再核对 Contents。
   权限验证可创建一个未引用的 Git blob，不要向其他生产仓库写探针文件。
3. 没有 fnOS 开发者证书，`fnpack` 固定用 **1.2.3**（`static2.fnnas.com` 可下），不要升 1.3+（要证书）。
4. 打包前清掉 `apps/*/src/cmd/__pycache__`，否则会被打进 fpk。`cmd/` 在 fpk 外层，
   `app.tgz` 只装应用负载；不能因为内层 tar 找不到 `cmd/` 就判断漏包。
5. 向 `uploads.github.com` 流式上传文件必须显式设置 **Content-Length=文件字节数**，否则返回
   `400 Bad Content-Length`。已存在资产须同时核对 `state=uploaded`、`size`、GitHub `digest` 与本地 SHA256。
   同名已发布文件不一致时拒绝覆盖；只有上次失败留下的 `starter` 未完成资产可删除重传。
6. `api_publish.py index` 提交前会验证所有本次产物均已发布且 SHA256 相等；`--no-commit` 仅离线生成。
   本机 GitHub 下载直连超时只能记录为“未验证”，不能冒充下载成功；可通过可信镜像补测，
   但源索引仍保留官方 GitHub 链接。运行 `python3 -m unittest discover -s tests -v` 检查发布脚本回归。
7. 本工作副本来自 codeload，**不是 git 检出**；不对它运行 `git status/push`。
   API 提交以远端当前 tree 为基线，只提交显式列出的文件；索引发布前重新核对远端索引，避免覆盖别人新发版。

## 5. 各应用特有点（踩过的坑）

| 应用 | 坑 |
|---|---|
| t3code | 上游 SPA 写死 `frame-ancestors 'none'` + `X-Frame-Options: DENY`，飞牛 iframe 打不开（issue #1）。`cmd/patch-csp.py` 对 t3 二进制做**等长**替换，`cmd/main`、`install_callback`、`upgrade_callback` 都会调用；上游若改版找不到 `SPA_FRAME_HEADERS` 会跳过并告警，不会写坏文件。桌面入口保持 `type: iframe`。当前 `frame-ancestors *` 允许任意网页嵌入，弱于上游点击劫持防护；仅在可信 NAS 网页环境使用，勿直接暴露公网。可设 `T3CODE_NO_CSP_PATCH=1` 阻止首次打补丁；已打补丁需恢复原始二进制后该开关才有效。 |
| magpie | Web 3430 / 网关 3425；启动前同样打 CSP 补丁；`/vol1/@appdata/magpie` 属主必须是 magpie(uid781)，**禁止递归 chown**。 |
| alma | 上游一天几十个版本，追最新不现实。**版本由 FnDepot 的包控制**：`cmd/main` 起 server 时 `ALMA_AUTO_UPDATE=off` 关掉了上游每 30 分钟自更新（不关的话包 0.4.2942 会被跑成 0.4.2948，冒烟测的≠用户跑的）；升级只走 FnDepot 发版。要锁上游版本：写 `apps/alma/PIN_VERSION`（一行，如 `0.4.2948`；`lib.sh` 的 `app_version` 认它 → build / auto_update / check_updates 一起生效），或临时 `PIN_VERSION=0.4.x bash apps/alma/build.sh`。网关默认带访问口令，裸 `GET /` 返回 **401 是正常**（带 `?k=<access.key>` 是 200）。`smoke.sh` 会对 alma 跑 `tests/alma_ui_smoke.js`（headless Chromium 真点两个入口；arm/qemu 跳过）：Web 前端是 Go/WASM，桌面专属路径会 panic（设置→网络搜索→打开 Google 设置 `gw_web.go:34`、Herdr→军团→添加项目 `rc_browse.go:134`），KNOWN 表里的已知上游 bug 只报 KNOWN 不拦发布，新 panic 判 FAIL；坐标按 1440×900 中文界面标定，上游改布局要重标。 |
| ekko-studio | Release 里的资产名跟**内部版本**（`hermes-web-ui-<ver>.tar.gz`），不能用 tag 拼；node 走 `registry.npmmirror.com`。 |
| ds-bot | 必须与所装 dsh 成对（当前 pin `0.2.2-rc.5`）；dsh 用 npm 装、pnpm 需一起打包；首次启动从 `dsh-template` 播种 DSH_HOME。裸 `GET /` 返回 302（带 token 跳转）是正常。 |
| varin | docker 应用，`VARIN_VERSION` 锁版本；前端写死根路径，子路径打开白屏，只能用 `http://设备IP:3000`。 |
| docker 应用通病 | 构建机没有 docker 权限，`smoke.sh` 起不了容器：识别到 `docker-project` 且 `docker info` 失败时只做静态校验并 `exit 3`，`auto_update.sh` 记 **SKIP** 不算失败。真机安装仍需人工验证（入口能否打开、容器是否起来）。 |
| 索引与 Release 必须对齐 | `build_index.py` 只看 `apps/*/dist/*.json`：dist 里躺着没发布过的版本，就会被写进 `fnpack.json`，用户点安装直接 **404**（实测 `rakazo 0.30.0-2` 就是这样：手工 build 出的 16KB 包从未建 Release，索引却已指向它）。正确姿势只有两条：走 `auto_update.sh`（构建→发布→索引一体），或手工 `build.sh` 之后必须 `scripts/publish_release.py` 上传再重建索引。改了 dist 就核对一遍：拿索引里每个应用的最新 tag 去 `GET /repos/{owner}/{repo}/releases/tags/{tag}`，确认资产名对得上。 |
| 构建机惯例 | `npm ci` 会被环境里的 `NODE_ENV=production` 静默跳过 devDeps（加 `--include=dev`）；本机 7890 代理对 github 有效，但对 `nodejs.org` / `npmmirror` 是 SSL 断连 —— npm 与 node 下载要清空代理变量，GitHub 相关保留代理。 |
| 上游改 appname | 一次改名要同步六处，漏一处下轮构建就被 `verify_fpk.py` 判死：`app.json` 的 `appname`/`upstream`、`src/manifest` 的 `appname` 与 `desktop_applaunchname`、`src/app/ui/config` 的 `.url` key（必须 `<appname>.Something` 且等于 `desktop_applaunchname`）、`src/cmd/common` 的 `APPNAME`、`build.sh` 里的 `APP=`、README 表格与索引键。agenthub→agenthub 那次只改了 `app.json`，`src/manifest` 里还是旧名，`appname == 文件名里的应用名` 这条校验会直接失败。 |

## 6. 新增一个应用

1. `cp -a template apps/<新应用>`，改 `app.json`（appname/upstream/service_port/pkg_revision）。
2. 在 `scripts/lib.sh` 的 `app_release_repo()` 加一行上游映射（版本唯一事实源就在这）。
   上游只在 **PyPI** 发布、仓库没有 Release（如 `opc-agent`）时，改在 `app_pypi_project()`
   加一行映射：`app_version()` 会优先走 PyPI JSON 取版本。
3. 写 `build.sh`（照现有应用，记住 `parse_arch` → `app_version` → `pkg_version` → 铺 runtime → `fnpack_build` → `publish`）。
4. `wizard/install` 要有 `launcher_port` 字段；`app/ui/config` 的 key 必须是 `<appname>.Application`。
5. 跑第 3 节 0–5 步。

## 7. 每日跟进建议

`python3 scripts/check_updates.py` 退出码：0 全最新 / 10 有更新 / 2 检查失败。
在有 git 凭证、能直连 github 的机器上可以直接跑 `bash scripts/auto_update.sh`（含 dry-run 模式）；
在这台 NAS 上用 `api_publish.py` 手动走一遍，或把 `auto_update.sh` 的提交/发版两段换成本脚本。
