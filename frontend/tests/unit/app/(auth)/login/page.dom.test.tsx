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
  return {
    push,
    router: { push, back: vi.fn(), refresh: vi.fn() },
    search: new URLSearchParams(),
    // `window.location.assign` behind a seam: jsdom-family DOMs cannot really navigate.
    fullLoad: vi.fn<(path: string) => void>(),
  };
});

vi.mock("next/navigation", () => ({
  useRouter: () => h.router,
  useSearchParams: () => h.search,
  usePathname: () => "/login",
}));
vi.mock("@/core/auth/navigation", () => ({
  navigateToFreshPage: h.fullLoad,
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
  jsonResponse,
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

/**
 * 登录后的去向（计划 Task 11 Step 3）：登录响应里任一强制标记 → /setup；已认证的强制用户访问 /login 也去
 * /setup 而不是 workspace。强制只由两个标记决定，与 `next` 参数无关（`next` 之后由 /setup 完成改密后的
 * workspace 重定向兜底，不能让一个还欠着改密的人绕过 /setup）。
 */
describe("LoginPage destination", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;

  const LOGIN = "/api/v1/auth/login/local";
  const REGISTER = "/api/v1/auth/register";
  const USER = {
    id: "u-1",
    email: "someone@example.com",
    system_role: "user",
    needs_setup: false,
  };

  beforeEach(() => {
    router = createFetchRouter();
    router.install();
    h.push.mockClear();
    h.fullLoad.mockClear();
    h.search = new URLSearchParams();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  });

  async function renderLogin(
    initialUser: Record<string, unknown> | null = null,
  ) {
    document.cookie = "locale=en-US; path=/";
    await act(async () => {
      root.render(
        <I18nProvider initialLocale="en-US">
          <AuthProvider initialUser={initialUser as never}>
            <LoginPage />
          </AuthProvider>
        </I18nProvider>,
      );
    });
    await flush();
  }

  async function signIn() {
    await typeInto(
      container.querySelector<HTMLInputElement>("#email")!,
      "someone@example.com",
    );
    await typeInto(
      container.querySelector<HTMLInputElement>("#password")!,
      "Str0ng!Pass99",
    );
    await click(container.querySelector("button[type='submit']")!);
    await flush();
  }

  it.each([
    [
      "must_change_password",
      { expires_in: 604800, needs_setup: false, must_change_password: true },
    ],
    [
      "needs_setup",
      { expires_in: 604800, needs_setup: true, must_change_password: false },
    ],
    [
      "both flags",
      { expires_in: 604800, needs_setup: true, must_change_password: true },
    ],
    [
      "the pre-upgrade shape with only needs_setup",
      { expires_in: 1, needs_setup: true },
    ],
  ])("goes to /setup when the login response says %s", async (_label, body) => {
    router.on("POST", LOGIN, () => jsonResponse(200, body));
    await renderLogin();

    await signIn();

    // A full page load, never the client router: this layout's AuthProvider still holds the anonymous
    // user it was rendered with, so a soft navigation lands on /setup "signed out" and bounces back to
    // /login (seen on the real stack, invisible to a test that mocks the router).
    expect(h.fullLoad).toHaveBeenCalledTimes(1);
    expect(h.fullLoad).toHaveBeenCalledWith("/setup");
    expect(h.push).not.toHaveBeenCalled();
  });

  it("does not let a ?next= target carry a forced user past /setup", async () => {
    h.search = new URLSearchParams({ next: "/workspace/chats" });
    router.on("POST", LOGIN, () =>
      jsonResponse(200, { expires_in: 1, must_change_password: true }),
    );
    await renderLogin();

    await signIn();

    expect(h.fullLoad).toHaveBeenCalledWith("/setup");
    expect(h.push).not.toHaveBeenCalled();
  });

  it("goes to the workspace after an ordinary login", async () => {
    router.on("POST", LOGIN, () =>
      jsonResponse(200, {
        expires_in: 1,
        needs_setup: false,
        must_change_password: false,
      }),
    );
    await renderLogin();

    await signIn();

    expect(h.push).toHaveBeenCalledTimes(1);
    expect(h.push).toHaveBeenCalledWith("/workspace");
    expect(h.fullLoad).not.toHaveBeenCalled(); // the ordinary path keeps its soft navigation
  });

  it("honours a validated ?next= target after an ordinary login", async () => {
    h.search = new URLSearchParams({ next: "/workspace/chats" });
    router.on("POST", LOGIN, () =>
      jsonResponse(200, {
        expires_in: 1,
        needs_setup: false,
        must_change_password: false,
      }),
    );
    await renderLogin();

    await signIn();

    expect(h.push).toHaveBeenCalledWith("/workspace/chats");
  });

  it("still goes to the workspace when the login response cannot be read", async () => {
    // The workspace layout re-checks the flags on the server and redirects a forced user to /setup,
    // so an unreadable body costs one extra hop, never a bypass.
    router.on(
      "POST",
      LOGIN,
      () => new Response("<html>oops</html>", { status: 200 }),
    );
    await renderLogin();

    await signIn();

    expect(h.push).toHaveBeenCalledWith("/workspace");
  });

  it("goes to the workspace after registering, which never leaves a password change pending", async () => {
    router.on("POST", REGISTER, () =>
      jsonResponse(201, { ...USER, must_change_password: false }),
    );
    await renderLogin();
    const toggle = [...container.querySelectorAll("button")].find(
      (b) => b.textContent === enUS.auth.toSignUp,
    )!;
    await click(toggle);

    await signIn();

    expect(h.push).toHaveBeenCalledWith("/workspace");
  });

  it("shows the gateway's own message and stays put when the credentials are wrong", async () => {
    router.on("POST", LOGIN, () =>
      jsonResponse(401, {
        detail: {
          code: "invalid_credentials",
          message: "Incorrect email or password",
        },
      }),
    );
    await renderLogin();

    await signIn();

    expect(container.textContent).toContain("Incorrect email or password");
    expect(h.push).not.toHaveBeenCalled();
  });

  it("sends an already signed-in user who owes a password change to /setup, not the workspace", async () => {
    await renderLogin({ ...USER, must_change_password: true });

    expect(h.push).toHaveBeenCalledWith("/setup");
    expect(h.push).not.toHaveBeenCalledWith("/workspace");
  });

  it("sends an already signed-in legacy needs_setup user to /setup as well", async () => {
    await renderLogin({ ...USER, needs_setup: true });

    expect(h.push).toHaveBeenCalledWith("/setup");
  });

  it("sends an already signed-in ordinary user to the workspace", async () => {
    await renderLogin(USER);
    expect(h.push).toHaveBeenCalledWith("/workspace");
    expect(h.push).not.toHaveBeenCalledWith("/setup");
  });
});
