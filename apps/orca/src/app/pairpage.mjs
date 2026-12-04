#!/usr/bin/env node
// Orca 在飞牛上的配对页：只做一件事——把本次启动的配对链接/端口展示出来，方便桌面端或手机 App 连上。
// 上游 orca 只提供 WebSocket 运行时，没有网页 UI，所以这个页面由我们提供。
import http from "node:http";
import fs from "node:fs";
import path from "node:path";

const argv = process.argv.slice(2);
const arg = (name, def) => {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : def;
};
const PORT = Number(arg("--port", "6768"));
const PAIR_FILE = arg("--pairing", "");
const RUNTIME_PORT = arg("--runtime-port", String(PORT + 1));

function readPairing() {
  try {
    return JSON.parse(fs.readFileSync(PAIR_FILE, "utf8"));
  } catch {
    return null;
  }
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function page(req) {
  const p = readPairing() || {};
  const pr = p.pairing || {};
  const host = (req.headers.host || `127.0.0.1:${PORT}`).split(":")[0];
  const ws = `ws://${host}:${RUNTIME_PORT}`;
  const pairUrl = pr.url || pr.pairUrl || "";
  const m = /[?&]code=([^&]+)/.exec(pairUrl);
  const code = pr.code || (m ? m[1].slice(0, 18) + "…" : "");
  const h = p.health || {};
  const version = [h.buildVersion, h.nodeVersion && `node ${h.nodeVersion}`].filter(Boolean).join(" · ");
  return `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Orca · 连接</title>
<style>
  :root{color-scheme:dark}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;background:radial-gradient(1200px 600px at 20% -10%,#1b2a4a,#0b0f17 60%);color:#e8edf7;
       font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
       display:flex;align-items:center;justify-content:center;padding:24px}
  .card{width:min(760px,100%);background:rgba(20,26,38,.86);border:1px solid #24304a;border-radius:18px;
        padding:28px 30px;box-shadow:0 24px 60px rgba(0,0,0,.45)}
  header{display:flex;align-items:center;gap:12px;margin-bottom:6px}
  .logo{width:34px;height:34px;border-radius:10px;background:linear-gradient(135deg,#4f8cff,#8b5cf6);
        display:grid;place-items:center;font-weight:700;font-size:16px}
  h1{font-size:19px;margin:0;font-weight:650;letter-spacing:.2px}
  .badge{margin-left:auto;font-size:12px;padding:4px 10px;border-radius:999px;background:#12301f;color:#5ee39a;border:1px solid #1d5136}
  .badge.off{background:#3a1a1a;color:#ff9d9d;border-color:#5b2626}
  p.sub{color:#93a1bd;margin:8px 0 22px;font-size:13.5px}
  .box{background:#0e1420;border:1px solid #223047;border-radius:12px;padding:14px 16px;margin-bottom:14px}
  .label{font-size:12px;color:#8fa0bd;letter-spacing:.06em;text-transform:uppercase;margin-bottom:6px}
  .row{display:flex;gap:10px;align-items:center}
  code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13.5px;color:#cfe0ff;
       word-break:break-all;flex:1}
  button{cursor:pointer;border:1px solid #2c3f61;background:#16223a;color:#dbe6ff;border-radius:9px;
         padding:7px 13px;font-size:13px;white-space:nowrap}
  button:hover{background:#1d2c4a}
  ol{margin:6px 0 0;padding-left:20px;color:#b9c6de;font-size:14px}
  ol li{margin:7px 0}
  .kv{display:grid;grid-template-columns:130px 1fr;gap:6px 14px;font-size:13.5px;color:#aebbcf}
  .kv b{color:#8fa0bd;font-weight:500}
  .tip{margin-top:18px;padding:12px 14px;border-radius:10px;background:#151d2c;border:1px dashed #2a3a55;
       color:#9fb0cb;font-size:13px}
  a{color:#7fb0ff}
</style></head><body>
<div class="card">
  <header>
    <div class="logo">O</div>
    <h1>Orca 远程运行时</h1>
    <span class="badge" id="st">运行中</span>
  </header>
  <p class="sub">本页只用于把 NAS 上的 Orca 运行时接到你的桌面端或手机 App。真正的工作界面在 App 里。</p>

  <div class="box">
    <div class="label">配对链接（复制后粘到 App 里）</div>
    <div class="row">
      <code id="pair">${pairUrl ? esc(pairUrl) : "未生成配对码 · 请检查应用日志"}</code>
      <button onclick="cp('pair')">复制</button>
    </div>
  </div>

  <div class="box">
    <div class="label">运行时地址</div>
    <div class="row"><code id="ws">${esc(ws)}</code><button onclick="cp('ws')">复制</button></div>
  </div>

  <ol>
    <li>桌面端 <b>Orca</b> → 添加远程运行时 / Add runtime → 粘贴上面的配对链接。</li>
    <li>手机端 <b>Orca</b> → 附近的运行时 → 扫码或粘贴同一链接。</li>
    <li>连接后，Agent 会话跑在这台 NAS 上，电脑关机也不影响。</li>
  </ol>

  <div class="kv" style="margin-top:18px">
    <b>版本</b><span>${version ? esc(version) : "—"}</span>
    <b>配对码</b><span>${code ? esc(code) : "—"}</span>
    <b>端口</b><span>页面 ${PORT} · 运行时 ${RUNTIME_PORT}</span>
  </div>

  <div class="tip">首次使用请在「应用设置」里确认端口没被占用；配对码随每次启动重新生成，旧链接会失效。数据与项目目录都在应用自己的主目录里，卸载不会删除。</div>
</div>
<script>
function cp(id){const t=document.getElementById(id).textContent.trim();
  navigator.clipboard.writeText(t).then(()=>{const b=event.target;b.textContent='已复制';setTimeout(()=>b.textContent='复制',1200)}).catch(()=>alert('复制失败，请手动选择复制'))}
fetch('/api/status').then(r=>r.json()).then(d=>{if(!d.runtime_ready){const s=document.getElementById('st');s.textContent='未就绪';s.classList.add('off')}}).catch(()=>{})
</script>
</body></html>`;
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || "localhost"}`);
  if (url.pathname === "/api/status" || url.pathname === "/healthz") {
    const p = readPairing();
    const body = JSON.stringify({
      ok: true,
      app: "orca",
      runtime_ready: Boolean(p && ((p.pairing && p.pairing.url) || p.endpoint)),
      runtime_port: Number(RUNTIME_PORT),
      endpoint: p ? p.advertisedEndpoint || p.endpoint || null : null,
      version: p && p.health ? p.health.buildVersion || null : null,
      ts: new Date().toISOString(),
    });
    res.writeHead(200, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
    return res.end(body);
  }
  if (url.pathname === "/" || url.pathname === "/index.html") {
    res.writeHead(200, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" });
    return res.end(page(req));
  }
  res.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
  res.end("not found");
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`[orca-pairpage] listening on 0.0.0.0:${PORT} -> runtime :${RUNTIME_PORT}`);
});
