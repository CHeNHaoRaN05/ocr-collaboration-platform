import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { PDFDocument } from "pdf-lib";

test("admin changes apply to a signed-in member and a rejected upload can be retried", async ({
  page: member,
  browser,
  baseURL,
  request,
}) => {
  const email = `${randomUUID()}@e2e.test`;
  const registration = await request.post("/api/v1/auth/register", {
    data: { email, password: "TestPassword123" },
  });
  expect(registration.status()).toBe(201);
  const { access_token: token } = await registration.json();
  const headers = { Authorization: `Bearer ${token}` };
  const me = await request.get("/api/v1/auth/me", { headers });
  const policy = `/api/v1/quota/users/${(await me.json()).id}`;
  const forbidden = await request.put(policy, {
    headers,
    data: { monthly_pages: 999, storage_bytes: 999 },
  });
  expect(forbidden.status()).toBe(403);
  await member.addInitScript(
    (value) => localStorage.setItem("pdf_system_token", value),
    token,
  );
  await member.goto("/quota");
  await expect(member.getByRole("heading", { name: "配额与用量" })).toBeVisible();
  await expect(member.locator(".quota-summary")).toHaveCount(2);

  const login = await request.post("/api/v1/auth/login", {
    data: {
      email: "admin@e2e.test",
      password: process.env.SE_SMOKE_ADMIN_PASSWORD,
    },
  });
  expect(login.status()).toBe(200);
  // Separate contexts keep the admin session out of the member's localStorage.
  const admin = await browser.newPage({ baseURL });
  try {
    await admin.addInitScript(
      (value) => localStorage.setItem("pdf_system_token", value),
      (await login.json()).access_token,
    );
    await admin.goto("/admin/users");
    await admin.getByLabel("搜索用户").fill(email);
    const row = admin.getByRole("row").filter({ hasText: email });
    const dialog = admin.getByRole("dialog");
    async function setLimits(pages: number, mib: number) {
      await row.getByRole("button", { name: "配额", exact: true }).click();
      await dialog.getByLabel("每月 OCR 页数").fill(String(pages));
      await dialog.getByLabel("存储上限（MiB）").fill(String(mib));
      const saved = admin.waitForResponse(
        (r) => new URL(r.url()).pathname === policy && r.request().method() === "PUT",
      );
      await dialog.getByRole("button", { name: "保存配额" }).click();
      const response = await saved;
      expect(response.status()).toBe(200);
      expect((await response.json()).overrides).toEqual({
        monthly_pages: pages,
        storage_bytes: mib * 1024 * 1024,
      });
      await expect(dialog).toBeHidden();
    }

    await setLimits(7, 0);
    await member.getByRole("button", { name: "刷新用量" }).click();
    await expect(member.getByText("剩余 7 页", { exact: true })).toBeVisible();
    await expect(member.getByText(/已达到上限.*新增文件/)).toBeVisible();
    const pdf = await PDFDocument.create();
    pdf.addPage();
    await member.goto("/upload");
    await member.locator("input[type=file]").setInputFiles({
      name: "quota.pdf",
      mimeType: "application/pdf",
      buffer: Buffer.from(await pdf.save()),
    });
    const rejected = member.waitForResponse(
      (r) => new URL(r.url()).pathname === "/api/v1/files" && r.request().method() === "POST",
    );
    await member.getByRole("button", { name: "开始上传", exact: true }).click();
    expect((await rejected).status()).toBe(429);
    await expect(member.locator(".upload-queue")).toContainText("存储配额不足");
    const overview = await request.get("/api/v1/quota/overview", { headers });
    expect(await overview.json()).toMatchObject({ files: 0, storage_bytes: 0 });

    await setLimits(0, 1);
    await member.getByRole("button", { name: "上传剩余 / 重试失败项" }).click();
    await expect(member.locator(".upload-summary")).toContainText("成功 1");
    await member.goto("/quota");
    await expect(member.getByText(/已达到上限.*识别任务/)).toBeVisible();
    await expect(member.getByText("文件库 1 份", { exact: true })).toBeVisible();
    await expect(member.locator(".quota-summary small").filter({ hasText: "1 MiB" })).toBeVisible();
  } finally {
    await admin.close();
  }
});


test("a signed-in member sees a role change on focus and loses access on disable", async ({
  page, request,
}) => {
  const login = await request.post("/api/v1/auth/login", {
    data: { email: "admin@e2e.test", password: process.env.SE_SMOKE_ADMIN_PASSWORD },
  });
  const admin = { Authorization: `Bearer ${(await login.json()).access_token}` };
  const account = await request.post("/api/v1/auth/register", {
    data: { email: `${randomUUID()}@e2e.test`, password: "TestPassword123" },
  });
  const { access_token } = await account.json();
  const headers = { Authorization: `Bearer ${access_token}` };
  const me = await request.get("/api/v1/auth/me", { headers });
  const path = `/api/v1/auth/users/${(await me.json()).id}`;
  await page.addInitScript((token) => localStorage.setItem("pdf_system_token", token), access_token);
  await page.goto("/upload");
  const upload = page.getByRole("button", { name: "拖拽文件至此，或点击选择" });
  await expect(upload).toBeEnabled();
  for (const role of ["viewer", "user"]) {
    const result = await request.patch(path + "/role", { headers: admin, data: { role } });
    expect(result.status()).toBe(200);
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect(upload).toBeEnabled({ enabled: role === "user" });
  }
  expect((await request.patch(path + "/disabled", { headers: admin, data: { disabled: true } })).status()).toBe(200);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page).toHaveURL(/login/);
  expect((await request.get("/api/v1/quota", { headers })).status()).toBe(401);
});
