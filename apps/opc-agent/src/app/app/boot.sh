#!/bin/sh
# opc-agent 容器入口（挂进容器当 /boot.sh）。
# 顺序：装/校验 Python 依赖 → 等 Ollama → 首次后台拉默认模型 → 起 FastAPI（Web UI 3000）。
set -eu

PY=/tools/pylibs
VER="${OPC_VERSION:?缺少 OPC_VERSION（compose 里应该注入）}"
MODEL="${OPC_MODEL:-qwen2.5:3b}"

mkdir -p "$PY" /root/.opc /workspace /root/.cache/pip

# 依赖落在持久化目录：容器重建不必重装（镜像每次都从 python:3.11-slim 起）
if [ ! -f "$PY/.version" ] || [ "$(cat "$PY/.version" 2>/dev/null)" != "$VER" ]; then
    echo "[opc] 安装 opc-agent==${VER}（首次启动需下载依赖，约 1-3 分钟）"
    python -m pip install --no-cache-dir --upgrade --target "$PY" "opc-agent==${VER}"
    printf '%s' "$VER" > "$PY/.version"
fi
export PYTHONPATH="$PY"

wait_ollama() {
    i=0
    while [ "$i" -lt 90 ]; do
        if python -c "import urllib.request as u; u.urlopen('http://localhost:11434/api/tags', timeout=2).read()" >/dev/null 2>&1; then
            return 0
        fi
        i=$((i + 1))
        sleep 2
    done
    return 1
}

if wait_ollama; then
    echo "[opc] Ollama 已就绪"
    if [ "${OPC_AUTO_PULL:-1}" = "1" ]; then
        n=$(python -c "import json,urllib.request as u; print(len(json.load(u.urlopen('http://localhost:11434/api/tags', timeout=5)).get('models') or []))" 2>/dev/null || echo 0)
        if [ "${n:-0}" = "0" ]; then
            echo "[opc] 首次启动：后台拉取默认模型 ${MODEL}（约 2GB，期间页面可用但对话会等模型）"
            (
                python - "$MODEL" <<'PY' >>/tools/pull.log 2>&1
import json, sys, urllib.request
body = json.dumps({"name": sys.argv[1], "stream": False}).encode()
req = urllib.request.Request("http://localhost:11434/api/pull", data=body,
                             headers={"Content-Type": "application/json"})
urllib.request.urlopen(req, timeout=None).read()
PY
            ) &
        else
            echo "[opc] 已有 ${n} 个本地模型，跳过自动拉取"
        fi
    fi
else
    echo "[opc] 警告：Ollama 未就绪，Web UI 仍会启动（模型页会提示不可用）"
fi

# 直接起 FastAPI：不经过 opc CLI（它默认会尝试打开浏览器，容器里没必要）
exec python -m uvicorn opc.server:app --host 0.0.0.0 --port 3000 --log-level info
