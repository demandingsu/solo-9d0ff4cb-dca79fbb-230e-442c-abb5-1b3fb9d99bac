/* 双机协作端到端验收：学生页 + 老师页，两个独立 Chromium 实例（模拟两台电脑）。
 *
 * 覆盖题目核心链路：
 *   1. 学生开始试按 -> 把本轮指导页发给老师（/t/<room>）；
 *   2. 老师页实时看到学生按住的实体键（带一次性 pressId）；
 *   3. 正常提示：老师点键 -> 学生页亮「请松开」-> 学生松开那一次 -> 老师「已照做」；
 *   4. 串行：一条提示未处理完时，老师端所有发送按钮禁用；
 *   5. 关键时序：老师点的那次键已松手、哪怕同键重新按下，旧提示到达学生页后
 *      不显示，老师端看到「已错过」（用路由拦截把学生轮询响应扣住到重按之后）；
 *   6. 失焦作废：正在亮的提示随 round-end 收起，老师端显示「已收起」；
 *   7. 下一轮开始后学生生成【新房间/新指导页】，老师打开新链接，新房间内
 *      正常提示仍可走通；旧房间保持已结束；
 *   8. 两个浏览器均无 pageerror / 脚本错误。
 *
 * 运行（Playwright 装在 /tmp/collab-e2e，Chromium 依赖解包在 /tmp/chromelibs）：
 *   cd /workspace
 *   NODE_PATH=/tmp/collab-e2e/node_modules \
 *   PLAYWRIGHT_BROWSERS_PATH=/tmp/collab-e2e/pw-browsers \
 *   PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS=1 \
 *   LD_LIBRARY_PATH=$(find /tmp/chromelibs/root -type d \( -name x86_64-linux-gnu -o -name lib \) | tr '\n' ':') \
 *   node tests/e2e_collab.cjs
 * 脚本会自行在 127.0.0.1:8013 启动 `python3 -I server.py`；
 * 若已用 BASE_URL=http://127.0.0.1:8000 启动服务，可设 BASE_URL 复用且不 spawn。
 */
'use strict';

const path = require('path');
const fs = require('fs');
const { spawn, execSync } = require('child_process');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

const ROOT = path.join(__dirname, '..');
const PORT = Number(process.env.COLLAB_PORT || 8013);
const BASE = process.env.BASE_URL || `http://127.0.0.1:${PORT}`;
const SHOT_DIR = process.env.COLLAB_SHOT_DIR || '/tmp/collab-e2e/shots';
fs.mkdirSync(SHOT_DIR, { recursive: true });

const DEFAULT_DOTS = [
  { primary: 'f', backup: 'r' }, { primary: 'd', backup: 'e' },
  { primary: 's', backup: 'w' }, { primary: 'j', backup: 'u' },
  { primary: 'k', backup: 'i' }, { primary: 'l', backup: 'o' },
];

