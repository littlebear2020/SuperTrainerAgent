/**
 * 登录 ↔ /setup 的真实交接（计划 Task 11 Step 3；真实隔离栈验收时发现的缺陷）。
 *
 * `(auth)` 布局被 /login 与 /setup 共用：Next 在客户端导航时**保留**它的 `AuthProvider` 实例，而 `initialUser`
 * 只在首次挂载时读一次。所以从登录表单「软跳转」到 /setup，/setup 看到的仍是布局当初渲染时的匿名用户——
 * 它会判定「没人登录」并把刚登录的账号送回 /login；反向同理（会话在 /setup 失效后软跳回 /login，
 * 还拿着旧的强制用户，又被送回 /setup）。逐页的单测都 mock 了路由或 `useAuth`，看不到这个交互。
 *
 * 这里用**真实的** LoginPage、SetupPage 与 AuthProvider，并按 Next 的行为模拟两种跳转：
 * - 软跳转（`router.push`）：同一个 AuthProvider 实例继续存在，`initialUser` 不再生效；
 * - 整页加载（`navigateToFreshPage`）：整棵树重新挂载，AuthProvider 以「服务端此刻看到的用户」重新开始。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type Page = "login" | "setup";

const h = vi.hoisted(() => {
  const nav = { go: (_path: string, _fullLoad: boolean): void => undefined };
  const push = vi.fn((path: string) => nav.go(path, false));
  return {
    nav,
    push,
    // A stable object, like the real router: a new one per render would re-run every `[router]` effect.
    router: { push, back: vi.fn(), refresh: vi.fn() },
    fullLoad: vi.fn((path: string) => nav.go(path, true)),
  };
});

vi.mock("next/navigation", () => ({
  useRouter: () => h.router,
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/",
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
vi.mock("@/components/ui/flickering-grid", () => ({
  FlickeringGrid: () => null,
}));

import LoginPage from "@/app/(auth)/login/page";
import SetupPage from "@/app/(auth)/setup/page";
import { AuthProvider } from "@/core/auth/AuthProvider";
import { type User } from "@/core/auth/types";
import { I18nProvider } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

import {
  click,
  createFetchRouter,
  flush,
  jsonResponse,
  structuredError,
  typeInto,
} from "../../components/workspace/settings/dom-harness";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const FORCED_USER: User = {
  id: "u-1",
  email: "forced@example.com",
  system_role: "user",
  needs_setup: false,
  must_change_password: true,
};

function Shell({
  page,
  initialUser,
}: {
  page: Page;
  initialUser: User | null;
}) {
  return (
    <I18nProvider initialLocale="en-US">
      <AuthProvider initialUser={initialUser}>
        {page === "login" ? <LoginPage /> : <SetupPage />}
      </AuthProvider>
    </I18nProvider>
  );
}

describe("login ↔ /setup hand-off under the shared (auth) layout", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;

  /** What the gateway says about the session cookie *right now* (what `getServerSideUser` would read). */
  let serverUser: User | null;
  /** Bumped by a full page load: a new key remounts the whole tree, like a new document. */
  let generation: number;
  /** The `initialUser` the currently mounted AuthProvider was created with — soft navigations keep it. */
  let mountedWith: User | null;
  let page: Page;

  beforeEach(() => {
    document.cookie = "csrf_token=csrf-abc; path=/";
    document.cookie = "locale=en-US; path=/";
    router = createFetchRouter();
    router.install();
    h.push.mockClear();
    h.fullLoad.mockClear();
    generation = 0;
    serverUser = null;
    mountedWith = null;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);

    h.nav.go = (path, fullLoad) => {
      // The workspace is a different layout with its own AuthProvider, and a soft navigation to it only
      // commits once the server has answered: until then the current page stays mounted and its effects
      // keep running. Leave the tree alone so that window is part of what the tests see.
      if (path === "/workspace") return;
      page = path === "/setup" ? "setup" : "login";
      if (fullLoad) {
        generation += 1;
        mountedWith = serverUser; // the layout re-renders on the server with the cookie as it is now
      }
      root.render(
        <Shell key={generation} page={page} initialUser={mountedWith} />,
      );
    };
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    document.cookie =
      "csrf_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    vi.unstubAllGlobals();
  });

  /** A first document load: the layout renders for `page` with `user`, as the server saw the cookie. */
  async function load(initial: Page, user: User | null) {
    serverUser = user;
    h.nav.go(initial === "setup" ? "/setup" : "/login", true);
    await flush();
  }

  const q = <T extends HTMLElement>(selector: string) =>
    container.querySelector<T>(selector);
  const byId = <T extends HTMLElement>(testId: string) =>
    q<T>(`[data-testid='${testId}']`);

  it("a forced account that just signed in lands on the forced form and is not bounced back to /login", async () => {
    router.on("POST", "/api/v1/auth/login/local", () => {
      serverUser = FORCED_USER; // the gateway now answers /me with the signed-in, forced account
      return jsonResponse(200, {
        expires_in: 604800,
        needs_setup: false,
        must_change_password: true,
      });
    });
    await load("login", null); // anonymous: the layout was rendered before anyone signed in

    await typeInto(q<HTMLInputElement>("#email")!, "forced@example.com");
    await typeInto(q<HTMLInputElement>("#password")!, "Init#Pass-2026-x");
    await click(q("button[type='submit']")!);
    await flush();
    await flush();

    expect(page).toBe("setup");
    expect(byId("setup-new-password")).not.toBeNull();
    expect(byId("setup-confirm-password")).not.toBeNull();
    expect(q("input[type='email']")).toBeNull();
    expect(h.push).not.toHaveBeenCalledWith("/login"); // no bounce
    expect(h.fullLoad).toHaveBeenCalledWith("/setup");
  });

  it("an ordinary account that just signed in still takes the soft navigation to the workspace", async () => {
    router.on("POST", "/api/v1/auth/login/local", () =>
      jsonResponse(200, {
        expires_in: 604800,
        needs_setup: false,
        must_change_password: false,
      }),
    );
    await load("login", null);

    await typeInto(q<HTMLInputElement>("#email")!, "someone@example.com");
    await typeInto(q<HTMLInputElement>("#password")!, "Str0ng!Pass99");
    await click(q("button[type='submit']")!);
    await flush();

    expect(h.push).toHaveBeenCalledWith("/workspace");
    expect(h.fullLoad).not.toHaveBeenCalled();
  });

  it("a finished password change goes to the workspace and never back to /login, even when /me cannot be reached", async () => {
    router.on("POST", "/api/v1/auth/complete-password-setup", () => {
      serverUser = { ...FORCED_USER, must_change_password: false };
      return jsonResponse(200, serverUser);
    });
    // A transient failure right after the change succeeded. A refresh of the user would turn it into
    // `user = null`, and the setup page would read that as "nobody is signed in" and head for /login.
    router.on("GET", "/api/v1/auth/me", () =>
      Promise.reject(new TypeError("Failed to fetch")),
    );
    await load("setup", FORCED_USER);

    await typeInto(
      byId<HTMLInputElement>("setup-new-password")!,
      "Brand#New-Pass-77",
    );
    await typeInto(
      byId<HTMLInputElement>("setup-confirm-password")!,
      "Brand#New-Pass-77",
    );
    await click(byId("setup-submit")!);
    await flush();
    await flush();

    expect(h.push).toHaveBeenCalledWith("/workspace");
    expect(h.push).not.toHaveBeenCalledWith("/login");
    // The workspace layout renders its own AuthProvider from the server's view of the new session,
    // so this page has no use for refreshing the one it is about to leave.
    expect(router.callsTo("GET", "/api/v1/auth/me")).toHaveLength(0);
  });

  it("a session that dies under the forced form returns to a usable login page — not back to /setup", async () => {
    router.on("POST", "/api/v1/auth/complete-password-setup", () => {
      serverUser = null; // an admin reset the account again: the cookie is dead
      return structuredError(401, "token_invalid");
    });
    await load("setup", FORCED_USER); // arrived here with a live forced session

    await typeInto(
      byId<HTMLInputElement>("setup-new-password")!,
      "Brand#New-Pass-77",
    );
    await typeInto(
      byId<HTMLInputElement>("setup-confirm-password")!,
      "Brand#New-Pass-77",
    );
    await click(byId("setup-submit")!);
    await flush();
    expect(byId("setup-session-ended")).not.toBeNull();

    await click(byId("setup-sign-in-again")!);
    await flush();
    await flush();

    expect(page).toBe("login");
    expect(q("#email")).not.toBeNull(); // the sign-in form is there to use
    expect(byId("setup-new-password")).toBeNull();
    expect(h.push).not.toHaveBeenCalledWith("/setup"); // no loop back to the forced form
    expect(container.textContent).toContain(enUS.auth.signIn);
  });
});
