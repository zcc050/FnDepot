#!/usr/bin/env python3
"""给 T3 Code 的 t3 可执行文件打「能在飞牛 iframe 里显示」的等长补丁。

背景（issue #1）
----------------
上游 pingdotgg/t3code 在 SPA 静态响应上写死了防点击劫持头：

    SPA_FRAME_HEADERS = {
        "Content-Security-Policy": "frame-ancestors 'none'",
        "X-Frame-Options": "DENY"
    };

飞牛桌面是用 iframe 打开应用的（祖先链是 fnOS 页面，跨源），浏览器会整帧拒绝，
表现就是桌面内置窗口打不开、只能新开标签页。

做法
----
只对 `SPA_FRAME_HEADERS` 那一段做**等长**字节替换，不改文件长度、不移动段偏移：

    frame-ancestors 'none'  (22B) -> frame-ancestors *       (22B，放宽到任意祖先)
    "X-Frame-Options"       (17B) -> "X-Frame-Optionz"      (17B，改掉头名让浏览器忽略)

只改 SPA 的那一处：t3 里另有 3 处 frame-ancestors（错误页、OAuth 回调页等），
那些页面不参与桌面入口，保持上游原样。

用法
----
    python3 patch-csp.py <t3-binary>          # 打补丁（幂等）
    python3 patch-csp.py <t3-binary> --check  # 只检查：0=已打/无需 1=未打 2=出错

必须在 t3 进程停止后执行（运行中的二进制写入会 Text file busy）。
写入采用「同目录临时文件 + os.replace」，失败不会留下半个文件。
"""
from __future__ import annotations

import os
import sys
import tempfile

ANCHOR = b"SPA_FRAME_HEADERS = {"
OLD_FRAME = b"frame-ancestors 'none'"
NEW_FRAME = b"frame-ancestors *     "
OLD_XFO = b'"X-Frame-Options"'
NEW_XFO = b'"X-Frame-Optionz"'
WINDOW = 260  # 两个头都在 SPA_FRAME_HEADERS 定义后 260 字节内


def plan(data: bytes) -> list[tuple[int, bytes]]:
    """返回 [(offset, new_bytes)]；空列表表示已打过或无需处理。"""
    a = data.find(ANCHOR)
    if a < 0:
        return []
    ops: list[tuple[int, bytes]] = []
    j = data.find(OLD_FRAME, a)
    if 0 <= j - a < WINDOW:
        ops.append((j, NEW_FRAME))
    k = data.find(OLD_XFO, a)
    if 0 <= k - a < WINDOW:
        ops.append((k, NEW_XFO))
    return ops


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    check_only = "--check" in argv
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    path = args[0]
    if not os.path.isfile(path) or os.path.islink(path):
        print(f"不是普通文件: {path}", file=sys.stderr)
        return 2

    with open(path, "rb") as f:
        data = f.read()

    if ANCHOR not in data:
        print(f"WARN 未找到 SPA_FRAME_HEADERS（上游可能改版），跳过: {os.path.basename(path)}",
              file=sys.stderr)
        return 0

    ops = plan(data)
    if not ops:
        print(f"already patched: {os.path.basename(path)}")
        return 0
    if check_only:
        print(f"NOT PATCHED ({len(ops)} 处): {os.path.basename(path)}")
        return 1

    out = bytearray(data)
    for off, new in ops:
        assert len(new) == (len(OLD_FRAME) if new is NEW_FRAME else len(OLD_XFO))
        out[off:off + len(new)] = new
    if len(out) != len(data):
        print("内部错误：替换后长度变化，放弃写入", file=sys.stderr)
        return 2

    print(f"已打补丁：{os.path.basename(path)}  " +
          " ".join(f"@{off}" for off, _ in ops))

    st = os.stat(path)
    d = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".t3-csp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(out)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, st.st_mode & 0o7777)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
