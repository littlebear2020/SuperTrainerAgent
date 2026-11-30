/**
 * 账号设置页回归（计划 Task 7，含 Q13：账号页既有文案并入 i18n）。
 *
 * 邀请码 / 改密 / 登出的**行为不变**，只是全部文案改走中英 key；资料区换成 ProfileSettingsSection。
 * 表单一律直接派发 `submit` 事件——happy-dom 的原生约束校验（required/minLength）
 * 不能吞掉我们要验证的受控校验分支。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => {
  const push = vi.fn();
  // A stable object, like the real router: a new one per render would re-run every `[router]` effect.
  return { push, router: { push, back: vi.fn(), refresh: vi.fn() } };
});

vi.mock("next/navigation", () => ({
  useRouter: () => h.router,
  usePathname: () => "/workspace",
}));

import { AccountSettingsPage } from "@/components/workspace/settings/account-settings-page";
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
  typeInto,
} from "./dom-harness";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const TEXT = { "en-US": enUS, "zh-CN": zhCN } as const;

function makeUser(role: "admin" | "user" = "user"): User {
  return {
    id: "u-1",
    email: "alice@example.com",
    system_role: role,
    needs_setup: false,
  };
}

const INVITE = {
  enabled: true,
  code_masked: "ab****yz",
  max_uses: 5,
  current_uses: 2,
  expires_at: null,
};

describe("AccountSettingsPage", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;

  beforeEach(() => {
    router = createFetchRouter();
    router.install();
    h.push.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  });

  async function renderPage(user: User, locale: Locale = "en-US") {
    document.cookie = `locale=${locale}; path=/`;
    await act(async () => {
      root.render(
        <I18nProvider initialLocale={locale}>
          <AuthProvider initialUser={user}>
            <AccountSettingsPage />
          </AuthProvider>
        </I18nProvider>,
      );
    });
    await flush();
  }

  const byId = <T extends HTMLElement>(testId: string) =>
    container.querySelector<T>(`[data-testid='${testId}']`);

  async function submit(form: Element) {
    await act(async () => {
      form.dispatchEvent(
        new Event("submit", { bubbles: true, cancelable: true }),
      );
    });
    await flush();
  }

  const inputsOf = (testIds: string[]) =>
    testIds.map((id) => byId<HTMLInputElement>(id)!);

  // ── 结构与 i18n ──────────────────────────────────────────────────────

  describe.each(["en-US", "zh-CN"] as const)("(%s)", (locale) => {
    it("renders the profile, password and sign-out sections in the active language", async () => {
      await renderPage(makeUser("user"), locale);
      const text = container.textContent ?? "";
      const t = TEXT[locale];

      expect(text).toContain(t.account.profile.title);
      expect(text).toContain(t.account.password.title);
      expect(text).toContain(t.account.password.description);
      expect(byId("account-sign-out")?.textContent).toBe(t.account.signOut);
      expect(byId("password-current-input")?.getAttribute("placeholder")).toBe(
        t.auth.currentPasswordPlaceholder,
      );
      expect(byId("password-new-input")?.getAttribute("placeholder")).toBe(
        t.auth.newPasswordPlaceholder,
      );
      expect(byId("password-confirm-input")?.getAttribute("placeholder")).toBe(
        t.auth.confirmNewPlaceholder,
      );
      expect(byId("password-submit")?.textContent).toBe(
        t.account.password.update,
      );
      // a regular user never sees (or loads) the invite-code section
      expect(byId("account-invite-form")).toBeNull();
      expect(router.callsTo("GET", "/api/v1/auth/invite-config")).toHaveLength(
        0,
      );
    });

    it("localizes the admin invite-code section", async () => {
      router.on("GET", "/api/v1/auth/invite-config", () =>
        jsonResponse(200, INVITE),
      );
      await renderPage(makeUser("admin"), locale);
      const t = TEXT[locale];

      expect(container.textContent).toContain(t.account.invite.title);
      expect(container.textContent).toContain(t.account.invite.description);
      expect(container.textContent).toContain(t.account.invite.enable);
      expect(container.textContent).toContain(
        t.account.invite.current("ab****yz"),
      );
      expect(container.textContent).toContain(t.account.invite.used(2, "5"));
      expect(byId("invite-code-input")?.getAttribute("placeholder")).toBe(
        t.account.invite.codePlaceholder,
      );
      expect(byId("invite-save")?.textContent).toBe(t.account.invite.save);
    });
  });

  it("leaves no hard-coded English behind in the Chinese UI", async () => {
    router.on("GET", "/api/v1/auth/invite-config", () =>
      jsonResponse(200, INVITE),
    );
    await renderPage(makeUser("admin"), "zh-CN");
    const text = container.textContent ?? "";
    for (const english of [
      "Change Password",
      "Update Password",
      "Sign Out",
      "Invite Code",
      "Save Invite Settings",
      "Max Uses",
      "Unlimited",
      "Profile",
    ]) {
      expect(text).not.toContain(english);
    }
  });

  // ── 邀请码（行为不变）────────────────────────────────────────────────

  it("loads the invite config for an admin and saves it with the same payload as before", async () => {
    router.on("GET", "/api/v1/auth/invite-config", () =>
      jsonResponse(200, INVITE),
    );
    router.on("PUT", "/api/v1/auth/invite-config", () =>
      jsonResponse(200, {
        ...INVITE,
        code_masked: "ne****de",
        current_uses: 3,
      }),
    );
    await renderPage(makeUser("admin"));
    expect(byId<HTMLInputElement>("invite-max-uses-input")!.value).toBe("5");

    await typeInto(byId<HTMLInputElement>("invite-code-input")!, "newcode123");
    await typeInto(byId<HTMLInputElement>("invite-max-uses-input")!, "10");
    await submit(byId("account-invite-form")!);

    const puts = router.callsTo("PUT", "/api/v1/auth/invite-config");
    expect(puts).toHaveLength(1);
    expect(jsonBodyOf(puts[0]!)).toEqual({
      enabled: true,
      code: "newcode123",
      max_uses: 10,
      expires_at: null,
    });
    expect(
      byId("account-invite-form")!.querySelector("[role='status']")
        ?.textContent,
    ).toBe(enUS.account.invite.saved);
    expect(byId<HTMLInputElement>("invite-code-input")!.value).toBe("");
    expect(container.textContent).toContain(
      enUS.account.invite.current("ne****de"),
    );
  });

  it("shows the server's message when saving the invite config fails, and a localized one on a network error", async () => {
    router.on("GET", "/api/v1/auth/invite-config", () =>
      jsonResponse(200, INVITE),
    );
    router.on("PUT", "/api/v1/auth/invite-config", () =>
      jsonResponse(422, {
        detail: {
          code: "invite_code_invalid",
          message: "Invite code too short",
        },
      }),
    );
    await renderPage(makeUser("admin"), "zh-CN");
    await submit(byId("account-invite-form")!);
    expect(
      byId("account-invite-form")!.querySelector("[role='alert']")?.textContent,
    ).toBe("Invite code too short");

    router.on("PUT", "/api/v1/auth/invite-config", () =>
      Promise.reject(new TypeError("Failed to fetch")),
    );
    await submit(byId("account-invite-form")!);
    expect(
      byId("account-invite-form")!.querySelector("[role='alert']")?.textContent,
    ).toBe(zhCN.auth.networkError);
  });

  // ── 修改密码（行为不变）──────────────────────────────────────────────

  async function fillPasswords(current: string, next: string, confirm: string) {
    const [a, b, c] = inputsOf([
      "password-current-input",
      "password-new-input",
      "password-confirm-input",
    ]);
    await typeInto(a!, current);
    await typeInto(b!, next);
    await typeInto(c!, confirm);
  }

  const passwordAlert = () =>
    byId("account-password-form")!.querySelector("[role='alert']")?.textContent;

  it("rejects mismatching and too-short passwords locally, in the active language", async () => {
    await renderPage(makeUser("user"), "zh-CN");

    await fillPasswords("old-password", "new-password-1", "new-password-2");
    await submit(byId("account-password-form")!);
    expect(passwordAlert()).toBe(zhCN.auth.passwordMismatch);

    await fillPasswords("old-password", "short", "short");
    await submit(byId("account-password-form")!);
    expect(passwordAlert()).toBe(zhCN.auth.passwordMin(8));

    expect(router.callsTo("POST", "/api/v1/auth/change-password")).toHaveLength(
      0,
    );
  });

  it("changes the password with the same payload as before, then clears the form", async () => {
    router.on("POST", "/api/v1/auth/change-password", () =>
      jsonResponse(200, { message: "Password changed successfully" }),
    );
    await renderPage(makeUser("user"));

    await fillPasswords("old-password", "new-password-1", "new-password-1");
    await submit(byId("account-password-form")!);

    const posts = router.callsTo("POST", "/api/v1/auth/change-password");
    expect(posts).toHaveLength(1);
    expect(jsonBodyOf(posts[0]!)).toEqual({
      current_password: "old-password",
      new_password: "new-password-1",
    });
    expect(
      byId("account-password-form")!.querySelector("[role='status']")
        ?.textContent,
    ).toBe(enUS.account.password.updated);
    for (const input of inputsOf([
      "password-current-input",
      "password-new-input",
      "password-confirm-input",
    ])) {
      expect(input.value).toBe("");
    }
  });

  it("shows the server's message for a wrong current password", async () => {
    router.on("POST", "/api/v1/auth/change-password", () =>
      jsonResponse(400, {
        detail: {
          code: "invalid_credentials",
          message: "Current password is incorrect",
        },
      }),
    );
    await renderPage(makeUser("user"));
    await fillPasswords("wrong", "new-password-1", "new-password-1");
    await submit(byId("account-password-form")!);
    expect(passwordAlert()).toBe("Current password is incorrect");
  });

  it("reports a network error in the active language", async () => {
    router.on("POST", "/api/v1/auth/change-password", () =>
      Promise.reject(new TypeError("Failed to fetch")),
    );
    await renderPage(makeUser("user"), "zh-CN");
    await fillPasswords("old-password", "new-password-1", "new-password-1");
    await submit(byId("account-password-form")!);
    expect(passwordAlert()).toBe(zhCN.auth.networkError);
  });

  // ── 登出（行为不变）──────────────────────────────────────────────────

  it("signs out through the auth provider and leaves for the home page", async () => {
    await renderPage(makeUser("user"));
    await click(byId("account-sign-out")!);
    await flush();
    expect(router.callsTo("POST", "/api/v1/auth/logout")).toHaveLength(1);
    expect(h.push).toHaveBeenCalledWith("/");
  });
});
