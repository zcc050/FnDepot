#!/usr/bin/env node
/*
 * Alma Web UI 冒烟（无头 Chromium + 原生 CDP，零 npm 依赖）
 * ---------------------------------------------------------------------------
 * 为什么要有它：Alma 的浏览器前端是 Go/WASM 编译出来的 desktop-native UI，
 * 有些按钮会走到桌面专属代码并直接 panic（Go 程序退出，整页冻住），
 * HTTP 200 / 接口探测都发现不了。这里用无头 Chromium 真点一遍已知会崩的入口：
 *
 *   1) 设置 → 网络搜索 → 打开 Google 设置   （gwOpenWebWindow → mygo.NewWindow）
 *   2) Herdr → 军团 → 添加项目              （rcBrowseDialog 重复 handle）
 *
 * 结果：
 *   PASS   该入口没有 panic（上游已修，或从未复现）
 *   KNOWN  命中了 KNOWN 表里的上游已知 bug（默认不判失败，不拦发布；--strict 时判失败）
 *   FAIL   出现 KNOWN 表以外的 panic，或页面根本没起来（canvas 没出现）
 *
 * 用法：
 *   node tests/alma_ui_smoke.js <url> [--api=<alma server 地址>] [--shots=<截图目录>] [--strict]
 *
 *   <url>     网关入口，如 http://127.0.0.1:18199/?k=<口令>（smoke.sh 的 $URL）
 *   --api     上游 alma-server 的内网地址（默认取 <url> 端口 +1），用来先把沙箱设置成
 *             中文界面并跳过引导（否则全新数据目录会停在 onboarding，点不到设置）
 *   --shots   把每一步的截图写到该目录（调试用）
 *   --strict  KNOWN 也当 FAIL（想拿它当硬闸门时用）
 *
 * 坐标（COORDS）按 1440×900、中文界面标定；上游改了 UI 布局要重新标定。
 * 环境：node >= 22（内置 WebSocket / fetch），chromium 在 /usr/bin/chromium
 *（可用 CHROME 环境变量覆盖）。
 */
'use strict';

const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const VIEW = { width: 1440, height: 900 };

// 按 1440×900 + 中文界面（general.language=zh）标定
const COORDS = {
  settingsSearch: [130, 72],      // 设置 → 左上搜索框
  settingsFirstHit: [50, 117],    // 搜索结果第一项「网络搜索」
  openGoogle: [464, 293],         // 「打开 Google 设置」按钮
  herdrTab: [188, 90],            // 顶部 Alma | Herdr 的 Herdr
  legionNav: [60, 163],           // Herdr 侧栏「军团」
  legionAddProject: [851, 525],   // 军团空状态「添加项目」按钮
};

// 上游已知 bug：命中时只报 KNOWN，不拦发布（等上游修好，这里会自动变 PASS）
const KNOWN = [
  {
    id: 'google-settings',
    desc: '设置→网络搜索→打开 Google 设置（gwOpenWebWindow → mygo.NewWindow）',
    match: (b) => b.includes('gw_web.go:') && b.includes('cannot create window'),
  },
  {
    id: 'legion-add-project',
    desc: 'Herdr→军团→添加项目（rcBrowseDialog 重复 handle）',
    match: (b) => b.includes('rc_browse.go:') && b.includes('Handle bound to two controls'),
  },
];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/* ------------------------------ CDP 客户端 ------------------------------ */

