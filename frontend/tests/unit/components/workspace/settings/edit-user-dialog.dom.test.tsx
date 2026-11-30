/**
 * 管理员「编辑用户」弹窗（计划 Task 8）：只纠正用户名与头像，邮箱/角色/状态只读。
 *
 * 弹窗本身不持久化任何东西：每次写入成功才把返回的用户交给 `onUpdated`（父级据此替换该行）；
 * 目标就是当前登录管理员时，另外 `refreshUser()` 让侧边栏立即更新；失败一律保留弹窗、不调用 `onUpdated`。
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

import { EditUserDialog } from "@/components/workspace/settings/edit-user-dialog";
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

const TARGET_ID = "00000000-0000-4000-8000-000000000003";
const PATH = `/api/v1/auth/admin/users/${TARGET_ID}`;
const AVATAR = `/api/v1/auth/users/${TARGET_ID}/avatar?v=${"a".repeat(32)}`;

function makeTarget(over: Partial<AdminUser> = {}): AdminUser {
  return {
    id: TARGET_ID,
    email: "target@example.com",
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

describe("EditUserDialog", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;
  const onClose = vi.fn();
  const onUpdated = vi.fn();

  beforeEach(() => {
    router = createFetchRouter();
    router.install();
    onClose.mockClear();
    onUpdated.mockClear();
    h.auth.user = {
      id: "00000000-0000-4000-8000-000000000001",
      email: "admin@example.com",
      system_role: "admin",
      needs_setup: false,
    };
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

  const tree = (target: AdminUser, locale: "en-US" | "zh-CN" = "en-US") => (
    <I18nProvider initialLocale={locale}>
      <EditUserDialog target={target} onClose={onClose} onUpdated={onUpdated} />
    </I18nProvider>
  );

  async function renderDialog(
    target: AdminUser,
    locale: "en-US" | "zh-CN" = "en-US",
  ) {
    document.cookie = `locale=${locale}; path=/`;
    await act(async () => {
      root.render(tree(target, locale));
    });
    await flush();
  }

  const dialog = () =>
    document.body.querySelector<HTMLElement>("[data-slot='dialog-content']")!;
  const q = <T extends HTMLElement>(testId: string) =>
    dialog().querySelector<T>(`[data-testid='${testId}']`)!;
  const alertText = () => dialog().querySelector("[role='alert']")?.textContent;
  const statusText = () =>
    dialog().querySelector("[role='status']")?.textContent;

  async function save(value: string) {
    await typeInto(q<HTMLInputElement>("profile-username-input"), value);
    await click(q("profile-username-save"));
    await flush();
  }

  async function chooseFile(file: File) {
    const input = q<HTMLInputElement>("profile-avatar-file-input");
    Object.defineProperty(input, "files", {
      value: [file],
      configurable: true,
    });
    await act(async () => {
      input.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flush();
  }

  const png = () =>
    new File([new Uint8Array([137, 80, 78, 71])], "a.png", {
      type: "image/png",
    });

  // ── 展示 ─────────────────────────────────────────────────────────────

  it.each([
    ["en-US", enUS],
    ["zh-CN", zhCN],
  ] as const)(
    "shows who is being edited, with email and role read-only (%s)",
    async (locale, t) => {
      await renderDialog(
        makeTarget({ username: "Alice_01", system_role: "admin" }),
        locale,
      );

      expect(dialog().textContent).toContain(t.account.users.editTitle);
      expect(dialog().textContent).toContain(t.account.users.editDescription);
      expect(q("edit-user-email").textContent).toBe("target@example.com");
      expect(q("edit-user-role").textContent).toBe(t.sidebar.roleAdmin);
      expect(q<HTMLInputElement>("profile-username-input").value).toBe(
        "Alice_01",
      );
      expect(
        [...dialog().querySelectorAll("input")].some(
          (i) => i.value === "target@example.com",
        ),
      ).toBe(false);
    },
  );

  it("follows the target when the parent updates the row", async () => {
    await renderDialog(makeTarget({ username: "Old_Name" }));
    expect(q<HTMLInputElement>("profile-username-input").value).toBe(
      "Old_Name",
    );

    await act(async () => {
      root.render(
        tree(makeTarget({ username: "New_Name", avatar_url: AVATAR })),
      );
    });

    expect(q<HTMLInputElement>("profile-username-input").value).toBe(
      "New_Name",
    );
    expect(dialog().querySelector("img")?.getAttribute("src")).toBe(AVATAR);
  });

  it("asks to close from the dialog's own close button", async () => {
    await renderDialog(makeTarget());
    await click(dialog().querySelector("[data-slot='dialog-close']")!);
    expect(onClose).toHaveBeenCalled();
  });

  // ── 写入 ─────────────────────────────────────────────────────────────

  it("saves a username for the target and hands the updated user to the parent", async () => {
    const updated = makeTarget({ username: "Fixed_Name" });
    router.on("PATCH", PATH, () => jsonResponse(200, updated));
    await renderDialog(makeTarget());

    await save("  Fixed_Name ");

    const patches = router.callsTo("PATCH", PATH);
    expect(patches).toHaveLength(1);
    expect(jsonBodyOf(patches[0]!)).toEqual({ username: "Fixed_Name" });
    expect(onUpdated).toHaveBeenCalledTimes(1);
    expect(onUpdated).toHaveBeenCalledWith(
      expect.objectContaining({ id: TARGET_ID, username: "Fixed_Name" }),
    );
    expect(statusText()).toBe(enUS.account.profile.usernameSaved);
    expect(h.auth.refreshUser).not.toHaveBeenCalled();
  });

  it("uploads an avatar for the target as multipart, then removes it", async () => {
    router.on("POST", `${PATH}/avatar`, () =>
      jsonResponse(200, makeTarget({ avatar_url: AVATAR })),
    );
    router.on("DELETE", `${PATH}/avatar`, () =>
      jsonResponse(200, makeTarget({ avatar_url: null })),
    );
    await renderDialog(makeTarget({ avatar_url: AVATAR }));

    await chooseFile(png());
    const [upload] = router.callsTo("POST", `${PATH}/avatar`);
    expect(upload!.init.body).toBeInstanceOf(FormData);
    expect(new Headers(upload!.init.headers).has("Content-Type")).toBe(false);
    expect(onUpdated).toHaveBeenLastCalledWith(
      expect.objectContaining({ avatar_url: AVATAR }),
    );
    expect(statusText()).toBe(enUS.account.profile.avatarUpdated);

    await click(q("profile-avatar-remove"));
    await flush();
    expect(router.callsTo("DELETE", `${PATH}/avatar`)).toHaveLength(1);
    expect(onUpdated).toHaveBeenLastCalledWith(
      expect.objectContaining({ avatar_url: null }),
    );
    expect(statusText()).toBe(enUS.account.profile.avatarRemoved);
  });

  it("refreshes the signed-in admin as well when the target is that admin", async () => {
    const me = {
      id: TARGET_ID,
      email: "target@example.com",
      system_role: "admin",
      needs_setup: false,
    };
    h.auth.user = me;
    router.on("PATCH", PATH, () =>
      jsonResponse(200, makeTarget({ username: "Boss", system_role: "admin" })),
    );
    await renderDialog(makeTarget({ system_role: "admin" }));

    await save("Boss");

    expect(h.auth.refreshUser).toHaveBeenCalledTimes(1);
    expect(onUpdated).toHaveBeenCalledTimes(1);
  });

  // ── 失败 ─────────────────────────────────────────────────────────────

  describe.each([
    [
      "409 username_taken",
      () => structuredError(409, "username_taken"),
      enUS.account.errors.usernameTaken,
    ],
    [
      "422 username_invalid",
      () => structuredError(422, "username_invalid"),
      enUS.account.errors.usernameInvalid,
    ],
    [
      "404 user_not_found",
      () => structuredError(404, "user_not_found"),
      enUS.account.errors.notFound,
    ],
    [
      "403 admin required",
      () => jsonResponse(403, { detail: "Admin access required" }),
      enUS.account.errors.forbidden,
    ],
    [
      "a malformed success body",
      () => jsonResponse(200, { nope: true }),
      enUS.account.errors.generic,
    ],
  ])("when the save fails with %s", (_name, respond, expected) => {
    it("shows the message, keeps the dialog and the draft, and does not touch the parent", async () => {
      router.on("PATCH", PATH, respond);
      await renderDialog(makeTarget({ username: "Old_Name" }));

      await save("New_Name");

      expect(alertText()).toBe(expected);
      expect(statusText()).toBeUndefined();
      expect(onUpdated).not.toHaveBeenCalled();
      expect(h.auth.refreshUser).not.toHaveBeenCalled();
      expect(onClose).not.toHaveBeenCalled();
      expect(q<HTMLInputElement>("profile-username-input").value).toBe(
        "New_Name",
      );
    });
  });

  it("explains an unsupported or oversized avatar and leaves the row alone", async () => {
    router.on("POST", `${PATH}/avatar`, () =>
      structuredError(415, "avatar_unsupported_type"),
    );
    await renderDialog(makeTarget({ avatar_url: AVATAR }));

    await chooseFile(png());
    expect(alertText()).toBe(enUS.account.errors.avatarUnsupportedType);

    router.on("POST", `${PATH}/avatar`, () =>
      structuredError(413, "avatar_too_large"),
    );
    await chooseFile(png());
    expect(alertText()).toBe(enUS.account.errors.avatarTooLarge);
    expect(onUpdated).not.toHaveBeenCalled();
    expect(dialog().querySelector("img")?.getAttribute("src")).toBe(AVATAR);
  });
});
