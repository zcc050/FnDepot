#!/usr/bin/env node
/**
 * 对外反代：0.0.0.0:<webPort> → 127.0.0.1:<apiPort>
 *
 * 为什么需要它（而不是让 server 直接绑 0.0.0.0）：
 *  1. 上游 server 强制只绑回环，并校验 Host/Origin 必须是回环名（非回环直接 403，
 *     server/index.ts 的 "forbidden host"）。飞牛应用中心的入口是一个 iframe，
 *     请求的 Host 是 NAS 的 IP 或域名，直连必 403。
 *  2. 上游给 index.html 发的 CSP 是 `frame-ancestors 'none'`，浏览器会拒绝在
 *     飞牛桌面里 iframe 渲染。改在反代这一层重写响应头，不动上游产物，
 *     上游升级时不用重新打补丁。
 * 3. SSE（/api/chat 的流式输出）必须直通，所以用 pipe 而不是缓冲。
 *
 * 用法：node proxy.mjs <webPort> <apiPort>
 */
import http from 'node:http';

const webPort = Number(process.argv[2]);
const apiPort = Number(process.argv[3]);
if (!webPort || !apiPort) {
  console.error('[proxy] usage: node proxy.mjs <webPort> <apiPort>');
  process.exit(2);
}

const UPSTREAM = '127.0.0.1';
const upOrigin = `http://127.0.0.1:${apiPort}`;

/** 把请求头改写成"看起来来自本机回环"，并把 CSP 放宽到允许被 iframe 嵌入 */
function rewriteRequestHeaders(headers) {
  const out = { ...headers };
  out.host = `127.0.0.1:${apiPort}`;
  if (out.origin) out.origin = upOrigin;
  if (out.referer) {
    try {
      const u = new URL(out.referer);
      out.referer = upOrigin + u.pathname + u.search;
    } catch {
      out.referer = upOrigin + '/';
    }
  }
  return out;
}

function rewriteResponseHeaders(headers) {
  const out = { ...headers };
  const csp = out['content-security-policy'];
  if (typeof csp === 'string') {
    out['content-security-policy'] = csp
      .replace(/frame-ancestors\s+'none'/i, "frame-ancestors *")
      .replace(/frame-ancestors\s+'self'/i, "frame-ancestors *");
  }
  // 反代的 Host 与上游一致，避免浏览器把 302 跟到 127.0.0.1
  delete out['transfer-encoding'];
  return out;
}

const server = http.createServer((req, res) => {
  const upstream = http.request(
    {
      host: UPSTREAM,
      port: apiPort,
      method: req.method,
      path: req.url,
      headers: rewriteRequestHeaders(req.headers),
    },
    (upRes) => {
      res.writeHead(upRes.statusCode || 502, rewriteResponseHeaders(upRes.headers));
      upRes.pipe(res);
    }
  );
  upstream.on('error', (err) => {
    if (!res.headersSent) {
      res.writeHead(502, { 'content-type': 'application/json; charset=utf-8' });
    }
    res.end(JSON.stringify({ error: 'proxy upstream error', detail: String(err && err.message) }));
  });
  req.pipe(upstream);
});

server.listen(webPort, '0.0.0.0', () => {
  console.log(`[proxy] 0.0.0.0:${webPort} -> ${UPSTREAM}:${apiPort}`);
});

const bye = () => server.close(() => process.exit(0));
process.on('SIGTERM', bye);
process.on('SIGINT', bye);
