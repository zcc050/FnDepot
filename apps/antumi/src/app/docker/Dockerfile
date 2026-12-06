# Antumi 网页版运行时镜像
#
# 设计取舍
# --------
# * 镜像只装「运行时依赖」，**不打进 Electron 载荷**。Antumi 本体 228MB，
#   由 fnOS 安装回调从随包的 AppImage 解到 ${TRIM_PKGVAR}/app，再以只读方式挂进容器。
#   这样镜像保持小体积、升级应用不用重建镜像，也不需要把 837MB 的 webtop 之类的东西搬来搬去。
# * 用 apt 装 Xvfb / x11vnc / noVNC / websockify，取代旧实现里
#   `apt-get download ... || true` + 手拷 .so 的做法（旧做法漏了 libvncclient.so.1，
#   x11vnc 一启动就报 cannot open shared object file）。
# * 基础镜像固定 digest，避免 :latest 漂移。
# * 非 root（uid 1000）。Electron 在非 root 下必须 --no-sandbox，
#   这一点的风险在 README 与 compose 注释里写明，不藏。
# * 只暴露一个端口 6778（gate）。x11vnc / websockify / CDP 全部只绑回环。

FROM public.ecr.aws/docker/library/debian:bookworm-slim@sha256:311f7a192fd9a92b165a86b32fa3aae9005b11849bfb1db2d4fd784559ee464f

LABEL org.opencontainers.image.title="antumi-web" \
      org.opencontainers.image.description="Antumi desktop (Electron) over noVNC, gated by an authenticated entry" \
      org.opencontainers.image.source="https://github.com/flyhero/antumi" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=Asia/Shanghai \
    ANTUMI_APP_DIR=/opt/antumi \
    ANTUMI_DATA_DIR=/data \
    NOVNC_WEB=/usr/share/novnc

# apt 源可覆盖（P0-3）。默认 deb.debian.org 在国内常只有几十 KB/s；
# 首次安装要装 262 个包（约 195MB 下载 / 664MB 落盘），慢源下跑几十分钟甚至超时，
# 表现就是「装完点开一直转圈」。构建时用 --build-arg APT_MIRROR=… 覆盖。
# 国内建议值：mirrors.tencentyun.com（腾讯云内网源，实测 32MB/s）、
#             mirrors.aliyun.com、mirrors.tuna.tsinghua.edu.cn、mirrors.ustc.edu.cn
ARG APT_MIRROR=mirrors.aliyun.com

RUN set -eux; \
    for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do \
        [ -f "$f" ] || continue; \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g" "$f"; \
    done; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates curl procps \
        xvfb x11vnc x11-utils xdotool \
        novnc python3-websockify \
        fonts-noto-cjk fonts-dejavu-core \
        libgtk-3-0 libnss3 libnspr4 libasound2 libgbm1 libdrm2 \
        libxss1 libxtst6 libx11-xcb1 libxkbcommon0 libxcomposite1 \
        libxdamage1 libxfixes3 libxrandr2 libcups2 libatk1.0-0 \
        libatk-bridge2.0-0 libatspi2.0-0 libpango-1.0-0 libcairo2 \
        libexpat1 libdbus-1-3 dbus-x11; \
    apt-get clean; \
    rm -rf /var/lib/apt/lists/*

# 非 root 运行用户。uid/gid 固定 1000，compose 里同步声明，宿主侧目录由安装回调 chown。
RUN set -eux; \
    groupadd -g 1000 antumi; \
    useradd -u 1000 -g 1000 -m -d /opt/antumi-home -s /usr/sbin/nologin antumi; \
    mkdir -p /data/home /data/config /data/cache /data/logs /data/tmp /data/secrets; \
    chown -R 1000:1000 /data /opt/antumi-home

COPY --chown=root:root gate.py /usr/local/bin/antumi-gate.py
COPY --chown=root:root entrypoint.sh /usr/local/bin/antumi-entrypoint
COPY --chown=root:root healthcheck.sh /usr/local/bin/antumi-healthcheck
RUN chmod 0755 /usr/local/bin/antumi-gate.py \
              /usr/local/bin/antumi-entrypoint \
              /usr/local/bin/antumi-healthcheck

# x11vnc 的 -nopw 只在回环上生效，口令由 gate 负责；这里不做 RFB 层二次认证，
# 因为 5901 只绑 127.0.0.1，容器外不可达。
EXPOSE 6778

HEALTHCHECK --interval=30s --timeout=15s --start-period=90s --retries=3 \
    CMD ["/usr/local/bin/antumi-healthcheck"]

USER 1000:1000
WORKDIR /opt/antumi-home

ENTRYPOINT ["/usr/local/bin/antumi-entrypoint"]
