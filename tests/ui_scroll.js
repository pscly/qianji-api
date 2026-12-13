const { chromium } = require('playwright-core');
const path = require('path');
const BASE = process.env.QJ_BASE || 'http://127.0.0.1:50012';
let pass = 0, fail = 0; const bad = [];
function ok(c, n, x) { if (c) { pass++; console.log('  ✓ ' + n); } else { fail++; bad.push(n + (x ? ' :: ' + x : '')); console.log('  ✗ ' + n + (x ? ' :: ' + x : '')); } }
(async () => {
  const b = await chromium.launch({ executablePath: process.env.QJ_CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'] });
  const p = await b.newPage({ viewport: { width: 1440, height: 900 } });
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  p.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  await p.goto(BASE + '/#ai', { waitUntil: 'networkidle' });
  await p.waitForTimeout(1600);
  await p.fill('#aiInput', '详细分析我最近三个月的支出结构，给 5 条具体建议，每条都说明依据');
  await p.press('#aiInput', 'Enter');

  const m = '#aiMessages';
  // 等到有正文
  await p.waitForFunction(() => {
    const el = document.querySelector('#aiMessages');
    const bubbles = document.querySelectorAll('#aiMessages .msg.assistant .md');
    const last = bubbles[bubbles.length - 1];
    return el && el.scrollHeight - el.clientHeight > 320 && last && last.innerText.length > 260;
  }, { timeout: 120000 }).catch(() => {});
  const followBefore = await p.evaluate(() => {
    const el = document.querySelector('#aiMessages');
    return { top: el.scrollTop, bottomGap: el.scrollHeight - el.scrollTop - el.clientHeight };
  });
  ok(followBefore.bottomGap < 80, '流式过程中默认跟随到底部', JSON.stringify(followBefore));

  // 往上翻 400px
  await p.evaluate(() => {
    const el = document.querySelector('#aiMessages');
    el.scrollTop = Math.max(0, el.scrollHeight - el.clientHeight - 300);
  });
  await p.waitForTimeout(400);
  const startTop = await p.evaluate(() => document.querySelector('#aiMessages').scrollTop);
  const samples = [];
  for (let i = 0; i < 8; i++) {
    await p.waitForTimeout(300);
    samples.push(await p.evaluate(() => document.querySelector('#aiMessages').scrollTop));
  }
  const drift = Math.max(...samples.map(v => Math.abs(v - startTop)));
  ok(drift <= 4, '用户上翻后流式不再抢滚动', 'drift=' + drift + ' samples=' + JSON.stringify(samples.slice(0, 4)));
  ok(await p.locator('#btnAiJump').isVisible(), '上翻后出现「回到底部」按钮');
  const jumpText = await p.locator('#btnAiJump').innerText();
  ok(/回到底部/.test(jumpText), '按钮文案正常', jumpText.replace(/\n/g, ' '));
  await p.screenshot({ path: path.join(__dirname, 'shots', 'scroll-up.png') });

  // 点回到底部
  await p.click('#btnAiJump');
  await p.waitForTimeout(900);
  const after = await p.evaluate(() => {
    const el = document.querySelector('#aiMessages');
    return { gap: el.scrollHeight - el.scrollTop - el.clientHeight, btn: !document.querySelector('#btnAiJump').hidden };
  });
  ok(after.gap < 40, '点击后回到底部', JSON.stringify(after));
  ok(after.btn === false, '回到底部后按钮隐藏');

  // 结束
  await p.waitForFunction(() => !document.querySelector('#aiMessages .pending'), { timeout: 180000 }).catch(() => {});
  await p.screenshot({ path: path.join(__dirname, 'shots', 'scroll-done.png') });
  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fail} 失败${fail ? '\n - ' + bad.join('\n - ') : ''}`);
  await b.close();
  process.exit(fail ? 1 : 0);
})();
