import { expect, test, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { PDFDocument } from "pdf-lib";

function responseFor(page: Page, method: string, path: string) {
  return page.waitForResponse(
    (response) => response.request().method() === method &&
      new URL(response.url()).pathname === path,
  );
}

test("custom role assignment and removal update a signed-in member's upload queue on focus", async ({
  page: member, browser, baseURL, request,
}) => {
  const email = `${randomUUID()}@e2e.test`;
  const roleName = `仅查看-${randomUUID()}`;
  const registration = await request.post("/api/v1/auth/register", {
    data: { email, password: "TestPassword123" },
  });
  expect(registration.status()).toBe(201);
  const token = (await registration.json()).access_token;
  const headers = { Authorization: `Bearer ${token}` };
  const me = await request.get("/api/v1/auth/me", { headers });
  expect(me.status()).toBe(200);
  const assignment = `/api/v1/rbac/users/${(await me.json()).id}/roles`;

  await member.addInitScript((value) => localStorage.setItem("pdf_system_token", value), token);
  await member.goto("/upload");
  const choose = member.getByRole("button", { name: "拖拽文件至此，或点击选择" });
  const start = member.getByRole("button", { name: "开始上传", exact: true });
  await expect(choose).toBeEnabled();
  const pdf = await PDFDocument.create();
  pdf.addPage();
  const file = { name: "rbac.pdf", mimeType: "application/pdf", buffer: Buffer.from(await pdf.save()) };
  await member.locator("input[type=file]").setInputFiles(file);
  await expect(start).toBeEnabled();

  const login = await request.post("/api/v1/auth/login", {
    data: { email: "admin@e2e.test", password: process.env.SE_SMOKE_ADMIN_PASSWORD },
  });
  expect(login.status()).toBe(200);
  const admin = await browser.newPage({ baseURL });
  try {
    await admin.addInitScript(
      (value) => localStorage.setItem("pdf_system_token", value),
      (await login.json()).access_token,
    );
    await admin.goto("/admin/roles");
    const dialog = admin.getByRole("dialog");
    await admin.getByRole("button", { name: "新建角色" }).click();
    await dialog.getByLabel("角色名称").fill(roleName);
    await dialog.getByRole("checkbox", { name: "查看", exact: true }).check();
    const creating = responseFor(admin, "POST", "/api/v1/rbac/roles");
    await dialog.getByRole("button", { name: "保存角色" }).click();
    const created = await creating;
    expect(created.status()).toBe(201);
    const role = await created.json();
    expect(role).toMatchObject({ name: roleName, permissions: ["view"] });
    await expect(dialog).toBeHidden();
    const roleRow = admin.getByRole("table", { name: "自定义角色" })
      .getByRole("row").filter({ hasText: roleName });
    await expect(roleRow).toBeVisible();

    await admin.getByLabel("搜索用户").fill(email);
    const memberRow = admin.getByRole("table", { name: "用户角色分配" })
      .getByRole("row").filter({ hasText: email });
    for (const restrict of [true, false]) {
      await admin.bringToFront();
      await memberRow.getByRole("button", { name: "分配角色" }).click();
      const checkbox = dialog.getByRole("checkbox", { name: roleName });
      await expect(checkbox).toBeChecked({ checked: !restrict });
      await checkbox.setChecked(restrict);
      const saving = responseFor(admin, "PUT", assignment);
      await dialog.getByRole("button", {
        name: restrict ? "保存分配" : "确认恢复默认权限",
      }).click();
      const saved = await saving;
      expect(saved.status()).toBe(200);
      const account = await saved.json();
      expect(account.role_ids).toEqual(restrict ? [role.id] : []);
      await expect(dialog).toBeHidden();
      await expect(memberRow).toContainText(restrict ? roleName : "系统默认");
      await expect(roleRow.getByRole("button", { name: "删除" })).toBeEnabled({ enabled: !restrict });

      // Headless Chromium may keep both pages focused. Trigger the same listener without reloading.
      const refreshing = responseFor(member, "GET", "/api/v1/rbac/me");
      await member.bringToFront();
      await member.evaluate(() => window.dispatchEvent(new Event("focus")));
      const refreshed = await refreshing;
      expect(refreshed.status()).toBe(200);
      const { permissions } = await refreshed.json();
      expect(permissions).toEqual(account.permissions);
      expect(permissions.includes("upload")).toBe(!restrict);
      await expect(member).toHaveURL(/\/upload$/);
      await expect(choose).toBeEnabled({ enabled: !restrict });
      await expect(start).toBeEnabled({ enabled: !restrict });
      if (restrict) {
        const denied = await request.post("/api/v1/files", { headers, multipart: { file } });
        expect(denied.status()).toBe(403);
      }
    }

    const uploading = responseFor(member, "POST", "/api/v1/files");
    await start.click();
    expect((await uploading).status()).toBe(201);
    await expect(member.locator(".upload-summary")).toContainText("成功 1");

    await admin.bringToFront();
    await roleRow.getByRole("button", { name: "删除" }).click();
    const deleting = responseFor(admin, "DELETE", `/api/v1/rbac/roles/${role.id}`);
    await dialog.getByRole("button", { name: "确认删除" }).click();
    expect((await deleting).status()).toBe(200);
    await expect(dialog).toBeHidden();
    await expect(roleRow).toHaveCount(0);
  } finally {
    await admin.close();
  }
});
