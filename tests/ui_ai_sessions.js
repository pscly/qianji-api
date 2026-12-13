/**
 * AI 多会话回归：
 *  1) 发问后切走，回复继续生成；侧栏出现状态点（生成中脉冲 → 完成常亮），回到 AI 页后消失
 *  2) 一个会话生成中，可以新建另一个会话继续问，两边互不干扰
 *  3) 切回还在生成的会话，内容已经接着写了
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_ai_sessions.js
 */
const { chromium } = require('playwright-core');
const path = require('path');

const BASE = process.env.QJ_BASE || 'http://127.0.0.1:50012';
const CHROME = process.env.QJ_CHROME || '/usr/bin/google-chrome';
let pass = 0; const fails = [];
function ok(c, name, extra) {
  if (c) { pass++; console.log('  ✓ ' + name); }
  else { fails.push(name + (extra ? ' :: ' + extra : '')); console.log('  ✗ ' + name + (extra ? ' :: ' + extra : '')); }
}

(async () => {
  const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 } });
  const errs = [];
  page.on('pageerror', (e) => errs.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });

  const badge = () => page.evaluate(() => {
    const d = document.querySelector('#aiNavDot');
    if (!d) return { hidden: true };
    return { hidden: d.hidden, run: d.classList.contains('is-run'), done: d.classList.contains('is-done'), title: d.title };
  });
  const sessions = () => page.evaluate(() => (window.AI && window.AI.sessions ? window.AI.sessions() : []));

  await page.goto(BASE + '/#ai', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1800);

  /* 1) 发问后马上切走 */
  await page.fill('#aiInput', '用三句话说明我本月支出结构，然后给一条建议');
  await page.press('#aiInput', 'Enter');
  await page.waitForTimeout(900);
  ok((await sessions()).some((s) => s.running), '发问后会话进入生成态', JSON.stringify(await sessions()));

  await page.click('.nav-item[data-view="overview"]');
  await page.waitForTimeout(600);
  let b = await badge();
  ok(!b.hidden && b.run, '切走后侧栏出现「生成中」状态点', JSON.stringify(b));
  ok((await page.title()).startsWith('●'), '页面标题带生成中标记', await page.title());

  // 气泡数在切换前后都是 2（user + 正在写的 assistant），所以用正文长度衡量是否还在写
  const textBefore = await page.evaluate(() => {
    const b = document.querySelectorAll('#aiMessages .msg.assistant .md');
    return b.length ? b[b.length - 1].innerText.length : 0;
  });

  /* 等它自己跑完（不回到 AI 页） */
  await page.waitForFunction(() => {
    const list = window.AI && window.AI.sessions ? window.AI.sessions() : [];
    return list.length > 0 && list.every((s) => !s.running);
  }, { timeout: 180000 }).catch(() => {});
  await page.waitForTimeout(400);
  b = await badge();
  ok(!b.hidden && b.done && !b.run, '完成且未读时状态点常亮', JSON.stringify(b));
  const textAfter = await page.evaluate(() => {
    const streams = document.querySelectorAll('.chat-stream');
    let best = 0;
    streams.forEach((s) => {
      const b = s.querySelectorAll('.msg.assistant .md');
      if (b.length) best = Math.max(best, b[b.length - 1].innerText.length);
    });
    return best;
  });
  ok(textAfter > textBefore + 20, '切走后回复继续写进了该会话',
    `before=${textBefore} after=${textAfter}`);

  /* 回到 AI 页 → 点消失、内容在 */
  await page.click('.nav-item[data-view="ai"]');
  await page.waitForTimeout(900);
  b = await badge();
  ok(b.hidden, '回到 AI 页后状态点消失', JSON.stringify(b));
  const visible = await page.evaluate(() => {
    const box = document.querySelector('#aiMessages');
    const last = box.querySelectorAll('.msg.assistant .md');
    return {
      msgs: box.querySelectorAll('.msg').length,
      lastLen: last.length ? last[last.length - 1].innerText.length : 0,
      text: box.innerText.slice(-120),
    };
  });
  ok(visible.msgs >= 2 && visible.lastLen > 20, '回到 AI 页能看到完整对话（含后台写完的正文）',
    JSON.stringify({ msgs: visible.msgs, lastLen: visible.lastLen }));
  await page.screenshot({ path: path.join(__dirname, 'shots', 'ai-background-done.png') });

  /* 2) 两个会话并行 */
  await page.fill('#aiInput', '再详细分析三个月的趋势，给五条建议');
  await page.press('#aiInput', 'Enter');
  await page.waitForTimeout(900);
  const runningA = (await sessions()).some((s) => s.running);
  ok(runningA, '会话 A 正在生成');

  await page.click('#btnAiNew');
  await page.waitForTimeout(500);
  const emptyNew = await page.evaluate(() => document.querySelectorAll('#aiMessages .msg').length);
  ok(emptyNew === 0, '新会话是干净的（没有串台）', 'msgs=' + emptyNew);

  await page.fill('#aiInput', '预算还剩多少？一句话');
  await page.press('#aiInput', 'Enter');
  await page.waitForTimeout(1200);
  const both = await sessions();
  ok(both.filter((s) => s.running).length >= 1, '新会话也能立即发问（不被 A 阻塞）', JSON.stringify(both));

  /* 等两个都结束 */
  await page.waitForFunction(() => {
    const list = window.AI && window.AI.sessions ? window.AI.sessions() : [];
    return list.length >= 2 && list.every((s) => !s.running);
  }, { timeout: 240000 }).catch(() => {});
  await page.waitForTimeout(400);
  const final = await sessions();
  ok(final.length >= 2, '内存里保留两个独立会话', JSON.stringify(final));
  ok(final.every((s) => s.cid), '两个会话都拿到了正式 conversation_id', JSON.stringify(final.map((s) => s.cid)));
  ok(new Set(final.map((s) => s.cid)).size === final.length, '会话 id 互不重复');

  /* 切回旧会话，内容还在 */
  const firstCid = final[0].cid;
  await page.evaluate((cid) => {
    const item = Array.from(document.querySelectorAll('#aiHistoryList .history-item'))
      .find((el) => el.dataset.id === cid);
    if (item) item.click();
  }, firstCid);
  await page.waitForTimeout(1400);
  const back = await page.evaluate(() => ({
    msgs: document.querySelectorAll('#aiMessages .msg').length,
    active: window.AI.sessions().find((s) => s.key === window.QJ && null),
    text: document.querySelector('#aiMessages').innerText.slice(0, 60),
  }));
  ok(back.msgs >= 2, '切回历史会话内容仍在', 'msgs=' + back.msgs);

  await page.screenshot({ path: path.join(__dirname, 'shots', 'ai-two-sessions.png') });
  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
