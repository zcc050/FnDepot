#!/usr/bin/env python3
"""Antumi 远程后端说明页。真正的界面在 Antumi 桌面端；这里只做环境预置与自检。"""
import argparse, json, os, socket, subprocess, glob, html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARGS = None

def run(cmd, timeout=4):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return (p.stdout or "").strip() or (p.stderr or "").strip()
    except Exception as e:
        return "ERR:%s" % e

def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("1.1.1.1", 80)); ip = s.getsockname()[0]; s.close(); return ip
    except Exception:
        return "127.0.0.1"

def tcp_open(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except Exception:
        return False

def ssh_port():
    for line in (run("grep -Ei '^[[:space:]]*Port[[:space:]]+' /etc/ssh/sshd_config 2>/dev/null") or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1])
    return 22

def human_users():
    out = []
    try:
        for line in open("/etc/passwd", encoding="utf-8", errors="ignore"):
            f = line.rstrip("\n").split(":")
            if len(f) < 7: continue
            name, uid, shell = f[0], f[2], f[6]
            if not uid.isdigit() or int(uid) < 1000 or int(uid) >= 65534: continue
            if shell.endswith(("/nologin", "/false")): continue
            out.append({"user": name, "uid": int(uid)})
    except Exception:
        pass
    return out

def linger_state(user):
    v = run("loginctl show-user %s --property=Linger --value 2>/dev/null" % user)
    return v.strip().lower() == "yes"

def node_info():
    v = run("bash -lc 'command -v node && node -v' 2>/dev/null").splitlines()
    return {"path": v[0] if v else "", "version": v[-1] if v else ""}

def checks():
    ip = lan_ip(); port = ssh_port()
    users = []
    for u in human_users():
        users.append({"user": u["user"], "linger": linger_state(u["user"]),
                      "cmd": "sudo loginctl enable-linger %s" % u["user"]})
    backends = [os.path.basename(p) for p in sorted(glob.glob(os.path.join(ARGS.backend_dir, "*.tar.gz")))]
    return {
        "host": socket.gethostname(), "ip": ip,
        "ssh": {"port": port, "open": tcp_open("127.0.0.1", port)},
        "users": users, "node": node_info(), "backends": backends,
        "app_version": ARGS.version,
    }

PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Antumi 远程后端</title>
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#262a33;--ink:#e8eaee;--dim:#8b93a3;--acc:#6ea8fe;--ok:#37c98b;--warn:#e0a13a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",system-ui,sans-serif}
.wrap{max-width:880px;margin:0 auto;padding:32px 20px 64px}
h1{font-size:24px;margin:0 0 6px}.sub{color:var(--dim);margin-bottom:24px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:14px 0}
.card h2{font-size:15px;margin:0 0 12px;color:var(--acc)}
.row{display:flex;justify-content:space-between;gap:12px;padding:7px 0;border-bottom:1px dashed var(--line)}.row:last-child{border:0}
.k{color:var(--dim)}.ok{color:var(--ok)}.warn{color:var(--warn)}
code{background:#0b0d11;border:1px solid var(--line);border-radius:6px;padding:2px 6px;font-size:13px}
pre{background:#0b0d11;border:1px solid var(--line);border-radius:8px;padding:10px 12px;overflow:auto;font-size:13px}
ol{padding-left:20px}li{margin:6px 0}
.note{color:var(--dim);font-size:13px}
</style></head><body><div class="wrap">
<h1>Antumi 远程后端</h1>
<div class="sub">这台 NAS 已准备好作为 Antumi 桌面端的远程开发机。真正的界面在桌面端，本页只做预置与自检。</div>
<div id="app"></div>
<div class="card note">版本 __VER__ · 本页不管理 Antumi 本体；后端由桌面端首次连接时自动上传（约 58MB）并安装 Node 24。</div>
</div>
<script>
function esc(s){return String(s==null?'':s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
function row(k,v,cls){return `<div class="row"><span class="k">${k}</span><span class="${cls||''}">${v}</span></div>`}
fetch('/api/checks').then(r=>r.json()).then(d=>{
  const ssh=d.ssh.open?`<span class="ok">监听中 :${d.ssh.port}</span>`:`<span class="warn">未监听 :${d.ssh.port}（请在「系统设置→SSH」开启）</span>`;
  const users=d.users.length?d.users.map(u=>`<div class="row"><span>${esc(u.user)}</span><span>${u.linger?'<span class="ok">linger 已开</span>':`<span class="warn">linger 未开</span> <code>${esc(u.cmd)}</code>`}</span></div>`).join(''):'<div class="row warn">未发现普通用户</div>';
  const node=d.node.version?`<span class="ok">${esc(d.node.version)}</span>`:'<span class="warn">未找到（桌面端首次连接会自动安装）</span>';
  const user0=d.users[0]?d.users[0].user:'<用户>';
  document.getElementById('app').innerHTML=`
  <div class="card"><h2>连接信息</h2>
    ${row('SSH 目标', `<code>${esc(user0)}@${esc(d.ip)}</code>`)}
    ${row('SSH 服务', ssh)}
    ${row('主机名', esc(d.host))}
    ${row('系统 Node', node)}
    ${row('预置后端包', d.backends.length?esc(d.backends.join(', ')):'<span class="warn">缺失</span>')}
  </div>
  <div class="card"><h2>账号与常驻</h2>${users}</div>
  <div class="card"><h2>在 Antumi 桌面端连接</h2><ol>
    <li>桌面端打开 <b>设置 → 远程服务器</b>（Remote / Servers），新增一台主机。</li>
    <li>主机填 <code>${esc(d.ip)}</code>，用户名填上面的普通用户，端口 <code>${d.ssh.port}</code>。</li>
    <li>认证用 SSH 密钥（必须免密；密码交互式登录不被支持）。可在桌面端生成并安装公钥。</li>
    <li>首次连接桌面端会自动上传后端包并安装 Node 24（约 58MB，1~3 分钟）。</li>
    <li>SSH 断开后后端要继续跑，需要给该用户开 linger（见上）。</li>
  </ol>
  <div class="note">官方说明：远程模式走 SSH 隧道，不在服务器上监听对外端口。</div></div>`;
}).catch(e=>{document.getElementById('app').innerHTML='<div class="card warn">读取自检信息失败：'+esc(e)+'</div>'});
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body.encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/", "/index.html"):
            self._send(200, PAGE.replace("__VER__", html.escape(ARGS.version)), "text/html; charset=utf-8")
        elif p == "/api/checks":
            self._send(200, json.dumps(checks(), ensure_ascii=False))
        elif p == "/api/health":
            self._send(200, json.dumps({"ok": True}))
        elif p == "/favicon.ico":
            self._send(204, "")
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def log_message(self, *a):
        pass

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=6778)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--backend-dir", default="")
    ap.add_argument("--version", default="")
    ARGS = ap.parse_args()
    srv = ThreadingHTTPServer((ARGS.bind, ARGS.port), H)
    print("antumi guide listening on %s:%d" % (ARGS.bind, ARGS.port), flush=True)
    srv.serve_forever()
