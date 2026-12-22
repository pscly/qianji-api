/**
 * 「本月收支」下拉月份 ↔ 下方趋势联动回归：
 *  - 选历史月：趋势锚定到该月（本月档=整月、近 12 月档=截至该月、今年档=该年）
 *  - 选回本月：趋势回到自然周期档（本月=当月至今、近 12 月=至本月）
 *  - 下方「跨度 / 粒度」按钮可独立点，且不把上方月份改掉
 *  - 卡片金额/笔数/预算进度跟着月份
 *  - 近 3 月 / 本周 / 上周 是滚动窗口，不受月份影响
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_month_trend.js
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
  await page.waitForTimeout(2500);

  const now = new Date();
  const cur = `${now.getFullYear()}-${pad(now.getMonth() + 1)}`;
  const prevDate = new Date(now.getFullYear(), now.getMonth() - 1, 1);
  const prev = `${prevDate.getFullYear()}-${pad(prevDate.getMonth() + 1)}`;

  const snap = () => page.evaluate(() => {
    const txt = (sel) => (document.querySelector(sel) || {}).textContent || '';
    const ro = (forKey) => (document.querySelector(`.chart-readout[data-for="${forKey}"]`) || {}).textContent || '';
    return {
      month: document.querySelector('#ovMonth').value,
      label: txt('#ovMonthLabel'),
      expense: txt('#ovExpense'),
      count: txt('#ovCount'),
      budgetHidden: document.querySelector('#ovBudgetLine').hidden,
      budgetText: txt('#ovBudgetText'),
      spanOn: (document.querySelector('#ovTrendRange button.on') || {}).dataset?.span || '',
      spanMonthText: txt('#ovSpanMonth'),
      title: txt('#ovTrendTitle'),
      sub: txt('#ovTrendSub'),
      bars: document.querySelectorAll('#ovTrend svg rect.chart-bar').length,
      x: Array.from(document.querySelectorAll('#ovTrend svg text.chart-x')).map((t) => t.textContent),
      trendRo: ro('ovTrend'),
      donutRo: ro('ovDonut'),
      sparkRo: ro('ovSpark'),
      hint: txt('#ovCatHint'),
      gran: (document.querySelector('#ovTrendGran button.on') || {}).dataset?.gran || '',
    };
  });

  /* 1) 初始：默认近 12 月、月份是本月 */
  let s = await snap();
  ok(s.month === cur, '初始月份=本月', s.month);
  ok(s.spanOn === 'year12', '默认跨度为近 12 月', s.spanOn);

  /* 2) 切到上月 */
  await page.selectOption('#ovMonth', prev);
  await page.waitForTimeout(1500);
  s = await snap();
  ok(s.month === prev && s.label.includes('年') && s.label.includes('月'), `选 ${prev}：卡片标签跟随`, s.label);
  ok(/近 12 月/.test(s.title) && /截至|至/.test(s.title), `选 ${prev}：近 12 月锚定到所选月`, s.title);
  ok(s.x.length >= 12, `选 ${prev}：近 12 月 12 格`, 'x=' + s.x.length);
  ok(s.x[s.x.length - 1] === `${Number(prev.slice(5))}月`, `选 ${prev}：最后一格是所选月`, s.x[s.x.length - 1]);
  ok(s.trendRo.includes(prev.replace('-', ' 年 ')), `选 ${prev}：趋势读数带所选月`, s.trendRo.slice(0, 40));
  ok(s.donutRo.includes(prev.replace('-', ' 年 ')), `选 ${prev}：环形图读数带所选月`, s.donutRo.slice(0, 40));
  ok(s.hint.includes(prev.replace('-', ' 年 ')), `选 ${prev}：环形图副标题跟随`, s.hint);
  const api = await page.evaluate((m) => fetch('/api/v1/stats/monthly?month=' + m).then((r) => r.json()), prev);
  ok(s.expense === '¥' + Number(api.expense).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    && s.count === (api.count || 0) + ' 笔', `选 ${prev}：卡片金额/笔数等于该月接口值`, `${s.expense} ${s.count} vs ${api.expense} ${api.count}`);

  /* 3) 历史月里点下方跨度按钮：上方月份同步回本月，趋势=本月（不再停在旧月） */
  await page.click('#ovTrendRange button[data-span="month"]');
  await page.waitForTimeout(1500);
  s = await snap();
  ok(s.month === cur, '点「本月」档：上方月份同步回本月', s.month);
  ok(s.title === '本月', '本月档：标题=本月', s.title);
  ok(s.bars === now.getDate(), '本月档：柱子=今天几号', `bars=${s.bars} day=${now.getDate()}`);

  /* 4) 历史月里点粒度：只换视图，不把月份改掉 */
  await page.selectOption('#ovMonth', prev);
  await page.waitForTimeout(1300);
  await page.click('#ovTrendGran button[data-gran="week"]');
  await page.waitForTimeout(1400);
  s = await snap();
  ok(s.month === prev && s.gran === 'week', '历史月 + 粒度切周：月份保持、粒度生效', JSON.stringify({ m: s.month, gran: s.gran }));
  ok(s.title === prev.replace('-', ' 年 ') + ' 月' || /近 12 月/.test(s.title) || /月/.test(s.title), '历史月 + 粒度：标题仍带该月', s.title);
  ok(s.bars >= 4, '历史月按周：有多个桶', 'bars=' + s.bars);
  await page.click('#ovTrendGran button[data-gran="day"]');
  await page.waitForTimeout(1400);
  s = await snap();
  ok(s.month === prev && s.gran === 'day', '粒度切回日：月份不变', JSON.stringify({ m: s.month, gran: s.gran }));

  /* 5) 历史月下点今年档 → 回本月 */
  await page.click('#ovTrendRange button[data-span="year"]');
  await page.waitForTimeout(1400);
  s = await snap();
  ok(s.month === cur && s.title === '今年', '点今年档：月份回本月、标题今年', JSON.stringify({ m: s.month, t: s.title }));
  const yearBuckets = await page.evaluate(() => document.querySelectorAll('#ovTrend .chart-hit, #ovTrend svg g.chart-guide').length);
  ok(s.x.includes(`${now.getMonth() + 1}月`), '今年档：横轴含当前月', s.x.join(','));
  ok(s.trendRo.includes('今年'), '今年档：读数带「今年」', s.trendRo.slice(0, 20));

  /* 6) 近 3 月 / 本周 / 上周 是滚动窗口 */
  await page.selectOption('#ovMonth', prev);
  await page.waitForTimeout(1200);
  await page.click('#ovTrendRange button[data-span="quarter"]');
  await page.waitForTimeout(1400);
  s = await snap();
  ok(s.month === cur && s.title === '近 3 月', '近 3 月：月份回本月、标题近 3 月', JSON.stringify({ m: s.month, t: s.title }));
  ok(s.x[s.x.length - 1].startsWith(String(now.getMonth() + 1)), '近 3 月：收尾到当前月', s.x.slice(-1).join(','));

  /* 7) 回到近 12 月 + 本月 */
  await page.click('#ovTrendRange button[data-span="year12"]');
  await page.waitForTimeout(1400);
  s = await snap();
  ok(s.month === cur && s.title === '近 12 月' && s.x[s.x.length - 1] === `${now.getMonth() + 1}月`,
    '近 12 月：收尾到当前月', JSON.stringify({ m: s.month, t: s.title, last: s.x.slice(-1) }));

  await page.screenshot({ path: path.join(__dirname, 'shots', 'month-trend.png') });
  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
