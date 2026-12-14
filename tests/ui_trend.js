/**
 * 概览趋势范围与粒度切换：本周 / 本月 / 近 3 月 / 今年 / 近 12 月，按日 / 周 / 月聚合，悬停出数、点击看明细。
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_trend.js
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
  const tip = () => page.evaluate(() => {
    const t = document.querySelector('.chart-tip-local.is-show[data-for="ovTrend"]')
      || document.querySelector('#chart-tip.is-show')
      || Array.from(document.querySelectorAll('.chart-tip-local.is-show'))[0];
    return t ? { text: t.innerText.replace(/\s+/g, ' ').trim(), visible: true } : { text: '', visible: false };
  });

  await page.goto(BASE + '/', { waitUntil: 'networkidle' });
  await page.waitForTimeout(2400);

  const spans = [
    // 4.7.1 起区间截到今天：本周 1–7 根、本月 1–31 根、近 3 月约 60–92 根
    ['week', '本周', 1, 'day'],
    ['month', '本月', 7, 'day'],
    ['quarter', '近 3 月', 30, 'day'],
    ['year', '今年', 12, 'week'],
    ['year12', '近 12 月', 12, 'month'],
  ];

  for (const [span, title, expectBars, kind] of spans) {
    await page.click(`#ovTrendRange button[data-span="${span}"]`);
    await page.waitForTimeout(1000);
    // 统一到该档的默认粒度，保证断言稳定
    await page.evaluate((g) => {
      const btn = document.querySelector(`#ovTrendGran button[data-gran="${g}"]`);
      if (btn && !btn.classList.contains('hidden')) btn.click();
    }, kind === 'day' ? 'day' : (kind === 'week' ? 'week' : 'month'));
    await page.waitForTimeout(1100);
    const info = await page.evaluate(() => ({
      title: document.querySelector('#ovTrendTitle').textContent,
      bars: document.querySelectorAll('#ovTrend svg rect.chart-bar').length,
      hits: document.querySelectorAll('#ovTrend .chart-hit').length,
      on: document.querySelector('#ovTrendRange button.on').dataset.span,
    }));
    ok(info.title.includes(title.replace('趋势', '')), `${span}：标题切换为「${title}」`, info.title);
    ok(info.on === span, `${span}：按钮选中态正确`);
    ok(info.bars >= expectBars, `${span}：柱子数量合理`, 'bars=' + info.bars + ' expect>=' + expectBars);

    // 悬停出数据
    const box = await page.locator('#ovTrend svg').boundingBox();
    await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * 0.6);
    await page.waitForTimeout(320);
    const t = await tip();
    ok(t.visible && /支出/.test(t.text) && /¥/.test(t.text), `${span}：悬停显示支出金额`, t.text.slice(0, 50));

    // 点击下钻，命中范围要和粒度一致
    await page.mouse.click(box.x + box.width * 0.6, box.y + box.height * 0.6);
    await page.waitForTimeout(1400);
    const d = await page.evaluate(() => ({
      bills: !document.querySelector('#view-bills').hidden,
      since: document.querySelector('#fSince').value,
      until: document.querySelector('#fUntil').value,
      rows: document.querySelectorAll('#billBody tr').length,
    }));
    ok(d.bills, `${span}：点击进入账单页`);
    if (kind === 'day') ok(d.since && d.since === d.until, `${span}：筛选为单日`, JSON.stringify({ since: d.since, until: d.until }));
    if (kind === 'week') ok(d.since && d.until && d.since !== d.until, `${span}：筛选为一周区间`, JSON.stringify({ since: d.since, until: d.until }));
    if (kind === 'month') ok(/^\d{4}-\d{2}-01$/.test(d.since) && /-31$|-30$|-28$|-29$/.test(d.until), `${span}：筛选为整月`, JSON.stringify({ since: d.since, until: d.until }));

    // 回到概览继续下一轮
    await page.click('.nav-item[data-view="overview"]');
    await page.waitForTimeout(1500);
  }

  /* 选择会被记住 */
  await page.click('#ovTrendRange button[data-span="month"]');
  await page.waitForTimeout(800);
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForTimeout(2200);
  const kept = await page.evaluate(() => ({
    span: document.querySelector('#ovTrendRange button.on').dataset.span,
    title: document.querySelector('#ovTrendTitle').textContent,
  }));
  ok(kept.span === 'month' && kept.title === '本月', '刷新后仍是上次选的范围', JSON.stringify(kept));
  await page.screenshot({ path: path.join(__dirname, 'shots', 'trend-month.png') });

  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
