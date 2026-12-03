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
export GITHUB_TOKEN=<细粒度令牌，需 Contents:RW + Releases:RW>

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
2. **令牌必须是细粒度且勾了 Contents:RW + Releases:RW**。只有 Contents 时：
   `POST /releases` 与 `POST /git/refs` 都是 `403 Resource not accessible by personal access token`。
3. 没有 fnOS 开发者证书，`fnpack` 固定用 **1.2.3**（`static2.fnnas.com` 可下），不要升 1.3+（要证书）。
4. 打包前清掉 `apps/*/src/cmd/__pycache__`，否则会被打进 fpk。

## 5. 各应用特有点（踩过的坑）

| 应用 | 坑 |
|---|---|
| t3code | 上游 SPA 写死 `frame-ancestors 'none'` + `X-Frame-Options: DENY`，飞牛 iframe 打不开（issue #1）。`cmd/patch-csp.py` 对 t3 二进制做**等长**替换，`cmd/main`、`install_callback`、`upgrade_callback` 都会调用；上游若改版找不到 `SPA_FRAME_HEADERS` 会跳过并告警，不会写坏文件。桌面入口保持 `type: iframe`。 |
| magpie | Web 3430 / 网关 3425；启动前同样打 CSP 补丁；`/vol1/@appdata/magpie` 属主必须是 magpie(uid781)，**禁止递归 chown**。 |
| alma | 上游一天几十个版本，追最新不现实；可用 `PIN_VERSION=0.4.x` 锁版本。网关默认带访问口令，裸 `GET /` 返回 **401 是正常**（带 `?k=<access.key>` 是 200）。 |
| ekko-studio | Release 里的资产名跟**内部版本**（`hermes-web-ui-<ver>.tar.gz`），不能用 tag 拼；node 走 `registry.npmmirror.com`。 |
| ds-bot | 必须与所装 dsh 成对（当前 pin `0.2.2-rc.5`）；dsh 用 npm 装、pnpm 需一起打包；首次启动从 `dsh-template` 播种 DSH_HOME。裸 `GET /` 返回 302（带 token 跳转）是正常。 |
| varin | docker 应用，`VARIN_VERSION` 锁版本；前端写死根路径，子路径打开白屏，只能用 `http://设备IP:3000`。 |

## 6. 新增一个应用

1. `cp -a template apps/<新应用>`，改 `app.json`（appname/upstream/service_port/pkg_revision）。
2. 在 `scripts/lib.sh` 的 `app_release_repo()` 加一行上游映射（版本唯一事实源就在这）。
3. 写 `build.sh`（照现有应用，记住 `parse_arch` → `app_version` → `pkg_version` → 铺 runtime → `fnpack_build` → `publish`）。
4. `wizard/install` 要有 `launcher_port` 字段；`app/ui/config` 的 key 必须是 `<appname>.Application`。
5. 跑第 3 节 0–5 步。

## 7. 每日跟进建议

`python3 scripts/check_updates.py` 退出码：0 全最新 / 10 有更新 / 2 检查失败。
在有 git 凭证、能直连 github 的机器上可以直接跑 `bash scripts/auto_update.sh`（含 dry-run 模式）；
在这台 NAS 上用 `api_publish.py` 手动走一遍，或把 `auto_update.sh` 的提交/发版两段换成本脚本。
