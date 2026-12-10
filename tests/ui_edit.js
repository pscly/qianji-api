/**
 * 前端写入路径断言：编辑 → 预览差异 → 确认保存 → 撤销。
 *
 * 依赖 tests/test_modify_flow.py 起的假上游 + 空库实例（QJ_BASE 指过去）。
 * 只操作假数据，不碰真实账号。
 */
const { chromium } = require("playwright-core");

const BASE = process.env.QJ_BASE || "http://127.0.0.1:50085";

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

  const jsErrors = [];
  page.on("pageerror", (e) => jsErrors.push(String(e)));

  await page.goto(BASE + "/", { waitUntil: "networkidle", timeout: 45000 });
  await page.waitForTimeout(2200);

  const rows = await page.locator("#tbody tr").count();
  if (!rows) { console.log("  ✗ 没有账单行，跳过"); await browser.close(); process.exit(1); }

  // 记录原始备注
  const row = page.locator("#tbody tr").first();
  const billId = await row.getAttribute("data-id");
  const originText = await row.locator('td[data-label="备注"]').innerText();

  console.log("=== 编辑 → 预览 → 保存 ===");
  await row.locator("[data-edit]").click();
  await page.waitForTimeout(600);
  ok(await page.locator("#eRemark").count() === 1, "编辑弹窗打开");

  const newRemark = "UI测试改的备注";
  await page.fill("#eRemark", newRemark);
  await page.click("#eSave");
  await page.waitForTimeout(1800);

  // 预览确认框
  const dialogText = await page.locator("#dialog").innerText();
  ok(dialogText.includes("确认修改这笔账单"), "保存前弹出确认预览", dialogText.slice(0, 60));
  const diffText = await page.locator("#dialog .diffbox").innerText().catch(() => "");
  ok(diffText.includes(newRemark), "预览里能看到新备注", diffText.slice(0, 80) || "(无 diffbox)");
  // 回归：输入框只到分钟，只改备注不能顺带把时间改掉
  const diffLines = diffText.split("\n").map((s) => s.trim()).filter(Boolean);
  ok(diffLines.length === 1, "只改备注时差异只有一行（时间不被动）", diffLines.join(" | "));
  ok(!/\d{10}/.test(diffText), "差异里不出现裸时间戳", diffText.slice(0, 80));

  // 真的提交
  const confirmBtn = page.locator("#dialog .btn.primary, #dialog .btn.danger").last();
  await confirmBtn.click();
  await page.waitForTimeout(2500);
  ok(await page.locator("#modal-root.show").count() === 0, "确认后弹窗关闭");

  const toastText = await page.locator("#toast").innerText().catch(() => "");
  ok(toastText.includes("成功"), "提示修改成功", toastText);

  await page.waitForTimeout(1200);
  const afterText = await page.locator(`#tbody tr[data-id="${billId}"] td[data-label="备注"]`).innerText();
  ok(afterText.includes(newRemark), "列表已显示新备注", afterText);

  console.log("\n=== 详情 → 撤销 ===");
  await page.locator(`#tbody tr[data-id="${billId}"] [data-detail]`).click();
  await page.waitForTimeout(1200);
  ok(await page.locator("#drawer-root.show").count() === 1, "详情抽屉打开");

  const undoBtn = page.locator("#drUndo");
  ok(await undoBtn.count() === 1, "抽屉里有撤销入口");
  await undoBtn.click();
  await page.waitForTimeout(1800);

  const undoDialog = await page.locator("#dialog").innerText();
  ok(undoDialog.includes("撤销") || undoDialog.includes("回滚"), "撤销先给预览确认", undoDialog.slice(0, 60));

  const undoConfirm = page.locator("#dialog .btn.primary, #dialog .btn.danger").last();
  await undoConfirm.click();
  await page.waitForTimeout(2500);

  const reverted = await page.locator(`#tbody tr[data-id="${billId}"] td[data-label="备注"]`).innerText();
  ok(!reverted.includes(newRemark), "撤销后备注回到原值", reverted);
  ok(originText.trim().length === 0 || reverted.includes(originText.trim().slice(0, 4)), "撤销结果与原值一致", reverted);

  console.log("\n=== 操作历史 ===");
  await page.locator('.navitem[data-page="history"]').click();
  await page.waitForTimeout(1800);
  const auditText = await page.locator("#page-history").innerText();
  ok(auditText.includes("修改") || auditText.includes("撤销") || auditText.includes("没有"),
     "历史页有记录或空状态", auditText.slice(0, 80));

  ok(jsErrors.length === 0, "无 JS 报错", jsErrors.slice(0, 2).join(" | "));

  await page.screenshot({ path: "tests/shots/ui-edit-flow.png" });
  await browser.close();
  console.log(`\n结果：${pass} 通过，${fail} 失败`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });


