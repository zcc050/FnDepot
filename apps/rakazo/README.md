# Rakazo（飞牛应用包）

[Rakazo](https://github.com/elie222/rakazo) 是开源的 Grok Bot 替代品：自己选模型、自己选沙箱，Bot 常驻跑在你自己的机器上。本包把上游官方的自托管形态（api + worker + web + Postgres + 沙箱 supervisor）打包成飞牛应用中心可直接安装的 `.fpk`。

## 装完是什么样

- 应用中心里出现 **Rakazo**，点开就是它的 Web 界面（默认端口 `23077`）。
- 第一次打开时注册的账号是普通用户，**不是服务器管理员**。
- 模型不在安装向导里配：注册后在 **设置 → 模型** 里填 OpenRouter Key，或接入自建模型服务（Claude Pro / ChatGPT 订阅可在同一页用自己的账号登录接入）。

## 需要什么

- x86 机器，建议 4 核 8G 以上。Rakazo 本体约 1G，每个跑起来的 Bot 沙箱默认最多 2G（`RAKAZO_COMPUTER_MEMORY`）。
- 飞牛的 Docker 需要能拉到这些镜像：`ghcr.io/elie222/rakazo/app`、`ghcr.io/elie222/rakazo/computer`、`postgres:16`、`busybox:1`。
  拉不动时先给 Docker 配好加速/代理再装——**首次启动的耗时基本都花在拉镜像上**。
- 安装包自身不含镜像，也不含任何预生成密钥。

## 数据放在哪

宿主目录 `/var/apps/rakazo/var/`（即应用数据目录 `@appdata/rakazo`）下，按 compose 里的卷名分目录：

| 目录 | 内容 |
| --- | --- |
| `pgdata` | Postgres 数据 |
| `appdata` | Bot 文件、附件、运行数据 |
| `webassets` | Web 端静态资源缓存 |
| `secrets*` | 首次启动生成的密钥（含 `ENCRYPTION_KEY`） |
| `ingress` / `tailscale*` | 反向入口与 tailscale 状态（默认不启用） |

`secrets` 里的 `ENCRYPTION_KEY` 丢了，加密内容就解不出来——**备份要和数据库一起做**。

## 几个实现说明

- 用的是上游 `infra/compose/docker-compose.standalone.yml`（官方给「面板贴 compose URL」用的那份），打包时只做三处改写：命名卷换成宿主目录、镜像 tag 钉到打包时的稳定版而不是 `latest`、Web 端口默认绑 `0.0.0.0:<安装时选的端口>`。其余与上游一致，改写在 `patch_compose.py` 里，可逐行核对。
- `RAKAZO_PUBLIC_URL` / `RAKAZO_ALLOWED_HOSTS` 由安装脚本按本机 IP 与所选端口写进 `app/.env`，否则 Rakazo 会拒绝非回环地址的访问。
- 端口在「设置」里改会重写 `.env` 并重建容器；已登录会话可能需要重新登录。
- tailscale 相关服务在上游 compose 里是 `profiles` 保护的可选服务，默认不启动。

## 卸载

默认保留数据。想连数据库和密钥一起删，在卸载向导里选「删除所有数据」。

## 许可

上游 Apache-2.0。本包只做打包与飞牛适配，不含上游代码修改。
