/**
 * 登录页「忘记密码？」提示（计划 Task 7）。
 *
 * 本期没有自助找回：点击只在本地显示「请联系管理员重置密码」，**不调用任何后端接口**
 * （尤其不能变成「邮箱是否存在」的探测口）。注册模式不显示。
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
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/login",
}));
vi.mock("next-themes", () => ({
  useTheme: () => ({ theme: "light", resolvedTheme: "light" }),
}));
vi.mock("next/link", () => ({
  default: ({
    href,
    children,
  }: {
    href: string;
    children: React.ReactNode;
  }) => <a href={href}>{children}</a>,
}));
vi.mock("@/components/workspace/floating-blobs-background", () => ({
  FloatingBlobsBackground: () => null,
}));

import LoginPage from "@/app/(auth)/login/page";
import { AuthProvider } from "@/core/auth/AuthProvider";
import { type Locale } from "@/core/i18n";
import { I18nProvider } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";
import { zhCN } from "@/core/i18n/locales/zh-CN";

import {
  click,
  createFetchRouter,
  flush,
  typeInto,
} from "../../../components/workspace/settings/dom-harness";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const TEXT = { "en-US": enUS, "zh-CN": zhCN } as const;

describe("LoginPage forgot-password hint", () => {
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

  async function renderLogin(locale: Locale) {
    document.cookie = `locale=${locale}; path=/`;
    await act(async () => {
      root.render(
        <I18nProvider initialLocale={locale}>
          <AuthProvider initialUser={null}>
            <LoginPage />
          </AuthProvider>
        </I18nProvider>,
      );
    });
    await flush();
  }

  const forgot = () =>
    container.querySelector<HTMLButtonElement>(
      "[data-testid='login-forgot-password']",
    );
  const hint = () =>
    container.querySelector("[data-testid='login-forgot-hint']");
  const modeToggle = (locale: Locale, toRegister: boolean) =>
    [...container.querySelectorAll("button")].find(
      (b) =>
        b.textContent ===
        (toRegister ? TEXT[locale].auth.toSignUp : TEXT[locale].auth.toSignIn),
    )!;

  describe.each(["en-US", "zh-CN"] as const)("(%s)", (locale) => {
    it("offers the link in sign-in mode and only reveals a local hint on click", async () => {
      await renderLogin(locale);
      expect(forgot()?.textContent).toBe(TEXT[locale].auth.forgotPassword);
      expect(hint()).toBeNull();

      const callsBefore = router.calls.length;
      await click(forgot()!);

      expect(hint()?.textContent).toBe(TEXT[locale].auth.forgotPasswordHint);
      expect(hint()?.getAttribute("role")).toBe("status");
      // no account-probing request: nothing at all went over the network
      expect(router.calls.length).toBe(callsBefore);
      expect(
        router.calls.some((c) => /forgot|reset|password|recover/i.test(c.path)),
      ).toBe(false);
    });

    it("does not read or send the typed email when the hint is shown", async () => {
      await renderLogin(locale);
      await typeInto(
        container.querySelector<HTMLInputElement>("#email")!,
        "someone@example.com",
      );
      await click(forgot()!);
      expect(
        JSON.stringify(router.calls.map((c) => [c.path, c.init.body ?? null])),
      ).not.toContain("someone@example.com");
    });
  });

  it("hides the hint again on a second click", async () => {
    await renderLogin("en-US");
    await click(forgot()!);
    expect(hint()).not.toBeNull();
    await click(forgot()!);
    expect(hint()).toBeNull();
  });

  it("is not offered in sign-up mode, and a shown hint does not follow the user there and back", async () => {
    await renderLogin("en-US");
    await click(forgot()!);
    expect(hint()).not.toBeNull();

    await click(modeToggle("en-US", true));
    expect(forgot()).toBeNull();
    expect(hint()).toBeNull();

    await click(modeToggle("en-US", false));
    expect(forgot()).not.toBeNull();
    expect(hint()).toBeNull();
  });

  it("keeps the existing sign-in form intact", async () => {
    await renderLogin("en-US");
    expect(container.querySelector("#email")).not.toBeNull();
    expect(container.querySelector("#password")).not.toBeNull();
    expect(container.querySelector("button[type='submit']")?.textContent).toBe(
      enUS.auth.signIn,
    );
    expect(container.textContent).toContain(enUS.auth.toSignUp);
  });
});
