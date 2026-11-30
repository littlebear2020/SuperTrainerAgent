import { deflateSync } from "node:zlib";

import { expect, test, type Page, type Route } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

/**
 * 设置 → 用户管理（用户账号系统 Task 8、11）：搜索 / 分页 / 未设置回退 / 用户名纠错 / 代传代删头像 /
 * 管理员编辑自己时侧边栏立即更新；预建账号（先确认邮箱、成功提示用归一化邮箱、不回显不落地初始密码）与
 * 重置密码（一次性展示、可复制、关闭即清零、再次重置得新值）。
 *
 * 按真实 HTTP 契约 mock 网关（page.route），与真网关一样**要求 CSRF 双提交**。普通用户看不到入口属于
 * 角色门控，由 Vitest（settings-dialog-roles）覆盖：e2e 的 SSR 是 DEER_FLOW_AUTH_DISABLED 的合成管理员，
 * 构造不出普通用户会话。强制改密页（/setup）的行为由 Vitest 与 Task 12 的真实隔离栈验收覆盖。
 */

// Same id as the synthetic user the e2e SSR hands to AuthProvider (DEER_FLOW_AUTH_DISABLED):
// "the target is the signed-in admin" is an id comparison, and in production both ids are the
// same user's. A different id here would silently turn the self-edit case into "someone else".
const ADMIN_ID = "e2e-user";
const CSRF = "e2e-csrf-token";
const PAGE_SIZE = 20;
const TOTAL_USERS = 45;

interface MockUser {
  id: string;
  email: string;
  system_role: "admin" | "user";
  needs_setup: boolean;
  must_change_password: boolean;
  username: string | null;
  avatar_url: string | null;
  created_at: string;
  status: "normal";
}

// ── 一张真实可解码的 PNG ────────────────────────────────────────────────────

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(data: Buffer): number {
  let c = 0xffffffff;
  for (const byte of data) c = CRC_TABLE[(c ^ byte) & 0xff]! ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type: string, data: Buffer): Buffer {
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const out = Buffer.alloc(body.length + 8);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE(crc32(body), body.length + 4);
  return out;
}

function solidPng(size: number): Buffer {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8;
  ihdr[9] = 2;
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(size * 3, 0x66)]);
  const raw = Buffer.concat(Array.from({ length: size }, () => row));
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", deflateSync(raw)),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

const PNG = solidPng(16);

// ── 有状态的网关 mock ──────────────────────────────────────────────────────

