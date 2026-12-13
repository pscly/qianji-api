/**
 * 图表悬停稳定性回归（防「抽搐」）：
 *  1) 悬停/移出、环带边缘微抖时，卡片高度、图表位置、读数行高度都不能变
 *  2) 读数行始终单行（ellipsis），文本变化不引起换行
 *  3) 环形图整圈慢扫：文本切换次数 ≈ 扇区数，不会来回闪
 *  4) 含图表的卡片悬停不再上浮（transform 保持 none）
 *  5) 趋势卡 / 迷你曲线同样几何冻结
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_chart_stability.js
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

async function probe(page, hostId) {
  return page.evaluate((id) => {
    const host = document.querySelector('#' + id);
    const card = host.closest('.card');
    const svg = host.querySelector('svg');
    const ro = card.querySelector('.chart-readout');
    const r = svg ? svg.getBoundingClientRect() : { top: 0, height: 0 };
    return {
      cardH: +card.getBoundingClientRect().height.toFixed(2),
      cardTop: +card.getBoundingClientRect().top.toFixed(2),
      svgTop: +r.top.toFixed(2),
      svgH: +r.height.toFixed(2),
      roH: ro ? +ro.getBoundingClientRect().height.toFixed(2) : 0,
      roLines: ro ? ro.getClientRects().length : 0,
      roScrollW: ro ? ro.scrollWidth : 0,
      roClientW: ro ? ro.clientWidth : 0,
      transform: getComputedStyle(card).transform,
      hot: host.querySelectorAll('.chart-arc.is-hot, rect.chart-bar.is-hot').length,
    };
  }, hostId);
}

(async () => {
  const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 980 } });
  const errs = [];
  page.on('pageerror', (e) => errs.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });

  await page.goto(BASE + '/#overview', { waitUntil: 'networkidle' });
  await page.waitForTimeout(2400);

  /* ---------- 环形图 ---------- */
  const base = await probe(page, 'ovDonut');
  ok(base.transform === 'none', '环形图卡片默认不做 transform', base.transform);
  ok(base.roLines === 1 && Math.abs(base.roH - 28) < 1, '读数行单行且高度 28px', JSON.stringify({ lines: base.roLines, h: base.roH }));

  const db = await page.locator('#ovDonut').boundingBox();
  const cx = db.x + db.width / 2;
  const cy = db.y + db.height / 2;
  const R = db.width / 2 - 16;

  /* 环带边缘微抖：切换次数必须为 0，几何必须冻结 */
  const tops = new Set();
  const hs = new Set();
  const rohs = new Set();
  let flips = 0;
  let prev = null;
  for (let i = 0; i < 80; i++) {
    const a = 0.9 + Math.sin(i / 4) * 0.02;
    const e = R + 7.5 + (i % 2 ? 0.7 : -0.7);
    await page.mouse.move(cx + Math.cos(a) * e, cy + Math.sin(a) * e);
    await page.waitForTimeout(14);
    const s = await probe(page, 'ovDonut');
    tops.add(s.svgTop); hs.add(s.cardH); rohs.add(s.roH);
    const k = s.hot > 0 ? 'ring' : 'center';
    if (prev && k !== prev) flips++;
    prev = k;
  }
  ok(flips === 0, '环带边缘微抖不来回切换', 'flips=' + flips);
  ok(tops.size === 1, '微抖时图表位置不动', JSON.stringify([...tops]));
  ok(hs.size === 1, '微抖时卡片高度不变', JSON.stringify([...hs]));
  ok(rohs.size === 1 && Math.abs([...rohs][0] - 28) < 1, '读数行高度始终 28px', JSON.stringify([...rohs]));

  /* 移出再进入：几何仍一致 */
  await page.mouse.move(10, 10);
  await page.waitForTimeout(260);
  const afterLeave = await probe(page, 'ovDonut');
  ok(afterLeave.cardH === base.cardH && afterLeave.svgTop === base.svgTop, '移出后布局与初始一致',
    JSON.stringify({ cardH: afterLeave.cardH, svgTop: afterLeave.svgTop }));

  /* 整圈慢扫：文本切换次数 ≈ 扇区数 */
  let textFlips = 0;
  let lastTxt = '';
  const ringTops = new Set();
  for (let i = 0; i < 100; i++) {
    const a = (i / 100) * Math.PI * 2;
    await page.mouse.move(cx + Math.cos(a) * R, cy + Math.sin(a) * R);
    await page.waitForTimeout(14);
    const s = await page.evaluate(() => {
      const ro = document.querySelector('.chart-readout[data-for="ovDonut"]');
      return { t: (ro ? ro.textContent : '').slice(0, 10), top: +document.querySelector('#ovDonut svg').getBoundingClientRect().top.toFixed(2) };
    });
    ringTops.add(s.top);
    if (lastTxt && s.t !== lastTxt) textFlips++;
    lastTxt = s.t;
  }
  ok(textFlips >= 4 && textFlips <= 12, '整圈慢扫切换次数接近扇区数（不闪）', 'flips=' + textFlips);
  ok(ringTops.size === 1, '慢扫全程图表位置不动', JSON.stringify([...ringTops]));
  await page.screenshot({ path: path.join(__dirname, 'shots', 'chart-stability-donut.png') });

  /* 读数行溢出用省略号而不是换行 */
  const roInfo = await page.evaluate(() => {
    const ro = document.querySelector('.chart-readout[data-for="ovDonut"]');
    const cs = getComputedStyle(ro);
    return { nowrap: cs.whiteSpace, overflow: cs.overflow, ellipsis: cs.textOverflow, lines: ro.getClientRects().length };
  });
  ok(roInfo.nowrap === 'nowrap' && roInfo.ellipsis === 'ellipsis' && roInfo.lines === 1,
    '读数行超长时省略而不是换行', JSON.stringify(roInfo));

  /* ---------- 趋势卡 ---------- */
  const tb = await page.locator('#ovTrend').boundingBox();
  const tTops = new Set();
  const tH = new Set();
  for (let i = 0; i < 40; i++) {
    await page.mouse.move(tb.x + tb.width * 0.4 + (i % 3), tb.y + tb.height * 0.5 + (i % 2));
    await page.waitForTimeout(14);
    const s = await probe(page, 'ovTrend');
    tTops.add(s.svgTop); tH.add(s.cardH);
  }
  ok(tTops.size === 1 && tH.size === 1, '趋势卡悬停时几何冻结', JSON.stringify({ tops: [...tTops], h: [...tH] }));

  /* ---------- 净资产曲线 ---------- */
  const sb = await page.locator('#ovSpark').boundingBox();
  const sTops = new Set();
  for (let i = 0; i < 40; i++) {
    await page.mouse.move(sb.x + sb.width * 0.3 + (i % 4), sb.y + sb.height * 0.5 + (i % 2));
    await page.waitForTimeout(14);
    const s = await probe(page, 'ovSpark');
    sTops.add(s.svgTop);
  }
  ok(sTops.size === 1, '迷你曲线悬停时几何冻结', JSON.stringify([...sTops]));
  const heroTf = await page.evaluate(() => getComputedStyle(document.querySelector('#ovSpark').closest('.card')).transform);
  ok(heroTf === 'none', '净资产英雄卡悬停不上浮', heroTf);

  /* ---------- 窄屏：读数行仍单行 ---------- */
  const m = await browser.newPage({ viewport: { width: 420, height: 900 } });
  await m.goto(BASE + '/#overview', { waitUntil: 'networkidle' });
  await m.waitForTimeout(2200);
  const mInfo = await m.evaluate(() => {
    const ro = document.querySelector('.chart-readout[data-for="ovDonut"]');
    if (!ro) return null;
    return { h: +ro.getBoundingClientRect().height.toFixed(1), lines: ro.getClientRects().length };
  });
  ok(!mInfo || (Math.abs(mInfo.h - 28) < 1.5 && mInfo.lines === 1), '窄屏读数行仍单行不撑高卡片', JSON.stringify(mInfo));
  const overflow = await m.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  ok(overflow <= 2, '窄屏无横向溢出', 'overflow=' + overflow);

  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
