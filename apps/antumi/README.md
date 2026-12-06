# Antumi（网页版）

把 [flyhero/antumi](https://github.com/flyhero/antumi) 的桌面界面跑在飞牛 NAS 上，浏览器打开就能用。
Antumi 本体是 Electron 桌面程序，没有官方 Web 前端，所以这个包的做法是：

```
浏览器 ──▶ gate.py :6778 ──▶ websockify :6779 ──▶ x11vnc :5901 ──▶ Xvfb :99 ──▶ Electron 桌面
            登录/静态页/WebSocket 鉴权      RFB 转发        屏幕采集        虚拟屏幕      真实应用
```

跑在容器里（`is_docker: true`）。**容器生命周期归飞牛应用中心**（`config/resource` 声明了
`docker-project`），本包的 `src/cmd/main` 只做 `status` 幂等健康查询，不做 `compose up/down`。

## 安装前置条件（重要）

**首次安装 / 首次启动需要外网。** 镜像是在本机用 `src/app/docker/Dockerfile` 现场构建的，
不是从镜像仓库拉现成的：

| 项 | 量级 |
| --- | --- |
| 拉基础镜像 `debian:bookworm-slim` | ~30MB（digest 固定，需能访问 registry-1.docker.io） |
| apt 安装运行依赖（xvfb/x11vnc/noVNC/Electron 的 GTK 依赖等） | ~262 个包，约 195MB 下载 / 664MB 落盘 |
| 首次构建耗时 | 快源 2-5 分钟；国内默认源（deb.debian.org）实测只有 18KB/s，会到 10-20 分钟甚至超时 |

两条出路，任选其一：

1. **让构建能出网**，并把 apt 源换成国内源（安装回调会把 `ANTUMI_APT_MIRROR` 传成
   `docker build --build-arg APT_MIRROR=...`）：

   ```bash
   # 腾讯云内网（同厂商机器最快，实测 32MB/s）
   ANTUMI_APT_MIRROR=mirrors.tencentyun.com
   # 或 mirrors.aliyun.com / mirrors.tuna.tsinghua.edu.cn / mirrors.ustc.edu.cn
   ```

2. **离线**：在能出网的机器上构建并导出，再把 tar 拷到 NAS 导入：

   ```bash
   bash src/app/docker/build-image.sh export antumi-web-0.22.4-6.tar
   # 拷到 NAS 后
   docker load -i antumi-web-0.22.4-6.tar
   ```

   镜像已在本地（tag `antumi-web:0.22.4-6`）时，安装与启动都不再需要外网。

安装回调会做一次连通性预检（apt 源、registry），不通就把原因写进安装日志并提示上面两条出路 ——
目的是让用户在**安装阶段**就看到"需要外网"，而不是装完点开一直转圈。

## 安装

安装向导里只设一样东西：

| 项 | 说明 |
| --- | --- |
| **访问口令** | **至少 8 位，必填**。没有默认口令，也没有"留空自动生成"。 |

**网页端口固定 6778，不可修改。** 端口写在 `manifest` 的 `service_port`、`app/ui/config` 的
`port` 与 compose 的 `ports` 三处，必须一致；应用中心按 docker-project 管理容器，
留一个能改一半的入口只会得到"检查通过但打不开"。

装完点应用中心的 Antumi 图标，会先看到登录页，输入口令后进入桌面。

## 数据与端口

| 路径 | 内容 |
| --- | --- |
| `/vol1/@appdata/antumi/app` | Electron 载荷（安装时从随包 AppImage 解出，只读挂进容器） |
| `/vol1/@appdata/antumi/app.old` | 上一次升级前的旧载荷。确认容器跑在新镜像上才删；升级失败回滚到这里，镜像落后时保留不删 |
| `/vol1/@appdata/antumi/data` | 桌面配置、缓存、日志、口令文件（属主 1000:1000，非递归 chown） |
| `/vol1/@appdata/antumi/data/secrets/web_password` | 访问口令，0600，属主 1000:1000 |
| `/vol1/@appdata/antumi/logs/lifecycle.log` | 生命周期日志（install/config/upgrade/uninstall） |

容器内监听面：

| 端口 | 绑定 | 用途 |
| --- | --- | --- |
| 6778 | `0.0.0.0` | gate：唯一对外端口 |
| 6779 | `127.0.0.1` | websockify，被 gate 反向代理 |
| 5901 | `127.0.0.1` | x11vnc，只回环 |
| 9222 | `127.0.0.1` | Electron CDP（默认开，只回环）。**向导里没有开关**；要关就改 compose 的 `ANTUMI_CDP=0` 后重启容器 |

## 改口令

在应用中心打开 Antumi 的「设置」，改访问口令并保存。容器能重启时会立即重启生效；
拿不到 docker 权限时口令文件已经更新，gate 在用户**下一次登录**时重读该文件，同样生效。

## 卸载

默认**保留数据**（配置、日志、口令文件）。要彻底删除，在卸载向导里选「删除所有数据」。

## 升级

在应用中心升级到新版本后，如果新版本改了容器内的东西（`gate.py`、`entrypoint.sh`、
`healthcheck.sh` 是打进镜像的），**必须让平台重建容器才会生效** —— 升级完成后到应用中心
点一次「**启动应用**」（升级回调会把容器停掉，所以这时按钮是「启动」而不是「重启」）。

为什么不能自动做：`docker restart` 复用容器已存的镜像，不会换镜像；而旧镜像里的健康检查
是旧代码自己判自己，照样会 healthy。所以本包的做法是：

1. 升级回调只做三件事：换载荷（旧载荷留在 `app.old`）、构建新版本镜像、比对容器实际镜像 ID；
2. 容器还在旧镜像上时**如实报告「待平台重建」**，日志里写明怎么操作，**不删** `app.old`；
3. 升级回调开头会 `stop_app`，所以升级结束、你还没点「启动应用」之前，**容器是停止状态**，
   `cmd/main status` 此时返回 **3**（容器未运行）—— 这是正常的，不是失败。

`status` 返回 **5** 是另一种情况：**容器在跑、healthy，但镜像 ID 不是当前版本的**。
它只会在「平台把旧容器 start 起来了、却没有按新 compose 重建」时出现，
用来发现「平台只 start 没 recreate」这种半吊子状态。

| status 返回码 | 含义 | 该做什么 |
| --- | --- | --- |
| 0 | 容器在跑、healthy，且用的是当前版本镜像 | 无 |
| 3 | 容器未运行，或 docker 不可用 | 升级后看到这个是**正常**的：到应用中心点「启动应用」 |
| 5 | 容器在跑、healthy，但仍是旧镜像 | 到应用中心「重启应用」，让它按新 compose 重建 |
| 4 | 容器在跑但没通过健康检查 | 看 `data/logs/` 下的 gate/websockify/x11vnc/electron 日志 |

升级后你会看到的更可能是 **3**（容器已被停掉、等平台启动时重建），而不是 5。

## 已知风险（不藏）

1. **Electron 以非 root 运行，因此必须带 `--no-sandbox`。** 这是 Electron 在非 root 环境下的硬性要求
   （内核 user namespace 沙箱在容器里通常不可用）。代价是渲染进程失去 Chromium 的沙箱隔离。
   缓解措施：容器本身非特权、根文件系统只读、不挂 docker.sock、不共享宿主网络、只暴露一个端口。
   如果 NAS 环境允许 privileged 容器，可以用 privileged + 去掉 `--no-sandbox` 换取渲染进程沙箱，
   但本包选择不 privileged（见 SECURITY.md H5），因此保留 `--no-sandbox` 并在此明示。
2. **口令是单因子。** 登录后拿到的是会话 Cookie（HttpOnly + SameSite=Lax，12 小时有效）。
   没有做 TOTP/MFA。建议只在可信网络暴露 6778，或放在反向代理后面再加一层认证。
3. **RFB 通道本身不设密码。** x11vnc 用 `-nopw`，因为 5901 只绑 127.0.0.1，容器外不可达；
   对外唯一的入口是 gate，认证在 gate 完成。这样避免"口令既在 gate 又在 VNC 里"的两套凭据。
4. **Xvfb 没有独立 GPU。** 用 `--disable-gpu` 走软件渲染，滚动/动画会比本地桌面慢。
5. **镜像是本地构建的**（compose 里 `build: .`，tag `antumi-web:0.22.4-6`）。仓库里没有预构建镜像，
   也不从任何远程镜像仓库拉现成 tag —— 所以「拉不到镜像」不会成为失败原因，但「构建没出网」会。
   首次构建依赖外网或离线 tar，见上面「安装前置条件」。

## 排障

```bash
# 容器状态与健康
docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' antumi

# 容器主日志（entrypoint 的 stdout/stderr：各层启动顺序、退出原因）
docker logs --tail 100 antumi

# 各层自己的日志文件（容器内 /data/logs 挂到宿主 /vol1/@appdata/antumi/data/logs）
tail -50 /vol1/@appdata/antumi/data/logs/gate.log
tail -50 /vol1/@appdata/antumi/data/logs/websockify.log
tail -50 /vol1/@appdata/antumi/data/logs/x11vnc.log
tail -50 /vol1/@appdata/antumi/data/logs/electron.log
tail -50 /vol1/@appdata/antumi/data/logs/xvfb.log
tail -50 /vol1/@appdata/antumi/logs/lifecycle.log    # fnOS 侧 install/config/upgrade 记录

# 口令归属（容器以 uid 1000 运行，这里必须是 1000 1000）
ls -ln /vol1/@appdata/antumi/data/secrets/web_password

# 手工验一次整条链路（含 RFB 握手断言）
docker exec antumi /usr/local/bin/antumi-healthcheck
```

`antumi-healthcheck` 依次验：gate `/healthz`、未认证访问被重定向、口令登录拿到会话、
`/vnc.html` 含 noVNC 标记、WebSocket 升级拿到 101 **并且**收到 `RFB 003.` 握手、
x11vnc 端口可连、Electron 进程还在。只看到 101 不算通过。

## 构建

见 `apps/antumi/build.sh`。需要 docker 权限才能真的构建镜像；没有 docker 权限的账号仍可完成打包
（Dockerfile/compose 会进 FPK，镜像由有权限的一端构建）。

- 只用 `--no-image` 打包、不构建镜像：`bash apps/antumi/build.sh --no-image`
- 单独校验构建上下文：`bash src/app/docker/build-image.sh verify`
- 换 apt 源构建：`ANTUMI_APT_MIRROR=mirrors.tencentyun.com bash src/app/docker/build-image.sh build`

`build.sh` 会强制校验 compose 里的镜像 tag 与包版本一致 —— 否则改了 `gate.py` 但 tag 不变，
安全修复不会生效。

## 0.22.4-6 安装修订
基础镜像改用 public.ecr.aws/docker/library/debian，保留原 amd64 digest；已通过 ECR 返回的 manifest 核实哈希。避开 Docker Hub 镜像站 HTML 401，安装仍依赖 ECR 与 apt 网络。继承 -5 的权限/健康检查/升级载荷回滚修复。当前为候选包，未完成 fnOS 真机安装与桌面交互验收，保留自动发布挂起。
