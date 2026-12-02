/**
 * 管理员「新建用户」弹窗（计划 Task 11 Step 1）：预建一个普通账号，初始密码由管理员自设。
 *
 * 关键边界：字段只有邮箱、初始密码、可选用户名（没有角色、没有邀请码）；提交前必须经「确认邮箱」一步——
 * 预建错邮箱的账号既不能改邮箱也不能删，这一步是产品内唯一的拦截；初始密码只存在于弹窗的局部状态里，
 * 不回显、不进 toast / 存储 / 回调参数，创建成功后只把**不含密码**的 AdminUser 交给父级。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CreateUserDialog } from "@/components/workspace/settings/create-user-dialog";
import { type AdminUser } from "@/core/account/types";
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
} from "./dom-harness";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const LIST = "/api/v1/auth/admin/users";
const PASSWORD = "Init#Pass-2026-x";

function created(over: Partial<AdminUser> = {}): AdminUser {
  return {
    id: "00000000-0000-4000-8000-000000000042",
    email: "User@example.com",
    system_role: "user",
    needs_setup: false,
    must_change_password: true,
    username: null,
    avatar_url: null,
    created_at: "2026-01-02T03:04:05+00:00",
    status: "normal",
    ...over,
  };
}

describe("CreateUserDialog", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;
  const onClose = vi.fn();
  const onCreated = vi.fn();

  beforeEach(() => {
    router = createFetchRouter();
    router.install();
    onClose.mockClear();
    onCreated.mockClear();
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
      <CreateUserDialog onClose={onClose} onCreated={onCreated} />
    </I18nProvider>
  );

  async function renderDialog(locale: "en-US" | "zh-CN" = "en-US") {
    document.cookie = `locale=${locale}; path=/`;
    await act(async () => {
      root.render(tree(locale));
    });
    await flush();
  }

  const body = () => document.body;
  const dialog = () =>
    body().querySelector<HTMLElement>("[data-slot='dialog-content']");
  const confirmBox = () =>
    body().querySelector<HTMLElement>("[data-slot='alert-dialog-content']");
  const q = <T extends HTMLElement>(testId: string) =>
    body().querySelector<T>(`[data-testid='${testId}']`);
  const text = (testId: string) => q(testId)?.textContent ?? null;
  const posts = () => router.callsTo("POST", LIST);

  async function fill(
    values: { email?: string; password?: string; username?: string } = {},
  ) {
    await typeInto(
      q<HTMLInputElement>("create-user-email")!,
      values.email ?? "User@EXAMPLE.COM",
    );
    await typeInto(
      q<HTMLInputElement>("create-user-password")!,
      values.password ?? PASSWORD,
    );
    if (values.username !== undefined) {
      await typeInto(
        q<HTMLInputElement>("create-user-username")!,
        values.username,
      );
    }
  }

  async function submitForm() {
    await click(q("create-user-submit")!);
    await flush();
  }

  async function confirm() {
    await click(q("create-user-confirm-submit")!);
    await flush();
  }

  async function fillAndConfirm(
    values: Parameters<typeof fill>[0] = {},
  ): Promise<void> {
    await fill(values);
    await submitForm();
    await confirm();
  }

  // ── 字段 ─────────────────────────────────────────────────────────────

  it("asks for an email, an initial password and an optional username — no role, no invite code", async () => {
    await renderDialog();

    const inputs = [...dialog()!.querySelectorAll("input")];
    expect(inputs.map((input) => input.type)).toEqual([
      "email",
      "password",
      "text",
    ]);
    expect(dialog()!.querySelector("select, [role='combobox']")).toBeNull();
    expect(dialog()!.textContent).not.toContain(enUS.auth.inviteCode);
    expect(dialog()!.textContent).toContain(enUS.account.users.createRoleNote);
    expect(dialog()!.textContent).toContain(enUS.account.users.create);
    expect(dialog()!.textContent).toContain(
      enUS.account.users.createInitialPassword,
    );
    expect(dialog()!.textContent).toContain(enUS.account.users.createUsername);
  });

  it("keeps the initial password out of browser autofill and password managers' reach", async () => {
    await renderDialog();
    const password = q<HTMLInputElement>("create-user-password")!;
    expect(password.type).toBe("password");
    expect(password.getAttribute("autocomplete")).toBe("new-password");
    expect(q<HTMLInputElement>("create-user-email")!.autocomplete).toBe("off");
  });

  it("localizes the dialog in Chinese", async () => {
    await renderDialog("zh-CN");
    expect(dialog()!.textContent).toContain(zhCN.account.users.create);
    expect(dialog()!.textContent).toContain(
      zhCN.account.users.createInitialPassword,
    );
    expect(dialog()!.textContent).toContain(zhCN.account.users.createRoleNote);
    expect(dialog()!.textContent).not.toContain(
      enUS.account.users.createInitialPassword,
    );
  });

  // ── 提交前的前端校验：不发请求、不弹确认框 ─────────────────────────────

  it.each([
    [
      "an empty email",
      { email: "" },
      "create-user-email-error",
      "emailRequired",
    ],
    [
      "a malformed email",
      { email: "not-an-email" },
      "create-user-email-error",
      "emailInvalid",
    ],
  ] as const)(
    "refuses %s without sending anything",
    async (_label, values, errorId, key) => {
      await renderDialog();
      await fill(values);
      await submitForm();

      expect(text(errorId)).toBe(enUS.auth[key]);
      expect(confirmBox()).toBeNull();
      expect(posts()).toHaveLength(0);
    },
  );

  it("draws the minimum password length at 8 characters, counted like the gateway: 7 are refused, 8 pass, 4 emoji are refused, 8 emoji pass", async () => {
    // Pins the mirror of the gateway's `MIN_PASSWORD_LENGTH` (backend/app/gateway/auth/password.py; its side is
    // pinned by `test_password_blocklist_keeps_short_passwords_for_length_check`): change one, and a test breaks.
    await renderDialog();

    for (const tooShort of ["Ab3!xyz", "😀😀😀😀"]) {
      await fill({ password: tooShort });
      await submitForm();
      expect(text("create-user-password-error")).toBe(enUS.auth.passwordMin(8));
      expect(confirmBox()).toBeNull();
    }
    expect(posts()).toHaveLength(0);

    for (const longEnough of ["Ab3!xyz9", "😀".repeat(8)]) {
      await fill({ password: longEnough });
      await submitForm();
      expect(q("create-user-password-error")).toBeNull();
      expect(confirmBox()).not.toBeNull(); // on to the email confirmation
      await click(q("create-user-confirm-back")!); // back to the form
      await flush();
    }
    expect(posts()).toHaveLength(0); // nothing is sent before the confirmation is accepted
  });

  it("refuses an empty or too-short initial password", async () => {
    await renderDialog();

    await fill({ password: "" });
    await submitForm();
    expect(text("create-user-password-error")).toBe(enUS.auth.passwordRequired);

    await typeInto(q<HTMLInputElement>("create-user-password")!, "short7!");
    await submitForm();
    expect(text("create-user-password-error")).toBe(enUS.auth.passwordMin(8));

    expect(confirmBox()).toBeNull();
    expect(posts()).toHaveLength(0);
  });

  it.each([["a"], ["x".repeat(33)]])(
    "refuses a username whose length is out of range (%s)",
    async (username) => {
      await renderDialog();
      await fill({ username });
      await submitForm();

      expect(text("create-user-username-error")).toBe(
        enUS.account.errors.usernameInvalid,
      );
      expect(confirmBox()).toBeNull();
      expect(posts()).toHaveLength(0);
    },
  );

  it("clears a field's complaint as soon as that field is edited", async () => {
    await renderDialog();
    await fill({ email: "" });
    await submitForm();
    expect(text("create-user-email-error")).not.toBeNull();

    await typeInto(q<HTMLInputElement>("create-user-email")!, "a");
    expect(q("create-user-email-error")).toBeNull();
  });

  // ── 确认邮箱 ─────────────────────────────────────────────────────────

  it("shows the typed address in a confirmation step before anything is sent", async () => {
    await renderDialog();
    await fill({ email: "  User@EXAMPLE.COM  " });

    await submitForm();

    expect(confirmBox()).not.toBeNull();
    expect(text("create-user-confirm-email")).toBe("User@EXAMPLE.COM");
    expect(confirmBox()!.textContent).toContain(
      enUS.account.users.confirmWarning,
    );
    expect(confirmBox()!.textContent).toContain(
      enUS.account.users.confirmFinalNote,
    );
    expect(confirmBox()!.textContent).not.toContain(PASSWORD);
    expect(posts()).toHaveLength(0);
  });

  it("goes back to the form with every typed value intact when the confirmation is cancelled", async () => {
    await renderDialog();
    await fill({ username: "Newbie" });
    await submitForm();

    await click(q("create-user-confirm-back")!);
    await flush();

    expect(confirmBox()).toBeNull();
    expect(q<HTMLInputElement>("create-user-email")!.value).toBe(
      "User@EXAMPLE.COM",
    );
    expect(q<HTMLInputElement>("create-user-password")!.value).toBe(PASSWORD);
    expect(q<HTMLInputElement>("create-user-username")!.value).toBe("Newbie");
    expect(posts()).toHaveLength(0);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("also treats Escape on the confirmation as cancelling it, not as closing the form", async () => {
    await renderDialog();
    await fill();
    await submitForm();
    expect(confirmBox()).not.toBeNull();

    await act(async () => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
    await flush();

    expect(confirmBox()).toBeNull();
    expect(dialog()).not.toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    expect(posts()).toHaveLength(0);
  });

  // ── 创建 ─────────────────────────────────────────────────────────────

  it("sends the trimmed email and the password, with a blank username as null", async () => {
    router.on("POST", LIST, () => jsonResponse(201, created()));
    await renderDialog();

    await fillAndConfirm({ email: "  User@EXAMPLE.COM  ", username: "   " });

    expect(posts()).toHaveLength(1);
    expect(jsonBodyOf(posts()[0]!)).toEqual({
      email: "User@EXAMPLE.COM",
      initial_password: PASSWORD,
      username: null,
    });
  });

  it("sends a trimmed username when one is given", async () => {
    router.on("POST", LIST, () => jsonResponse(201, created()));
    await renderDialog();

    await fillAndConfirm({ username: "  Newbie  " });

    expect(jsonBodyOf(posts()[0]!)).toMatchObject({ username: "Newbie" });
  });

  it("hands only the password-free account to the parent on success", async () => {
    const response = created({ email: "User@example.com", username: "Newbie" });
    router.on("POST", LIST, () => jsonResponse(201, response));
    await renderDialog();

    await fillAndConfirm({ username: "Newbie" });

    expect(onCreated).toHaveBeenCalledTimes(1);
    expect(onCreated).toHaveBeenCalledWith(response);
    expect(JSON.stringify(onCreated.mock.calls)).not.toContain(PASSWORD);
    expect(onClose).not.toHaveBeenCalled(); // closing is the parent's call once it has the account
    expect(body().textContent).not.toContain(PASSWORD);
  });

  it("shows the busy state while the request is in flight and never sends twice", async () => {
    const pending = deferred();
    router.on("POST", LIST, () => pending.promise);
    await renderDialog();
    await fill();
    await submitForm();

    await click(q("create-user-confirm-submit")!);
    await flush();
    expect(q<HTMLButtonElement>("create-user-submit")!.disabled).toBe(true);
    expect(text("create-user-submit")).toBe(enUS.auth.creating);

    await click(q("create-user-submit")!);
    await flush();
    expect(posts()).toHaveLength(1);

    await act(async () => pending.resolve(jsonResponse(201, created())));
    await flush();
    expect(onCreated).toHaveBeenCalledTimes(1);
  });

  // ── 失败：保留弹窗和输入，不显示伪成功 ─────────────────────────────────

  it.each([
    [409, "email_already_exists", () => enUS.account.errors.emailAlreadyExists],
    [409, "username_taken", () => enUS.account.errors.usernameTaken],
    [
      422,
      "initial_password_invalid",
      () => enUS.account.errors.initialPasswordInvalid,
    ],
    [422, "username_invalid", () => enUS.account.errors.usernameInvalid],
    [422, "email_required", () => enUS.auth.emailRequired],
  ])(
    "explains a %i %s refusal, keeps the form and does not report a success",
    async (status, code, expected) => {
      router.on("POST", LIST, () =>
        structuredError(status, code, "server text"),
      );
      await renderDialog();

      await fillAndConfirm({ username: "Newbie" });

      expect(text("create-user-error")).toBe(expected());
      expect(q("create-user-error")!.getAttribute("role")).toBe("alert");
      expect(dialog()).not.toBeNull();
      expect(confirmBox()).toBeNull();
      expect(q<HTMLInputElement>("create-user-email")!.value).toBe(
        "User@EXAMPLE.COM",
      );
      expect(q<HTMLInputElement>("create-user-password")!.value).toBe(PASSWORD);
      expect(q<HTMLInputElement>("create-user-username")!.value).toBe("Newbie");
      expect(q<HTMLButtonElement>("create-user-submit")!.disabled).toBe(false);
      expect(onCreated).not.toHaveBeenCalled();
      expect(body().textContent).not.toContain("server text");
    },
  );

  it("reads a list-shaped 422 as an email the gateway could not accept", async () => {
    router.on("POST", LIST, () =>
      jsonResponse(422, {
        detail: [{ type: "value_error", loc: ["body", "email"], msg: "bad" }],
      }),
    );
    await renderDialog();
    await fillAndConfirm();
    expect(text("create-user-error")).toBe(enUS.auth.emailInvalid);
  });

  it("explains a missing admin permission and a network failure", async () => {
    router.on("POST", LIST, () =>
      jsonResponse(403, { detail: "Admin access required" }),
    );
    await renderDialog();
    await fillAndConfirm();
    expect(text("create-user-error")).toBe(enUS.account.errors.forbidden);

    router.fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await submitForm();
    await confirm();
    expect(text("create-user-error")).toBe(enUS.auth.networkError);
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("lets the admin correct the form and try again through the confirmation again", async () => {
    router.on("POST", LIST, () => structuredError(409, "email_already_exists"));
    await renderDialog();
    await fillAndConfirm();
    expect(text("create-user-error")).not.toBeNull();

    router.on("POST", LIST, () => jsonResponse(201, created()));
    await typeInto(q<HTMLInputElement>("create-user-email")!, "other@x.com");
    await submitForm();
    expect(text("create-user-confirm-email")).toBe("other@x.com");
    expect(text("create-user-error")).toBeNull();
    await confirm();

    expect(posts()).toHaveLength(2);
    expect(onCreated).toHaveBeenCalledTimes(1);
  });

  // ── 关闭与迟到响应 ───────────────────────────────────────────────────

  it("asks the parent to close from the dialog's own close button without sending anything", async () => {
    await renderDialog();
    await fill();
    await click(dialog()!.querySelector("[data-slot='dialog-close']")!);
    expect(onClose).toHaveBeenCalled();
    expect(posts()).toHaveLength(0);
  });

  it("asks the parent to close on Escape", async () => {
    await renderDialog();
    await act(async () => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
    expect(onClose).toHaveBeenCalled();
  });

  async function pressEscape() {
    await act(async () => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
  }

  async function pressOverlay() {
    const overlay = body().querySelector("[data-slot='dialog-overlay']")!;
    await act(async () => {
      overlay.dispatchEvent(
        new PointerEvent("pointerdown", {
          bubbles: true,
          cancelable: true,
          button: 0,
          pointerType: "mouse",
        }),
      );
    });
  }

  it("also treats a press on the overlay as closing (control for the in-flight test)", async () => {
    await renderDialog();
    await pressOverlay();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("cannot be dismissed while the request is in flight, and the answer still reaches the parent", async () => {
    const pending = deferred();
    router.on("POST", LIST, () => pending.promise);
    await renderDialog();
    await fill();
    await submitForm();
    await click(q("create-user-confirm-submit")!); // the request is now in flight
    await flush();

    expect(dialog()).not.toBeNull(); // the confirmation is gone, the form (busy) is back
    expect(q<HTMLButtonElement>("create-user-cancel")!.disabled).toBe(true);
    expect(dialog()!.querySelector("[data-slot='dialog-close']")).toBeNull();
    await click(q("create-user-cancel")!);
    await pressEscape();
    await pressOverlay();
    expect(onClose).not.toHaveBeenCalled(); // a late onCreated would otherwise tear down a re-opened dialog
    expect(dialog()).not.toBeNull();
    expect(posts()).toHaveLength(1);

    await act(async () => pending.resolve(jsonResponse(201, created())));
    await flush();
    expect(onCreated).toHaveBeenCalledTimes(1);
    expect(onCreated).toHaveBeenCalledWith(created());
  });

  it("can be left again once the request has failed", async () => {
    const pending = deferred();
    router.on("POST", LIST, () => pending.promise);
    await renderDialog();
    await fill();
    await submitForm();
    await click(q("create-user-confirm-submit")!);
    await flush();
    expect(q<HTMLButtonElement>("create-user-cancel")!.disabled).toBe(true);

    await act(async () =>
      pending.resolve(structuredError(409, "email_already_exists")),
    );
    await flush();

    expect(text("create-user-error")).toBe(
      enUS.account.errors.emailAlreadyExists,
    );
    expect(q<HTMLButtonElement>("create-user-cancel")!.disabled).toBe(false);
    expect(
      dialog()!.querySelector("[data-slot='dialog-close']"),
    ).not.toBeNull();
    await click(q("create-user-cancel")!);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("never re-mounts after it was closed, and a late success still reports only the account", async () => {
    const pending = deferred();
    router.on("POST", LIST, () => pending.promise);
    await renderDialog();
    await fill();
    await submitForm();
    await click(q("create-user-confirm-submit")!); // the request is now in flight

    await act(async () => root.render(null)); // the parent closed the dialog
    expect(dialog()).toBeNull();

    await act(async () => pending.resolve(jsonResponse(201, created())));
    await flush();

    expect(dialog()).toBeNull();
    expect(confirmBox()).toBeNull();
    expect(body().textContent).not.toContain(PASSWORD);
    // The account exists on the server, so the parent still learns about it — without the password.
    expect(onCreated).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(onCreated.mock.calls)).not.toContain(PASSWORD);
  });

  it("remembers nothing: no storage writes, and a fresh dialog starts empty", async () => {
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
    router.on("POST", LIST, () => jsonResponse(201, created()));
    await renderDialog();
    await fillAndConfirm({ username: "Newbie" });
    expect(storage.setItem).not.toHaveBeenCalled();

    await act(async () => root.render(null));
    await renderDialog();

    expect(q<HTMLInputElement>("create-user-email")!.value).toBe("");
    expect(q<HTMLInputElement>("create-user-password")!.value).toBe("");
    expect(q<HTMLInputElement>("create-user-username")!.value).toBe("");
    expect(storage.setItem).not.toHaveBeenCalled();
  });
});
