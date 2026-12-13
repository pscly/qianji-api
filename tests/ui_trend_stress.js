/**
 * 趋势卡压力验收：重绘后不移动指针、四档多点覆盖、读数行、下钻、窄屏。
 */
const { chromium } = require('playwright-core');
const BASE = process.env.QJ_BASE || 'http://127.0.0.1:50012';
let pass = 0, fail = 0; const bad = [];
const ok = (c, n, x) => { if (c) { pass++; console.log('  ✓ ' + n); } else { fail++; bad.push(n + (x ? ' :: ' + x : '')); console.log('  ✗ ' + n + (x ? ' :: ' + x : '')); } };

(async () => {
  const b = await chromium.launch({ executablePath: process.env.QJ_CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'] });
  const ctx = await b.newContext({ viewport: { width: 1440, height: 980 } });
  const p = await ctx.newPage();
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  p.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  await p.goto(BASE + '/#overview', { waitUntil: 'networkidle' });
  await p.waitForTimeout(2400);

  // 1) 切换后不移动指针（模拟「鼠标已经在图上，图被重绘」）
  await p.click('#ovTrendRange button[data-span="month"]');
  await p.waitForTimeout(1400);
  const box = await p.locator('#ovTrend').boundingBox();
  await p.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.55);
  await p.waitForTimeout(250);
  const before = await p.evaluate(() => !!(document.querySelector('.chart-tip-local.is-show') || document.querySelector('#chart-tip.is-show')));
  ok(before, '近一月：悬停立即出数据');

  // 强制重绘（切换再切回），指针保持不动
  await p.evaluate(() => { document.querySelector('#ovTrendRange button[data-span="quarter"]').click(); });
  await p.waitForTimeout(1200);
  await p.evaluate(() => { document.querySelector('#ovTrendRange button[data-span="month"]').click(); });
  await p.waitForTimeout(1400);
  const afterRedraw = await p.evaluate(() => ({
    tip: !!(document.querySelector('.chart-tip-local.is-show') || document.querySelector('#chart-tip.is-show')),
    readout: (document.querySelector('.chart-readout[data-for="ovTrend"]')?.textContent || '').trim(),
    ready: document.querySelector('#ovTrend')?.dataset.chartReady,
  }));
  ok(afterRedraw.tip || afterRedraw.readout.length > 0, '重绘后指针不动也有数据', JSON.stringify(afterRedraw));
  ok(afterRedraw.ready === '1', '容器标记 chart-ready', String(afterRedraw.ready));

  // 2) 网格覆盖：4 档 × 12 点
  for (const span of ['week', 'month', 'quarter', 'year']) {
    await p.click(`#ovTrendRange button[data-span="${span}"]`);
    await p.waitForTimeout(1100);
    const bx = await p.locator('#ovTrend').boundingBox();
    let hit = 0, total = 0;
    for (const fy of [0.12, 0.45, 0.75, 0.95]) {
      for (const fx of [0.02, 0.25, 0.5, 0.75, 0.98]) {
        total++;
        await p.mouse.move(bx.x + bx.width * fx, bx.y + bx.height * fy);
        await p.waitForTimeout(60);
        const shown = await p.evaluate(() => {
          const t = document.querySelector('.chart-tip-local.is-show') || document.querySelector('#chart-tip.is-show');
          return !!t && t.innerText.trim().length > 0;
        });
        if (shown) hit++;
      }
    }
    ok(hit === total, `${span}：20 点全部命中`, `${hit}/${total}`);
  }

  // 3) 读数行在离开后回到汇总
  await p.click('#ovTrendRange button[data-span="month"]');
  await p.waitForTimeout(1100);
  const b3 = await p.locator('#ovTrend').boundingBox();
  await p.mouse.move(b3.x + b3.width * 0.4, b3.y + b3.height * 0.5);
  await p.waitForTimeout(220);
  const hoverText = await p.evaluate(() => (document.querySelector('.chart-readout[data-for="ovTrend"]')?.textContent || '').trim());
  await p.mouse.move(10, 10);
  await p.waitForTimeout(300);
  const idleText = await p.evaluate(() => (document.querySelector('.chart-readout[data-for="ovTrend"]')?.textContent || '').trim());
  ok(hoverText.length > 0 && hoverText !== idleText, '读数行随悬停更新', `${hoverText.slice(0, 40)} | ${idleText.slice(0, 40)}`);

  // 4) 点击仍能下钻
  await p.mouse.move(b3.x + b3.width * 0.6, b3.y + b3.height * 0.5);
  await p.waitForTimeout(120);
  await p.mouse.click(b3.x + b3.width * 0.6, b3.y + b3.height * 0.5);
  await p.waitForTimeout(1400);
  ok(await p.evaluate(() => !document.querySelector('#view-bills').hidden), '点击仍下钻到账单');

  // 5) 极端窄屏（不给横向溢出，也不丢交互）
  const m = await b.newPage({ viewport: { width: 420, height: 900 } });
  await m.goto(BASE + '/#overview', { waitUntil: 'networkidle' });
  await m.waitForTimeout(2200);
  await m.click('#ovTrendRange button[data-span="month"]');
  await m.waitForTimeout(1200);
  const mb = await m.locator('#ovTrend').boundingBox();
  await m.touchscreen.tap(mb.x + mb.width * 0.5, mb.y + mb.height * 0.5).catch(() => {});
  await m.waitForTimeout(300);
  const mTip = await m.evaluate(() => {
    const t = document.querySelector('#chart-tip');
    const ro = document.querySelector('.chart-readout[data-for="ovTrend"]');
    return { tip: !!t && t.classList.contains('is-show'), readout: (ro?.textContent || '').trim() };
  });
  ok(mTip.tip || mTip.readout.length > 0, '窄屏轻触也有数据', JSON.stringify(mTip));
  const of = await m.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  ok(of <= 2, '窄屏无横向溢出', 'overflow=' + of);

  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fail} 失败${fail ? '\n - ' + bad.join('\n - ') : ''}`);
  await b.close();
  process.exit(fail ? 1 : 0);
})();
