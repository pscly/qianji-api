/**
 * 前端交互回归：真实后端 + 系统 Chrome 无头。
 * 覆盖首页筛选/排序/小结/趋势/多选/详情抽屉/主题、API 文档页渲染，并出桌面与窄屏截图。
 */
const { chromium } = require("playwright-core");
const path = require("path");

const BASE = process.env.QJ_BASE || "http://127.0.0.1:50012";
const CHROME = process.env.QJ_CHROME || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const OUT = path.join(__dirname, "shots");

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

  await page.goto(BASE + "/", { waitUntil: "networkidle", timeout: 45000 });
  // 等首屏数据真正到位（比死等固定毫秒稳）
  await page.waitForFunction(
    () => {
      const a = document.getElementById("cardExpense");
      const b = document.getElementById("smCount");
      return a && a.textContent.trim() !== "—" && b && /^\d+$/.test(b.textContent.trim());
    },
    { timeout: 20000 },
  ).catch(() => {});
  await page.waitForTimeout(400);

  /* ---------- 基础渲染 ---------- */
  ok((await page.title()).includes("钱迹"), "首页标题包含「钱迹」");
  ok((await page.locator("#cardExpense").innerText()).trim() !== "—", "本月支出卡片已填充");
  ok((await page.locator("#cardAssets").innerText()).trim() !== "—", "资产总额卡片已填充");

  const rowCount = await page.locator("#tbody tr").count();
  ok(rowCount > 0, "账单表格有数据行", "rows=" + rowCount);
  ok(/共 \d+ 条/.test(await page.locator("#pagerInfo").innerText()), "分页信息显示总数");
  ok((await page.locator("#fBook option").count()) >= 2, "账本下拉已加载");
  ok((await page.locator("#fCate option").count()) > 10, "分类下拉已加载");

  /* ---------- 新增：筛选小结 / 趋势 ---------- */
  const smCount = (await page.locator("#smCount").innerText()).trim();
  ok(/^\d+$/.test(smCount), "筛选小结显示条数", smCount);
  const smExp = (await page.locator("#smExpense").innerText()).trim();
  ok(/[\d,]+\.\d{2}/.test(smExp), "筛选小结显示支出合计", smExp);
  const trendCols = await page.locator("#trend .col").count();
  ok(trendCols >= 1, "近 6 月趋势图已渲染", "cols=" + trendCols);
  ok((await page.locator("#trend .bar").count()) >= 1, "趋势图有柱子");

  /* ---------- 筛选交互 ---------- */
  await page.locator('.chip[data-range="today"]').click();
  await page.waitForTimeout(900);
  ok(/^\d{4}-\d{2}-\d{2}$/.test(await page.locator("#fSince").inputValue()), "点「今天」写入开始日期");
  ok(await page.locator('.chip[data-range="today"]').evaluate((el) => el.classList.contains("on")), "「今天」进入选中态");

  await page.locator('.chip[data-range="month"]').click();
  await page.waitForTimeout(800);

  await page.selectOption("#fType", "0");
  await page.waitForTimeout(900);
  const typeCells = await page.locator("#tbody tr td:nth-child(3)").allInnerTexts();
  ok(typeCells.length > 0 && typeCells.every((t) => t.trim() === "支出"), "类型筛选=支出 生效", typeCells.slice(0, 3).join(","));
  const smAfterFilter = Number((await page.locator("#smCount").innerText()).trim());
  ok(smAfterFilter > 0 && smAfterFilter === typeCells.length, "小结条数随筛选同步", `sm=${smAfterFilter} rows=${typeCells.length}`);

  // 关键词搜索：从当前数据里动态取一个真实备注词，避免依赖特定数据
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
  await page.waitForTimeout(1100);
  const remarks = await page.locator("#tbody tr td:nth-child(7)").allInnerTexts();
  ok(
    remarks.length > 0 && remarks.every((r) => r.includes(sampleRemark)),
    "关键词搜索命中正确",
    "hits=" + remarks.length,
  );

  await page.click("#btnReset");
  await page.waitForTimeout(1000);
  ok((await page.locator("#fQ").inputValue()) === "", "重置清空关键词");

  /* ---------- 排序 ---------- */
  await page.locator("#thAmount").click();
  await page.waitForTimeout(900);
  const descFirst = await page.locator("#tbody tr td:nth-child(4)").first().innerText();
  await page.locator("#thAmount").click();
  await page.waitForTimeout(900);
  const ascFirst = await page.locator("#tbody tr td:nth-child(4)").first().innerText();
  ok(descFirst !== ascFirst, "金额排序 desc/asc 结果不同", descFirst + " vs " + ascFirst);

  /* ---------- 每页条数 ---------- */
  await page.selectOption("#pageSize", "20");
  await page.waitForTimeout(900);
  const rows20 = await page.locator("#tbody tr").count();
  ok(rows20 <= 20, "每页条数切换到 20 生效", "rows=" + rows20);
  await page.selectOption("#pageSize", "50");
  await page.waitForTimeout(900);

  /* ---------- 多选与批量条 ---------- */
  await page.locator("#chkAll").check();
  await page.waitForTimeout(400);
  const batchVisible = await page.locator("#batchBar.show").count() === 1;
  const selN = Number((await page.locator("#selCount").innerText()).trim());
  ok(batchVisible, "全选后显示批量操作条");
  ok(selN > 0, "批量条显示已选条数", "sel=" + selN);
  const pickedRows = await page.locator("#tbody tr.picked").count();
  ok(pickedRows === selN, "选中行高亮数与计数一致", `${pickedRows}/${selN}`);

  await page.click("#btnBulkClear");
  await page.waitForTimeout(400);
  ok(await page.locator("#batchBar.show").count() === 0, "取消选择后隐藏批量条");

  // 批量弹窗能打开（不提交）
  await page.locator("#tbody tr [data-pick]").first().check();
  await page.waitForTimeout(300);
  await page.click("#btnBulkCate");
  await page.waitForTimeout(400);
  const bulkDialogOpen = await page.locator("#modal-root.show").count() === 1;
  const hasSelect = await page.locator("#bulkVal").count() === 1;
  ok(bulkDialogOpen && hasSelect, "批量改分类弹窗可打开且含选择框");
  await page.click("#bulkCancel");
  await page.waitForTimeout(300);
  await page.click("#btnBulkClear");

  /* ---------- 详情抽屉 ---------- */
  await page.locator("#tbody tr [data-detail]").first().click();
  await page.waitForTimeout(1300);
  ok(await page.locator("#drawer-root.show").count() === 1, "点「详情」打开抽屉");
  const drawerText = await page.locator("#drawer").innerText();
  ok(drawerText.includes("账单 ID"), "抽屉显示账单 ID 字段");
  ok(/账单详情/.test(drawerText), "抽屉标题正确");
  ok(await page.locator("#drCopy").count() === 1, "抽屉提供复制 ID 按钮");
  ok(await page.locator("#drUndo").count() === 1, "抽屉提供撤销入口");
  await page.click("#drClose");
  await page.waitForTimeout(300);
  ok(await page.locator("#drawer-root.show").count() === 0, "可关闭抽屉");

  /* ---------- 编辑弹窗 ---------- */
  await page.locator("#tbody tr [data-edit]").first().click();
  await page.waitForTimeout(500);
  ok(await page.locator("#modal-root.show").count() === 1, "点「编辑」弹出弹窗");
  ok((await page.locator("#eMoney").inputValue()) !== "", "弹窗回填金额");
  ok(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(await page.locator("#eTime").inputValue()), "弹窗回填时间");
  await page.click("#eCancel");
  await page.waitForTimeout(300);
  ok(await page.locator("#modal-root.show").count() === 0, "取消可关闭弹窗");

  /* ---------- 主题切换 ---------- */
  const themeBefore = await page.evaluate(() => document.documentElement.getAttribute("data-theme"));
  await page.click("#btnTheme");
  await page.waitForTimeout(400);
  const themeAfter = await page.evaluate(() => document.documentElement.getAttribute("data-theme"));
  ok(themeBefore !== themeAfter, "主题切换改变了 data-theme", `${themeBefore} → ${themeAfter}`);
  await page.evaluate(() => { localStorage.setItem("qj-theme", "light"); document.documentElement.setAttribute("data-theme", "light"); });
  await page.waitForTimeout(300);

  ok(errors.length === 0, "首页无控制台错误", errors.slice(0, 2).join(" | "));

  await page.screenshot({ path: path.join(OUT, "home-1440.png"), fullPage: true });

  /* ---------- 分析页 ---------- */
  await page.locator('.navitem[data-page="analysis"]').click();
  await page.waitForTimeout(2200);
  ok(await page.locator("#page-analysis").isVisible(), "切到分析页可见");
  const streakTxt = (await page.locator("#inStreak").innerText()).trim();
  ok(/\d+ 天/.test(streakTxt), "连续记账天数有值", streakTxt);
  ok((await page.locator("#inDays").innerText()).includes("天"), "累计记账天数有值");
  const catRows = await page.locator("#catBars .bar-row").count();
  ok(catRows > 0, "支出分类占比有条目", "rows=" + catRows);
  const assetRows = await page.locator("#assetBars .bar-row").count();
  ok(assetRows > 0, "资产分布有条目", "rows=" + assetRows);
  ok((await page.locator("#weekBars .col").count()) === 7, "星期分布 7 根柱");
  ok((await page.locator("#trend2 .col").count()) >= 1, "12 月趋势已渲染");
  await page.screenshot({ path: path.join(OUT, "analysis-1440.png"), fullPage: true });

  /* ---------- 预算页 ---------- */
  await page.locator('.navitem[data-page="budget"]').click();
  await page.waitForTimeout(2000);
  ok(await page.locator("#page-budget").isVisible(), "切到预算页可见");
  const budgetText = await page.locator("#budgetBody").innerText();
  const budgetHasData = /\d/.test(budgetText) && !budgetText.includes("加载中");
  ok(budgetHasData, "预算页有内容（数据或空状态引导）", budgetText.slice(0, 60));
  if (budgetHasData && !budgetText.includes("还没有预算数据")){
    ok(/[\d,]+\.\d{2}/.test(budgetText), "预算页显示金额", budgetText.slice(0, 60));
  }
  const monthOpts = await page.locator("#budgetMonth option").count();
  ok(monthOpts >= 1, "月份下拉有选项（或无预算占位）", "opts=" + monthOpts);

  /* ---------- 操作历史页 ---------- */
  await page.locator('.navitem[data-page="history"]').click();
  await page.waitForTimeout(1500);
  ok(await page.locator("#page-history").isVisible(), "切到操作历史页可见");
  const auditRows = await page.locator("#auditBody tr").count();
  const auditEmptyShown = await page.locator("#auditEmpty").isVisible();
  ok(auditRows > 0 || auditEmptyShown, "历史页显示记录或空状态", `rows=${auditRows} empty=${auditEmptyShown}`);
  ok(/共 \d+ 条/.test(await page.locator("#auditPagerInfo").innerText()), "历史页分页信息正常");
  await page.screenshot({ path: path.join(OUT, "history-1440.png"), fullPage: true });

  /* ---------- 快捷键 ---------- */
  await page.locator('.navitem[data-page="bills"]').click();
  await page.waitForTimeout(600);
  await page.keyboard.press("/");
  await page.waitForTimeout(300);
  const focused = await page.evaluate(() => document.activeElement && document.activeElement.id);
  ok(focused === "fQ", "按 / 聚焦到关键词输入框", "focused=" + focused);
  await page.evaluate(() => document.activeElement.blur());

  /* ---------- 窄屏 ---------- */
  const mobile = await browser.newPage({ viewport: { width: 420, height: 900 } });
  await mobile.goto(BASE + "/", { waitUntil: "networkidle", timeout: 45000 });
  await mobile.waitForTimeout(1400);
  ok((await mobile.locator("#tbody tr").count()) > 0, "窄屏下仍有数据行");
  const overflow = await mobile.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  ok(overflow <= 2, "窄屏无整页横向溢出", "overflow=" + overflow);
  const cardMode = await mobile.evaluate(() => {
    const td = document.querySelector("#tbody tr td");
    return td ? getComputedStyle(td).display : "";
  });
  ok(cardMode === "flex", "窄屏表格转为卡片式（td=flex）", "display=" + cardMode);
  await mobile.screenshot({ path: path.join(OUT, "home-420.png"), fullPage: true });

  /* ---------- API 文档页 ---------- */
  const docs = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const docErrors = [];
  docs.on("pageerror", (e) => docErrors.push(String(e)));
  await docs.goto(BASE + "/api", { waitUntil: "networkidle", timeout: 45000 });
  await docs.waitForTimeout(1100);

  ok((await docs.locator(".ep").count()) >= 20, "API 文档渲染端点卡片", "cards=" + (await docs.locator(".ep").count()));
  ok((await docs.locator("#navEndpoints a").count()) >= 20, "侧栏端点导航齐全");
  ok((await docs.locator(".m").count()) >= 20, "端点带方法徽章");
  ok((await docs.locator("pre").count()) >= 40, "端点都有请求/响应示例");
  ok((await docs.locator(".ep table").count()) >= 10, "带参数端点渲染参数表");
  ok((await docs.locator("#recipes").count()) === 1, "常见场景章节存在");
  ok((await docs.locator("#errors").count()) === 1, "错误码章节存在");
  ok((await docs.locator("#conventions").count()) === 1, "通用约定章节存在");
  ok((await docs.locator("#pagination").count()) === 1, "分页排序章节存在");
  ok((await docs.locator("#changelog").count()) === 1, "变更记录章节存在");
  ok((await docs.locator(".steps li").count()) >= 5, "快速上手步骤完备");
  ok((await docs.locator("#baseUrl").innerText()).startsWith("http"), "Base URL 自动填充");

  // 搜索过滤
  await docs.fill("#navSearch", "insights");
  await docs.waitForTimeout(400);
  const shownAfterSearch = await docs.locator("#epRoot .ep:visible").count();
  ok(shownAfterSearch >= 1 && shownAfterSearch < 20, "文档搜索能过滤端点", "visible=" + shownAfterSearch);
  await docs.fill("#navSearch", "zzzznotexist");
  await docs.waitForTimeout(400);
  ok(await docs.locator("#noResult").isVisible(), "无结果时显示空状态提示");
  await docs.fill("#navSearch", "");
  await docs.waitForTimeout(300);

  ok(docErrors.length === 0, "API 页无 JS 错误", docErrors.slice(0, 2).join(" | "));
  await docs.screenshot({ path: path.join(OUT, "api-1440.png"), fullPage: true });

  // 文档页窄屏
  const docsMobile = await browser.newPage({ viewport: { width: 420, height: 900 } });
  await docsMobile.goto(BASE + "/api", { waitUntil: "networkidle", timeout: 45000 });
  await docsMobile.waitForTimeout(900);
  const docOverflow = await docsMobile.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  ok(docOverflow <= 2, "文档页窄屏无横向溢出", "overflow=" + docOverflow);
  await docsMobile.screenshot({ path: path.join(OUT, "api-420.png"), fullPage: true });

  await browser.close();

  console.log(`\n结果：${pass} 通过，${fails.length} 失败`);
  if (fails.length) { console.log("失败项：\n - " + fails.join("\n - ")); process.exit(1); }
})().catch((e) => { console.error("测试脚本异常:", e); process.exit(2); });

