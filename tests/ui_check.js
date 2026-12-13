/**
 * 前端交互回归：真实后端 + 系统 Chrome 无头。
 * 覆盖六个视图、筛选/排序/多选/抽屉/编辑弹窗/主题/AI 页渲染，并出桌面与窄屏截图。
 *
 * 用法：
 *   QJ_BASE=http://127.0.0.1:50012 QJ_CHROME=/usr/bin/google-chrome node tests/ui_check.js
 */
const { chromium } = require("playwright-core");
const path = require("path");

const BASE = process.env.QJ_BASE || "http://127.0.0.1:50012";
const CHROME = process.env.QJ_CHROME || "/usr/bin/google-chrome";
const OUT = path.join(__dirname, "shots");

let pass = 0;
const fails = [];
function ok(cond, name, extra) {
  if (cond) { pass++; console.log("  ✓ " + name); }
  else { fails.push(name + (extra ? " :: " + extra : "")); console.log("  ✗ " + name + (extra ? " :: " + extra : "")); }
}

(async () => {
  const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ["--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 940 } });
  const errors = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));

  await page.goto(BASE + "/", { waitUntil: "networkidle", timeout: 45000 });
  await page.waitForFunction(() => {
    const v = document.querySelector("#ovNetWorth");
    return v && v.textContent.trim() !== "—" && v.textContent.trim() !== "";
  }, { timeout: 20000 }).catch(() => {});
  await page.waitForTimeout(600);

  /* ---------- 概览 ---------- */
  ok((await page.title()).includes("钱迹"), "首页标题包含「钱迹」");
  ok((await page.locator("#ovNetWorth").innerText()).trim() !== "—", "净资产已填充");
  ok((await page.locator("#ovExpense").innerText()).trim() !== "—", "本月支出已填充");
  ok((await page.locator("#ovTrend svg").count()) >= 1, "12 月趋势图已渲染");
  ok((await page.locator("#ovDonut svg").count()) >= 1, "分类环形图已渲染");
  ok((await page.locator("#ovRecent .bill-row").count()) > 0, "最近账单有数据");

  /* ---------- 账单页 ---------- */
  await page.click('.nav-item[data-view="bills"]');
  await page.waitForTimeout(1200);
  ok(await page.locator("#view-bills").isVisible(), "切到账单页可见");
  const rowCount = await page.locator("#billBody tr").count();
  ok(rowCount > 0, "账单表格有数据行", "rows=" + rowCount);
  ok(/\/ \d+/.test(await page.locator("#pagerInfo").innerText()), "分页信息显示总数");
  ok((await page.locator("#fBook option").count()) >= 2, "账本下拉已加载");
  ok((await page.locator("#fCate option").count()) > 10, "分类下拉已加载");
  ok(/^\d+$/.test((await page.locator("#smCount").innerText()).trim()), "筛选小结显示条数");

  /* 快捷时间 */
  await page.click('.chip[data-range="today"]');
  await page.waitForTimeout(900);
  ok(/^\d{4}-\d{2}-\d{2}$/.test(await page.locator("#fSince").inputValue()), "点「今天」写入开始日期");
  ok(await page.locator('.chip[data-range="today"]').evaluate((el) => el.classList.contains("on")), "「今天」进入选中态");
  await page.click('.chip[data-range="month"]');
  await page.waitForTimeout(900);

  /* 高级筛选 */
  ok(await page.locator("#filtersCard").isHidden(), "高级筛选默认收起");
  await page.click("#btnAdvanced");
  await page.waitForTimeout(400);
  ok(await page.locator("#filtersCard").isVisible(), "点「更多筛选」展开");

  await page.selectOption("#fType", "0");
  await page.waitForTimeout(1000);
  const typeCells = await page.locator("#billBody tr td:nth-child(3)").allInnerTexts();
  ok(typeCells.length > 0 && typeCells.every((t) => t.trim() === "支出"), "类型筛选=支出 生效", typeCells.slice(0, 3).join(","));

  const sampleRemark = await page.evaluate(async () => {
    const r = await fetch("/api/v1/bills/latest?limit=20").then((x) => x.json());
    for (const b of r.items || []) {
      const t = (b.remark || "").trim();
      if (t.length >= 2) return t.slice(0, 2);
    }
    return "";
  });
  ok(sampleRemark.length > 0, "能取到用于搜索的样本关键词", "kw=" + sampleRemark);
  await page.selectOption("#fType", "");
  await page.fill("#fQ", sampleRemark);
  await page.waitForTimeout(1200);
  const remarks = await page.locator("#billBody tr td.remark").allInnerTexts();
  ok(remarks.length > 0 && remarks.every((r) => r.includes(sampleRemark)), "关键词搜索命中正确", "hits=" + remarks.length);
  await page.click("#btnReset");
  await page.waitForTimeout(1000);
  ok((await page.locator("#fQ").inputValue()) === "", "重置清空关键词");

  /* 排序 */
  await page.click("#thAmount");
  await page.waitForTimeout(900);
  const descFirst = await page.locator("#billBody tr td:nth-child(4)").first().innerText();
  await page.click("#thAmount");
  await page.waitForTimeout(900);
  const ascFirst = await page.locator("#billBody tr td:nth-child(4)").first().innerText();
  ok(descFirst !== ascFirst, "金额排序 desc/asc 结果不同", descFirst + " vs " + ascFirst);

  /* 每页条数 */
  await page.selectOption("#pageSize", "20");
  await page.waitForTimeout(900);
  ok((await page.locator("#billBody tr").count()) <= 20, "每页条数切换到 20 生效");
  await page.selectOption("#pageSize", "50");
  await page.waitForTimeout(900);

  /* 多选与批量条 */
  await page.check("#chkAll");
  await page.waitForTimeout(400);
  ok(await page.locator("#batchBar").isVisible(), "全选后显示批量操作条");
  const selN = Number((await page.locator("#selCount").innerText()).trim());
  ok(selN > 0, "批量条显示已选条数", "sel=" + selN);
  ok(await page.locator("#btnBulkDelete").isVisible(), "批量条有删除入口");
  await page.click("#btnBulkClear");
  await page.waitForTimeout(300);
  ok(await page.locator("#batchBar").isHidden(), "取消选择后隐藏批量条");

  /* 详情抽屉 */
  await page.locator("#billBody tr td.remark").first().click();
  await page.waitForFunction(() => {
    const t = document.querySelector("#drawer")?.innerText || "";
    return /\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(t);
  }, { timeout: 8000 }).catch(() => {});
  ok(await page.locator("#drawerRoot").isVisible(), "点行打开详情抽屉");
  const drawerText = await page.locator("#drawer").innerText();
  ok(drawerText.includes("账单 ID"), "抽屉显示账单 ID 字段");
  ok(drawerText.includes("分类"), "抽屉显示分类字段");
  ok(/\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(drawerText), "抽屉时间格式正常（不是 NaN）", drawerText.slice(0, 60));
  ok(!/NaN/.test(drawerText), "抽屉没有 NaN 占位");
  await page.click("#drawerClose");
  await page.waitForTimeout(400);
  ok(await page.locator("#drawerRoot").isHidden(), "可关闭抽屉");

  /* 编辑弹窗 */
  await page.locator("#billBody .row-edit").first().click();
  await page.waitForTimeout(700);
  ok(await page.locator("#modalRoot").isVisible(), "点「编辑」弹出弹窗");
  ok((await page.locator("#fMoney").inputValue()) !== "", "弹窗回填金额");
  ok(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(await page.locator("#fTime").inputValue()), "弹窗回填时间");
  await page.click('[data-act="cancel"]');
  await page.waitForTimeout(400);
  ok(await page.locator("#modalRoot").isHidden(), "取消可关闭弹窗");

  /* 主题 */
  const themeBefore = await page.evaluate(() => document.documentElement.getAttribute("data-theme"));
  await page.click("#btnTheme");
  await page.waitForTimeout(600);
  const themeAfter = await page.evaluate(() => document.documentElement.getAttribute("data-theme"));
  ok(themeBefore !== themeAfter, "主题切换改变了 data-theme", `${themeBefore} → ${themeAfter}`);
  await page.screenshot({ path: path.join(OUT, "bills-1440.png") });
  await page.click("#btnTheme");
  await page.waitForTimeout(400);

  /* ---------- 分析 ---------- */
  await page.click('.nav-item[data-view="analysis"]');
  await page.waitForTimeout(2200);
  ok(await page.locator("#view-analysis").isVisible(), "切到分析页可见");
  ok(/\d+ 天/.test((await page.locator("#inStreak").innerText()).trim()), "连续记账天数有值");
  ok((await page.locator("#inDays").innerText()).includes("天"), "累计记账天数有值");
  ok((await page.locator("#catBars .bar-row").count()) > 0, "支出分类榜有条目");
  ok((await page.locator("#assetBars .bar-row").count()) > 0, "资产分布有条目");
  ok((await page.locator("#weekChart svg").count()) === 1, "星期分布已渲染");
  ok((await page.locator("#anTrend svg").count()) === 1, "12 月趋势已渲染");
  await page.screenshot({ path: path.join(OUT, "analysis-1440.png") });

  /* ---------- 预算 ---------- */
  await page.click('.nav-item[data-view="budget"]');
  await page.waitForTimeout(2000);
  ok(await page.locator("#view-budget").isVisible(), "切到预算页可见");
  const budgetText = await page.locator("#budgetBody").innerText();
  ok(/\d/.test(budgetText) && !budgetText.includes("加载中"), "预算页有内容（数据或空状态）", budgetText.slice(0, 40));
  ok((await page.locator("#budgetMonth option").count()) >= 1, "月份下拉有选项");

  /* ---------- 历史 ---------- */
  await page.click('.nav-item[data-view="history"]');
  await page.waitForTimeout(1500);
  ok(await page.locator("#view-history").isVisible(), "切到操作历史页可见");
  const auditRows = await page.locator("#auditBody tr").count();
  const auditEmpty = await page.locator("#auditEmpty").isVisible();
  ok(auditRows > 0 || auditEmpty, "历史页显示记录或空状态", `rows=${auditRows} empty=${auditEmpty}`);

  /* ---------- AI 页 ---------- */
  await page.click('.nav-item[data-view="ai"]');
  await page.waitForTimeout(2200);
  ok(await page.locator("#view-ai").isVisible(), "切到 AI 页可见");
  ok((await page.locator("#aiModel option").count()) >= 3, "模型下拉有选项");
  ok((await page.locator("#aiQuickAsks .ask-chip").count()) >= 4, "快捷提问已渲染");
  const aiStatus = await page.locator("#aiStatus").innerText();
  ok(/已连接|未启用|未配置|失败/.test(aiStatus), "AI 状态文案正常", aiStatus);
  ok((await page.locator("#aiHistoryList").innerText()).length > 0, "侧栏历史对话已渲染");
  ok((await page.locator("#aiUsageAt").count()) === 0, "不再展示中转站额度卡");
  const historyCount = await page.locator("#aiHistoryList .history-item").count();
  ok(historyCount > 0, "历史对话有记录", "items=" + historyCount);
  if (historyCount > 0) {
    await page.locator("#aiHistoryList .history-item").first().click();
    await page.waitForTimeout(1200);
    const loaded = await page.locator("#aiMessages .msg").count();
    ok(loaded > 0, "点历史记录能载入对话", "msgs=" + loaded);
  }
  ok((await page.locator("#aiKnow").innerText()).length > 10, "知识库摘要已渲染");

  // 模型记忆：切到 V4 Pro → 服务端记住 → 刷新后仍是它 → 还原成 V4.1 Flash
  await page.selectOption("#aiModel", "deepseek-v4-pro");
  await page.waitForTimeout(700);
  const savedModel = await page.evaluate(() =>
    fetch("/api/v1/ai/config").then((r) => r.json()).then((d) => d.last_model));
  ok(savedModel === "deepseek-v4-pro", "服务端记住用户选择的模型", String(savedModel));
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForTimeout(1800);
  const shownModel = await page.locator("#aiModel").inputValue();
  ok(shownModel === "deepseek-v4-pro", "刷新后仍是上次选的模型", shownModel);
  await page.selectOption("#aiModel", "deepseek-v4.1-flash");
  await page.waitForTimeout(700);
  const restored = await page.evaluate(() =>
    fetch("/api/v1/ai/config").then((r) => r.json()).then((d) => d.last_model));
  ok(restored === "deepseek-v4.1-flash", "模型偏好可还原", String(restored));
  await page.screenshot({ path: path.join(OUT, "ai-1440.png") });

  ok(errors.length === 0, "全站无控制台错误", errors.slice(0, 2).join(" | "));

  /* ---------- 窄屏 ---------- */
  const mobile = await browser.newPage({ viewport: { width: 420, height: 900 } });
  await mobile.goto(BASE + "/", { waitUntil: "networkidle", timeout: 45000 });
  await mobile.waitForTimeout(1600);
  const overflow = await mobile.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  ok(overflow <= 2, "窄屏无整页横向溢出", "overflow=" + overflow);
  ok(await mobile.locator("#btnSidebar").isVisible(), "窄屏显示菜单按钮");
  await mobile.click("#btnSidebar");
  await mobile.waitForTimeout(500);
  ok(await mobile.locator("body.sidebar-open").count() === 1, "菜单按钮能拉出侧栏");
  await mobile.screenshot({ path: path.join(OUT, "overview-420.png") });

  /* ---------- API 文档页（结构与旧版一致） ---------- */
  const docs = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const docErrors = [];
  docs.on("pageerror", (e) => docErrors.push(String(e)));
  await docs.goto(BASE + "/api", { waitUntil: "networkidle", timeout: 45000 });
  await docs.waitForTimeout(1100);
  ok((await docs.locator(".ep").count()) >= 20, "API 文档渲染端点卡片");
  ok((await docs.locator("#navEndpoints a").count()) >= 20, "侧栏端点导航齐全");
  ok((await docs.locator(".m").count()) >= 20, "端点带方法徽章");
  ok((await docs.locator("#recipes").count()) === 1, "常见场景章节存在");
  ok((await docs.locator("#errors").count()) === 1, "错误码章节存在");
  ok((await docs.locator("#conventions").count()) === 1, "通用约定章节存在");
  await docs.fill("#navSearch", "insights");
  await docs.waitForTimeout(400);
  const shown = await docs.locator("#epRoot .ep:visible").count();
  ok(shown >= 1 && shown < 20, "文档搜索能过滤端点", "visible=" + shown);
  ok(docErrors.length === 0, "API 页无 JS 错误", docErrors.slice(0, 2).join(" | "));

  await browser.close();
  console.log(`\n结果：${pass} 通过，${fails.length} 失败`);
  if (fails.length) { console.log("失败项：\n - " + fails.join("\n - ")); process.exit(1); }
})().catch((e) => { console.error("测试脚本异常:", e); process.exit(2); });
