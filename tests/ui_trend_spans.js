/**
 * 趋势卡跨度 × 粒度矩阵回归：上周/本周/上月/本月/近3月/今年/近12月 × 日/周/月
 * 验证：可用粒度按钮显隐正确；每格都能出数、悬停有数据；点击下钻范围与粒度一致；选择被记住。
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_trend_spans.js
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

const SPANS = [
  // 区间已截到「今天」：进行中的周期柱数会少于自然周期长度
  { key: 'lastweek', title: '上周', grans: ['day'], minBars: 7, maxBars: 7 },
  { key: 'week', title: '本周', grans: ['day'], minBars: 1, maxBars: 7 },
  { key: 'lastmonth', title: '上月', grans: ['day', 'week'], minBars: 4, maxBars: 31 },
  { key: 'month', title: '本月', grans: ['day', 'week'], minBars: 1, maxBars: 31 },
  { key: 'quarter', title: '近 3 月', grans: ['day', 'week', 'month'], minBars: 3, maxBars: 92 },
  { key: 'year', title: '今年', grans: ['week', 'month'], minBars: 12, maxBars: 56 },
  { key: 'year12', title: '近 12 月', grans: ['week', 'month'], minBars: 12, maxBars: 56 },
];

(async () => {
  const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 } });
  const errs = [];
  page.on('pageerror', (e) => errs.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });

  const state = () => page.evaluate(() => {
    const title = document.querySelector('#ovTrendTitle').textContent;
    const sub = document.querySelector('#ovTrendSub').textContent;
    const shown = Array.from(document.querySelectorAll('#ovTrendGran button'))
      .filter((b) => !b.classList.contains('hidden')).map((b) => b.dataset.gran);
    const active = document.querySelector('#ovTrendGran button.on');
    const bars = document.querySelectorAll('#ovTrend svg rect.chart-bar').length;
    const scale = Array.from(document.querySelectorAll('#ovTrend svg text'))
      .map((t) => t.textContent).filter(Boolean).slice(-12);
    return { title, sub, shown, gran: active ? active.dataset.gran : null, bars, scale };
  });
  const tipText = () => page.evaluate(() => {
    const t = document.querySelector('.chart-tip-local.is-show[data-for="ovTrend"]');
    return t ? t.innerText.replace(/\s+/g, ' ').trim() : '';
  });

  await page.goto(BASE + '/#overview', { waitUntil: 'networkidle' });
  await page.waitForTimeout(2400);

  for (const span of SPANS) {
    await page.click(`#ovTrendRange button[data-span="${span.key}"]`);
    await page.waitForTimeout(1100);
    let st = await state();
    ok(st.title === span.title, `${span.title}：标题正确`, st.title);
    ok(JSON.stringify(st.shown) === JSON.stringify(span.grans), `${span.title}：可用粒度 = ${span.grans.join('/')}`, JSON.stringify(st.shown));

    // 净资产曲线与支出构成跟随同一跨度
    const follow = await page.evaluate(() => ({
      spark: (document.querySelector('.chart-readout[data-for="ovSpark"]') || {}).textContent || '',
      donut: (document.querySelector('.chart-readout[data-for="ovDonut"]') || {}).textContent || '',
      hint: (document.querySelector('#ovCatHint') || {}).textContent || '',
      sparkPts: document.querySelectorAll('#ovSpark svg path').length,
      slices: document.querySelectorAll('#ovDonut .chart-arc').length,
    }));
    ok(follow.spark.includes(span.title), `${span.title}：净资产曲线读数跟随`, follow.spark.slice(0, 26));
    ok(follow.donut.includes(span.title), `${span.title}：支出构成读数跟随`, follow.donut.slice(0, 26));
    ok(follow.hint.includes(span.title), `${span.title}：支出构成副标题跟随`, follow.hint);
    ok(follow.sparkPts > 0 && follow.slices > 0, `${span.title}：两张图都有数据`, JSON.stringify({ sparkPts: follow.sparkPts, slices: follow.slices }));

    for (const gran of span.grans) {
      const btn = page.locator(`#ovTrendGran button[data-gran="${gran}"]`);
      if (!(await btn.isVisible())) continue;
      await btn.click();
      await page.waitForTimeout(1100);
      st = await state();
      ok(st.gran === gran, `${span.title}·${gran}：粒度选中`, String(st.gran));
      ok(/悬停看数据/.test(st.sub), `${span.title}·${gran}：副标题带说明`, st.sub);
      ok(st.bars >= span.minBars && st.bars <= span.maxBars, `${span.title}·${gran}：柱子数量合理`, 'bars=' + st.bars);

      // 悬停
      const box = await page.locator('#ovTrend').boundingBox();
      await page.mouse.move(box.x + box.width * 0.55, box.y + box.height * 0.55);
      await page.waitForTimeout(340);
      const txt = await tipText();
      ok(/¥/.test(txt) && /支出/.test(txt), `${span.title}·${gran}：悬停显示支出`, txt.slice(0, 48));

      // 点击下钻，范围要和粒度对齐
      const since = await page.evaluate(() => performance.now()); // 占位，保持节奏
      await page.mouse.click(box.x + box.width * 0.55, box.y + box.height * 0.55);
      await page.waitForTimeout(1300);
      const d = await page.evaluate(() => ({
        bills: !document.querySelector('#view-bills').hidden,
        since: document.querySelector('#fSince').value,
        until: document.querySelector('#fUntil').value,
      }));
      ok(d.bills, `${span.title}·${gran}：点击进账单页`);
      if (gran === 'day') ok(d.since === d.until && /^\d{4}-\d{2}-\d{2}$/.test(d.since), `${span.title}·${gran}：筛单日`, JSON.stringify(d));
      if (gran === 'week') ok(/^\d{4}-\d{2}-\d{2}$/.test(d.since) && /^\d{4}-\d{2}-\d{2}$/.test(d.until) && d.since < d.until, `${span.title}·${gran}：筛一周区间`, JSON.stringify(d));
      if (gran === 'month') ok(/^\d{4}-\d{2}-01$/.test(d.since) && /-2[89]$|-3[01]$/.test(d.until), `${span.title}·${gran}：筛整月`, JSON.stringify(d));

      await page.click('.nav-item[data-view="overview"]');
      await page.waitForTimeout(1500);
    }
  }

  /* 选择记忆：跨度 + 粒度 */
  await page.click('#ovTrendRange button[data-span="year"]');
  await page.waitForTimeout(1000);
  await page.click('#ovTrendGran button[data-gran="week"]');
  await page.waitForTimeout(900);
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForTimeout(2300);
  const kept = await state();
  ok(kept.title === '今年' && kept.gran === 'week', '刷新后跨度与粒度都记住', JSON.stringify({ title: kept.title, gran: kept.gran }));
  await page.screenshot({ path: path.join(__dirname, 'shots', 'trend-year-week.png') });

  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
