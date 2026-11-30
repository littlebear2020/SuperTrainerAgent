import { deflateSync } from "node:zlib";

import { expect, test, type Page, type Route } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

/**
 * 个人资料（用户账号系统 Task 7）：用户名 / 受保护头像 / 无用户名回退。
 *
 * 按真实 HTTP 契约 mock 网关（page.route）：PATCH /me、POST|DELETE /me/avatar、
 * GET /users/{id}/avatar?v=…、结构化错误码、2MiB 上限、nginx 超限的 HTML 413。
 * mock 与真网关一样**要求 CSRF 双提交**——前端漏带头就会拿到 403，用例随即变红。
 *
 * 持久化（刷新 / 重新登录后仍在）在 e2e 里用「触发一次 visibilitychange → AuthProvider 重新
 * 拉取 /me」代替整页刷新：e2e 的 SSR 是 DEER_FLOW_AUTH_DISABLED 的合成用户，整页刷新只会回到
 * 合成用户。真正的刷新 / 重新登录由 PR C 的隔离栈行为验收覆盖。
 */

const USER_ID = "123e4567-e89b-42d3-a456-426614174000";
const CSRF = "e2e-csrf-token";
const TWO_MIB = 2 * 1024 * 1024;

interface MockUser {
  id: string;
  email: string;
  system_role: "admin" | "user";
  needs_setup: boolean;
  must_change_password: boolean;
  username: string | null;
  avatar_url: string | null;
}

// ── 一张真实可解码的 PNG（不依赖手敲的 base64）────────────────────────────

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
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // truecolor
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

interface AccountApi {
  user: MockUser;
  /** 其他人已占用的用户名（小写）；与网关一样不区分大小写。 */
  taken: Set<string>;
  csrfHeaders: (string | undefined)[];
  uploadContentTypes: (string | undefined)[];
}

const versionOf = (n: number) => n.toString(16).padStart(32, "0");