const checks = [];
function check(name, cond, detail = '') {
  checks.push({ name, ok: !!cond, detail });
  console.log(`${cond ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function textOf(page, selector) {
  return page.$eval(selector, (el) => el.textContent.replace(/\s+/g, ' ').trim());
}
async function keyCaps(page, selector = '#targetPanel .target-keys .keycap') {
  return page.$$eval(selector, (els) => els.map((e) => e.textContent.trim()));
}
async function shot(page, name) {
  try { await page.screenshot({ path: path.join(SHOT_DIR, name), fullPage: false }); } catch (_) {}
}

async function waitHealth(base, timeoutMs = 12000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    try {
      const r = await fetch(base + '/api/health');
      if (r.ok) return true;
    } catch (_) { /* 服务还没起 */ }
    await sleep(200);
  }
  throw new Error('server health timeout');
}

async function getRoom(rid, role = 'teacher') {
  const r = await fetch(`${BASE}/api/rooms/${rid}?role=${role}`);
  if (!r.ok) throw new Error(`GET room ${rid} -> ${r.status}`);
  return r.json();
}

async function waitNudgeDom(page, nid, status, timeout = 9000) {
  await page.waitForFunction(
    ([id, st]) => {
      const el = document.querySelector(`.nudge-item[data-nudge-id="${id}"]`);
      return !!(el && el.dataset.status === st);
    },
    [nid, status],
    { timeout, polling: 60 },
  );
}

function browserEnv() {
  const env = { ...process.env };
  try {
    const dirs = execSync(
      "find /tmp/chromelibs/root -type d \\( -name x86_64-linux-gnu -o -name lib \\) 2>/dev/null",
      { encoding: 'utf8' },
    ).trim().split('\n').filter(Boolean);
    if (dirs.length) env.LD_LIBRARY_PATH = `${dirs.join(':')}${env.LD_LIBRARY_PATH ? ':' + env.LD_LIBRARY_PATH : ''}`;
  } catch (_) { /* 依赖系统库或外部 LD_LIBRARY_PATH */ }
  env.PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS = '1';
  return env;
}

(async () => {
  let serverProc = null;
  let sBrowser = null, tBrowser = null;
  let sPage = null, tPage = null;
  const errors = [];

  try {
    // ---- 启动被测服务（与容器相同的启动命令 python -u server.py 的隔离版）----
    if (!process.env.BASE_URL) {
      serverProc = spawn('python3', ['-I', '-u', path.join(ROOT, 'server.py')], {
        cwd: ROOT,
        env: { ...process.env, HOST: '127.0.0.1', PORT: String(PORT), PYTHONUNBUFFERED: '1' },
        stdio: ['ignore', 'pipe', 'pipe'],
      });
      serverProc.stdout.on('data', (d) => { if (process.env.VERBOSE_SERVER) process.stdout.write('[srv] ' + d); });
      serverProc.stderr.on('data', (d) => { if (process.env.VERBOSE_SERVER) process.stderr.write('[srv] ' + d); });
      serverProc.on('exit', (code) => { if (code && process.env.VERBOSE_SERVER) console.log('[srv] exited', code); });
      await waitHealth(BASE);
      console.log(`· 测试服务已启动：${BASE}（pid ${serverProc.pid}）`);
    } else {
      await waitHealth(BASE);
      console.log(`· 复用外部服务：${BASE}`);
    }

    // 重置为单点点组 [1] -> 目标键 F，简化双机时序
    const reset = await fetch(BASE + '/api/config', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dots: DEFAULT_DOTS, groups: [[0]] }),
    });
    check('前置：重置配置为点组 1（目标 F）', reset.ok, `HTTP ${reset.status}`);

    const launchOpts = {
      headless: true,
      args: ['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage', '--disable-gpu'],
      env: browserEnv(),
    };
    // 两台“电脑” = 两个独立浏览器进程
    sBrowser = await chromium.launch(launchOpts);
    tBrowser = await chromium.launch(launchOpts);
    sPage = await sBrowser.newPage({ viewport: { width: 1440, height: 1000 } });
    tPage = await tBrowser.newPage({ viewport: { width: 1440, height: 1000 } });

    const attachErrors = (label, page) => {
      page.on('pageerror', (err) => errors.push(`[${label}] pageerror: ${String(err && err.stack || err).slice(0, 300)}`));
      page.on('console', (msg) => {
        if (msg.type() === 'error') {
          const t = msg.text();
          if (!/favicon|Failed to load resource/i.test(t)) errors.push(`[${label}] console.error: ${t.slice(0, 300)}`);
        }
      });
    };
    attachErrors('student', sPage);
    attachErrors('teacher', tPage);

    // ---- 学生页：渲染 + 初始目标 F ----
    await sPage.goto(BASE + '/', { waitUntil: 'networkidle' });
    await sPage.waitForFunction(() => document.querySelectorAll('#dotRows .dot-row').length === 6);
    check('学生页标题', (await sPage.title()).includes('盲文并击键盘确认'), await sPage.title());
    check('初始引导目标为 F', JSON.stringify(await keyCaps(sPage)) === JSON.stringify(['F']),
      JSON.stringify(await keyCaps(sPage)));
    check('共享按钮初始禁用（未开始试按）', await sPage.$eval('#shareBtn', (b) => b.disabled));

    // ---- 开始试按 -> 发送本轮指导页 ----
    await sPage.click('#startBtn');
    await sPage.waitForFunction(() => !document.querySelector('#endBtn').disabled);
    await sPage.evaluate(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); });
    check('开始后共享按钮可用', !(await sPage.$eval('#shareBtn', (b) => b.disabled)));

    await sPage.click('#shareBtn');
    await sPage.waitForSelector('#shareBox:not([hidden])', { timeout: 6000 });
    const shareUrl1 = await sPage.$eval('#shareRoomUrl', (i) => i.value);
    const rid1 = (shareUrl1.match(/\/t\/([A-Za-z0-9]{4,32})/) || [])[1];
    check('学生生成老师端链接 /t/<room>', !!rid1 && shareUrl1.startsWith(BASE + '/t/'), shareUrl1);
    check('复制/打开控件齐全',
      !!(await sPage.$('#sharePanel [data-share-action="copy-url"]')) &&
      (await sPage.$eval('#shareOpenLink', (a) => a.href)) === shareUrl1);
    await shot(sPage, '00-student-share.png');

    // ---- 老师在另一台浏览器打开指导页 ----
    // 老师页会持续轮询房间，不能用 networkidle（永远有请求）
    await tPage.goto(`${BASE}/t/${rid1}`, { waitUntil: 'domcontentloaded' });
    await tPage.waitForFunction(() => {
      const p = document.querySelector('#guidePanel');
      return p && p.textContent.includes('点组 1') && p.textContent.includes('摆法 #0');
    }, null, { timeout: 8000 });
    check('老师页渲染本轮指导：点组 1 / F / 摆法 #0',
      (await textOf(tPage, '#guidePanel')).includes('F') &&
      (await tPage.$eval('#teacherApp', (el) => !el.hidden)));
    check('老师页房间徽章显示房间号', (await textOf(tPage, '#roomBadge')).includes(rid1));
    await shot(tPage, '00-teacher-guide.png');

    // ---- 学生按住 F，老师看到带 pressId 的实体键 ----
    await sPage.keyboard.down('f');
    await tPage.waitForSelector('button.held-key-btn[data-code="KeyF"]', { timeout: 9000 });
    const pressA = await tPage.$eval('button.held-key-btn[data-code="KeyF"]', (b) => b.dataset.press);
    check('老师实时看到学生按住 KeyF 且带按键实例', /^p.+-\d+$/.test(pressA), `pressId=${pressA}`);
    check('老师键帽按钮文案为“请松开 F”',
      (await textOf(tPage, 'button.held-key-btn[data-code="KeyF"]')).includes('请松开 F'));

    // ---- 场景一：正常提示 -> 显示 -> 松开 -> 已照做 ----
    await tPage.click('button.held-key-btn[data-code="KeyF"]');
    await tPage.waitForSelector('#openNudge[data-nudge-id="1"]', { timeout: 6000 });
    await sPage.waitForSelector('#nudgeBanner:not([hidden])[data-nudge-id="1"]', { timeout: 9000 });
    const bannerKey = await sPage.$eval('#nudgeKeyCap', (e) => e.textContent.trim());
    check('学生页亮出第 1 条「请松开」且键为 F', bannerKey === 'F', `key=${bannerKey}`);
    await shot(sPage, '01a-student-nudge-banner.png');
    await shot(tPage, '01a-teacher-shown.png');
    await waitNudgeDom(tPage, 1, 'shown');
    const shownText = await tPage.$eval('.nudge-item[data-nudge-id="1"]', (e) => e.textContent);
    check('老师端显示学生已看到（shown）', shownText.includes('学生已亮出提示'));
    const heldDisabledWhileOpen = await tPage.$eval('button.held-key-btn[data-code="KeyF"]', (b) => b.disabled);
    check('串行约束：提示未处理完时发送按钮禁用', heldDisabledWhileOpen === true);

    await sPage.keyboard.up('f');
    await waitNudgeDom(tPage, 1, 'complied');
    const compliedText = await tPage.$eval('.nudge-item[data-nudge-id="1"]', (e) => e.textContent);
    check('学生松开那次按键后老师端显示「已照做」', compliedText.includes('已照做'), compliedText.replace(/\s+/g, ' ').slice(0, 120));
    await sPage.waitForFunction(() => document.querySelector('#nudgeBanner').hidden === true, null, { timeout: 6000 });
    check('学生页提示横幅在照做后收起', await sPage.$eval('#nudgeBanner', (b) => b.hidden));
    await shot(tPage, '01-teacher-complied.png');
    await shot(sPage, '01-student-log.png');
    const roomAfter1 = await getRoom(rid1);
    check('服务端 nudge#1=complied 且指向 pressA',
      roomAfter1.nudges[0].status === 'complied' && roomAfter1.nudges[0].pressId === pressA);

    // ---- 场景二：同键新一轮按压（新 pressId），第二条正常闭环 ----
    await sPage.keyboard.down('f');
    await tPage.waitForFunction((oldPress) => {
      const b = document.querySelector('button.held-key-btn[data-code="KeyF"]');
      return !!(b && b.dataset.press && b.dataset.press !== oldPress);
    }, pressA, { timeout: 9000 });
    const pressB = await tPage.$eval('button.held-key-btn[data-code="KeyF"]', (b) => b.dataset.press);
    check('再次按下产生新的按键实例', pressB !== pressA, `${pressA} -> ${pressB}`);
    await tPage.click('button.held-key-btn[data-code="KeyF"]');
    await sPage.waitForSelector('#nudgeBanner:not([hidden])[data-nudge-id="2"]', { timeout: 9000 });
    await waitNudgeDom(tPage, 2, 'shown');
    await sPage.keyboard.up('f');
    await waitNudgeDom(tPage, 2, 'complied');
    check('第二条提示同样走通「已照做」',
      (await tPage.$eval('.nudge-item[data-nudge-id="2"]', (e) => e.textContent)).includes('已照做'));

    // ---- 场景三（关键）：松手 + 同键重按后，旧提示才到达 -> 已错过、不显示 ----
    await sPage.keyboard.down('f'); // 实例 C 按住
    await tPage.waitForFunction((oldPress) => {
      const b = document.querySelector('button.held-key-btn[data-code="KeyF"]');
      return !!(b && b.dataset.press && b.dataset.press !== oldPress);
    }, pressB, { timeout: 9000 });
    const pressC = await tPage.$eval('button.held-key-btn[data-code="KeyF"]', (b) => b.dataset.press);

    // 扣住学生页“含 sent 提示”的房间轮询响应，直到测试完成松手+重按
    let gateResolve = null;
    const gate = new Promise((res) => { gateResolve = res; });
    let holding = false;
    let armed = false;
    await sPage.route(/\/api\/rooms\/[A-Za-z0-9]{4,32}(?:\?|$)/, async (route) => {
      const u = route.request().url();
      if (!u.includes('role=student')) { await route.continue(); return; }
      try {
        const resp = await route.fetch();
        const body = await resp.text();
        if (armed && /"status":\s*"sent"/.test(body)) {
          holding = true;
          await gate; // 等测试把 C 松开、同键重按成 D 后再放行
          await route.fulfill({
            status: resp.status(),
            headers: { 'content-type': 'application/json; charset=utf-8' },
            body,
          });
        } else {
          await route.fulfill({
            status: resp.status(),
            headers: { 'content-type': 'application/json; charset=utf-8' },
            body,
          });
        }
      } catch (_) {
        try { await route.continue(); } catch (_) { /* 已处理 */ }
      }
    });

    armed = true;
    await tPage.click('button.held-key-btn[data-code="KeyF"]'); // 老师点的是实例 C
    const holdT0 = Date.now();
    while (!holding && Date.now() - holdT0 < 9000) await sleep(50);
    check('路由已截获携带第 3 条 sent 的学生轮询响应', holding, '旧提示尚未投递到学生页');

    // 学生先松开 C，再按下同一个 F（新实例 D）
    await sPage.keyboard.up('f');
    await sleep(180);
    await sPage.keyboard.down('f');
    await tPage.waitForFunction((oldPress) => {
      const b = document.querySelector('button.held-key-btn[data-code="KeyF"]');
      return !!(b && b.dataset.press && b.dataset.press !== oldPress);
    }, pressC, { timeout: 9000 });
    const pressD = await tPage.$eval('button.held-key-btn[data-code="KeyF"]', (b) => b.dataset.press);
    check('松手后同键重按得到新实例 D（与老师点的 C 不同）', pressD !== pressC, `${pressC} -> ${pressD}`);

    gateResolve(); // 放行旧提示
    await waitNudgeDom(tPage, 3, 'missed');
    const missText = await tPage.$eval('.nudge-item[data-nudge-id="3"]', (e) => e.textContent);
    check('老师端对旧提示显示「已错过」', missText.includes('已错过'), missText.replace(/\s+/g, ' ').slice(0, 140));
    const roomMiss = await getRoom(rid1);
    const n3 = roomMiss.nudges.find((n) => n.id === 3);
    check('服务端 nudge#3=missed 且仍记录旧实例 C',
      n3.status === 'missed' && n3.pressId === pressC, JSON.stringify({ status: n3.status, pressId: n3.pressId, pressC }));
    const currentPress = (roomMiss.presence.held.find((h) => h.code === 'KeyF') || {}).pressId;
    check('服务端当前按住的是重按后的实例 D', currentPress === pressD, `current=${currentPress} D=${pressD}`);
    await sleep(600); // 给学生页轮询/渲染留时间，确认没有亮横幅
    const banner3 = await sPage.$eval('#nudgeBanner', (b) => ({ hidden: b.hidden, id: b.dataset.nudgeId || null }));
    check('学生页对已错过的旧提示不显示横幅', banner3.hidden === true && banner3.id !== '3', JSON.stringify(banner3));
    const chip3 = await sPage.$eval('.nudge-chip[data-nudge-id="3"]', (e) => e.textContent);
    check('学生页共享记录同步为「已错过」', chip3.includes('已错过'), chip3);
    await shot(tPage, '03-teacher-missed-repress.png');
    await shot(sPage, '03-student-missed-log.png');

    // ---- 场景四：失焦作废 -> 未完成提示收起为「已收起」 ----
    // 当前 F 由实例 D 按住；老师再发第 4 条并让学生亮出来
    await tPage.click('button.held-key-btn[data-code="KeyF"]');
    await sPage.waitForSelector('#nudgeBanner:not([hidden])[data-nudge-id="4"]', { timeout: 9000 });
    await waitNudgeDom(tPage, 4, 'shown');
    await sPage.evaluate(() => window.dispatchEvent(new FocusEvent('blur')));
    await sPage.waitForFunction(() => {
      const b = document.querySelector('#resultBanner');
      return !!(b && b.textContent.includes('本轮已作废'));
    }, null, { timeout: 9000 });
    await waitNudgeDom(tPage, 4, 'dismissed');
    const disText = await tPage.$eval('.nudge-item[data-nudge-id="4"]', (e) => e.textContent);
    check('失焦后老师端未完成提示显示「已收起」', disText.includes('已收起'), disText.replace(/\s+/g, ' ').slice(0, 120));
    await sPage.waitForFunction(() => document.querySelector('#nudgeBanner').hidden === true, null, { timeout: 6000 });
    check('学生页横幅随作废收起', await sPage.$eval('#nudgeBanner', (b) => b.hidden));
    const roomVoid = await getRoom(rid1);
    check('服务端房间 roundActive=false 且原因 void，n4=dismissed',
      roomVoid.roundActive === false && roomVoid.roundEndReason === 'void' &&
      roomVoid.nudges.find((n) => n.id === 4).status === 'dismissed');
    await shot(tPage, '04-teacher-dismissed-void.png');
    await sPage.keyboard.up('f').catch(() => {});

    // ---- 场景五：下一轮用新的指导页（新房间），新链接里正常闭环 ----
    await sPage.waitForFunction(() => !document.querySelector('#startBtn').disabled, null, { timeout: 9000 });
    await sPage.click('#startBtn');
    await sPage.waitForFunction(() => !document.querySelector('#endBtn').disabled);
    await sPage.waitForFunction(() => document.querySelector('#shareBox').hidden === true, null, { timeout: 4000 });
    check('新一轮开始后旧共享面板收起、等待重新发送', true);
    await sPage.click('#shareBtn');
    await sPage.waitForSelector('#shareBox:not([hidden])', { timeout: 6000 });
    const shareUrl2 = await sPage.$eval('#shareRoomUrl', (i) => i.value);
    const rid2 = (shareUrl2.match(/\/t\/([A-Za-z0-9]{4,32})/) || [])[1];
    check('下一轮生成【新房间号/新指导页】', !!rid2 && rid2 !== rid1, `${rid1} -> ${rid2}`);

    await tPage.goto(`${BASE}/t/${rid2}`, { waitUntil: 'domcontentloaded' });
    await tPage.waitForFunction((id) => (document.querySelector('#roomBadge') || {}).textContent.includes(id), rid2, { timeout: 8000 });
    check('老师浏览器打开新一轮指导页（新房间）', (await textOf(tPage, '#guidePanel')).includes('点组 1'));
    const oldRoom = await getRoom(rid1);
    check('旧房间保持已结束（不串轮）', oldRoom.roundActive === false);

    await sPage.keyboard.down('f');
    await tPage.waitForSelector('button.held-key-btn[data-code="KeyF"]', { timeout: 9000 });
    await tPage.click('button.held-key-btn[data-code="KeyF"]');
    await sPage.waitForSelector('#nudgeBanner:not([hidden])[data-nudge-id="1"]', { timeout: 9000 });
    await waitNudgeDom(tPage, 1, 'shown');
    await sPage.keyboard.up('f');
    await waitNudgeDom(tPage, 1, 'complied');
    check('新指导页房间内正常提示闭环为「已照做」',
      (await tPage.$eval('.nudge-item[data-nudge-id="1"]', (e) => e.textContent)).includes('已照做'));
    await shot(tPage, '05-new-round-room-comply.png');
    await shot(sPage, '05-student-new-round.png');

    // ---- 双浏览器无脚本错误 ----
    await sleep(400);
    check('两个浏览器均无 pageerror / 脚本错误', errors.length === 0, errors.join(' || ').slice(0, 400));
  } catch (err) {
    check('E2E 协作脚本异常', false, String(err && err.stack || err).slice(0, 600));
    try { await shot(sPage, '99-collab-error-student.png'); } catch (_) {}
    try { await shot(tPage, '99-collab-error-teacher.png'); } catch (_) {}
  } finally {
    try { await sBrowser.close(); } catch (_) {}
    try { await tBrowser.close(); } catch (_) {}
    if (serverProc) {
      try { serverProc.kill('SIGTERM'); } catch (_) {}
      await sleep(300);
      try { process.kill(serverProc.pid, 'SIGKILL'); } catch (_) {}
    }
  }

  const failed = checks.filter((c) => !c.ok);
  console.log('\n================ 双机协作 E2E 汇总 ================');
  console.log(`共 ${checks.length} 项，通过 ${checks.length - failed.length}，失败 ${failed.length}`);
  if (failed.length) {
    console.log('失败项：');
    failed.forEach((c) => console.log(` - ${c.name} :: ${c.detail}`));
    process.exit(1);
  }
  console.log('COLLAB_E2E_ALL_PASS');
  process.exit(0);
})();
