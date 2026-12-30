import { randomUUID } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";
import { PDFDocument } from "pdf-lib";

async function register(page: Page) {
  const email = `${randomUUID()}@e2e.test`;
  const response = await page.request.post("/api/v1/auth/register", {
    data: { email, password: "TestPassword123" },
  });
  expect(response.status()).toBe(201);
  const { access_token } = await response.json();
  await page.addInitScript((token) => localStorage.setItem("pdf_system_token", token), access_token);
  return email;
}

const click = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true }).click();

async function confirm(page: Page, name: string) {
  await click(page, name);
  await click(page, "确认" + name);
  await expect(page.getByRole("dialog")).toHaveCount(0);
}

async function createTeam(page: Page) {
  await register(page);
  await page.goto("/teams");
  await click(page, "创建团队");
  await page.getByLabel("团队名称").fill("联合校对组");
  await click(page, "确认创建团队");
  await expect(page.getByText("已创建团队「联合校对组」。")).toBeVisible();
}

async function invite(page: Page, email: string, role = "member") {
  await click(page, "邀请成员");
  await page.getByLabel("成员邮箱").fill(email);
  await page.getByLabel("团队角色").selectOption(role);
  await click(page, "发送邀请");
  await expect(page.getByRole("button", { name: "撤销邀请" })).toBeVisible();
}

test("团队文件可上传、移出后重新添加，访客升为成员后可阅读并接管团队", async ({
  page, browser, baseURL,
}) => {
  const partner = await browser.newPage({ baseURL });
  try {
    const email = await register(partner);
    await createTeam(page);
    const doc = await PDFDocument.create();
    doc.addPage([120, 240]);
    await click(page, "上传文件");
    await page.getByLabel("选择文件").setInputFiles({
      name: "proof.pdf", mimeType: "application/pdf", buffer: Buffer.from(await doc.save()),
    });
    await click(page, "确认上传文件");
    const fileLink = page.getByRole("link", { name: "proof.pdf" });
    await expect(fileLink).toBeVisible();
    const href = await fileLink.getAttribute("href");
    expect(href).toMatch(/^\/files\/[a-f0-9]{32}$/i);
    await confirm(page, "移出文件");
    await expect(page.getByText("暂无团队文件")).toBeVisible();
    await click(page, "添加已有文件");
    await page.getByLabel("我的文件").selectOption(href!.split("/").pop()!);
    await click(page, "确认添加已有文件");
    await expect(fileLink).toHaveAttribute("href", href!);

    await invite(page, email, "guest");
    await partner.goto("/teams");
    await confirm(partner, "接受邀请");
    await expect(partner.getByRole("link", { name: "proof.pdf" })).toHaveAttribute("href", href!);
    await expect(partner.getByRole("button", { name: "上传文件" })).toHaveCount(0);
    await expect(partner.getByRole("button", { name: "邀请成员" })).toHaveCount(0);
    await click(page, "刷新");
    await click(page, "更改角色");
    await page.getByLabel("团队角色").selectOption("member");
    await click(page, "确认更改角色");
    await expect(page.getByText("已更新成员角色。")).toBeVisible();
    await click(partner, "刷新");
    await expect(partner.getByRole("button", { name: "上传文件" })).toBeVisible();
    await partner.getByRole("link", { name: "proof.pdf" }).click();
    await expect(partner.locator("canvas").first()).toBeVisible();

    await confirm(page, "转让团队");
    await expect(page.getByText("已转让团队，你现在是管理员。")).toBeVisible();
    await partner.goto("/teams");
    await expect(partner.locator(".teams-page .card .role-badge")).toHaveText("所有者");
    await confirm(partner, "移除成员");
    await expect(partner.getByText("暂无团队文件")).toBeVisible();
    await click(page, "刷新");
    await expect(page.getByText("尚未加入团队")).toBeVisible();
    await page.goto("/files");
    await expect(page.getByText("proof.pdf", { exact: true }).first()).toBeVisible();
  } finally {
    await partner.close();
  }
});

test("邀请撤销与拒绝均不产生团队成员关系", async ({ page, browser, baseURL }) => {
  const partner = await browser.newPage({ baseURL });
  try {
    const email = await register(partner);
    await createTeam(page);
    await invite(page, email);
    await confirm(page, "撤销邀请");
    await partner.goto("/teams");
    await expect(partner.getByText("尚未加入团队")).toBeVisible();
    await expect(partner.getByRole("button", { name: "刷新" })).toBeEnabled();
    await expect(partner.getByRole("button", { name: "接受邀请" })).toHaveCount(0);
    await invite(page, email);
    await click(partner, "刷新");
    await confirm(partner, "拒绝邀请");
    await expect(partner.getByText("尚未加入团队")).toBeVisible();
    await click(page, "刷新");
    await expect(page.getByRole("button", { name: "邀请成员" })).toBeVisible();
    await expect(page.getByRole("row").filter({ hasText: email })).toHaveCount(0);
  } finally {
    await partner.close();
  }
});
