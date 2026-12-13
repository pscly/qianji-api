/**
 * 支出构成（环形图）与净资产（迷你曲线）：卡内 tooltip、读数行、悬停出数、点击下钻、重绘自愈。
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_donut_spark.js
 */
const { chromium } = require('playwright-core');
const path = require('path');
const BASE = process.env.QJ_BASE || 'http://127.0.0.1:50012';
let pass = 0, fail = 0; const bad = [];
const ok = (c, n, x) => { if (c) { pass++; console.log('  ✓ ' + n); } else { fail++; bad.push(n + (x ? ' :: ' + x : '')); console.log('  ✗ ' + n + (x ? ' :: ' + x : '')); } };
(async () => {
  const b = await chromium.launch({ executablePath: process.env.QJ_CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'] });
  const p = await b.newPage({ viewport: { width: 1440, height: 980 } });
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  p.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  await p.goto(BASE + '/#overview', { waitUntil: 'networkidle' });
  await p.waitForTimeout(2500);

  const state = () => p.evaluate(() => {
    const t = document.querySelector('.chart-tip-local.is-show');
    const ros = Array.from(document.querySelectorAll('.chart-readout')).map(r => ({ for: r.dataset.for, text: r.textContent.replace(/\s+/g, ' ').trim(), active: r.classList.contains('is-active') }));
    return { tip: t ? { text: t.innerText.replace(/\s+/g, ' ').trim(), for: t.dataset.for } : null, ros };
  });

  // 环形图：环带
  const db = await p.locator('#ovDonut').boundingBox();
  await p.mouse.move(db.x + db.width * 0.5, db.y + 8);
  await p.waitForTimeout(320);
  let st = await state();
  const donutRo = st.ros.find(r => r.for === 'ovDonut');
  ok(donutRo && /%/.test(donutRo.text), '环形图环带在读数行出占比', JSON.stringify(donutRo));
  ok(st.ros.some(r => r.for === 'ovDonut'), '环形图有读数行', JSON.stringify(st.ros.map(r => r.for)));
  await p.screenshot({ path: path.join(__dirname, 'shots', 'donut-hover.png') });

  // 环形图：中心
  await p.mouse.move(db.x + db.width * 0.5, db.y + db.height * 0.5);
  await p.waitForTimeout(320);
  st = await state();
  const centerRo = st.ros.find(r => r.for === 'ovDonut');
  ok(centerRo && /合计/.test(centerRo.text), '环形图中心在读数行出合计', JSON.stringify(centerRo));

  // 环形图：边缘角落
  await p.mouse.move(db.x + 3, db.y + db.height - 3);
  await p.waitForTimeout(300);
  st = await state();
  const cornerRo = (await state()).ros.find(r => r.for === 'ovDonut');
  ok(cornerRo && cornerRo.text.length > 0, '环形图角落也有数据', JSON.stringify(cornerRo));

  // 净资产迷你曲线
  const sb = await p.locator('#ovSpark').boundingBox();
  await p.mouse.move(sb.x + sb.width * 0.45, sb.y + sb.height * 0.5);
  await p.waitForTimeout(320);
  st = await state();
  ok(st.tip && /¥/.test(st.tip.text), '净资产曲线出金额', JSON.stringify(st.tip));
  ok(st.ros.some(r => r.for === 'ovSpark'), '净资产曲线有读数行');
  await p.screenshot({ path: path.join(__dirname, 'shots', 'spark-hover.png') });

  // 重绘自愈：触发整页重绘（resize 会重跑 overview 渲染），指针保持在曲线上不动
  await p.mouse.move(sb.x + sb.width * 0.6, sb.y + sb.height * 0.5);
  await p.waitForTimeout(300);
  const beforeRedraw = await state();
  await p.evaluate(() => window.QJ.loadOverview());
  await p.waitForTimeout(1800);
  st = await state();
  ok(beforeRedraw.tip && beforeRedraw.tip.for === 'ovSpark', '重绘前已在曲线上出数', JSON.stringify(beforeRedraw.tip));
  ok(st.tip && st.tip.for === 'ovSpark', '迷你曲线重绘后指针不动仍有数据', JSON.stringify(st.tip));
  const sb2 = await p.locator('#ovSpark').boundingBox();

  // 点击下钻
  await p.mouse.move(sb2.x + sb2.width * 0.6, sb2.y + sb2.height * 0.5);
  await p.waitForTimeout(150);
  await p.mouse.click(sb2.x + sb2.width * 0.6, sb2.y + sb2.height * 0.5);
  await p.waitForTimeout(1400);
  const drill = await p.evaluate(() => ({ bills: !document.querySelector('#view-bills').hidden, since: document.querySelector('#fSince').value, until: document.querySelector('#fUntil').value }));
  ok(drill.bills && /^\d{4}-\d{2}-01$/.test(drill.since), '点曲线下钻到该月账单', JSON.stringify(drill));

  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fail} 失败${fail ? '\n - ' + bad.join('\n - ') : ''}`);
  await b.close();
  process.exit(fail ? 1 : 0);
})();