class CDP {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
    this.ws.addEventListener('message', (ev) => {
      let m;
      try {
        const raw = typeof ev.data === 'string' ? ev.data : Buffer.from(ev.data).toString('utf8');
        m = JSON.parse(raw);
      } catch {
        return;
      }
      if (m.id && this.pending.has(m.id)) {
        const p = this.pending.get(m.id);
        this.pending.delete(m.id);
        if (m.error) p.reject(new Error(m.error.message || JSON.stringify(m.error)));
        else p.resolve(m.result);
      } else if (m.method) {
        for (const cb of this.listeners.get(m.method) || []) {
          try { cb(m.params); } catch { /* 监听器出错不影响主流程 */ }
        }
      }
    });
  }
  static async connect(wsUrl) {
    const c = new CDP(wsUrl);
    await new Promise((resolve, reject) => {
      c.ws.addEventListener('open', resolve, { once: true });
      c.ws.addEventListener('error', () => reject(new Error('CDP WebSocket 连接失败')), { once: true });
    });
    return c;
  }
  on(evt, cb) {
    if (!this.listeners.has(evt)) this.listeners.set(evt, []);
    this.listeners.get(evt).push(cb);
  }
  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      try {
        this.ws.send(JSON.stringify({ id, method, params }));
      } catch (e) {
        this.pending.delete(id);
        reject(e);
      }
    });
  }
  close() {
    try { this.ws.close(); } catch { /* ignore */ }
  }
}

/* ------------------------------ 启动 Chromium ------------------------------ */

function findChrome() {
  const cands = [
    process.env.CHROME,
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
  ].filter(Boolean);
  for (const c of cands) {
    try { if (fs.existsSync(c)) return c; } catch { /* ignore */ }
  }
  return null;
}

