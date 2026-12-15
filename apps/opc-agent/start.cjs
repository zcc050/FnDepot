#!/usr/bin/env node
/**
 * cmd/main 的入口：`node start.cjs`。
 *
 * 为什么不在 esbuild 的 bundle 里直接执行：
 *   server/index.ts 末尾靠 `import.meta.url` 判断"是否被直接执行"来决定自启动，
 *   esbuild 打成 CJS 后 import.meta 变成 undefined，自启动分支会跳过（作者刻意
 *   留的 CJS 兼容口子，给 electron 主进程显式调用 startServer）。这里就是那个
 *   显式调用方。
 */
process.env.OPC_HARNESS = process.env.OPC_HARNESS || '0';

const mod = require('./server.cjs');
const start = mod.startServer || (mod.default && mod.default.startServer);
if (typeof start !== 'function') {
  console.error('[start] server.cjs 没有导出 startServer —— 构建产物不对');
  process.exit(2);
}
start();
