import { chromium } from "playwright-core";
import { mkdir } from "node:fs/promises";
import path from "node:path";

const base = process.argv[2] || "http://127.0.0.1:8080";
const output = path.resolve("../saas-test-data/screenshots");
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ channel: "msedge", headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
const page = await context.newPage();
const errors = [];
page.on("pageerror", error => errors.push(error.message));
const stamp = Date.now();
try {
  await page.goto(base);
  await page.getByRole("button", { name: "创建新空间", exact: true }).click();
  await page.getByLabel("邮箱", { exact: true }).fill(`demo-${stamp}@example.com`);
  await page.getByLabel("密码", { exact: true }).fill("demo-test-password-123");
  await page.getByLabel("空间名称", { exact: true }).fill("产品研究示例空间");
  await page.locator('form button[type="submit"]').click();
  await page.getByRole("button", { name: /新建研究/ }).waitFor();
  await page.screenshot({ path: path.join(output, "01-workspace.png"), fullPage: true });
  await page.locator(".team-sidebar nav button").filter({ hasText: "团队资料" }).click();
  await page.locator('input[type="file"]').setInputFiles({ name: "示例产品定位.md", mimeType: "text/markdown", buffer: Buffer.from("【合成示例材料】本团队关注产品协作功能与用量管理。研究报告需要可复核引用。") });
  await page.getByText("可检索", { exact: true }).waitFor({ timeout: 45000 });
  await page.locator(".team-sidebar nav button").filter({ hasText: "我的研究" }).click();
  await page.getByRole("button", { name: /新建研究/ }).click();
  await page.getByLabel("研究问题与团队约束").fill("对比产品的协作功能与用量管理，结合团队产品定位说明证据缺口。");
  await page.getByLabel("允许发送给搜索服务的公开主题").fill("协作产品 功能与用量管理对比");
  await page.getByLabel("确认公开检索主题不含团队秘密或个人信息").check();
  await page.getByRole("button", { name: "开始研究", exact: true }).click();
  await page.getByRole("button", { name: "打开研究初稿", exact: true }).waitFor({ timeout: 45000 });
  await page.getByRole("button", { name: "打开研究初稿", exact: true }).click();
  await page.getByRole("heading", { name: "产品方案对比 · 研究初稿", exact: true }).waitFor();
  await page.screenshot({ path: path.join(output, "02-report-evidence.png"), fullPage: true });
  await page.getByRole("button", { name: "分享给团队", exact: true }).click();
  await page.locator(".ant-modal-confirm-btns .ant-btn-primary").click();
  await page.getByRole("button", { name: "撤回分享", exact: true }).waitFor();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出 PDF", exact: true }).click();
  await (await download).saveAs(path.join(output, "demo-report.pdf"));
  while (await page.locator(".ant-drawer-open .ant-drawer-close").count()) {
    await page.locator(".ant-drawer-open .ant-drawer-close").last().click();
    await page.waitForTimeout(350);
  }
  await page.locator(".team-sidebar nav button").filter({ hasText: "团队成果" }).click();
  await page.getByRole("heading", { name: "产品方案对比 · 研究初稿", exact: true }).waitFor();
  await page.screenshot({ path: path.join(output, "03-team-library.png"), fullPage: true });
  await page.locator(".team-sidebar nav button").filter({ hasText: "空间与用量" }).click();
  await page.getByRole("heading", { name: "额度与用量", exact: true }).waitFor();
  await page.screenshot({ path: path.join(output, "04-usage.png"), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator(".team-sidebar nav button").filter({ hasText: "我的研究" }).click();
  await page.screenshot({ path: path.join(output, "05-mobile.png"), fullPage: true });
  if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 2)) throw new Error("Mobile page overflows viewport");
  if (errors.length) throw new Error(errors.join("\n"));
  console.log("PASS: registration, ingestion, research, evidence, sharing, PDF export, usage, mobile; no page errors.");
  console.log(`Artifacts: ${output}`);
} catch (error) {
  await page.screenshot({ path: path.join(output, "failure.png"), fullPage: true });
  throw error;
} finally {
  await browser.close();
}
