/**
 * 设置页（计划 Task 11 Step 3）：两种互不相干的模式。
 *
 * - `init_admin`：只由「未登录 + setup-status 说系统还没有管理员」触发，保持原样。
 * - 强制改密：已认证且 `needs_setup || must_change_password`（含 legacy `needs_setup=true, must=false` 与预建账号）
 *   一律走同一个表单——**没有邮箱、没有当前密码**，只有新密码与确认；只调用 `complete-password-setup`。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => {
  const push = vi.fn();
  return {
    push,
    // `window.location.assign` behind a seam: jsdom-family DOMs cannot really navigate.
    fullLoad: vi.fn<(path: string) => void>(),
    // A stable object, like the real router: a new one per render would re-run every `[router]` effect.
    router: { push, back: vi.fn(), refresh: vi.fn() },
    auth: {
      user: null as unknown,
      isAuthenticated: false,
      isAdmin: false,
      isLoading: false,
      logout: vi.fn(() => Promise.resolve()),
      refreshUser: vi.fn(() => Promise.resolve()),
    },
  };
});

vi.mock("next/navigation", () => ({
  useRouter: () => h.router,
  usePathname: () => "/setup",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("@/core/auth/navigation", () => ({
  navigateToFreshPage: h.fullLoad,
}));
vi.mock("next-themes", () => ({
  useTheme: () => ({ theme: "light", resolvedTheme: "light" }),
}));
vi.mock("@/components/ui/flickering-grid", () => ({
  FlickeringGrid: () => null,
}));
vi.mock("@/core/auth/AuthProvider", () => ({ useAuth: () => h.auth }));

import SetupPage from "@/app/(auth)/setup/page";
import { type Locale } from "@/core/i18n";
import { I18nProvider } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";
import { zhCN } from "@/core/i18n/locales/zh-CN";

import {
  click,
  createFetchRouter,
  deferred,
  flush,
  jsonBodyOf,
  jsonResponse,
  structuredError,
  typeInto,
} from "../../../components/workspace/settings/dom-harness";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const COMPLETE = "/api/v1/auth/complete-password-setup";
const NEW_PASSWORD = "Brand#New-Pass-77";

const FORCED_USER = {
  id: "u-1",
  email: "forced@example.com",
  system_role: "user",
  needs_setup: false,
  must_change_password: true,
};
const LEGACY_USER = {
  ...FORCED_USER,
  needs_setup: true,
  must_change_password: false,
};
const NORMAL_USER = { ...FORCED_USER, must_change_password: false };

describe("SetupPage", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;

  beforeEach(() => {
    document.cookie = "csrf_token=csrf-abc; path=/";
    router = createFetchRouter();
    router.install();
    h.push.mockClear();
    h.fullLoad.mockClear();
    h.auth.refreshUser.mockClear();
    h.auth.user = null;
    h.auth.isAuthenticated = false;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    document.cookie =
      "csrf_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    vi.unstubAllGlobals();
  });

  async function renderSetup(
    user: Record<string, unknown> | null,
    locale: Locale = "en-US",
  ) {
    h.auth.user = user;
    h.auth.isAuthenticated = user !== null;
    document.cookie = `locale=${locale}; path=/`;
    await act(async () => {
      root.render(
        <I18nProvider initialLocale={locale}>
          <SetupPage />
        </I18nProvider>,
      );
    });
    await flush();
  }

  const q = <T extends HTMLElement>(testId: string) =>
    container.querySelector<T>(`[data-testid='${testId}']`);
  const text = (testId: string) => q(testId)?.textContent ?? null;
  const completions = () => router.callsTo("POST", COMPLETE);

  async function submitNewPassword(
    password = NEW_PASSWORD,
    confirmation = password,
  ) {
    await typeInto(q<HTMLInputElement>("setup-new-password")!, password);
    await typeInto(
      q<HTMLInputElement>("setup-confirm-password")!,
      confirmation,
    );
    await click(q("setup-submit")!);
    await flush();
  }

  // ── 强制改密表单 ─────────────────────────────────────────────────────

  describe.each([
    [
      "an admin-created or admin-reset account (must_change_password)",
      FORCED_USER,
    ],
    ["a legacy needs_setup account", LEGACY_USER],
  ])("forced form for %s", (_label, user) => {
    it("asks only for a new password and its confirmation — no email, no current password", async () => {
      await renderSetup(user);

      const inputs = [...container.querySelectorAll("input")];
      expect(inputs.map((input) => input.type)).toEqual([
        "password",
        "password",
      ]);
      expect(container.querySelector("input[type='email']")).toBeNull();
      expect(container.textContent).toContain(enUS.auth.completeSetupSubtitle);
      expect(container.textContent).toContain(enUS.auth.completeSetupHint);
      expect(container.textContent).not.toMatch(/current password/i);
      // no "does the system have an admin yet?" probe for someone who is already signed in
      expect(router.callsTo("GET", "/api/v1/auth/setup-status")).toHaveLength(
        0,
      );
    });

    it("calls only complete-password-setup with just the new password, then enters the workspace without refreshing the user", async () => {
      router.on("POST", COMPLETE, () =>
        jsonResponse(200, {
          ...user,
          needs_setup: false,
          must_change_password: false,
        }),
      );
      await renderSetup(user);

      await submitNewPassword();

      expect(completions()).toHaveLength(1);
      expect(jsonBodyOf(completions()[0]!)).toEqual({
        new_password: NEW_PASSWORD,
      });
      expect(
        new Headers(completions()[0]!.init.headers).get("X-CSRF-Token"),
      ).toBe("csrf-abc");
      expect(
        router.callsTo("POST", "/api/v1/auth/change-password"),
      ).toHaveLength(0);
      expect(router.callsTo("POST", "/api/v1/auth/initialize")).toHaveLength(0);
      // The workspace renders its own AuthProvider from the server's view of the new session; a
      // refresh of this layout's provider would only add a request that can fail (see forced-handoff).
      expect(h.auth.refreshUser).not.toHaveBeenCalled();
      expect(h.push).toHaveBeenCalledWith("/workspace");
    });
  });

  it("localizes the forced form in Chinese", async () => {
    await renderSetup(FORCED_USER, "zh-CN");
    expect(container.textContent).toContain(zhCN.auth.completeSetupSubtitle);
    expect(container.textContent).toContain(zhCN.auth.completeSetupHint);
    expect(q("setup-submit")!.textContent).toBe(zhCN.auth.completeSetup);
  });

  it("refuses a short password and a mismatched confirmation without sending anything", async () => {
    await renderSetup(FORCED_USER);

    await submitNewPassword("short7!");
    expect(text("setup-password-error")).toBe(enUS.auth.passwordMin(8));

    await submitNewPassword(NEW_PASSWORD, "Different#Pass-1");
    expect(text("setup-confirm-error")).toBe(enUS.auth.passwordMismatch);

    expect(completions()).toHaveLength(0);
    expect(h.push).not.toHaveBeenCalled();
  });

  it("counts the minimum length in characters like the gateway does — 4 emoji are 4 long, not 8", async () => {
    router.on("POST", COMPLETE, () =>
      jsonResponse(200, {
        ...FORCED_USER,
        needs_setup: false,
        must_change_password: false,
      }),
    );
    await renderSetup(FORCED_USER);

    // 8 UTF-16 units but 4 characters: the gateway refuses it (`string_too_short`), so it must not even be sent.
    await submitNewPassword("😀😀😀😀");
    expect(text("setup-password-error")).toBe(enUS.auth.passwordMin(8));
    expect(completions()).toHaveLength(0);

    // 8 characters are enough even though they take 16 UTF-16 units.
    await submitNewPassword("😀".repeat(8));
    expect(q("setup-password-error")).toBeNull();
    expect(completions()).toHaveLength(1);
  });

  it("explains reusing the current password and keeps the form for another try", async () => {
    router.on("POST", COMPLETE, () => structuredError(422, "password_reuse"));
    await renderSetup(FORCED_USER);

    await submitNewPassword();

    expect(text("setup-error")).toBe(enUS.auth.passwordReuse);
    expect(q("setup-error")!.getAttribute("role")).toBe("alert");
    expect(q("setup-new-password")).not.toBeNull();
    expect(h.auth.refreshUser).not.toHaveBeenCalled();
    expect(h.push).not.toHaveBeenCalled();
  });

  it("explains a password the gateway considers too common (its list-shaped 422)", async () => {
    router.on("POST", COMPLETE, () =>
      jsonResponse(422, {
        detail: [
          {
            type: "value_error",
            loc: ["body", "new_password"],
            msg: "too common",
          },
        ],
      }),
    );
    await renderSetup(FORCED_USER);

    await submitNewPassword();

    expect(text("setup-error")).toBe(enUS.auth.passwordTooCommon);
    expect(q("setup-new-password")).not.toBeNull();
  });

  it.each([
    ["a dead session (401)", () => structuredError(401, "token_invalid")],
    [
      "a concurrent reset (409 password_state_conflict)",
      () => structuredError(409, "password_state_conflict"),
    ],
  ])(
    "replaces the form with a sign-in-again notice after %s",
    async (_label, answer) => {
      router.on("POST", COMPLETE, answer);
      await renderSetup(FORCED_USER);

      await submitNewPassword();

      expect(q("setup-new-password")).toBeNull(); // nothing left to submit
      expect(q("setup-submit")).toBeNull();
      expect(text("setup-session-ended")).toContain(
        enUS.auth.sessionEndedTitle,
      );
      expect(text("setup-session-ended")).toContain(enUS.auth.sessionEndedHint);
      expect(h.push).not.toHaveBeenCalled(); // the notice has to be readable first
      expect(h.fullLoad).not.toHaveBeenCalled();
      expect(h.auth.refreshUser).not.toHaveBeenCalled();

      await click(q("setup-sign-in-again")!);
      // A full page load: the (auth) layout's AuthProvider still holds the forced user whose session
      // just died, and a soft push to /login would send that "signed-in" user straight back to /setup.
      expect(h.fullLoad).toHaveBeenCalledWith("/login");
      expect(h.push).not.toHaveBeenCalled();
    },
  );

  it("goes on to the workspace when the change turned out to be done already (409 password_setup_not_required)", async () => {
    router.on("POST", COMPLETE, () =>
      structuredError(409, "password_setup_not_required"),
    );
    await renderSetup(FORCED_USER);

    await submitNewPassword();

    expect(h.auth.refreshUser).not.toHaveBeenCalled();
    expect(h.push).toHaveBeenCalledWith("/workspace");
  });

  it("reports a network failure and keeps the form", async () => {
    await renderSetup(FORCED_USER);
    router.fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));

    await submitNewPassword();

    expect(text("setup-error")).toBe(enUS.auth.networkError);
    expect(q("setup-new-password")).not.toBeNull();
    expect(h.push).not.toHaveBeenCalled();
  });

  it("is busy while the request runs and cannot submit twice", async () => {
    const pending = deferred();
    router.on("POST", COMPLETE, () => pending.promise);
    await renderSetup(FORCED_USER);

    await submitNewPassword();
    expect(q<HTMLButtonElement>("setup-submit")!.disabled).toBe(true);
    expect(q("setup-submit")!.textContent).toBe(enUS.auth.settingUp);
    await click(q("setup-submit")!);
    expect(completions()).toHaveLength(1);

    await act(async () => pending.resolve(jsonResponse(200, NORMAL_USER)));
    await flush();
    expect(h.push).toHaveBeenCalledWith("/workspace");
  });

  // ── 其余模式不受影响 ─────────────────────────────────────────────────

  it("sends an authenticated user who owes no password change to the workspace", async () => {
    await renderSetup(NORMAL_USER);
    expect(h.push).toHaveBeenCalledWith("/workspace");
    expect(q("setup-new-password")).toBeNull();
  });

  describe("first-boot admin creation (unauthenticated)", () => {
    it("offers the create-admin form when the system has no admin yet, and still posts email + password to /initialize", async () => {
      router.on("GET", "/api/v1/auth/setup-status", () =>
        jsonResponse(200, { needs_setup: true }),
      );
      router.on("POST", "/api/v1/auth/initialize", () =>
        jsonResponse(201, { ...NORMAL_USER, system_role: "admin" }),
      );
      await renderSetup(null);

      expect(container.querySelector("#email")).not.toBeNull();
      expect(container.querySelector("#password")).not.toBeNull();
      expect(container.querySelector("#confirmPassword")).not.toBeNull();
      expect(q("setup-new-password")).toBeNull();

      await typeInto(
        container.querySelector<HTMLInputElement>("#email")!,
        "root@example.com",
      );
      await typeInto(
        container.querySelector<HTMLInputElement>("#password")!,
        NEW_PASSWORD,
      );
      await typeInto(
        container.querySelector<HTMLInputElement>("#confirmPassword")!,
        NEW_PASSWORD,
      );
      await click(container.querySelector("button[type='submit']")!);
      await flush();

      const initializes = router.callsTo("POST", "/api/v1/auth/initialize");
      expect(initializes).toHaveLength(1);
      expect(jsonBodyOf(initializes[0]!)).toEqual({
        email: "root@example.com",
        password: NEW_PASSWORD,
      });
      expect(completions()).toHaveLength(0);
      expect(h.push).toHaveBeenCalledWith("/workspace");
    });

    it("counts the admin password's minimum length in characters like the gateway does — 4 emoji are 4 long, not 8", async () => {
      router.on("GET", "/api/v1/auth/setup-status", () =>
        jsonResponse(200, { needs_setup: true }),
      );
      await renderSetup(null);

      await typeInto(
        container.querySelector<HTMLInputElement>("#email")!,
        "root@example.com",
      );
      // 8 UTF-16 units but 4 characters: `/initialize` checks `min_length` on code points.
      await typeInto(
        container.querySelector<HTMLInputElement>("#password")!,
        "😀😀😀😀",
      );
      await typeInto(
        container.querySelector<HTMLInputElement>("#confirmPassword")!,
        "😀😀😀😀",
      );
      await click(container.querySelector("button[type='submit']")!);
      await flush();

      expect(container.textContent).toContain(enUS.auth.passwordMin(8));
      expect(router.callsTo("POST", "/api/v1/auth/initialize")).toHaveLength(0);
      expect(h.push).not.toHaveBeenCalled();
    });

    it("sends a visitor to the login page when an admin already exists", async () => {
      router.on("GET", "/api/v1/auth/setup-status", () =>
        jsonResponse(200, { needs_setup: false }),
      );
      await renderSetup(null);
      expect(h.push).toHaveBeenCalledWith("/login");
    });

    it("still offers the create-admin form when the status check is rate limited", async () => {
      router.on("GET", "/api/v1/auth/setup-status", () =>
        jsonResponse(429, {}),
      );
      await renderSetup(null);
      expect(container.querySelector("#confirmPassword")).not.toBeNull();
      expect(h.push).not.toHaveBeenCalled();
    });
  });
});