async function installAccountApi(
  page: Page,
  baseURL: string,
  initial: Partial<MockUser> = {},
): Promise<AccountApi> {
  const api: AccountApi = {
    user: {
      id: USER_ID,
      email: "e2e@test.local",
      system_role: "admin",
      needs_setup: false,
      must_change_password: false,
      username: null,
      avatar_url: null,
      ...initial,
    },
    taken: new Set(["alice"]),
    csrfHeaders: [],
    uploadContentTypes: [],
  };
  let avatarVersion = 0;

  await page
    .context()
    .addCookies([{ name: "csrf_token", value: CSRF, url: baseURL }]);

  const json = (route: Route, status: number, body: unknown) =>
    route.fulfill({
      status,
      contentType: "application/json",
      body: JSON.stringify(body),
    });
  const structured = (
    route: Route,
    status: number,
    code: string,
    message: string,
  ) => json(route, status, { detail: { code, message } });
  const csrfRejected = (route: Route) => {
    const header = route.request().headers()["x-csrf-token"];
    api.csrfHeaders.push(header);
    return header === CSRF
      ? null
      : json(route, 403, {
          detail: "CSRF token missing. Include X-CSRF-Token header.",
        });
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

  await page.route("**/api/v1/auth/me", async (route) => {
    const request = route.request();
    if (request.method() === "GET") return json(route, 200, api.user);
    const rejected = csrfRejected(route);
    if (rejected) return rejected;

    const { username } = request.postDataJSON() as { username: string };
    const trimmed = username.trim();
    if (
      !/^[\p{Script=Han}A-Za-z0-9_.-]{2,32}$/u.test(trimmed) ||
      /^[_.-]+$/.test(trimmed)
    ) {
      return structured(route, 422, "username_invalid", "Username is invalid");
    }
    if (api.taken.has(trimmed.toLowerCase())) {
      return structured(
        route,
        409,
        "username_taken",
        "Username is already taken",
      );
    }
    api.user = { ...api.user, username: trimmed };
    return json(route, 200, api.user);
  });

  await page.route("**/api/v1/auth/me/avatar", async (route) => {
    const request = route.request();
    const rejected = csrfRejected(route);
    if (rejected) return rejected;

    if (request.method() === "DELETE") {
      api.user = { ...api.user, avatar_url: null };
      return json(route, 200, api.user);
    }

    api.uploadContentTypes.push(request.headers()["content-type"]);
    const body = request.postDataBuffer() ?? Buffer.alloc(0);
    const part = /filename="([^"]*)"\r\nContent-Type: ([^\r\n]+)/.exec(
      body.toString("latin1"),
    );
    const [filename, fileType] = [part?.[1] ?? "", part?.[2] ?? ""];

    if (filename === "nginx-limit.png") {
      // nginx 在网关看到请求之前就拒绝：HTML 413，没有 JSON
      return route.fulfill({
        status: 413,
        contentType: "text/html",
        body: "<html><body><h1>413 Request Entity Too Large</h1></body></html>",
      });
    }
    if (body.length > TWO_MIB) {
      return structured(
        route,
        413,
        "avatar_too_large",
        "Avatar must be 2 MiB or smaller",
      );
    }
    if (!["image/png", "image/jpeg", "image/webp"].includes(fileType)) {
      return structured(
        route,
        415,
        "avatar_unsupported_type",
        "Avatar must be a JPEG, PNG or WEBP image",
      );
    }
    avatarVersion += 1;
    api.user = {
      ...api.user,
      avatar_url: `/api/v1/auth/users/${USER_ID}/avatar?v=${versionOf(avatarVersion)}`,
    };
    return json(route, 200, api.user);
  });

  // 头像读取：只有「当前版本」可读，旧 URL 404（与网关一致）
  await page.route("**/api/v1/auth/users/**", (route) => {
    const version = new URL(route.request().url()).searchParams.get("v");
    if (api.user.avatar_url?.endsWith(`v=${version}`)) {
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

const sidebarIdentity = (page: Page) =>
  page.locator("[data-sidebar='sidebar'] [title='e2e@test.local']");
const sidebarAvatar = (page: Page) =>
  page.locator("[data-sidebar='sidebar'] [data-testid='user-avatar']");

async function openProfile(page: Page) {
  await page.goto("/workspace");
  await page
    .locator("[data-sidebar='sidebar']")
    .getByRole("button", { name: "设置", exact: true })
    .click();
  const dialog = page.getByRole("dialog");
  await dialog
    .locator("nav")
    .getByRole("button", { name: "账号", exact: true })
    .click();
  await expect(dialog.getByTestId("profile-username-input")).toBeVisible();
  return dialog;
}

/** 模拟「刷新」：触发 visibilitychange，AuthProvider 会重新拉取 /me。 */
async function refreshFromServer(page: Page) {
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
}

test.describe("Account profile", () => {
  let api: AccountApi;

  test.beforeEach(async ({ page, baseURL }) => {
    mockLangGraphAPI(page, { threads: [] });
    api = await installAccountApi(page, baseURL!);
  });

  test("falls back to the email prefix and an initial when no username is set", async ({
    page,
  }) => {
    const dialog = await openProfile(page);

    await expect(sidebarIdentity(page)).toContainText("e2e");
    await expect(sidebarAvatar(page)).toHaveAttribute(
      "data-avatar-state",
      "initial",
    );
    await expect(sidebarAvatar(page)).toHaveText("E");
    await expect(dialog.getByTestId("profile-email")).toHaveText(
      "e2e@test.local",
    );
    await expect(dialog.getByTestId("profile-username-input")).toHaveValue("");
    await expect(dialog.getByTestId("profile-username-save")).toBeDisabled();
  });

  test("changes the username, updates the sidebar at once and keeps it after a refresh", async ({
    page,
  }) => {
    const dialog = await openProfile(page);

    await dialog.getByTestId("profile-username-input").fill("  Zhang_San  ");
    await dialog.getByTestId("profile-username-save").click();

    await expect(dialog.getByRole("status")).toHaveText("用户名已保存");
    await expect(sidebarIdentity(page)).toContainText("Zhang_San");
    await expect(sidebarAvatar(page)).toHaveText("Z");
    await expect(dialog.getByTestId("profile-username-input")).toHaveValue(
      "Zhang_San",
    );

    await refreshFromServer(page);
    await expect(sidebarIdentity(page)).toContainText("Zhang_San");
    await expect(dialog.getByTestId("profile-username-input")).toHaveValue(
      "Zhang_San",
    );
  });

  test("refuses a case-variant of someone else's username without changing anything", async ({
    page,
  }) => {
    const dialog = await openProfile(page);

    await dialog.getByTestId("profile-username-input").fill("ALICE");
    await dialog.getByTestId("profile-username-save").click();

    await expect(dialog.getByRole("alert")).toHaveText("该用户名已被占用");
    await expect(sidebarIdentity(page)).toContainText("e2e");
    await expect(dialog.getByTestId("profile-username-input")).toHaveValue(
      "ALICE",
    );
  });

  test("rejects an invalid username locally, without a request", async ({
    page,
  }) => {
    const dialog = await openProfile(page);

    await dialog.getByTestId("profile-username-input").fill("a");
    await dialog.getByTestId("profile-username-save").click();

    await expect(dialog.getByRole("alert")).toContainText("2–32 个字符");
  });

  test("uploads an avatar: sidebar and profile both show the protected image, and it survives a refresh", async ({
    page,
  }) => {
    const dialog = await openProfile(page);

    await dialog.getByTestId("profile-avatar-file-input").setInputFiles({
      name: "me.png",
      mimeType: "image/png",
      buffer: PNG,
    });

    await expect(dialog.getByRole("status")).toHaveText("头像已更新");
    const profileImage = dialog.locator("[data-testid='user-avatar'] img");
    const sidebarImage = sidebarAvatar(page).locator("img");
    for (const image of [profileImage, sidebarImage]) {
      await expect(image).toHaveAttribute(
        "src",
        new RegExp(`^/api/v1/auth/users/${USER_ID}/avatar\\?v=[0-9a-f]{32}$`),
      );
      await expect
        .poll(() => image.evaluate((el: HTMLImageElement) => el.naturalWidth))
        .toBeGreaterThan(0);
    }
    expect(api.uploadContentTypes[0]).toMatch(
      /^multipart\/form-data; boundary=/,
    );
    expect(api.csrfHeaders.every((header) => header === CSRF)).toBe(true);

    await refreshFromServer(page);
    await expect(sidebarImage).toBeVisible();
    await expect(dialog.getByTestId("profile-avatar-remove")).toBeVisible();
  });

  test("removes the avatar and falls back to the initial everywhere", async ({
    page,
  }) => {
    const dialog = await openProfile(page);
    await dialog
      .getByTestId("profile-avatar-file-input")
      .setInputFiles({ name: "me.png", mimeType: "image/png", buffer: PNG });
    await expect(sidebarAvatar(page).locator("img")).toBeVisible();

    await dialog.getByTestId("profile-avatar-remove").click();

    await expect(dialog.getByRole("status")).toHaveText("头像已删除");
    await expect(sidebarAvatar(page)).toHaveAttribute(
      "data-avatar-state",
      "initial",
    );
    await expect(sidebarAvatar(page)).toHaveText("E");
    await expect(dialog.getByTestId("profile-avatar-remove")).toHaveCount(0);
  });

  test("explains unsupported formats, oversized files and nginx's HTML 413 — and keeps the old avatar", async ({
    page,
  }) => {
    const dialog = await openProfile(page);
    const input = dialog.getByTestId("profile-avatar-file-input");
    await input.setInputFiles({
      name: "me.png",
      mimeType: "image/png",
      buffer: PNG,
    });
    const before = await sidebarAvatar(page).locator("img").getAttribute("src");
    expect(before).not.toBeNull();

    await input.setInputFiles({
      name: "evil.svg",
      mimeType: "image/svg+xml",
      buffer: Buffer.from("<svg/>"),
    });
    await expect(dialog.getByRole("alert")).toHaveText(
      "仅支持 JPG、PNG、WEBP 图片",
    );

    await input.setInputFiles({
      name: "big.png",
      mimeType: "image/png",
      buffer: Buffer.concat([PNG, Buffer.alloc(TWO_MIB)]),
    });
    await expect(dialog.getByRole("alert")).toHaveText(
      "图片超过 2MB，请压缩后重试",
    );

    await input.setInputFiles({
      name: "nginx-limit.png",
      mimeType: "image/png",
      buffer: PNG,
    });
    await expect(dialog.getByRole("alert")).toHaveText(
      "图片超过 2MB，请压缩后重试",
    );

    await expect(sidebarAvatar(page).locator("img")).toHaveAttribute(
      "src",
      before!,
    );
  });
});
