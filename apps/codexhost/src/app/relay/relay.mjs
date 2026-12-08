#!/usr/bin/env node
// fnOS 应用入口中转：
//  - 监听已登记的 service_port（0.0.0.0），转发到 codexhost web 的 127.0.0.1:<appPort>
//  - 转发前去掉反代头（X-Forwarded-* / Origin / Referer）：codexhost 用它们判定“远程访问”，
//    远程访问只认 web pair 生成的远程令牌，会把本机令牌判为无效；去掉后按本机访问处理。
//  - 上游 401 时清过期 cookie 并 302 到 ?token=<当前令牌>（相对 Location，适配 /app/<name>/ 挂载）
import http from "node:http";
import net from "node:net";
import fs from "node:fs";

const LISTEN_PORT = Number(process.env.RELAY_LISTEN_PORT || 0);
const APP_HOST = process.env.RELAY_APP_HOST || "127.0.0.1";
const APP_PORT = Number(process.env.RELAY_APP_PORT || 0);
const AUTH_JSON = process.env.RELAY_AUTH_JSON || "";
const COOKIE = "codexhost_token";
const DROP = new Set([
  "x-forwarded-host", "x-forwarded-proto", "x-forwarded-for", "x-real-ip",
  "x-forwarded-port", "forwarded", "origin", "referer",
]);

function currentToken() {
  try {
    return JSON.parse(fs.readFileSync(AUTH_JSON, "utf8")).token || "";
  } catch {
    return "";
  }
}

function forwardHeaders(src) {
  const h = { ...src, host: `${APP_HOST}:${APP_PORT}` };
  for (const k of Object.keys(h)) if (DROP.has(k.toLowerCase())) delete h[k];
  return h;
}

const server = http.createServer((req, res) => {
  const url = req.url || "/";
  const up = http.request(
    { host: APP_HOST, port: APP_PORT, path: url, method: req.method, headers: forwardHeaders(req.headers) },
    (upRes) => {
      if (upRes.statusCode === 401) {
        const tok = currentToken();
        const m = /(?:^|[?&])token=([^&]*)/.exec(url);
        if (tok && !(m && m[1] === tok)) {
          upRes.destroy();
          res.writeHead(302, {
            Location: `?token=${encodeURIComponent(tok)}`,
            "Set-Cookie": `${COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax`,
            "Cache-Control": "no-store",
          });
          res.end();
          return;
        }
      }
      res.writeHead(upRes.statusCode || 502, upRes.headers);
      upRes.pipe(res);
    },
  );
  up.on("error", () => {
    if (!res.headersSent) res.writeHead(502, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("codexhost relay: upstream unavailable");
  });
  req.pipe(up);
});

server.on("upgrade", (req, socket, head) => {
  const up = net.connect(APP_PORT, APP_HOST, () => {
    const h = forwardHeaders(req.headers);
    const lines = [`${req.method} ${req.url} HTTP/1.1`];
    for (const [k, v] of Object.entries(h)) lines.push(`${k}: ${Array.isArray(v) ? v.join(", ") : v}`);
    up.write(lines.join("\r\n") + "\r\n\r\n");
    if (head && head.length) up.write(head);
    socket.pipe(up);
    up.pipe(socket);
  });
  up.on("error", () => socket.destroy());
  socket.on("error", () => up.destroy());
});

server.listen(LISTEN_PORT, "0.0.0.0", () => {
  process.stdout.write(`relay listening 0.0.0.0:${LISTEN_PORT} -> ${APP_HOST}:${APP_PORT}\n`);
});
