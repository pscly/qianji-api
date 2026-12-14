/**
 * 「不显示还没到的日期」回归：
 *  - 本月：柱子数 = 今天几号，最后一根是今天（不是月末）
 *  - 本周：柱子数 = 从周一到今天的天数
 *  - 今年 / 近 12 月：最后一格是当前月，横轴不出现未来月份
 *  - 上周 / 上月：完整周期（7 天 / 上月自然天数）
 *  - 支出构成与趋势卡的区间一致（读数都带「本月」等跨度且总支出对得上）
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_no_future.js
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
const pad = (n) => String(n).padStart(2, '0');

(async () => {
  const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 } });
  const errs = [];
  page.on('pageerror', (e) => errs.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });

  await page.goto(BASE + '/#overview', { waitUntil: 'networkidle' });
  await page.waitForTimeout(2400);

  const today = new Date();
  const todayLabel = `${today.getMonth() + 1}/${today.getDate()}`;
  const weekDayIdx = (today.getDay() + 6) % 7; // 周一 = 0

  const read = () => page.evaluate(() => {
    const xLabels = Array.from(document.querySelectorAll('#ovTrend svg text.chart-x'))
      .filter((t) => t.getAttribute('opacity') !== '0')
      .map((t) => t.textContent.trim());
    const allX = Array.from(document.querySelectorAll('#ovTrend svg text.chart-x')).map((t) => t.textContent.trim());
    return {
      title: document.querySelector('#ovTrendTitle').textContent,
      sub: document.querySelector('#ovTrendSub').textContent,
      bars: document.querySelectorAll('#ovTrend svg rect.chart-bar').length,
      xLabels,
      allX,
      trendReadout: (document.querySelector('.chart-readout[data-for="ovTrend"]') || {}).textContent || '',
      donutReadout: (document.querySelector('.chart-readout[data-for="ovDonut"]') || {}).textContent || '',
    };
  });

  /* 本月 */
  await page.click('#ovTrendRange button[data-span="month"]');
  await page.waitForTimeout(1300);
  let s = await read();
  ok(s.bars === today.getDate(), '本月：柱数 = 今天几号（不含未来）', `bars=${s.bars} day=${today.getDate()}`);
  ok(s.xLabels[s.xLabels.length - 1] === todayLabel, '本月：最后一根是今天', s.xLabels.slice(-2).join(','));
  ok(s.sub.includes('截至'), '本月：副标题标注截至日期', s.sub);
  ok(s.donutReadout.includes('本月'), '本月：支出构成区间同步', s.donutReadout.slice(0, 24));

  /* 本周 */
  await page.click('#ovTrendRange button[data-span="week"]');
  await page.waitForTimeout(1200);
  s = await read();
  ok(s.bars === weekDayIdx + 1, '本周：柱数 = 周一到今天', `bars=${s.bars} expect=${weekDayIdx + 1}`);
  ok(s.xLabels[s.xLabels.length - 1] === todayLabel, '本周：最后一根是今天', s.xLabels.slice(-2).join(','));

  /* 今年（按月聚合）：不能出现未来月份 */
  await page.click('#ovTrendRange button[data-span="year"]');
  await page.waitForTimeout(1300);
  s = await read();
  const curMonth = `${today.getMonth() + 1}月`;
  ok(s.xLabels[s.xLabels.length - 1] === curMonth, '今年：最后一格是当前月', s.xLabels.slice(-2).join(','));
  const futureMonths = s.xLabels.filter((t) => {
    const m = /^(\d{1,2})月$/.exec(t);
    return m && Number(m[1]) > today.getMonth() + 1;
  });
  ok(futureMonths.length === 0, '今年：横轴无未来月份', JSON.stringify(s.xLabels));

  /* 近 12 月：同样按当前月收尾 */
  await page.click('#ovTrendRange button[data-span="year12"]');
  await page.waitForTimeout(1300);
  s = await read();
  ok(s.xLabels[s.xLabels.length - 1] === curMonth, '近 12 月：最后一格是当前月', s.xLabels.slice(-2).join(','));

  /* 上周 / 上月：完整周期 */
  await page.click('#ovTrendRange button[data-span="lastweek"]');
  await page.waitForTimeout(1200);
  s = await read();
  ok(s.bars === 7, '上周：完整 7 天', 'bars=' + s.bars);
  const lastWeekEnd = new Date(today.getFullYear(), today.getMonth(), today.getDate() - weekDayIdx - 1);
  ok(s.xLabels[s.xLabels.length - 1] === `${lastWeekEnd.getMonth() + 1}/${lastWeekEnd.getDate()}`,
    '上周：最后一根是上周日', s.xLabels.slice(-1).join(','));

  await page.click('#ovTrendRange button[data-span="lastmonth"]');
  await page.waitForTimeout(1300);
  s = await read();
  const lastMonthDays = new Date(today.getFullYear(), today.getMonth(), 0).getDate();
  ok(s.bars === lastMonthDays, '上月：完整自然月天数', `bars=${s.bars} expect=${lastMonthDays}`);
  ok(!s.sub.includes('截至'), '上月：副标题不标截至（周期已结束）', s.sub);

  /* 支出构成与趋势卡区间一致：本月两者总额应相等 */
  await page.click('#ovTrendRange button[data-span="month"]');
  await page.waitForTimeout(1400);
  const totals = await page.evaluate(() => {
    const num = (txt) => {
      const m = /¥([\d,]+\.\d{2})/.exec(txt || '');
      return m ? Number(m[1].replace(/,/g, '')) : null;
    };
    return {
      trend: num((document.querySelector('.chart-readout[data-for="ovTrend"]') || {}).textContent),
      donut: num((document.querySelector('.chart-readout[data-for="ovDonut"]') || {}).textContent),
      spark: num((document.querySelector('.chart-readout[data-for="ovSpark"]') || {}).textContent),
    };
  });
  ok(totals.trend != null && totals.donut === totals.trend, '本月：支出构成总额与趋势一致', JSON.stringify(totals));
  ok(totals.spark === totals.trend, '本月：净资产曲线合计与趋势一致', JSON.stringify(totals));

  await page.screenshot({ path: path.join(__dirname, 'shots', 'no-future-month.png') });
  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