async function launchChrome(chromePath) {
  // Chromium 的 SingletonSocket 在 user-data-dir 里，路径太长会直接 FATAL；
  // 所以固定用 /tmp（不要跟随 FnDepot 的 TMPDIR=/vol1/... 长路径）。
  const base = '/tmp';
  const userDataDir = fs.mkdtempSync(path.join(base, 'alma-ui-smoke-'));
  const args = [
    '--headless=new',
    '--no-sandbox',
    '--disable-gpu',
    '--disable-dev-shm-usage',
    '--remote-debugging-port=0',
    '--remote-allow-origins=*',
    `--user-data-dir=${userDataDir}`,
    `--window-size=${VIEW.width},${VIEW.height}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-extensions',
    '--mute-audio',
    '--hide-scrollbars',
    'about:blank',
  ];
  const child = spawn(chromePath, args, {
    env: { ...process.env, TMPDIR: base },
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  let stderr = '';
  child.stderr.on('data', (d) => { stderr = (stderr + d.toString()).slice(-4000); });

  const cleanup = () => {
    try { child.kill('SIGTERM'); } catch { /* ignore */ }
    setTimeout(() => { try { child.kill('SIGKILL'); } catch { /* ignore */ } }, 1500).unref?.();
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch { /* ignore */ }
  };

  // --remote-debugging-port=0 时，端口写在 <user-data-dir>/DevToolsActivePort 第一行
  const portFile = path.join(userDataDir, 'DevToolsActivePort');
  let port = 0;
  for (let i = 0; i < 100; i++) {
    await sleep(200);
    if (child.exitCode !== null) {
      cleanup();
      throw new Error(`chromium 启动即退出（exit=${child.exitCode}）: ${stderr.slice(-500)}`);
    }
    try {
      if (fs.existsSync(portFile)) {
        port = Number(fs.readFileSync(portFile, 'utf8').split('\n')[0].trim());
        if (port > 0) break;
      }
    } catch { /* ignore */ }
  }
  if (!port) { cleanup(); throw new Error('chromium 没有写出 DevToolsActivePort: ' + stderr.slice(-500)); }

  let wsUrl = '';
  for (let i = 0; i < 60 && !wsUrl; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      const page = (Array.isArray(list) ? list : []).find((t) => t.type === 'page');
      wsUrl = page && page.webSocketDebuggerUrl;
    } catch { /* ignore */ }
    if (!wsUrl) await sleep(200);
  }
  if (!wsUrl) { cleanup(); throw new Error('chromium 没有 page target'); }
  return { child, cleanup, wsUrl };
}

/* ------------------------------ 页面操作 ------------------------------ */

async function click(cdp, [x, y]) {
  await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
  await sleep(60);
  await cdp.send('Input.dispatchMouseEvent', {
    type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1,
  });
  await cdp.send('Input.dispatchMouseEvent', {
    type: 'mouseReleased', x, y, button: 'left', buttons: 0, clickCount: 1,
  });
}

async function pressCtrlComma(cdp) {
  const k = {
    modifiers: 2, // Ctrl
    key: ',',
    code: 'Comma',
    windowsVirtualKeyCode: 188,
    nativeVirtualKeyCode: 188,
  };
  await cdp.send('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...k });
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', ...k });
}

async function evaluate(cdp, expression) {
  const r = await cdp.send('Runtime.evaluate', { expression, returnByValue: true });
  return r && r.result ? r.result.value : undefined;
}

// 等 WASM UI 起来：index.html 只是壳，真正画界面的是 canvas（wasm 约 40MB gz）
async function waitForUi(cdp, timeoutMs = 60000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    try {
      if (await evaluate(cdp, "document.readyState !== 'loading' && !!document.querySelector('canvas')")) {
        await sleep(3500); // 等首帧 + 设置/会话请求回来
        return true;
      }
    } catch { /* 导航中执行上下文会被销毁，重试 */ }
    await sleep(400);
  }
  return false;
}

async function screenshot(cdp, dir, name) {
  if (!dir) return;
  try {
    const r = await cdp.send('Page.captureScreenshot', { format: 'png' });
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, name), Buffer.from(r.data, 'base64'));
  } catch { /* 截图失败不影响判定 */ }
}

/* ------------------------------ 结果判定 ------------------------------ */

function classify(lines) {
  const idx = lines.findIndex((l) => /(^|\s)panic: /.test(l));
  const text = lines.join('\n');
  if (idx < 0 && !text.includes('Go program has already exited')) return { status: 'PASS' };
  const block = idx >= 0 ? lines.slice(idx, idx + 80).join('\n') : text;
  for (const k of KNOWN) {
    if (k.match(block)) return { status: 'KNOWN', id: k.id, desc: k.desc, block };
  }
  return { status: 'FAIL', why: '出现了 KNOWN 表以外的 panic', block };
}

/* ------------------------------ 两个场景 ------------------------------ */

async function scenarioGoogle(cdp, url, logs, shots) {
  const start = logs.length;
  await cdp.send('Page.navigate', { url });
  if (!(await waitForUi(cdp))) return { name: 'google-settings', status: 'FAIL', why: '页面没起来（canvas 未出现）' };

  await pressCtrlComma(cdp);
  await sleep(1200);
  await click(cdp, COORDS.settingsSearch);
  await sleep(400);
  await cdp.send('Input.insertText', { text: '网络搜索' });
  await sleep(900);
  await screenshot(cdp, shots, 'alma-ui-1-websearch-list.png');
  await click(cdp, COORDS.settingsFirstHit);
  await sleep(1200);
  await screenshot(cdp, shots, 'alma-ui-2-websearch-page.png');
  await click(cdp, COORDS.openGoogle);
  await sleep(1500);
  await screenshot(cdp, shots, 'alma-ui-3-after-google-click.png');

  return { name: 'google-settings', ...classify(logs.slice(start)) };
}

async function scenarioLegion(cdp, url, logs, shots) {
  const start = logs.length;
  await cdp.send('Page.navigate', { url });
  if (!(await waitForUi(cdp))) return { name: 'legion-add-project', status: 'FAIL', why: '页面没起来（canvas 未出现）' };

  await click(cdp, COORDS.herdrTab);
  await sleep(1200);
  await click(cdp, COORDS.legionNav);
  await sleep(1500);
  await screenshot(cdp, shots, 'alma-ui-4-legion.png');
  await click(cdp, COORDS.legionAddProject);
  await sleep(1500);
  await screenshot(cdp, shots, 'alma-ui-5-after-addproject-click.png');

  return { name: 'legion-add-project', ...classify(logs.slice(start)) };
}

/* ------------------------------ 主流程 ------------------------------ */

async function main() {
  const argv = process.argv.slice(2);
  const url = argv.find((a) => !a.startsWith('--'));
  const opt = { shots: '', api: '', strict: false };
  for (const a of argv) {
    if (a.startsWith('--shots=')) opt.shots = a.slice('--shots='.length);
    if (a.startsWith('--api=')) opt.api = a.slice('--api='.length);
    if (a === '--strict') opt.strict = true;
  }
  if (!url) {
    console.error('用法: alma_ui_smoke.js <url> [--api=<alma server>] [--shots=<dir>] [--strict]');
    return 2;
  }

  const chrome = findChrome();
  if (!chrome) {
    console.error('SKIP: 找不到 chromium');
    return 2;
  }
  if (typeof WebSocket !== 'function' || typeof fetch !== 'function') {
    console.error('SKIP: 需要 node >= 22（内置 WebSocket / fetch）');
    return 2;
  }

  // 全新数据目录默认英文 + onboarding；先把界面设成中文并跳过引导，坐标才稳定
  let api = opt.api;
  if (!api) {
    try {
      const u = new URL(url);
      api = `${u.protocol}//${u.hostname}:${Number(u.port || 80) + 1}`;
    } catch { /* ignore */ }
  }
  if (api) {
    try {
      const r = await fetch(api + '/api/settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ general: { language: 'zh' }, onboarding: { dismissed: true } }),
      });
      if (!r.ok) {
        console.error(`FAIL 预置沙箱设置失败: PUT ${api}/api/settings -> HTTP ${r.status}`);
        return 1;
      }
    } catch (e) {
      console.error(`FAIL 预置沙箱设置失败: ${api}/api/settings: ${e.message || e}`);
      return 1;
    }
  }

  let chromeProc;
  try {
    chromeProc = await launchChrome(chrome);
  } catch (e) {
    console.error('FAIL 启动 chromium 失败: ' + (e.message || e));
    return 1;
  }

  const logs = [];
  let cdp;
  try {
    cdp = await CDP.connect(chromeProc.wsUrl);
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Log.enable');
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: VIEW.width, height: VIEW.height, deviceScaleFactor: 1, mobile: false,
    });

    cdp.on('Runtime.consoleAPICalled', (p) => {
      const text = (p.args || [])
        .map((a) => (a.value !== undefined ? String(a.value) : a.description || a.type || ''))
        .join(' ');
      logs.push(text);
    });
    cdp.on('Runtime.exceptionThrown', (p) => {
      const d = p.exceptionDetails || {};
      logs.push('EXCEPTION: ' + ((d.exception && d.exception.description) || d.text || ''));
    });
    cdp.on('Log.entryAdded', (p) => {
      const e = p.entry || {};
      logs.push(String(e.text || ''));
    });

    const results = [];
    results.push(await scenarioGoogle(cdp, url, logs, opt.shots));
    results.push(await scenarioLegion(cdp, url, logs, opt.shots));

    console.log('== alma UI 冒烟（headless chromium，' + VIEW.width + 'x' + VIEW.height + '）');
    let failed = 0;
    let known = 0;
    for (const r of results) {
      if (r.status === 'PASS') {
        console.log(`  PASS  ${r.name}: 无 panic`);
      } else if (r.status === 'KNOWN') {
        known++;
        console.log(`  KNOWN ${r.name}: 上游已知 bug 仍在 — ${r.desc} [${r.id}]`);
      } else {
        failed++;
        console.log(`  FAIL  ${r.name}: ${r.why || '未知原因'}`);
        if (r.block) console.log(r.block.split('\n').slice(0, 30).map((l) => '        ' + l).join('\n'));
      }
    }
    if (failed > 0) return 1;
    if (known > 0) {
      if (opt.strict) {
        console.log('  --strict：KNOWN 也按失败处理');
        return 1;
      }
      console.log('  （KNOWN 是上游已知问题，不拦发布；上游修好后这里会变 PASS）');
    }
    return 0;
  } catch (e) {
    console.error('FAIL UI 冒烟异常: ' + (e && e.stack ? e.stack : e));
    return 1;
  } finally {
    if (cdp) cdp.close();
    chromeProc.cleanup();
  }
}

main().then((code) => process.exit(code)).catch((e) => {
  console.error('FAIL ' + (e && e.stack ? e.stack : e));
  process.exit(1);
});
