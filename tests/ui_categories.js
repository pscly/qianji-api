/**
 * 分类去重回归：跨账本同名分类在图表/下拉里只出现一次，且下钻能用整组 ID 过滤。
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_categories.js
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
const norm = (s) => String(s || '').replace(/\s*\(\d+\)\s*$/, '').trim();

(async () => {
  const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 } });
  const errs = [];
  page.on('pageerror', (e) => errs.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });

  /* 后端聚合去重（先打开同源页面再读接口） */
  const backend = await page.goto(BASE + '/#overview', { waitUntil: 'networkidle' }).then(() =>
    page.evaluate(async () => {
      const r = await fetch('/api/v1/stats/by-category?since=2026-01-01').then((x) => x.json());
      return r.items || [];
    }));
  const expNameCount = {};
  backend.filter((i) => i.type === 0).forEach((i) => { expNameCount[i.name] = (expNameCount[i.name] || 0) + 1; });
  ok(Object.values(expNameCount).every((v) => v === 1), '后端支出分类按名称唯一', JSON.stringify(Object.entries(expNameCount).filter(([, v]) => v > 1)));
  const merged = backend.filter((i) => (i.cateids || []).length > 1);
  ok(merged.length > 0, '存在跨账本合并的分类', 'merged=' + merged.length);

  await page.waitForTimeout(2200);

  /* 概览图例唯一 */
  const legend = await page.evaluate(() =>
    Array.from(document.querySelectorAll('#ovCatLegend .legend-row span')).map((s) => s.textContent.trim()));
  ok(legend.length > 0 && new Set(legend).size === legend.length, '概览分类图例无重复', JSON.stringify(legend));

  /* 分析页分类榜唯一 */
  await page.click('.nav-item[data-view="analysis"]');
  await page.waitForTimeout(2000);
  const bars = await page.evaluate(() =>
    Array.from(document.querySelectorAll('#catBars .bar-name')).map((s) => s.textContent.trim()));
  ok(bars.length > 0 && new Set(bars).size === bars.length, '分析页分类榜无重复', JSON.stringify(bars.slice(0, 8)));

  /* 下拉里按名称唯一，且带 (n) 标记 */
  await page.click('.nav-item[data-view="bills"]');
  await page.waitForTimeout(1200);
  await page.click('#btnAdvanced');
  await page.waitForTimeout(300);
  const opts = await page.evaluate(() =>
    Array.from(document.querySelectorAll('#fCate option')).slice(1).map((o) => ({ v: o.value, t: o.textContent.trim() })));
  // 展示名唯一：同名但类型不同的分类会带「（收入）」后缀，属于有意区分而不是重复
  const names = opts.map((o) => norm(o.t));
  ok(new Set(names).size === names.length, '分类下拉按名称唯一（收入同名加后缀区分）',
    JSON.stringify(names.filter((n, i) => names.indexOf(n) !== i)));
  const incomeLabel = opts.find((o) => /（收入）/.test(o.t));
  ok(!incomeLabel || /^[^（]+（收入）/.test(incomeLabel.t), '收入分类带类型后缀', JSON.stringify(incomeLabel));
  const grouped = opts.find((o) => o.v.includes(','));
  ok(!!grouped, '跨账本分类在下拉里是一组 ID', JSON.stringify(grouped));

  /* 用整组 ID 过滤，能同时命中两个账本的账单 */
  if (grouped) {
    await page.click('.chip[data-range="all"]');
    await page.waitForTimeout(1400);
    await page.evaluate((val) => {
      const s = document.querySelector('#fCate');
      s.value = val;
      s.dispatchEvent(new Event('change'));
    }, grouped.v);
    await page.waitForTimeout(1600);
    const rows = await page.evaluate(() => ({
      rows: document.querySelectorAll('#billBody tr').length,
      sm: document.querySelector('#smCount').textContent.trim(),
      cats: Array.from(new Set(Array.from(document.querySelectorAll('#billBody td:nth-child(5)')).map((t) => t.textContent.trim()))),
      books: Array.from(new Set(Array.from(document.querySelectorAll('#billBody td:nth-child(9)')).map((t) => t.textContent.trim()))),
    }));
    ok(rows.rows > 0, '按整组分类能筛出账单', JSON.stringify(rows));
    ok(rows.sm === String(rows.rows), '筛选小结条数与列表一致', `sm=${rows.sm} rows=${rows.rows}`);
  }

  /* 点图例下钻仍然带整组 ID */
  await page.click('.nav-item[data-view="overview"]');
  await page.waitForTimeout(1800);
  const before = await page.evaluate(() => {
    const row = document.querySelector('#ovCatLegend .legend-row');
    return row ? row.textContent.trim() : '';
  });
  await page.locator('#ovCatLegend .legend-row').first().click();
  await page.waitForTimeout(1500);
  const drill = await page.evaluate(() => ({
    bills: !document.querySelector('#view-bills').hidden,
    cate: document.querySelector('#fCate').value,
    rows: document.querySelectorAll('#billBody tr').length,
  }));
  ok(drill.bills && drill.cate.length > 0, '点图例下钻带上分类筛选', JSON.stringify({ label: before.slice(0, 20), ...drill }));

  await page.screenshot({ path: path.join(__dirname, 'shots', 'categories-dedup.png') });
  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
