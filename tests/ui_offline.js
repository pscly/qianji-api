/**
 * 前端离线模式断言：登录门上的「先看本地数据」入口、只读拦截。
 * 依赖 tests/test_offline_flow.py 起的实例（已离线导入，未登录）。
 */
const { chromium } = require("playwright-core");

const BASE = process.env.QJ_BASE || "http://127.0.0.1:50081";

(async () => {
  const browser = await chromium.launch({
    executablePath: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    headless: true,
    args: ["--no-sandbox"],
  });
  const page = await browser.newPage({ viewport: { width: 1440, height: 950 } });
  let pass = 0, fail = 0;
  const ok = (c, n, e) => {
    if (c) { pass++; console.log("  ✓ " + n); }
    else { fail++; console.log("  ✗ " + n + (e ? " :: " + e : "")); }
  };
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));

  await page.goto(BASE + "/", { waitUntil: "networkidle", timeout: 45000 });
  await page.waitForTimeout(2200);

  console.log("=== 登录门 ===");
  ok(await page.locator("#authGate").isVisible(), "未登录显示登录卡片");
  ok(await page.locator("#authOffline").isVisible(), "有「先看本地数据」入口");

  console.log("\n=== 进入离线浏览 ===");
  await page.locator("#authOffline").click();
  await page.waitForTimeout(3000);
  ok(!(await page.locator("#authGate").isVisible()), "进入应用");
  ok(await page.locator("#offlineBar").count() === 1, "顶部有离线提示条");

  const rows = await page.locator("#tbody tr").count();
  ok(rows > 0, "能看到账单", "rows=" + rows);

  // 名称必须解析出来（分类/资产不能是裸 ID）
  const catText = await page.locator("#tbody tr").first().locator("td").nth(4).innerText();
  ok(/[\u4e00-\u9fa5]/.test(catText), "分类显示中文名称", catText);

  console.log("\n=== 只读拦截 ===");
  await page.locator("#tbody tr").first().locator("[data-edit]").click();
  await page.waitForTimeout(900);
  ok(await page.locator("#modal-root.show").count() === 0, "表格里的编辑被拦");

  await page.locator("#btnSync").click();
  await page.waitForTimeout(1000);
  ok(await page.locator("#offlineBar").count() === 1, "同步被拦");

  await page.locator("#tbody tr").first().locator("[data-detail]").click();
  await page.waitForTimeout(1000);
  await page.locator("#drEdit").click();
  await page.waitForTimeout(800);
  ok(await page.locator("#modal-root.show").count() === 0, "抽屉里的编辑被拦");

  // 提示条上的「登录账号」按钮要能回到登录卡片
  await page.locator("#drClose").click();
  await page.waitForTimeout(500);
  await page.locator("#obLogin").click();
  await page.waitForTimeout(900);
  ok(await page.locator("#authGate").isVisible(), "点「登录账号」回到登录卡片");

  ok(errors.length === 0, "无 JS 报错", errors.slice(0, 2).join(" | "));

  await page.screenshot({ path: "tests/shots/offline-mode.png" });
  await browser.close();
  console.log(`\n结果：${pass} 通过，${fail} 失败`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
