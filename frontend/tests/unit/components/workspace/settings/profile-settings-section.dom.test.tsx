/**
 * 个人资料设置（计划 Task 7）：头像 / 用户名 / 只读邮箱 / 角色。
 *
 * 全部经真实的 core/account/api + fetcher（stub 全局 fetch），AuthProvider 也是真的：
 * 「保存成功立即刷新」要靠 refreshUser → GET /api/v1/auth/me 才成立。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => {
  // A stable object, like the real router: a new one per render would re-run every `[router]` effect.
  const router = { push: vi.fn(), back: vi.fn(), refresh: vi.fn() };
  return { useRouter: () => router, usePathname: () => "/workspace" };
});

import { ProfileSettingsSection } from "@/components/workspace/settings/profile-settings-section";
import { AuthProvider } from "@/core/auth/AuthProvider";
import { type User } from "@/core/auth/types";
import { type Locale } from "@/core/i18n";
import { I18nProvider } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";
import { zhCN } from "@/core/i18n/locales/zh-CN";

import {
  click,
  createFetchRouter,
  flush,
  jsonBodyOf,
  jsonResponse,
  structuredError,
  typeInto,
} from "./dom-harness";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const USER_ID = "123e4567-e89b-42d3-a456-426614174000";
const AVATAR_URL = `/api/v1/auth/users/${USER_ID}/avatar?v=${"a".repeat(32)}`;

function makeUser(overrides: Partial<User> = {}): User {
  return {
    id: USER_ID,
    email: "alice@example.com",
    system_role: "user",
    needs_setup: false,
    ...overrides,
  };
}

const TEXT = { "en-US": enUS, "zh-CN": zhCN } as const;

describe("ProfileSettingsSection", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;

  beforeEach(() => {
    router = createFetchRouter();
    router.install();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  });

  async function renderSection(user: User, locale: Locale = "en-US") {
    document.cookie = `locale=${locale}; path=/`;
    await act(async () => {
      root.render(
        <I18nProvider initialLocale={locale}>
          <AuthProvider initialUser={user}>
            <ProfileSettingsSection />
          </AuthProvider>
        </I18nProvider>,
      );
    });
  }

  const q = <T extends HTMLElement>(testId: string) =>
    container.querySelector<T>(`[data-testid='${testId}']`);
  const usernameInput = () => q<HTMLInputElement>("profile-username-input")!;
  const saveButton = () => q<HTMLButtonElement>("profile-username-save")!;
  const fileInput = () => q<HTMLInputElement>("profile-avatar-file-input")!;
  const alertText = () =>
    container.querySelector("[role='alert']")?.textContent;
  const statusText = () =>
    container.querySelector("[role='status']")?.textContent;

  async function save(value: string) {
    await typeInto(usernameInput(), value);
    await click(saveButton());
    await flush();
  }

  async function chooseFile(file: File) {
    Object.defineProperty(fileInput(), "files", {
      value: [file],
      configurable: true,
    });
    await act(async () => {
      fileInput().dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flush();
  }

  const png = () =>
    new File([new Uint8Array([137, 80, 78, 71])], "me.png", {
      type: "image/png",
    });

  // ── 展示 ─────────────────────────────────────────────────────────────

  describe.each(["en-US", "zh-CN"] as const)("display (%s)", (locale) => {
    it("shows the username, a read-only email and the localized role", async () => {
      await renderSection(makeUser({ username: "Alice_01" }), locale);

      expect(usernameInput().value).toBe("Alice_01");
      expect(q("profile-email")?.textContent).toBe("alice@example.com");
      expect(
        [...container.querySelectorAll("input")].some(
          (input) => input.value === "alice@example.com",
        ),
      ).toBe(false);
      expect(q("profile-role")?.textContent).toBe(
        TEXT[locale].sidebar.roleUser,
      );
      expect(container.textContent).toContain(
        TEXT[locale].account.profile.title,
      );
      expect(container.textContent).toContain(
        TEXT[locale].account.profile.emailHint,
      );
    });

    it("shows the admin role", async () => {
      await renderSection(makeUser({ system_role: "admin" }), locale);
      expect(q("profile-role")?.textContent).toBe(
        TEXT[locale].sidebar.roleAdmin,
      );
    });
  });

  it("shows the initial when there is no avatar, and the avatar image when there is one", async () => {
    await renderSection(makeUser({ username: "Zoe" }));
    expect(q("user-avatar")?.dataset.avatarState).toBe("initial");
    expect(q("user-avatar")?.textContent).toBe("Z");
    expect(q("profile-avatar-remove")).toBeNull();
    expect(q("profile-avatar-upload")?.textContent).toBe(
      enUS.account.profile.uploadAvatar,
    );

    await act(async () => root.unmount());
    root = createRoot(container);
    await renderSection(makeUser({ username: "Zoe", avatar_url: AVATAR_URL }));
    expect(container.querySelector("img")?.getAttribute("src")).toBe(
      AVATAR_URL,
    );
    expect(q("profile-avatar-remove")).not.toBeNull();
    expect(q("profile-avatar-upload")?.textContent).toBe(
      enUS.account.profile.changeAvatar,
    );
  });

  // ── 保存用户名 ───────────────────────────────────────────────────────

  it("trims, saves, refreshes the user and shows the new name", async () => {
    const updated = makeUser({ username: "Alice_01" });
    router.on("PATCH", "/api/v1/auth/me", () => jsonResponse(200, updated));
    router.on("GET", "/api/v1/auth/me", () => jsonResponse(200, updated));
    await renderSection(makeUser());

    await save("  Alice_01  ");

    const patches = router.callsTo("PATCH", "/api/v1/auth/me");
    expect(patches).toHaveLength(1);
    expect(jsonBodyOf(patches[0]!)).toEqual({ username: "Alice_01" });
    expect(
      router.callsTo("GET", "/api/v1/auth/me").length,
    ).toBeGreaterThanOrEqual(1);
    expect(statusText()).toBe(enUS.account.profile.usernameSaved);
    expect(alertText()).toBeUndefined();
    expect(usernameInput().value).toBe("Alice_01");
  });

  it("does not offer to save an unchanged username", async () => {
    await renderSection(makeUser({ username: "Alice_01" }));
    expect(saveButton().disabled).toBe(true);
    await typeInto(usernameInput(), "Alice_01 ");
    expect(saveButton().disabled).toBe(true);
    await typeInto(usernameInput(), "Alice_02");
    expect(saveButton().disabled).toBe(false);
  });

  it("never sends an empty username when the user has none yet", async () => {
    await renderSection(makeUser({ username: null }));
    expect(saveButton().disabled).toBe(true);
    await typeInto(usernameInput(), "   ");
    expect(saveButton().disabled).toBe(true);
    await click(saveButton());
    expect(router.callsTo("PATCH", "/api/v1/auth/me")).toHaveLength(0);
  });

  it("refuses to clear an existing username (no request, clear message)", async () => {
    await renderSection(makeUser({ username: "Alice_01" }));
    await save("");
    expect(router.callsTo("PATCH", "/api/v1/auth/me")).toHaveLength(0);
    expect(alertText()).toBe(enUS.account.errors.usernameRequired);
  });

  it.each([
    ["one character", "a"],
    ["33 characters", "a".repeat(33)],
  ])("pre-checks the length for %s without a request", async (_name, value) => {
    await renderSection(makeUser());
    await save(value);
    expect(router.callsTo("PATCH", "/api/v1/auth/me")).toHaveLength(0);
    expect(alertText()).toBe(enUS.account.errors.usernameInvalid);
  });

  it("counts code points like the server: 32 Han characters pass the pre-check", async () => {
    router.on("PATCH", "/api/v1/auth/me", () =>
      jsonResponse(200, makeUser({ username: "中".repeat(32) })),
    );
    await renderSection(makeUser());
    await save("中".repeat(32));
    expect(router.callsTo("PATCH", "/api/v1/auth/me")).toHaveLength(1);
  });

  describe.each(["en-US", "zh-CN"] as const)("save errors (%s)", (locale) => {
    const cases: [
      string,
      () => Response | Promise<Response>,
      (t: typeof enUS) => string,
    ][] = [
      [
        "409 username_taken",
        () => structuredError(409, "username_taken"),
        (t) => t.account.errors.usernameTaken,
      ],
      [
        "422 username_invalid",
        () => structuredError(422, "username_invalid"),
        (t) => t.account.errors.usernameInvalid,
      ],
      [
        "403 plain detail",
        () => jsonResponse(403, { detail: "Admin access required" }),
        (t) => t.account.errors.forbidden,
      ],
      [
        "500",
        () => jsonResponse(500, { detail: "boom" }),
        (t) => t.account.errors.generic,
      ],
      [
        "network failure",
        () => Promise.reject(new TypeError("Failed to fetch")),
        (t) => t.auth.networkError,
      ],
    ];

    it.each(cases)(
      "shows the %s message and keeps the draft",
      async (_name, respond, expected) => {
        router.on("PATCH", "/api/v1/auth/me", respond);
        await renderSection(makeUser(), locale);

        await save("Alice_01");

        expect(alertText()).toBe(expected(TEXT[locale]));
        expect(statusText()).toBeUndefined();
        expect(usernameInput().value).toBe("Alice_01");
      },
    );
  });

  // ── 头像 ─────────────────────────────────────────────────────────────

  it("uploads the avatar as multipart, then refreshes so the new image shows at once", async () => {
    router.on("POST", "/api/v1/auth/me/avatar", () =>
      jsonResponse(200, makeUser({ avatar_url: AVATAR_URL })),
    );
    router.on("GET", "/api/v1/auth/me", () =>
      jsonResponse(200, makeUser({ avatar_url: AVATAR_URL })),
    );
    await renderSection(makeUser());
    expect(fileInput().accept).toContain("image/jpeg");
    expect(fileInput().accept).toContain("image/png");
    expect(fileInput().accept).toContain("image/webp");

    await chooseFile(png());

    const uploads = router.callsTo("POST", "/api/v1/auth/me/avatar");
    expect(uploads).toHaveLength(1);
    expect(uploads[0]!.init.body).toBeInstanceOf(FormData);
    expect((uploads[0]!.init.body as FormData).get("file")).toBeInstanceOf(
      File,
    );
    expect(new Headers(uploads[0]!.init.headers).has("Content-Type")).toBe(
      false,
    );
    expect(statusText()).toBe(enUS.account.profile.avatarUpdated);
    expect(container.querySelector("img")?.getAttribute("src")).toBe(
      AVATAR_URL,
    );
    expect(fileInput().value).toBe("");
  });

  describe.each(["en-US", "zh-CN"] as const)("upload errors (%s)", (locale) => {
    const html413 = () =>
      new Response("<html><body>413 Request Entity Too Large</body></html>", {
        status: 413,
        headers: { "content-type": "text/html" },
      });
    const cases: [
      string,
      () => Response | Promise<Response>,
      (t: typeof enUS) => string,
    ][] = [
      [
        "contracted 413",
        () => structuredError(413, "avatar_too_large"),
        (t) => t.account.errors.avatarTooLarge,
      ],
      ["nginx HTML 413", html413, (t) => t.account.errors.avatarTooLarge],
      [
        "415",
        () => structuredError(415, "avatar_unsupported_type"),
        (t) => t.account.errors.avatarUnsupportedType,
      ],
      [
        "422 avatar_invalid",
        () => structuredError(422, "avatar_invalid"),
        (t) => t.account.errors.avatarInvalid,
      ],
      [
        "network failure",
        () => Promise.reject(new TypeError("Failed to fetch")),
        (t) => t.auth.networkError,
      ],
    ];

    it.each(cases)(
      "shows the %s message and leaves the current avatar alone",
      async (_name, respond, expected) => {
        router.on("POST", "/api/v1/auth/me/avatar", respond);
        await renderSection(makeUser({ avatar_url: AVATAR_URL }), locale);

        await chooseFile(png());

        expect(alertText()).toBe(expected(TEXT[locale]));
        expect(statusText()).toBeUndefined();
        expect(container.querySelector("img")?.getAttribute("src")).toBe(
          AVATAR_URL,
        );
        expect(router.callsTo("GET", "/api/v1/auth/me")).toHaveLength(0);
      },
    );
  });

  it("removes the avatar and falls back to the initial", async () => {
    router.on("DELETE", "/api/v1/auth/me/avatar", () =>
      jsonResponse(200, makeUser({ username: "Zoe", avatar_url: null })),
    );
    router.on("GET", "/api/v1/auth/me", () =>
      jsonResponse(200, makeUser({ username: "Zoe", avatar_url: null })),
    );
    await renderSection(makeUser({ username: "Zoe", avatar_url: AVATAR_URL }));

    await click(q("profile-avatar-remove")!);
    await flush();

    expect(router.callsTo("DELETE", "/api/v1/auth/me/avatar")).toHaveLength(1);
    expect(statusText()).toBe(enUS.account.profile.avatarRemoved);
    expect(container.querySelector("img")).toBeNull();
    expect(q("user-avatar")?.textContent).toBe("Z");
    expect(q("profile-avatar-remove")).toBeNull();
  });

  it("disables every action while an upload is in flight", async () => {
    let release!: (response: Response) => void;
    router.on(
      "POST",
      "/api/v1/auth/me/avatar",
      () =>
        new Promise<Response>((resolve) => {
          release = resolve;
        }),
    );
    await renderSection(makeUser({ username: "Zoe", avatar_url: AVATAR_URL }));

    await chooseFile(png());

    expect(q<HTMLButtonElement>("profile-avatar-upload")!.disabled).toBe(true);
    expect(q<HTMLButtonElement>("profile-avatar-remove")!.disabled).toBe(true);
    expect(saveButton().disabled).toBe(true);

    await act(async () =>
      release(jsonResponse(200, makeUser({ avatar_url: AVATAR_URL }))),
    );
    await flush();
    expect(q<HTMLButtonElement>("profile-avatar-upload")!.disabled).toBe(false);
  });
});
