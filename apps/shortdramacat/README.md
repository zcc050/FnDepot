# 短剧猫（ShortDramaCat，飞牛打包）

把 [短剧盒 hongguo-shortdramabox](https://github.com/kiroswu/hongguo-shortdramabox) 的**无头蜂巢服务端「短剧猫」**
跑在飞牛 NAS 上：后台常驻，局域网里的手机、平板、电视、电脑用浏览器打开就能看剧，不用装客户端、不用登录。

上游产物来自该仓库的 GitHub Release（`ShortDramaCat-v<版本>-x86_64-linux`，单文件静态二进制，
自带 Web 前端与运行时，不依赖 glibc / Node / Docker）。本包只做生命周期脚本与飞牛适配，**二进制原样打包、未做修改**。

## 装完是什么样

- 应用中心出现 **短剧猫**，点开就是它的网页（默认端口 **23093**）。
- 同一局域网内，任意设备浏览器打开 `http://<NAS IP>:23093/` 都能用，无需 App。
- 应用设置里可改 **Web 端口**，改完自动重启，用新端口访问。

## 端口与目录

| 项 | 值 |
| --- | --- |
| 对外端口（Web） | 应用设置里的 `launcher_port`，默认 **23093**，监听 `0.0.0.0` |
| 数据目录 | `/vol1/@appdata/shortdramacat`（卸载时可选保留） |
| 配置 / 数据库 | `…/shortdramacat/home/.config/.shortDramaBox/`（`config.json`、`app.db`） |
| 设备身份 / 在线池 | `…/shortdramacat/home/.local/share/shortDramaBox/` |
| 日志 | `/vol1/@appdata/shortdramacat/logs/shortdramacat.log` |

上游把配置写在 `$HOME/.config/.shortDramaBox`、数据写在 `$HOME/.local/share/shortDramaBox`，
本包把 `HOME` 与 `XDG_*` 都指到数据目录下的 `home/`，所以**观看记录、收藏、点赞、追更、预约与设置都在数据目录里**。
升级不丢；卸载默认保留，向导里选「删除所有数据」才清空。

### 备份

备份 `/vol1/@appdata/shortdramacat/home/.config/.shortDramaBox/`（`config.json` + `app.db`）即可保住观看记录与设置。

## 安全提醒（重要）

- **默认没有登录口令**：这是上游蜂巢服务的设计（局域网内设备直接看）。只在可信内网使用，
  **不要把这个端口做公网端口映射或公网反代**——能打开页面的人就能用这份数据与它的网络请求。
- 想要一道门：编辑数据目录里的 `home/.config/.shortDramaBox/config.json`，把 `hive.pin` 设成自己的 PIN，
  在应用里重启（改端口或停启应用）后生效。设置 PIN 后 `/api/call` 会返回 401「需要访问 PIN」——这是正常现象。
- 服务直接监听 `0.0.0.0`，网页没有 `X-Frame-Options`/CSP，飞牛桌面的 iframe 入口可以直接嵌入。

## 能做什么 / 不做什么

- 网页端就是短剧盒同一套前端（经蜂巢桥调用服务端）：找剧、推荐、榜单、搜索、播放、收藏、历史、追更、预约、下载等。
- 无头服务端**没有**桌面端专属能力（托盘/小窗、本地字幕库、本地 AI 景深弹幕推理等）。
- 内容来自网络公开接口，**本包不包含任何视频内容**。

## 实现说明

- `cmd/main` 用 `-f` 前台方式拉起短剧猫并由脚本托管后台化；`status` 以端口监听为准，`stop` 发 SIGTERM（超时再 SIGKILL）。
- 上游更新走 `scripts/lib.sh` 的 `app_release_repo()` → `kiroswu/hongguo-shortdramabox`；
  同仓库还有 `asr-engine` 这类非版本 tag，`app_tag_filter()` 只认 `vX.Y.Z`。
- 只打 **x86** 包（构建机是 x86_64）。上游同时提供 `aarch64-linux`，接入 `--arch arm` 前需在 ARM 真机上验证。

## 许可与声明

上游仓库**没有 LICENSE 文件**；README 写明是「个人开源学习项目，仅供学习与技术交流使用，严禁用于任何商业用途」，
完整源码尚未开源（只部分开源了皮肤前端与原生桥协议）。本包仅将上游 Release 二进制原样打包并加生命周期脚本，
不含任何上游代码修改；再分发请自行遵守上游声明。