const uid = (n: number) =>
  `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const versionOf = (n: number) => n.toString(16).padStart(32, "0");

interface AdminApi {
  users: MockUser[];
  listRequests: URL[];
  /** Every `POST /admin/users` body the gateway received (the passwords in them are throw-away mock values). */
  createRequests: Record<string, unknown>[];
  /** The id of every user a reset was requested for. */
  resetRequests: string[];
}

function seedUsers(): MockUser[] {
  // 最新创建的在最前（与网关的 created_at DESC 一致）：管理员自己在最前
  const users: MockUser[] = [
    {
      id: ADMIN_ID,
      email: "e2e@test.local",
      system_role: "admin",
      needs_setup: false,
      must_change_password: false,
      username: null,
      avatar_url: null,
      created_at: "2026-03-01T08:00:00+00:00",
      status: "normal",
    },
  ];
  for (let i = 1; i < TOTAL_USERS; i++) {
    users.push({
      id: uid(i + 1),
      email: `user-${String(i).padStart(2, "0")}@example.com`,
      system_role: "user",
      needs_setup: false,
      must_change_password: false,
      username: null,
      avatar_url: null,
      created_at: `2026-02-${String(28 - (i % 27)).padStart(2, "0")}T09:00:00+00:00`,
      status: "normal",
    });
  }
  users[1]!.username = "张三";
  users[2]!.username = "Alice_01";
  return users;
}

async function installAdminApi(page: Page, baseURL: string): Promise<AdminApi> {
  const api: AdminApi = {
    users: seedUsers(),
    listRequests: [],
    createRequests: [],
    resetRequests: [],
  };
  let avatarVersion = 0;
  let createdCount = 0;

  await page
    .context()
    .addCookies([{ name: "csrf_token", value: CSRF, url: baseURL }]);

  const json = (
    route: Route,
    status: number,
    body: unknown,
    headers: Record<string, string> = {},
  ) =>
    route.fulfill({
      status,
      contentType: "application/json",
      headers,
      body: JSON.stringify(body),
    });
  const structured = (
    route: Route,
    status: number,
    code: string,
    message: string,
  ) => json(route, status, { detail: { code, message } });
  const csrfRejected = (route: Route) =>
    route.request().headers()["x-csrf-token"] === CSRF
      ? null
      : json(route, 403, {
          detail: "CSRF token missing. Include X-CSRF-Token header.",
        });
  const find = (route: Route) => {
    const id = /\/admin\/users\/([^/?]+)/.exec(route.request().url())?.[1];
    return api.users.find((u) => u.id === id);
  };
  const replace = (updated: MockUser) => {
    api.users = api.users.map((u) => (u.id === updated.id ? updated : u));
    return updated;
  };

  await page.route("**/api/v1/auth/csrf-token", (route) =>
    json(route, 200, {}),
  );
  await page.route("**/api/v1/auth/invite-config", (route) =>
    json(route, 200, {
      enabled: false,
      code_masked: "",
      max_uses: null,
      current_uses: 0,
      expires_at: null,
    }),
  );
  // 管理员自己：refreshUser 读到的就是列表里那一行的当前状态
  await page.route("**/api/v1/auth/me", (route) => {
    const me = api.users.find((u) => u.id === ADMIN_ID)!;
    return json(route, 200, {
      id: me.id,
      email: me.email,
      system_role: me.system_role,
      needs_setup: false,
      must_change_password: false,
      username: me.username,
      avatar_url: me.avatar_url,
    });
  });

  // The gateway's own order of refusals for `POST /admin/users`: email required → initial password
  // → username format → conflicts. Its email normalization keeps the local part and lower-cases the domain.
  const createUser = (route: Route) => {
    const rejected = csrfRejected(route);
    if (rejected) return rejected;
    const body = route.request().postDataJSON() as Record<string, unknown>;
    api.createRequests.push(body);

    const { email, initial_password: password, username } = body;
    if (typeof email !== "string" || !email.trim()) {
      return structured(route, 422, "email_required", "Email is required");
    }
    if (
      typeof password !== "string" ||
      password.length < 8 ||
      ["password123", "12345678", "iloveyou"].includes(password.toLowerCase())
    ) {
      return structured(
        route,
        422,
        "initial_password_invalid",
        "Initial password is too weak",
      );
    }
    let name: string | null = null;
    if (typeof username === "string") {
      name = username.trim();
      if (
        !/^[\p{Script=Han}A-Za-z0-9_.-]{2,32}$/u.test(name) ||
        /^[_.-]+$/.test(name)
      ) {
        return structured(
          route,
          422,
          "username_invalid",
          "Username is invalid",
        );
      }
    }
    const [local = "", domain = ""] = email.trim().split("@");
    const normalized = `${local}@${domain.toLowerCase()}`;
    if (api.users.some((u) => u.email === normalized)) {
      return structured(
        route,
        409,
        "email_already_exists",
        "Email already registered",
      );
    }
    if (
      name !== null &&
      api.users.some(
        (u) => (u.username ?? "").toLowerCase() === name.toLowerCase(),
      )
    ) {
      return structured(
        route,
        409,
        "username_taken",
        "Username is already taken",
      );
    }
    createdCount += 1;
    const created: MockUser = {
      id: uid(1000 + createdCount),
      email: normalized,
      system_role: "user",
      needs_setup: false,
      must_change_password: true,
      username: name,
      avatar_url: null,
      created_at: "2026-03-02T08:00:00+00:00",
      status: "normal",
    };
    api.users.unshift(created); // newest first, like the gateway's created_at DESC
    return json(route, 201, created);
  };

  await page.route(/\/api\/v1\/auth\/admin\/users(\?.*)?$/, (route) => {
    if (route.request().method() === "POST") return createUser(route);
    const url = new URL(route.request().url());
    api.listRequests.push(url);
    const q = (url.searchParams.get("q") ?? "").toLowerCase();
    const pageNo = Number(url.searchParams.get("page") ?? "1");
    const size = Number(url.searchParams.get("page_size") ?? String(PAGE_SIZE));
    const matches = api.users.filter(
      (u) =>
        !q ||
        u.email.toLowerCase().includes(q) ||
        (u.username ?? "").toLowerCase().includes(q),
    );
    return json(
      route,
      200,
      {
        items: matches.slice((pageNo - 1) * size, pageNo * size),
        total: matches.length,
        page: pageNo,
        page_size: size,
        total_pages: Math.max(1, Math.ceil(matches.length / size)),
      },
      { "cache-control": "no-store" },
    );
  });

  await page.route(/\/api\/v1\/auth\/admin\/users\/[^/?]+$/, async (route) => {
    const rejected = csrfRejected(route);
    if (rejected) return rejected;
    const user = find(route);
    if (!user)
      return structured(route, 404, "user_not_found", "User not found");

    const { username } = route.request().postDataJSON() as { username: string };
    const trimmed = username.trim();
    if (
      !/^[\p{Script=Han}A-Za-z0-9_.-]{2,32}$/u.test(trimmed) ||
      /^[_.-]+$/.test(trimmed)
    ) {
      return structured(route, 422, "username_invalid", "Username is invalid");
    }
    if (
      api.users.some(
        (u) =>
          u.id !== user.id &&
          (u.username ?? "").toLowerCase() === trimmed.toLowerCase(),
      )
    ) {
      return structured(
        route,
        409,
        "username_taken",
        "Username is already taken",
      );
    }
    return json(route, 200, replace({ ...user, username: trimmed }));
  });

  await page.route(
    /\/api\/v1\/auth\/admin\/users\/[^/?]+\/avatar$/,
    async (route) => {
      const rejected = csrfRejected(route);
      if (rejected) return rejected;
      const user = find(route);
      if (!user)
        return structured(route, 404, "user_not_found", "User not found");

      if (route.request().method() === "DELETE") {
        return json(route, 200, replace({ ...user, avatar_url: null }));
      }
      const body = (
        route.request().postDataBuffer() ?? Buffer.alloc(0)
      ).toString("latin1");
      const fileType =
        /filename="[^"]*"\r\nContent-Type: ([^\r\n]+)/.exec(body)?.[1] ?? "";
      if (!["image/png", "image/jpeg", "image/webp"].includes(fileType)) {
        return structured(
          route,
          415,
          "avatar_unsupported_type",
          "Avatar must be a JPEG, PNG or WEBP image",
        );
      }
      avatarVersion += 1;
      return json(
        route,
        200,
        replace({
          ...user,
          avatar_url: `/api/v1/auth/users/${user.id}/avatar?v=${versionOf(avatarVersion)}`,
        }),
      );
    },
  );

  // 一次性临时密码：每次重置都是新值；管理员目标一律 403（界面不给管理员行提供入口，这里按契约兜底）
  await page.route(
    /\/api\/v1\/auth\/admin\/users\/[^/?]+\/reset-password$/,
    (route) => {
      const rejected = csrfRejected(route);
      if (rejected) return rejected;
      const user = find(route);
      if (!user)
        return structured(route, 404, "user_not_found", "User not found");
      if (user.system_role === "admin") {
        return structured(
          route,
          403,
          "admin_target_forbidden",
          "Administrator passwords can only be reset from the server CLI",
        );
      }
      api.resetRequests.push(user.id);
      return json(
        route,
        200,
        {
          temporary_password: `E2eTempPw${String(api.resetRequests.length).padStart(3, "0")}`,
        },
        { "cache-control": "no-store" },
      );
    },
  );

  // 头像读取：只有「当前版本」可读，旧 URL 404
  await page.route("**/api/v1/auth/users/**", (route) => {
    const url = new URL(route.request().url());
    const id = /\/users\/([^/]+)\/avatar/.exec(url.pathname)?.[1];
    const user = api.users.find((u) => u.id === id);
    if (user?.avatar_url?.endsWith(`v=${url.searchParams.get("v")}`)) {
      return route.fulfill({
        status: 200,
        contentType: "image/png",
        body: PNG,
      });
    }
    return structured(route, 404, "avatar_not_found", "Avatar not found");
  });

  return api;
}

// ── 页面辅助 ─────────────────────────────────────────────────────────────────

const rows = (page: Page) => page.locator("[data-testid='user-row']");
const rowByEmail = (page: Page, email: string) =>
  rows(page).filter({
    has: page.locator("[data-testid='user-row-email']", { hasText: email }),
  });
const sidebarIdentity = (page: Page) =>
  page.locator("[data-sidebar='sidebar'] [title='e2e@test.local']");

async function openUserManagement(page: Page) {
  await page.goto("/workspace");
  await page
    .locator("[data-sidebar='sidebar']")
    .getByRole("button", { name: "设置", exact: true })
    .click();
  const dialog = page.getByRole("dialog");
  await dialog
    .locator("nav")
    .getByRole("button", { name: "用户管理", exact: true })
    .click();
  await expect(rows(page).first()).toBeVisible();
  return dialog;
}

async function search(page: Page, term: string) {
  await page.getByTestId("users-search-input").fill(term);
  await page.getByTestId("users-search-submit").click();
}

test.describe("User management", () => {
  let api: AdminApi;

  test.beforeEach(async ({ page, baseURL }) => {
    mockLangGraphAPI(page, { threads: [] });
    api = await installAdminApi(page, baseURL!);
  });

  test("pages 20 users at a time and shows 未设置 for users without a username", async ({
    page,
  }) => {
    await openUserManagement(page);

    await expect(rows(page)).toHaveCount(20);
    await expect(page.getByTestId("users-page-info")).toHaveText(
      "第 1 / 3 页 · 共 45 位用户",
    );
    await expect(page.getByTestId("users-prev")).toBeDisabled();
    await expect(
      rowByEmail(page, "e2e@test.local").getByTestId("user-row-name"),
    ).toContainText("未设置");
    await expect(
      rowByEmail(page, "e2e@test.local").getByTestId("user-row-role"),
    ).toHaveText("管理员");
    await expect(
      rowByEmail(page, "user-01@example.com").getByTestId("user-row-name"),
    ).toContainText("张三");
    await expect(
      rowByEmail(page, "user-03@example.com").getByTestId("user-row-name"),
    ).toContainText("未设置");

    await page.getByTestId("users-next").click();
    await expect(page.getByTestId("users-page-info")).toHaveText(
      "第 2 / 3 页 · 共 45 位用户",
    );
    await expect(rows(page)).toHaveCount(20);

    await page.getByTestId("users-next").click();
    await expect(page.getByTestId("users-page-info")).toHaveText(
      "第 3 / 3 页 · 共 45 位用户",
    );
    await expect(rows(page)).toHaveCount(5);
    await expect(page.getByTestId("users-next")).toBeDisabled();

    const sizes = new Set(
      api.listRequests.map((u) => u.searchParams.get("page_size")),
    );
    expect([...sizes]).toEqual([String(PAGE_SIZE)]);
  });

  test("searches by email and by username, and shows an empty state", async ({
    page,
  }) => {
    await openUserManagement(page);

    await search(page, "user-07");
    await expect(rows(page)).toHaveCount(1);
    await expect(rows(page).first().getByTestId("user-row-email")).toHaveText(
      "user-07@example.com",
    );

    await search(page, "张");
    await expect(rows(page)).toHaveCount(1);
    await expect(rows(page).first().getByTestId("user-row-name")).toContainText(
      "张三",
    );

    await search(page, "ALICE");
    await expect(rows(page)).toHaveCount(1);
    await expect(rows(page).first().getByTestId("user-row-email")).toHaveText(
      "user-02@example.com",
    );

    await search(page, "nobody-matches-this");
    await expect(page.getByTestId("users-empty")).toHaveText("没有匹配的用户");
  });

  test("searching from page 2 starts again at page 1", async ({ page }) => {
    await openUserManagement(page);
    await page.getByTestId("users-next").click();
    await expect(page.getByTestId("users-page-info")).toContainText(
      "第 2 / 3 页",
    );

    await search(page, "example.com");

    await expect(page.getByTestId("users-page-info")).toContainText("第 1 /");
    const last = api.listRequests.at(-1)!;
    expect(last.searchParams.get("q")).toBe("example.com");
    expect(last.searchParams.get("page")).toBe("1");
  });

  test("corrects a username: only that row changes, and the list is not reloaded", async ({
    page,
  }) => {
    const dialog = await openUserManagement(page);
    const requestsBefore = api.listRequests.length;

    await rowByEmail(page, "user-05@example.com")
      .getByTestId("user-row-edit")
      .click();
    const editor = page.locator("[data-slot='dialog-content']").last();
    await expect(editor).toContainText("编辑用户");
    await expect(editor.getByTestId("edit-user-email")).toHaveText(
      "user-05@example.com",
    );
    await editor.getByTestId("profile-username-input").fill("  Fixed_Name ");
    await editor.getByTestId("profile-username-save").click();

    await expect(editor.getByRole("status")).toHaveText("用户名已保存");
    await expect(
      rowByEmail(page, "user-05@example.com").getByTestId("user-row-name"),
    ).toContainText("Fixed_Name");
    await expect(
      rowByEmail(page, "user-06@example.com").getByTestId("user-row-name"),
    ).toContainText("未设置");
    expect(api.listRequests.length).toBe(requestsBefore);
    await expect(dialog).toBeVisible();
  });

  test("keeps the editor open and the row unchanged on a duplicate username", async ({
    page,
  }) => {
    await openUserManagement(page);

    await rowByEmail(page, "user-05@example.com")
      .getByTestId("user-row-edit")
      .click();
    const editor = page.locator("[data-slot='dialog-content']").last();
    await editor.getByTestId("profile-username-input").fill("alice_01");
    await editor.getByTestId("profile-username-save").click();

    await expect(editor.getByRole("alert")).toHaveText("该用户名已被占用");
    await expect(
      rowByEmail(page, "user-05@example.com").getByTestId("user-row-name"),
    ).toContainText("未设置");
    await expect(editor.getByTestId("profile-username-input")).toHaveValue(
      "alice_01",
    );
  });

  test("uploads and removes an avatar on behalf of a user", async ({
    page,
  }) => {
    await openUserManagement(page);
    const target = rowByEmail(page, "user-05@example.com");

    await target.getByTestId("user-row-edit").click();
    const editor = page.locator("[data-slot='dialog-content']").last();
    await editor
      .getByTestId("profile-avatar-file-input")
      .setInputFiles({ name: "a.png", mimeType: "image/png", buffer: PNG });

    await expect(editor.getByRole("status")).toHaveText("头像已更新");
    const image = target.locator("img");
    await expect(image).toHaveAttribute(
      "src",
      /^\/api\/v1\/auth\/users\/.+\/avatar\?v=[0-9a-f]{32}$/,
    );
    await expect
      .poll(() => image.evaluate((el: HTMLImageElement) => el.naturalWidth))
      .toBeGreaterThan(0);

    await editor.getByTestId("profile-avatar-remove").click();
    await expect(editor.getByRole("status")).toHaveText("头像已删除");
    await expect(target.locator("img")).toHaveCount(0);
    await expect(target.getByTestId("user-avatar")).toHaveText("U");
  });

  test("rejects an unsupported avatar format with a clear message", async ({
    page,
  }) => {
    await openUserManagement(page);
    await rowByEmail(page, "user-05@example.com")
      .getByTestId("user-row-edit")
      .click();
    const editor = page.locator("[data-slot='dialog-content']").last();

    await editor.getByTestId("profile-avatar-file-input").setInputFiles({
      name: "evil.svg",
      mimeType: "image/svg+xml",
      buffer: Buffer.from("<svg/>"),
    });

    await expect(editor.getByRole("alert")).toHaveText(
      "仅支持 JPG、PNG、WEBP 图片",
    );
    await expect(
      rowByEmail(page, "user-05@example.com").locator("img"),
    ).toHaveCount(0);
  });

  test("an admin correcting their own account updates the sidebar at once", async ({
    page,
  }) => {
    await openUserManagement(page);
    await expect(sidebarIdentity(page)).toContainText("e2e");

    await rowByEmail(page, "e2e@test.local")
      .getByTestId("user-row-edit")
      .click();
    const editor = page.locator("[data-slot='dialog-content']").last();
    await editor.getByTestId("profile-username-input").fill("Site_Admin");
    await editor.getByTestId("profile-username-save").click();

    await expect(editor.getByRole("status")).toHaveText("用户名已保存");
    await expect(sidebarIdentity(page)).toContainText("Site_Admin");
    await expect(
      rowByEmail(page, "e2e@test.local").getByTestId("user-row-name"),
    ).toContainText("Site_Admin");
  });

  // ── 预建账号与重置密码（计划 Task 11）──────────────────────────────────────
  // 下面所有「密码」都是只给 mock 网关用的一次性假值，不是任何真实凭据；断言只比较、不截图、不 attach。

  const INITIAL_PASSWORD = "E2e-fake-initial-1";
  const TYPED_EMAIL = "New.User@EXAMPLE.COM"; // 大写域名：网关会把域名归一化为小写
  const LOGIN_EMAIL = "New.User@example.com";

  async function openCreateDialog(page: Page) {
    await openUserManagement(page);
    await page.getByTestId("users-create").click();
    await expect(page.getByTestId("create-user-email")).toBeVisible();
  }

  async function fillCreateForm(
    page: Page,
    values: { email?: string; password?: string; username?: string },
  ) {
    await page.getByTestId("create-user-email").fill(values.email ?? "");
    await page.getByTestId("create-user-password").fill(values.password ?? "");
    await page.getByTestId("create-user-username").fill(values.username ?? "");
  }

  /** Submit the form and confirm the address in the second step. */
  async function submitAndConfirm(page: Page) {
    await page.getByTestId("create-user-submit").click();
    await page.getByTestId("create-user-confirm-submit").click();
  }

  /** Nothing the admin typed may be left on the page or in browser storage. */
  async function expectNoTrace(page: Page, secret: string) {
    await expect(page.locator("body")).not.toContainText(secret);
    const stored = await page.evaluate(() =>
      JSON.stringify({
        local: { ...localStorage },
        session: { ...sessionStorage },
      }),
    );
    expect(stored.includes(secret)).toBe(false);
  }

  test("pre-creates an account: nothing is sent until the email is confirmed, and the notice shows the normalized login address", async ({
    page,
  }) => {
    await openCreateDialog(page);
    await fillCreateForm(page, {
      email: TYPED_EMAIL,
      password: INITIAL_PASSWORD,
    });

    await page.getByTestId("create-user-submit").click();
    await expect(page.getByTestId("create-user-confirm-email")).toHaveText(
      TYPED_EMAIL,
    );
    expect(api.createRequests).toHaveLength(0);

    // 取消确认：回到表单，输入原样保留，仍然什么都没发
    await page.getByTestId("create-user-confirm-back").click();
    await expect(page.getByTestId("create-user-confirm-email")).toHaveCount(0);
    await expect(page.getByTestId("create-user-email")).toHaveValue(
      TYPED_EMAIL,
    );
    await expect(page.getByTestId("create-user-password")).toHaveValue(
      INITIAL_PASSWORD,
    );
    expect(api.createRequests).toHaveLength(0);

    await submitAndConfirm(page);

    // 成功提示用网关返回的归一化邮箱，而不是表单里输入的
    const notice = page.getByTestId("users-created-notice");
    await expect(notice).toContainText(`已创建账号 ${LOGIN_EMAIL}`);
    await expect(notice).not.toContainText(TYPED_EMAIL);
    expect(api.createRequests).toHaveLength(1);
    expect(api.createRequests[0]).toMatchObject({
      email: TYPED_EMAIL,
      username: null,
    });

    // 表单已卸载；列表刷新并带上新账号；管理员自己的会话不变
    await expect(page.getByTestId("create-user-password")).toHaveCount(0);
    await expect(rowByEmail(page, LOGIN_EMAIL)).toHaveCount(1);
    await expect(page.getByTestId("users-page-info")).toContainText(
      "共 46 位用户",
    );
    await expect(sidebarIdentity(page)).toContainText("e2e");
    await expectNoTrace(page, INITIAL_PASSWORD);

    await page.getByTestId("users-created-notice-dismiss").click();
    await expect(notice).toHaveCount(0);
  });

  test("can set an optional username while pre-creating", async ({ page }) => {
    await openCreateDialog(page);
    await fillCreateForm(page, {
      email: "with-name@example.com",
      password: INITIAL_PASSWORD,
      username: "  Newbie_01 ",
    });

    await submitAndConfirm(page);

    await expect(page.getByTestId("users-created-notice")).toBeVisible();
    expect(api.createRequests[0]).toMatchObject({ username: "Newbie_01" });
    await expect(
      rowByEmail(page, "with-name@example.com").getByTestId("user-row-name"),
    ).toContainText("Newbie_01");
    await expectNoTrace(page, INITIAL_PASSWORD);
  });

  test("refuses a short initial password locally and a common one at the gateway, keeping what was typed", async ({
    page,
  }) => {
    await openCreateDialog(page);

    await fillCreateForm(page, {
      email: "weak@example.com",
      password: "short7!",
    });
    await page.getByTestId("create-user-submit").click();
    await expect(page.getByTestId("create-user-password-error")).toHaveText(
      "密码至少 8 位",
    );
    await expect(page.getByTestId("create-user-confirm-email")).toHaveCount(0);
    expect(api.createRequests).toHaveLength(0);

    await fillCreateForm(page, {
      email: "weak@example.com",
      password: "password123",
    });
    await submitAndConfirm(page);

    await expect(page.getByTestId("create-user-error")).toHaveText(
      "初始密码至少 8 位，且不能是常见的弱密码",
    );
    expect(api.createRequests).toHaveLength(1);
    await expect(page.getByTestId("create-user-email")).toHaveValue(
      "weak@example.com",
    );
    await expect(page.getByTestId("users-created-notice")).toHaveCount(0);
    expect(api.users).toHaveLength(TOTAL_USERS);
  });

  test("explains an email or username that is already taken, and creates nothing", async ({
    page,
  }) => {
    await openCreateDialog(page);

    await fillCreateForm(page, {
      email: "user-05@example.com",
      password: INITIAL_PASSWORD,
    });
    await submitAndConfirm(page);
    await expect(page.getByTestId("create-user-error")).toHaveText(
      "该邮箱已被注册",
    );

    await fillCreateForm(page, {
      email: "someone-new@example.com",
      password: INITIAL_PASSWORD,
      username: "ALICE_01",
    });
    await submitAndConfirm(page);
    await expect(page.getByTestId("create-user-error")).toHaveText(
      "该用户名已被占用",
    );

    expect(api.createRequests).toHaveLength(2);
    expect(api.users).toHaveLength(TOTAL_USERS);
    await expect(page.getByTestId("users-created-notice")).toHaveCount(0);
  });

  test("offers a password reset on ordinary users only", async ({ page }) => {
    await openUserManagement(page);

    await expect(
      rowByEmail(page, "user-05@example.com").getByTestId("user-row-reset"),
    ).toHaveText("重置密码");
    await expect(
      rowByEmail(page, "e2e@test.local").getByTestId("user-row-reset"),
    ).toHaveCount(0);
  });

  test("shows a temporary password once: copyable, gone after closing, and a second reset gives a new one", async ({
    page,
    context,
  }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await openUserManagement(page);
    const target = rowByEmail(page, "user-05@example.com");
    const shown = page.getByTestId("reset-password-value");

    // 先确认目标与影响，确认前什么都没发
    await target.getByTestId("user-row-reset").click();
    const dialog = page.locator("[data-slot='dialog-content']").last();
    await expect(dialog).toContainText("user-05@example.com");
    await expect(shown).toHaveCount(0);
    expect(api.resetRequests).toHaveLength(0);

    await page.getByTestId("reset-password-confirm").click();
    await expect(shown).toHaveText(/^[A-Za-z0-9]{12}$/);
    const first = (await shown.textContent())!;
    const targetId = api.users.find(
      (u) => u.email === "user-05@example.com",
    )!.id;
    expect(api.resetRequests).toEqual([targetId]);

    // 可复制：剪贴板里是同一个值
    await page.getByTestId("reset-password-copy").click();
    await expect(page.getByTestId("reset-password-copy-status")).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      first,
    );

    // 关闭后不可回看
    await page.getByTestId("reset-password-done").click();
    await expect(shown).toHaveCount(0);
    await expectNoTrace(page, first);

    // 重开：回到确认步骤，不出现旧值；再次重置得到新值
    await target.getByTestId("user-row-reset").click();
    await expect(shown).toHaveCount(0);
    await expectNoTrace(page, first);
    await page.getByTestId("reset-password-confirm").click();
    await expect(shown).toHaveText(/^[A-Za-z0-9]{12}$/);
    const second = (await shown.textContent())!;
    expect(second).not.toBe(first);
    expect(api.resetRequests).toHaveLength(2);

    // ESC 同样关闭并清零
    await page.keyboard.press("Escape");
    await expect(shown).toHaveCount(0);
    await expectNoTrace(page, second);
    await expect(page.getByRole("dialog")).toBeVisible(); // 设置对话框还在
  });
});
