/**
 * 登录门 UI 断言：空库打开页面 → 应出现登录卡片 → 输错报错 → 输对进入 → 看到数据。
 * 依赖 tests/mock_upstream.py + 指向它的服务实例（由 test_login_flow.py 拉起）。
 */
const { chromium } = require("playwright-core");
const path = require("path");

const BASE = process.env.QJ_BASE || "http://127.0.0.1:50096";
const CHROME = process.env.QJ_CHROME || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const OUT = path.join(__dirname, "shots");
const EMAIL = process.env.QJ_TEST_EMAIL || "test@example.com";
const PASSWORD = process.env.QJ_TEST_PASSWORD || "password";

let pass = 0;
const fails = [];
function ok(cond, name, extra) {
  if (cond) { pass++; console.log("  ✓ " + name); }
  else { fails.push(name + (extra ? " :: " + extra : "")); console.log("  ✗ " + name + (extra ? " :: " + extra : "")); }
}

(async () => {
  const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));
  // 记录所有非 2xx 响应，便于定位
  page.on("response", async (r) => {
    if (r.status() >= 400) {
      let body = "";
      try { body = (await r.text()).slice(0, 200); } catch (e) {}
      console.log(`  [http ${r.status()}] ${r.request().method()} ${r.url()}  ${body}`);
    }
  });

  // ---------- 1. 未登录：应显示登录卡片 ----------
  await page.goto(BASE + "/", { waitUntil: "networkidle", timeout: 45000 });
  await page.waitForTimeout(1200);

  ok(await page.locator("#authGate").isVisible(), "未登录时显示登录卡片");
  ok(await page.locator("#authEmail").isVisible(), "登录卡片有邮箱输入框");
  ok(await page.locator("#authPassword").isVisible(), "登录卡片有密码输入框");
  ok((await page.locator("#authTitle").innerText()).includes("登录"), "卡片标题是登录");
  ok(!(await page.locator("#keyStep").isVisible()), "未设 API Key 时不显示密钥输入");

  await page.screenshot({ path: path.join(OUT, "login-gate.png") });

  // ---------- 2. 空提交应被拦 ----------
  await page.click("#authSubmit");
  await page.waitForTimeout(400);
  ok(await page.locator("#authErr").isVisible(), "空提交提示错误");

  // ---------- 3. 错误密码 ----------
  await page.fill("#authEmail", EMAIL);
  await page.fill("#authPassword", "definitely-wrong");
  await page.click("#authSubmit");
  await page.waitForTimeout(1600);
  const errText = await page.locator("#authErr").innerText();
  ok(errText.length > 0 && /登录失败|不匹配|错误/.test(errText), "错误密码显示失败原因", errText.slice(0, 60));
  ok(await page.locator("#authGate").isVisible(), "错误后仍停留在登录卡片");

  // ---------- 4. 正确密码 ----------
  await page.fill("#authPassword", PASSWORD);
  await page.click("#authSubmit");
  await page.waitForTimeout(3500);

  ok(!(await page.locator("#authGate").isVisible()), "登录成功后登录卡片消失");
  ok(await page.locator("#page-bills").isVisible(), "进入账单页");

  const rows = await page.locator("#tbody tr").count();
  ok(rows > 0, "登录后看到账单数据", "rows=" + rows);

  const expense = (await page.locator("#cardExpense").innerText()).trim();
  ok(expense !== "—" && expense.length > 0, "统计卡有数字", expense);

  const acctName = await page.locator("#acctName").innerText();
  ok(acctName.includes("@"), "侧栏显示当前账号", acctName);

  await page.screenshot({ path: path.join(OUT, "login-done.png") });

  // ---------- 5. 登出 ----------
  await page.click("#btnLogout");
  await page.waitForTimeout(500);
  ok(await page.locator("#modal-root.show").isVisible(), "登出前二次确认");
  await page.click("#dlgOk");
  await page.waitForTimeout(2500);
  ok(await page.locator("#authGate").isVisible(), "登出后回到登录卡片");

  ok(errors.filter((e) => !/favicon/.test(e) && !/401/.test(e)).length === 0,
     "无预期外的控制台错误（错密码那步的 401 属预期）",
     errors.filter((e) => !/favicon/.test(e) && !/401/.test(e)).slice(0, 2).join(" | "));

  await browser.close();
  console.log(`\n结果：${pass} 通过，${fails.length} 失败`);
  if (fails.length) { console.log("失败项：\n - " + fails.join("\n - ")); process.exit(1); }
})().catch((e) => { console.error("脚本异常:", e); process.exit(2); });
