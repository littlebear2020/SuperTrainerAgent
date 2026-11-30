/**
 * 设置 → 用户管理（计划 Task 8）：列表、搜索、分页、资料纠错入口与跨账号隔离。
 *
 * 全部经真实的 core/account/api + fetcher（stub 全局 fetch）。`useAuth` 被 mock 成可变对象——
 * 这样才能在**不卸载页面组件**的前提下把操作者从管理员 A 换成 B（AuthProvider 的 user.id 变化），
 * 验证列表同帧清空、A 的迟到响应被丢弃（列表含全员邮箱，不得跨账号留缓存）。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  auth: {
    user: null as unknown,
    isAdmin: true,
    refreshUser: vi.fn(() => Promise.resolve()),
  },
}));

vi.mock("@/core/auth/AuthProvider", () => ({ useAuth: () => h.auth }));

import { UserManagementPage } from "@/components/workspace/settings/user-management-page";
import { type AdminUser } from "@/core/account/types";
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

const LIST = "/api/v1/auth/admin/users";
const uid = (n: number) =>
  `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const AVATAR = (id: string) =>
  `/api/v1/auth/users/${id}/avatar?v=${"a".repeat(32)}`;

const ADMIN_A = {
  id: uid(1),
  email: "admin-a@example.com",
  system_role: "admin",
  needs_setup: false,
};
const ADMIN_B = {
  id: uid(2),
  email: "admin-b@example.com",
  system_role: "admin",
  needs_setup: false,
};

function row(n: number, over: Partial<AdminUser> = {}): AdminUser {
  return {
    id: uid(n),
    email: `user${n}@example.com`,
    system_role: "user",
    needs_setup: false,
    must_change_password: false,
    username: null,
    avatar_url: null,
    created_at: "2026-01-02T03:04:05+00:00",
    status: "normal",
    ...over,
  };
}

function listBody(items: AdminUser[], over: Record<string, unknown> = {}) {
  return {
    items,
    total: items.length,
    page: 1,
    page_size: 20,
    total_pages: 1,
    ...over,
  };
}

function deferred() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

describe("UserManagementPage", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;

  beforeEach(() => {
    router = createFetchRouter();
    router.install();
    h.auth.user = ADMIN_A;
    h.auth.refreshUser.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
  });

  const tree = (locale: "en-US" | "zh-CN" = "en-US") => (
    <I18nProvider initialLocale={locale}>
      <UserManagementPage />
    </I18nProvider>
  );

  async function renderPage(locale: "en-US" | "zh-CN" = "en-US") {
    document.cookie = `locale=${locale}; path=/`;
    await act(async () => {
      root.render(tree(locale));
    });
    await flush();
  }

  const q = <T extends HTMLElement>(testId: string) =>
    container.querySelector<T>(`[data-testid='${testId}']`);
  const rows = () => [
    ...container.querySelectorAll<HTMLElement>("[data-testid='user-row']"),
  ];
  const rowOf = (n: number) => rows().find((r) => r.dataset.userId === uid(n))!;
  const text = () => container.textContent ?? "";
  const listCalls = () => router.callsTo("GET", LIST);

  async function submitSearch(value: string) {
    await typeInto(q<HTMLInputElement>("users-search-input")!, value);
    await act(async () => {
      q("users-search-form")!.dispatchEvent(
        new Event("submit", { bubbles: true, cancelable: true }),
      );
    });
    await flush();
  }

  // ── 列表 ─────────────────────────────────────────────────────────────

  it("loads the first page without a search term and renders every row field", async () => {
    router.on("GET", LIST, () =>
      jsonResponse(
        200,
        listBody([
          row(1, {
            system_role: "admin",
            email: "admin-a@example.com",
            username: "Root_Admin",
          }),
          row(2, { username: "Alice_01", avatar_url: AVATAR(uid(2)) }),
          row(3, { username: null }),
        ]),
      ),
    );

    await renderPage();

    const [first] = listCalls();
    expect(first!.query.get("page")).toBe("1");
    expect(first!.query.get("page_size")).toBe("20");
    expect(first!.query.has("q")).toBe(false);
    expect(rows()).toHaveLength(3);

    const alice = rowOf(2);
    expect(
      alice.querySelector("[data-testid='user-row-name']")?.textContent,
    ).toContain("Alice_01");
    expect(
      alice.querySelector("[data-testid='user-row-email']")?.textContent,
    ).toBe("user2@example.com");
    expect(
      alice.querySelector("[data-testid='user-row-role']")?.textContent,
    ).toBe(enUS.sidebar.roleUser);
    expect(
      alice.querySelector("[data-testid='user-row-status']")?.textContent,
    ).toBe(enUS.account.users.statusNormal);
    expect(alice.querySelector("time")?.getAttribute("datetime")).toBe(
      "2026-01-02T03:04:05+00:00",
    );
    expect(alice.querySelector("time")?.textContent).toContain("2026");
    expect(alice.querySelector("img")?.getAttribute("src")).toBe(
      AVATAR(uid(2)),
    );

    expect(
      rowOf(1).querySelector("[data-testid='user-row-role']")?.textContent,
    ).toBe(enUS.sidebar.roleAdmin);

    const unnamed = rowOf(3);
    expect(
      unnamed.querySelector("[data-testid='user-row-name']")?.textContent,
    ).toContain(enUS.account.users.usernameNotSet);
    expect(
      unnamed.querySelector("[data-testid='user-avatar']")?.textContent,
    ).toBe("U"); // email prefix "user3"
    expect(unnamed.querySelector("img")).toBeNull();
  });

  it("localizes the chrome in Chinese", async () => {
    router.on("GET", LIST, () => jsonResponse(200, listBody([row(3)])));
    await renderPage("zh-CN");

    expect(text()).toContain(zhCN.account.users.title);
    expect(text()).toContain(zhCN.account.users.columns.email);
    expect(
      rowOf(3).querySelector("[data-testid='user-row-name']")?.textContent,
    ).toContain(zhCN.account.users.usernameNotSet);
    expect(
      rowOf(3).querySelector("[data-testid='user-row-role']")?.textContent,
    ).toBe(zhCN.sidebar.roleUser);
    expect(q<HTMLInputElement>("users-search-input")?.placeholder).toBe(
      zhCN.account.users.searchPlaceholder,
    );
  });

  it("shows a loading state first", async () => {
    const pending = deferred();
    router.on("GET", LIST, () => pending.promise);
    await renderPage();
    expect(q("users-loading")?.textContent).toContain(enUS.common.loading);
    expect(rows()).toHaveLength(0);

    await act(async () =>
      pending.resolve(jsonResponse(200, listBody([row(3)]))),
    );
    await flush();
    expect(q("users-loading")).toBeNull();
    expect(rows()).toHaveLength(1);
  });

  it("shows an empty state when nothing matches", async () => {
    router.on("GET", LIST, () => jsonResponse(200, listBody([], { total: 0 })));
    await renderPage();
    expect(q("users-empty")?.textContent).toBe(enUS.account.users.empty);
  });

  it("explains a failed load and retries on demand", async () => {
    let attempt = 0;
    router.on("GET", LIST, () =>
      ++attempt === 1
        ? jsonResponse(500, { detail: "boom" })
        : jsonResponse(200, listBody([row(3)])),
    );
    await renderPage();

    expect(q("users-error")?.textContent).toContain(
      enUS.account.errors.generic,
    );
    expect(rows()).toHaveLength(0);

    await click(q("users-retry")!);
    await flush();
    expect(listCalls()).toHaveLength(2);
    expect(q("users-error")).toBeNull();
    expect(rows()).toHaveLength(1);
  });

  it("reports a missing admin permission in plain words", async () => {
    router.on("GET", LIST, () =>
      jsonResponse(403, { detail: "Admin access required" }),
    );
    await renderPage();
    expect(q("users-error")?.textContent).toContain(
      enUS.account.errors.forbidden,
    );
  });

  // ── 搜索与分页 ───────────────────────────────────────────────────────

  it("searches by email or username with the trimmed term and goes back to page 1", async () => {
    router.on("GET", LIST, (call) =>
      jsonResponse(
        200,
        listBody([row(3)], {
          page: Number(call.query.get("page")),
          total: 41,
          total_pages: 3,
        }),
      ),
    );
    await renderPage();
    await click(q("users-next")!);
    await flush();
    expect(listCalls().at(-1)!.query.get("page")).toBe("2");

    await submitSearch("  ali  ");

    const last = listCalls().at(-1)!;
    expect(last.query.get("q")).toBe("ali");
    expect(last.query.get("page")).toBe("1");
    expect(last.query.get("page_size")).toBe("20");
  });

  it("pages through results 20 at a time and disables the buttons at the ends", async () => {
    router.on("GET", LIST, (call) => {
      const page = Number(call.query.get("page"));
      return jsonResponse(
        200,
        listBody([row(page)], { page, total: 41, total_pages: 3 }),
      );
    });
    await renderPage();

    expect(q("users-page-info")?.textContent).toBe(
      enUS.account.users.pageInfo(1, 3, 41),
    );
    expect(q<HTMLButtonElement>("users-prev")!.disabled).toBe(true);
    expect(q<HTMLButtonElement>("users-next")!.disabled).toBe(false);

    await click(q("users-next")!);
    await flush();
    expect(listCalls().at(-1)!.query.get("page")).toBe("2");
    expect(q("users-page-info")?.textContent).toBe(
      enUS.account.users.pageInfo(2, 3, 41),
    );
    expect(q<HTMLButtonElement>("users-prev")!.disabled).toBe(false);

    await click(q("users-next")!);
    await flush();
    expect(q<HTMLButtonElement>("users-next")!.disabled).toBe(true);

    await click(q("users-prev")!);
    await flush();
    expect(listCalls().at(-1)!.query.get("page")).toBe("2");
  });

  it("hides the previous page's rows while the next page is loading", async () => {
    const nextPage = deferred();
    router.on("GET", LIST, (call) =>
      call.query.get("page") === "2"
        ? nextPage.promise
        : jsonResponse(
            200,
            listBody([row(7, { email: "page-one@example.com" })], {
              total: 41,
              total_pages: 3,
            }),
          ),
    );
    await renderPage();
    expect(text()).toContain("page-one@example.com");

    await click(q("users-next")!);

    expect(text()).not.toContain("page-one@example.com");
    expect(q("users-loading")).not.toBeNull();

    await act(async () =>
      nextPage.resolve(
        jsonResponse(
          200,
          listBody([row(8, { email: "page-two@example.com" })], {
            page: 2,
            total: 41,
            total_pages: 3,
          }),
        ),
      ),
    );
    await flush();
    expect(text()).toContain("page-two@example.com");
    expect(text()).not.toContain("page-one@example.com");
  });

  // ── 跨账号隔离（列表含全员邮箱）────────────────────────────────────

  it("never renders the previous list when the page is mounted again", async () => {
    router.on("GET", LIST, () =>
      jsonResponse(200, listBody([row(7, { email: "secret-7@example.com" })])),
    );
    await renderPage();
    expect(text()).toContain("secret-7@example.com");

    await act(async () => root.unmount());
    root = createRoot(container);
    const pending = deferred();
    router.on("GET", LIST, () => pending.promise);
    await renderPage();

    expect(text()).not.toContain("secret-7@example.com");
    expect(q("users-loading")).not.toBeNull();
  });

  it("clears the list in the same frame when the signed-in admin changes, without unmounting", async () => {
    router.on("GET", LIST, () =>
      jsonResponse(200, listBody([row(7, { email: "secret-7@example.com" })])),
    );
    await renderPage();
    expect(text()).toContain("secret-7@example.com");

    const pendingForB = deferred();
    router.on("GET", LIST, () => pendingForB.promise);
    h.auth.user = ADMIN_B;
    await act(async () => {
      root.render(tree());
    }); // no flush: the very frame in which the actor changed

    expect(text()).not.toContain("secret-7@example.com");
    expect(q("users-loading")).not.toBeNull();
  });

  it("drops the previous admin's late response and shows only the new admin's list", async () => {
    const forA = deferred();
    const forB = deferred();
    let calls = 0;
    router.on("GET", LIST, () => (++calls === 1 ? forA.promise : forB.promise));

    await renderPage(); // admin A's request is still in flight
    h.auth.user = ADMIN_B;
    await act(async () => {
      root.render(tree());
    });
    expect(listCalls()).toHaveLength(2);

    await act(async () =>
      forB.resolve(
        jsonResponse(200, listBody([row(8, { email: "for-b@example.com" })])),
      ),
    );
    await flush();
    expect(text()).toContain("for-b@example.com");

    await act(async () =>
      forA.resolve(
        jsonResponse(200, listBody([row(9, { email: "for-a@example.com" })])),
      ),
    );
    await flush();

    expect(text()).toContain("for-b@example.com");
    expect(text()).not.toContain("for-a@example.com");
  });

  it("never writes to browser storage while searching or editing", async () => {
    // Stubbed with spies rather than read back: the point is that nothing is *ever written*, and a
    // length check would prove nothing where the environment has no usable storage.
    const storage = {
      getItem: vi.fn(() => null),
      setItem: vi.fn(),
      removeItem: vi.fn(),
      clear: vi.fn(),
      key: vi.fn(() => null),
      length: 0,
    };
    vi.stubGlobal("localStorage", storage);
    vi.stubGlobal("sessionStorage", storage);
    router.on("GET", LIST, () =>
      jsonResponse(200, listBody([row(3, { username: "Someone" })])),
    );
    router.on("PATCH", `${LIST}/${uid(3)}`, () =>
      jsonResponse(200, row(3, { username: "Renamed" })),
    );
    await renderPage();

    await submitSearch("some");
    await click(rowOf(3).querySelector("[data-testid='user-row-edit']")!);
    await flush();
    await typeInto(
      document.body.querySelector<HTMLInputElement>(
        "[data-testid='profile-username-input']",
      )!,
      "Renamed",
    );
    await click(
      document.body.querySelector("[data-testid='profile-username-save']")!,
    );
    await flush();

    expect(router.callsTo("PATCH", `${LIST}/${uid(3)}`)).toHaveLength(1);
    expect(storage.setItem).not.toHaveBeenCalled();
  });

  // ── 资料纠错入口 ─────────────────────────────────────────────────────

  const dialog = () =>
    document.body.querySelector<HTMLElement>("[data-slot='dialog-content']");
  const inDialog = <T extends HTMLElement>(testId: string) =>
    dialog()?.querySelector<T>(`[data-testid='${testId}']`) ?? null;

  async function openEditor(n: number) {
    await click(rowOf(n).querySelector("[data-testid='user-row-edit']")!);
    await flush();
  }

  it("opens an editor for the row, saves the new username into that row and does not reload the list", async () => {
    router.on("GET", LIST, () =>
      jsonResponse(200, listBody([row(3), row(4, { username: "Keep_Me" })])),
    );
    router.on("PATCH", `${LIST}/${uid(3)}`, () =>
      jsonResponse(200, row(3, { username: "Fixed_Name" })),
    );
    await renderPage();

    await openEditor(3);
    expect(dialog()).not.toBeNull();
    expect(inDialog<HTMLInputElement>("profile-username-input")!.value).toBe(
      "",
    );

    await typeInto(
      inDialog<HTMLInputElement>("profile-username-input")!,
      "Fixed_Name",
    );
    await click(inDialog("profile-username-save")!);
    await flush();

    const patches = router.callsTo("PATCH", `${LIST}/${uid(3)}`);
    expect(patches).toHaveLength(1);
    expect(jsonBodyOf(patches[0]!)).toEqual({ username: "Fixed_Name" });
    expect(
      rowOf(3).querySelector("[data-testid='user-row-name']")?.textContent,
    ).toContain("Fixed_Name");
    expect(
      rowOf(4).querySelector("[data-testid='user-row-name']")?.textContent,
    ).toContain("Keep_Me");
    expect(listCalls()).toHaveLength(1);
    expect(dialog()?.querySelector("[role='status']")?.textContent).toBe(
      enUS.account.profile.usernameSaved,
    );
  });

  it("keeps the editor open and the row untouched when a save fails", async () => {
    router.on("GET", LIST, () =>
      jsonResponse(200, listBody([row(3, { username: "Old_Name" })])),
    );
    router.on("PATCH", `${LIST}/${uid(3)}`, () =>
      structuredError(409, "username_taken"),
    );
    await renderPage();
    await openEditor(3);

    await typeInto(
      inDialog<HTMLInputElement>("profile-username-input")!,
      "Taken_Name",
    );
    await click(inDialog("profile-username-save")!);
    await flush();

    expect(dialog()).not.toBeNull();
    expect(dialog()?.querySelector("[role='alert']")?.textContent).toBe(
      enUS.account.errors.usernameTaken,
    );
    expect(
      rowOf(3).querySelector("[data-testid='user-row-name']")?.textContent,
    ).toContain("Old_Name");
    expect(inDialog<HTMLInputElement>("profile-username-input")!.value).toBe(
      "Taken_Name",
    );
  });

  it("uploads and removes an avatar on behalf of the user, updating the row each time", async () => {
    router.on("GET", LIST, () =>
      jsonResponse(200, listBody([row(3, { username: "Zoe" })])),
    );
    router.on("POST", `${LIST}/${uid(3)}/avatar`, () =>
      jsonResponse(
        200,
        row(3, { username: "Zoe", avatar_url: AVATAR(uid(3)) }),
      ),
    );
    router.on("DELETE", `${LIST}/${uid(3)}/avatar`, () =>
      jsonResponse(200, row(3, { username: "Zoe", avatar_url: null })),
    );
    await renderPage();
    await openEditor(3);

    const input = inDialog<HTMLInputElement>("profile-avatar-file-input")!;
    Object.defineProperty(input, "files", {
      value: [new File([new Uint8Array([1])], "a.png", { type: "image/png" })],
      configurable: true,
    });
    await act(async () => {
      input.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flush();
    expect(rowOf(3).querySelector("img")?.getAttribute("src")).toBe(
      AVATAR(uid(3)),
    );

    await click(inDialog("profile-avatar-remove")!);
    await flush();
    expect(rowOf(3).querySelector("img")).toBeNull();
    // the initial now comes from the username ("Zoe"); only a user without one falls back to the email prefix
    expect(
      rowOf(3).querySelector("[data-testid='user-avatar']")?.textContent,
    ).toBe("Z");
  });

  it("refreshes the signed-in admin only when they correct their own account", async () => {
    router.on("GET", LIST, () =>
      jsonResponse(
        200,
        listBody([
          row(1, { email: "admin-a@example.com", system_role: "admin" }),
          row(3),
        ]),
      ),
    );
    router.on("PATCH", `${LIST}/${uid(1)}`, () =>
      jsonResponse(
        200,
        row(1, {
          email: "admin-a@example.com",
          system_role: "admin",
          username: "Boss",
        }),
      ),
    );
    router.on("PATCH", `${LIST}/${uid(3)}`, () =>
      jsonResponse(200, row(3, { username: "Other_One" })),
    );
    await renderPage();

    await openEditor(3);
    await typeInto(
      inDialog<HTMLInputElement>("profile-username-input")!,
      "Other_One",
    );
    await click(inDialog("profile-username-save")!);
    await flush();
    expect(h.auth.refreshUser).not.toHaveBeenCalled();

    await act(async () => {
      document.body
        .querySelector<HTMLElement>("[data-slot='dialog-close']")!
        .click();
    });
    await flush();
    expect(dialog()).toBeNull();

    await openEditor(1);
    await typeInto(
      inDialog<HTMLInputElement>("profile-username-input")!,
      "Boss",
    );
    await click(inDialog("profile-username-save")!);
    await flush();
    expect(h.auth.refreshUser).toHaveBeenCalledTimes(1);
  });

  it("starts every editing session clean: a reopened editor has no leftover draft or message", async () => {
    router.on("GET", LIST, () => jsonResponse(200, listBody([row(3)])));
    router.on("PATCH", `${LIST}/${uid(3)}`, () =>
      structuredError(422, "username_invalid"),
    );
    await renderPage();
    await openEditor(3);
    await typeInto(
      inDialog<HTMLInputElement>("profile-username-input")!,
      "ab c",
    );
    await click(inDialog("profile-username-save")!);
    await flush();
    expect(dialog()?.querySelector("[role='alert']")).not.toBeNull();

    await act(async () => {
      document.body
        .querySelector<HTMLElement>("[data-slot='dialog-close']")!
        .click();
    });
    await flush();
    await openEditor(3);

    expect(inDialog<HTMLInputElement>("profile-username-input")!.value).toBe(
      "",
    );
    expect(dialog()?.querySelector("[role='alert']")).toBeNull();
    expect(dialog()?.querySelector("[role='status']")).toBeNull();
  });
});
