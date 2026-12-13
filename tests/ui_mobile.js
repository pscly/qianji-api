/**
 * 手机侧栏回归：打开不糊、点外部/Esc/导航能关、背景锁滚、放大回桌面自动收起。
 * 用法：QJ_BASE=http://... QJ_CHROME=/usr/bin/google-chrome node tests/ui_mobile.js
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
  const page = await browser.newPage({ viewport: { width: 420, height: 900 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
  const errs = [];
  page.on('pageerror', (e) => errs.push(String(e.stack || e)));
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });

  await page.goto(BASE + '/', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1600);

  /* 打开 */
  await page.click('#btnSidebar');
  await page.waitForTimeout(420);
  const opened = await page.evaluate(() => {
    const sb = document.querySelector('#sidebar');
    const shell = getComputedStyle(document.querySelector('#shell'));
    const cs = getComputedStyle(sb);
    const r = sb.getBoundingClientRect();
    return {
      open: document.body.classList.contains('sidebar-open'),
      z: cs.zIndex, vis: cs.visibility, x: Math.round(r.x), w: Math.round(r.width),
      shellZ: shell.zIndex,
      expanded: document.querySelector('#btnSidebar').getAttribute('aria-expanded'),
    };
  });
  ok(opened.open && opened.vis === 'visible' && opened.x === 0, '侧栏滑出并可见', JSON.stringify(opened));
  ok(opened.shellZ === 'auto', '外壳不再建层叠上下文（避免遮罩糊住侧栏）', opened.shellZ);
  ok(opened.z === '80', '侧栏层级高于遮罩', opened.z);
  ok(opened.expanded === 'true', '菜单按钮 aria-expanded 同步');
  await page.screenshot({ path: path.join(__dirname, 'shots', 'mobile-sidebar-open.png') });

  /* 背景锁滚 */
  const beforeY = await page.evaluate(() => window.scrollY);
  await page.mouse.wheel(0, 600);
  await page.waitForTimeout(350);
  const afterY = await page.evaluate(() => window.scrollY);
  ok(beforeY === afterY, '侧栏打开时背景不滚动', `${beforeY} → ${afterY}`);

  /* 点外部关闭，且不触发下面的行 */
  await page.touchscreen.tap(390, 720);
  await page.waitForTimeout(380);
  const closedByTap = await page.evaluate(() => ({
    open: document.body.classList.contains('sidebar-open'),
    drawer: !document.querySelector('#drawerRoot').hidden,
    modal: !document.querySelector('#modalRoot').hidden,
  }));
  ok(!closedByTap.open, '点侧栏外部可关闭');
  ok(!closedByTap.drawer && !closedByTap.modal, '点外部不会误触下层内容');

  /* Esc 关闭 */
  await page.click('#btnSidebar');
  await page.waitForTimeout(320);
  await page.keyboard.press('Escape');
  await page.waitForTimeout(320);
  ok(await page.evaluate(() => !document.body.classList.contains('sidebar-open')), 'Esc 可关闭侧栏');

  /* 导航项点击关闭并切页 */
  await page.click('#btnSidebar');
  await page.waitForTimeout(320);
  await page.click('.nav-item[data-view="bills"]');
  await page.waitForTimeout(1200);
  const navState = await page.evaluate(() => ({
    open: document.body.classList.contains('sidebar-open'),
    bills: !document.querySelector('#view-bills').hidden,
  }));
  ok(!navState.open && navState.bills, '点导航切页并自动收起侧栏', JSON.stringify(navState));

  /* 放大到桌面：自动清掉抽屉状态 */
  await page.setViewportSize({ width: 1100, height: 900 });
  await page.waitForTimeout(500);
  const desk = await page.evaluate(() => {
    const sb = document.querySelector('#sidebar');
    const r = sb.getBoundingClientRect();
    return {
      open: document.body.classList.contains('sidebar-open'),
      visible: getComputedStyle(sb).visibility,
      x: Math.round(r.x), w: Math.round(r.width),
      overflow: getComputedStyle(document.body).overflow,
    };
  });
  ok(!desk.open, '放大后清掉 sidebar-open');
  ok(desk.visible === 'visible' && desk.x === 0 && desk.w > 150, '桌面侧栏恢复常驻', JSON.stringify(desk));
  await page.screenshot({ path: path.join(__dirname, 'shots', 'mobile-sidebar-desktop.png') });

  ok(errs.length === 0, '无 console 错误', errs.slice(0, 2).join(' | '));
  console.log(`\n结果：${pass} 通过，${fails.length} 失败${fails.length ? '\n - ' + fails.join('\n - ') : ''}`);
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})().catch((e) => { console.error('测试脚本异常:', e); process.exit(2); });
