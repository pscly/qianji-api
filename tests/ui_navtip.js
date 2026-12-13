/**
 * 侧栏图标悬停预览 / 图例与洞察卡下钻。
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_navtip.js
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
    const t = document.querySelector('#nav-tip');
    if (!t) return { text: '', visible: false };
    return { text: t.innerText.replace(/\s+/g, ' ').trim(), visible: t.classList.contains('is-show') };
  });
  const hover = async (sel) => {
    await page.locator(sel).hover();
    await page.waitForTimeout(360);
  };

  await page.goto(BASE + '/', { waitUntil: 'networkidle' });
  await page.waitForTimeout(2400);

  /* 侧栏每个导航项都有数据预览 */
  const navs = [
    ['bills', /缓存账单|本月笔数/],
    ['analysis', /日均|环比/],
    ['budget', /预算|使用率/],
    ['history', /修改记录/],
    ['ai', /模型|对话/],
    ['overview', /净资产|本月支出/],
  ];
  for (const [view, re] of navs) {
    await hover(`.nav-item[data-view="${view}"]`);
    const t = await tip();
    ok(t.visible && re.test(t.text), `${view} 悬停出数据`, t.text.slice(0, 60));
  }
  await page.screenshot({ path: path.join(__dirname, 'shots', 'nav-tip.png') });

  /* 移开消失 */
  await page.mouse.move(700, 400);
  await page.waitForTimeout(300);
  ok(!(await tip()).visible, '移开侧栏预览消失');

  /* 键盘聚焦也能看到 */
  await page.locator('.nav-item[data-view="budget"]').focus();
  await page.waitForTimeout(320);
  ok((await tip()).visible, '键盘聚焦显示预览');
  await page.evaluate(() => document.activeElement.blur());

  /* 点图标仍能进入对应页 */
  await page.locator('.nav-item[data-view="analysis"]').click();
  await page.waitForTimeout(1200);
  ok(await page.evaluate(() => !document.querySelector('#view-analysis').hidden), '点图标进入分析页');
  await page.locator('.nav-item[data-view="overview"]').click();
  await page.waitForTimeout(1800);

  /* 分类图例：悬停高亮 + 点击筛该分类 */
  const row = page.locator('#ovCatLegend .legend-row').first();
  await row.hover();
  await page.waitForTimeout(260);
  const legendVisible = await row.isVisible();
  const rowText = await row.innerText();
  ok(legendVisible && /%/.test(rowText), '图例显示占比', rowText.replace(/\s+/g, ' '));
  await row.click();
  await page.waitForTimeout(1400);
  const drilled = await page.evaluate(() => ({
    bills: !document.querySelector('#view-bills').hidden,
    cate: document.querySelector('#fCate').value,
    rows: document.querySelectorAll('#billBody tr').length,
  }));
  ok(drilled.bills && drilled.cate !== '' && drilled.rows > 0, '点图例按分类下钻', JSON.stringify(drilled));

  /* 洞察卡点击 */
  await page.locator('.nav-item[data-view="overview"]').click();
  await page.waitForTimeout(1800);
  const card = page.locator('#ovInsights [data-insight="biggest"]');
  await card.hover();
  await page.waitForTimeout(200);
  await card.click();
  await page.waitForTimeout(1500);
  const after = await page.evaluate(() => ({
    bills: !document.querySelector('#view-bills').hidden,
    rows: document.querySelectorAll('#billBody tr').length,
  }));
  ok(after.bills && after.rows > 0, '点「最大单笔」卡跳到账单', JSON.stringify(after));

  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
