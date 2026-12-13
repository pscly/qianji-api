/**
 * 图表交互回归：悬停出数（含环形图中心）、点击固定、点击下钻到账单。
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_charts.js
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

  // 趋势卡 4.6.1 起用卡内 .chart-tip-local；其它图仍用全局 #chart-tip
  const tip = () => page.evaluate(() => {
    const t = document.querySelector('.chart-tip-local.is-show') || document.querySelector('#chart-tip.is-show') || document.querySelector('#chart-tip');
    if (!t) return { text: '', visible: false, pinned: false };
    return {
      text: t.innerText.replace(/\s+/g, ' ').trim(),
      visible: t.classList.contains('is-show'),
      pinned: t.classList.contains('is-pinned'),
    };
  });
  const hover = async (sel, fx, fy) => {
    const loc = page.locator(sel);
    await loc.scrollIntoViewIfNeeded().catch(() => {});
    await page.waitForTimeout(200);
    const box = await loc.boundingBox();
    if (!box) return false;
    await page.mouse.move(box.x + box.width * fx, box.y + box.height * fy);
    await page.waitForTimeout(320);
    return true;
  };

  await page.goto(BASE + '/', { waitUntil: 'networkidle' });
  await page.waitForTimeout(2200);

  /* 趋势图悬停 */
  ok(await hover('#ovTrend svg', 0.55, 0.6), '趋势图可悬停');
  let t = await tip();
  ok(t.visible && /支出/.test(t.text) && /¥/.test(t.text), '趋势图显示支出金额', JSON.stringify(t));
  const cursor = await page.evaluate(() => getComputedStyle(document.querySelector('#ovTrend')).cursor);
  ok(cursor === 'pointer', '图表热区鼠标手型', cursor);

  /* 边缘悬停：坐标轴标签附近也要有数据（整块 svg 可交互） */
  ok(await hover('#ovTrend svg', 0.03, 0.96), '趋势图边缘可悬停');
  t = await tip();
  ok(t.visible && /支出/.test(t.text), '边缘悬停也显示数据', JSON.stringify(t));

  /* 环形图中心（以前是死区） */
  ok(await hover('#ovDonut svg', 0.5, 0.5), '环形图中心可悬停');
  const centerText = await page.evaluate(() => {
    const ro = document.querySelector('.chart-readout[data-for="ovDonut"]');
    return ro ? ro.textContent.replace(/\s+/g, ' ').trim() : '';
  });
  ok(/合计/.test(centerText) && /支出/.test(centerText), '环形图中心显示合计', centerText);
  await page.screenshot({ path: path.join(__dirname, 'shots', 'chart-donut-center.png') });

  /* 环形图左上角空白（也应有合计） */
  ok(await hover('#ovDonut svg', 0.12, 0.12), '环形图角落可悬停');
  const cornerText = await page.evaluate(() => {
    const ro = document.querySelector('.chart-readout[data-for="ovDonut"]');
    return ro ? ro.textContent.replace(/\s+/g, ' ').trim() : '';
  });
  ok(/合计/.test(cornerText), '环形图空白区显示合计', cornerText);

  /* 环形图环带 */
  ok(await hover('#ovDonut svg', 0.92, 0.5), '环形图环带可悬停');
  const ringReadout = await page.evaluate(() => {
    const ro = document.querySelector('.chart-readout[data-for="ovDonut"]');
    return ro ? ro.textContent.replace(/\s+/g, ' ').trim() : '';
  });
  ok(/%/.test(ringReadout), '环形图环带显示占比', ringReadout);

  /* 点趋势柱下钻到账单 */
  await hover('#ovTrend svg', 0.55, 0.6);
  await page.mouse.click(
    (await page.locator('#ovTrend svg').boundingBox()).x + (await page.locator('#ovTrend svg').boundingBox()).width * 0.55,
    (await page.locator('#ovTrend svg').boundingBox()).y + (await page.locator('#ovTrend svg').boundingBox()).height * 0.6,
  );
  await page.waitForTimeout(1500);
  const drill = await page.evaluate(() => ({
    bills: !document.querySelector('#view-bills').hidden,
    since: document.querySelector('#fSince').value,
    until: document.querySelector('#fUntil').value,
    rows: document.querySelectorAll('#billBody tr').length,
    tip: !!(document.querySelector('.chart-tip-local.is-show') || document.querySelector('#chart-tip.is-show')),
  }));
  ok(drill.bills, '点趋势柱切到账单页');
  ok(/^\d{4}-\d{2}-01$/.test(drill.since) && /^\d{4}-\d{2}-\d{2}$/.test(drill.until), '自动带上整月日期筛选', JSON.stringify(drill));
  ok(drill.rows > 0, '下钻后有账单数据', 'rows=' + drill.rows);
  ok(!drill.tip, '下钻后 tooltip 自动收起');

  /* 点环形图分类下钻 */
  await page.click('.nav-item[data-view="overview"]');
  await page.waitForTimeout(1800);
  await hover('#ovDonut svg', 0.92, 0.5);
  const box = await page.locator('#ovDonut svg').boundingBox();
  await page.mouse.click(box.x + box.width * 0.92, box.y + box.height * 0.5);
  await page.waitForTimeout(1500);
  const cat = await page.evaluate(() => ({
    bills: !document.querySelector('#view-bills').hidden,
    cate: document.querySelector('#fCate').value,
  }));
  ok(cat.bills && cat.cate !== '', '点环形图分类带筛选下钻', JSON.stringify(cat));

  /* 预算节奏点某天下钻 */
  await page.click('.nav-item[data-view="budget"]');
  await page.waitForTimeout(1800);
  ok(await hover('#paceChart svg', 0.6, 0.5), '预算节奏可悬停');
  const pb = await page.locator('#paceChart svg').boundingBox();
  await page.mouse.click(pb.x + pb.width * 0.6, pb.y + pb.height * 0.5);
  await page.waitForTimeout(1500);
  const day = await page.evaluate(() => ({
    bills: !document.querySelector('#view-bills').hidden,
    since: document.querySelector('#fSince').value,
    until: document.querySelector('#fUntil').value,
  }));
  ok(day.bills && day.since === day.until && /^\d{4}-\d{2}-\d{2}$/.test(day.since), '点节奏曲线下钻到单日账单', JSON.stringify(day));

  /* 星期柱：点击固定，移开仍显示，点外部取消 */
  await page.click('.nav-item[data-view="analysis"]');
  await page.waitForTimeout(2000);
  await hover('#weekChart svg', 0.5, 0.82);
  const wb = await page.locator('#weekChart svg').boundingBox();
  await page.mouse.click(wb.x + wb.width * 0.5, wb.y + wb.height * 0.82);
  await page.waitForTimeout(400);
  await page.mouse.move(10, 10);
  await page.waitForTimeout(350);
  t = await tip();
  ok(t.visible && t.pinned && /周/.test(t.text), '点击后固定 tooltip，移开不消失', JSON.stringify(t));
  await page.screenshot({ path: path.join(__dirname, 'shots', 'chart-pinned.png') });
  await page.mouse.click(20, 300);
  await page.waitForTimeout(350);
  t = await tip();
  ok(!t.visible, '点图表外取消固定');

  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
