/**
 * 管理员「重置密码」弹窗（计划 Task 11 Step 2）：先确认目标与影响，成功后**只在这个弹窗里**显示一次 12 位临时密码。
 *
 * 临时密码的全部边界：只存在于弹窗的局部状态；弹窗只有 `onClose` 一个出口（没有任何把密码交给父级的回调）；
 * 关闭 / ESC / 遮罩即卸载并清零，重开永远从确认步骤开始；关闭后在途请求的迟到响应不得重新挂载或落到任何地方；
 * 失败不产生伪密码；不进 toast、不进存储。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  toast: Object.assign(vi.fn(), {
    success: vi.fn(),
    error: vi.fn(),
    message: vi.fn(),
  }),
}));

vi.mock("sonner", () => ({ toast: h.toast }));

import { ResetPasswordDialog } from "@/components/workspace/settings/reset-password-dialog";
import { type AdminUser } from "@/core/account/types";
import { I18nProvider } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";
import { zhCN } from "@/core/i18n/locales/zh-CN";

import {
  click,
  createFetchRouter,
  deferred,
  flush,
  jsonResponse,
  structuredError,
} from "./dom-harness";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const TARGET_ID = "00000000-0000-4000-8000-000000000005";
const RESET = `/api/v1/auth/admin/users/${TARGET_ID}/reset-password`;
const TEMP_1 = "Xk2Xk2Xk2Xk2";
const TEMP_2 = "Zy9Xw8Vu7Ts6";

function makeTarget(over: Partial<AdminUser> = {}): AdminUser {
  return {
    id: TARGET_ID,
    email: "target@example.com",
    system_role: "user",
    needs_setup: false,
    must_change_password: false,
    username: "Target_01",
    avatar_url: null,
    created_at: "2026-01-02T03:04:05+00:00",
    status: "normal",
    ...over,
  };
}

describe("ResetPasswordDialog", () => {
  let container: HTMLDivElement;
  let root: Root;
  let router: ReturnType<typeof createFetchRouter>;
  const onClose = vi.fn();
  const writeText = vi.fn((_text: string) => Promise.resolve());

  beforeEach(() => {
    router = createFetchRouter();
    router.install();
    onClose.mockClear();
    writeText.mockClear();
    writeText.mockImplementation(() => Promise.resolve());
    h.toast.mockClear();
    h.toast.success.mockClear();
    h.toast.error.mockClear();
    h.toast.message.mockClear();
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    document.body.innerHTML = "";
    Reflect.deleteProperty(navigator, "clipboard");
    vi.unstubAllGlobals();
  });

  const tree = (
    target: AdminUser = makeTarget(),
    locale: "en-US" | "zh-CN" = "en-US",
  ) => (
    <I18nProvider initialLocale={locale}>
      <ResetPasswordDialog target={target} onClose={onClose} />
    </I18nProvider>
  );

  async function renderDialog(
    target: AdminUser = makeTarget(),
    locale: "en-US" | "zh-CN" = "en-US",
  ) {
    document.cookie = `locale=${locale}; path=/`;
    await act(async () => {
      root.render(tree(target, locale));
    });
    await flush();
  }

  const dialog = () =>
    document.body.querySelector<HTMLElement>("[data-slot='dialog-content']");
  const q = <T extends HTMLElement>(testId: string) =>
    dialog()?.querySelector<T>(`[data-testid='${testId}']`) ?? null;
  const resets = () => router.callsTo("POST", RESET);

  async function confirmReset() {
    await click(q("reset-password-confirm")!);
    await flush();
  }

  // ── 确认步骤 ─────────────────────────────────────────────────────────

  it("names the account and the consequences before doing anything", async () => {
    await renderDialog();

    expect(dialog()!.textContent).toContain(
      enUS.account.users.resetConfirm("target@example.com"),
    );
    expect(q("reset-password-value")).toBeNull();
    expect(resets()).toHaveLength(0);
  });

  it("localizes the confirmation in Chinese", async () => {
    await renderDialog(makeTarget(), "zh-CN");
    expect(dialog()!.textContent).toContain(
      zhCN.account.users.resetConfirm("target@example.com"),
    );
    expect(q("reset-password-confirm")!.textContent).toBe(
      zhCN.account.users.resetConfirmAction,
    );
  });

  it("does nothing when the admin backs out", async () => {
    await renderDialog();
    await click(q("reset-password-cancel")!);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(resets()).toHaveLength(0);
  });

  // ── 成功：一次展示 ───────────────────────────────────────────────────

  it("resets with an empty POST and shows the temporary password once, with a hint that it is never shown again", async () => {
    router.on("POST", RESET, () =>
      jsonResponse(200, { temporary_password: TEMP_1 }),
    );
    await renderDialog();

    await confirmReset();

    expect(resets()).toHaveLength(1);
    expect(resets()[0]!.init.body).toBeUndefined();
    expect(q("reset-password-value")!.textContent).toBe(TEMP_1);
    expect(dialog()!.textContent).toContain(enUS.account.users.resetResultHint);
    expect(q("reset-password-confirm")).toBeNull(); // no second reset from the result screen
    expect(onClose).not.toHaveBeenCalled();
  });

  it("is busy while the reset runs and cannot be started twice", async () => {
    const pending = deferred();
    router.on("POST", RESET, () => pending.promise);
    await renderDialog();

    await click(q("reset-password-confirm")!);
    await flush();
    expect(q<HTMLButtonElement>("reset-password-confirm")!.disabled).toBe(true);
    await click(q("reset-password-confirm")!);
    await flush();
    expect(resets()).toHaveLength(1);

    await act(async () =>
      pending.resolve(jsonResponse(200, { temporary_password: TEMP_1 })),
    );
    await flush();
    expect(q("reset-password-value")!.textContent).toBe(TEMP_1);
  });

  it("copies exactly the temporary password and says so", async () => {
    router.on("POST", RESET, () =>
      jsonResponse(200, { temporary_password: TEMP_1 }),
    );
    await renderDialog();
    await confirmReset();

    await click(q("reset-password-copy")!);
    await flush();

    expect(writeText).toHaveBeenCalledTimes(1);
    expect(writeText).toHaveBeenCalledWith(TEMP_1);
    expect(q("reset-password-copy-status")!.textContent).toBe(
      enUS.clipboard.copiedToClipboard,
    );
  });

  it("says when the copy did not work instead of pretending", async () => {
    writeText.mockImplementation(() => Promise.reject(new Error("denied")));
    router.on("POST", RESET, () =>
      jsonResponse(200, { temporary_password: TEMP_1 }),
    );
    await renderDialog();
    await confirmReset();

    await click(q("reset-password-copy")!);
    await flush();

    expect(q("reset-password-copy-status")!.textContent).toBe(
      enUS.clipboard.failedToCopy,
    );
    expect(q("reset-password-value")!.textContent).toBe(TEMP_1); // still selectable by hand
  });

  // ── 关闭即清零 ───────────────────────────────────────────────────────

  it("asks the parent to close from the done button, and the password is gone once it unmounts", async () => {
    router.on("POST", RESET, () =>
      jsonResponse(200, { temporary_password: TEMP_1 }),
    );
    await renderDialog();
    await confirmReset();

    await click(q("reset-password-done")!);
    expect(onClose).toHaveBeenCalledTimes(1);

    await act(async () => root.render(null));
    expect(document.body.textContent).not.toContain(TEMP_1);
  });

  it("asks the parent to close from the dialog's close button and from Escape", async () => {
    router.on("POST", RESET, () =>
      jsonResponse(200, { temporary_password: TEMP_1 }),
    );
    await renderDialog();
    await confirmReset();

    await click(dialog()!.querySelector("[data-slot='dialog-close']")!);
    expect(onClose).toHaveBeenCalledTimes(1);

    await act(async () => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("never shows an old password again: a reopened dialog starts at the confirmation and a second reset shows a new value", async () => {
    let n = 0;
    router.on("POST", RESET, () =>
      jsonResponse(200, { temporary_password: ++n === 1 ? TEMP_1 : TEMP_2 }),
    );
    await renderDialog();
    await confirmReset();
    expect(q("reset-password-value")!.textContent).toBe(TEMP_1);

    await act(async () => root.render(null)); // closed
    await renderDialog(); // opened again

    expect(q("reset-password-value")).toBeNull();
    expect(document.body.textContent).not.toContain(TEMP_1);
    await confirmReset();
    expect(q("reset-password-value")!.textContent).toBe(TEMP_2);
    expect(resets()).toHaveLength(2);
  });

  it("drops a response that arrives after the dialog was closed: nothing re-mounts, nothing shows the password", async () => {
    const pending = deferred();
    router.on("POST", RESET, () => pending.promise);
    await renderDialog();
    await click(q("reset-password-confirm")!);
    await flush();
    const signal = resets()[0]!.init.signal!;

    await act(async () => root.render(null)); // closed while the request is in flight
    expect(signal.aborted).toBe(true);

    await act(async () =>
      pending.resolve(jsonResponse(200, { temporary_password: TEMP_1 })),
    );
    await flush();

    expect(dialog()).toBeNull();
    expect(document.body.textContent).not.toContain(TEMP_1);
    expect(onClose).not.toHaveBeenCalledWith(expect.anything()); // `onClose` takes no arguments at all
    expect(JSON.stringify(onClose.mock.calls)).not.toContain(TEMP_1);
  });

  // ── 请求在途时不可关闭 ───────────────────────────────────────────────
  // 请求一旦发出，网关可能已经重置了该账号；临时密码只在这次响应里出现一次。此时关闭 = 把唯一一份新密码丢掉，
  // 而管理员以为是「取消」。所以在途期间不给任何关闭路径：取消按钮禁用、右上角 × 不渲染、Esc 与点击遮罩无效。

  async function pressEscape() {
    await act(async () => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
  }

  async function pressOverlay() {
    const overlay = document.body.querySelector(
      "[data-slot='dialog-overlay']",
    )!;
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

  it("treats Escape and a press on the overlay as closing at the confirmation step (control for the in-flight test)", async () => {
    await renderDialog();

    await pressEscape();
    expect(onClose).toHaveBeenCalledTimes(1);
    await pressOverlay();
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("cannot be dismissed while the reset is in flight, and the answer still arrives", async () => {
    const pending = deferred();
    router.on("POST", RESET, () => pending.promise);
    await renderDialog();
    await click(q("reset-password-confirm")!);
    await flush();

    expect(q<HTMLButtonElement>("reset-password-cancel")!.disabled).toBe(true);
    expect(dialog()!.querySelector("[data-slot='dialog-close']")).toBeNull();
    await click(q("reset-password-cancel")!);
    await pressEscape();
    await pressOverlay();
    expect(onClose).not.toHaveBeenCalled();
    expect(resets()[0]!.init.signal!.aborted).toBe(false); // nothing cancelled the request

    await act(async () =>
      pending.resolve(jsonResponse(200, { temporary_password: TEMP_1 })),
    );
    await flush();
    expect(q("reset-password-value")!.textContent).toBe(TEMP_1);
    await click(q("reset-password-done")!);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("can be left again once the reset has failed — the failure is the answer", async () => {
    const pending = deferred();
    router.on("POST", RESET, () => pending.promise);
    await renderDialog();
    await click(q("reset-password-confirm")!);
    await flush();
    expect(q<HTMLButtonElement>("reset-password-cancel")!.disabled).toBe(true);

    await act(async () =>
      pending.resolve(jsonResponse(403, { detail: "Admin access required" })),
    );
    await flush();

    expect(q("reset-password-error")).not.toBeNull();
    expect(q<HTMLButtonElement>("reset-password-cancel")!.disabled).toBe(false);
    expect(
      dialog()!.querySelector("[data-slot='dialog-close']"),
    ).not.toBeNull();
    await click(q("reset-password-cancel")!);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  // ── 失败：没有伪密码 ─────────────────────────────────────────────────

  it.each([
    [
      403,
      "admin_target_forbidden",
      () => enUS.account.errors.adminTargetForbidden,
    ],
    [404, "user_not_found", () => enUS.account.errors.notFound],
  ])(
    "explains a %i %s refusal and shows no password",
    async (status, code, expected) => {
      router.on("POST", RESET, () =>
        structuredError(status, code, "server text"),
      );
      await renderDialog();

      await confirmReset();

      expect(q("reset-password-error")!.textContent).toBe(expected());
      expect(q("reset-password-error")!.getAttribute("role")).toBe("alert");
      expect(q("reset-password-value")).toBeNull();
      expect(q("reset-password-copy")).toBeNull();
      expect(document.body.textContent).not.toContain("server text");
    },
  );

  it("explains a plain 403, a network failure and an unusable response, each without a password", async () => {
    router.on("POST", RESET, () =>
      jsonResponse(403, { detail: "Admin access required" }),
    );
    await renderDialog();
    await confirmReset();
    expect(q("reset-password-error")!.textContent).toBe(
      enUS.account.errors.forbidden,
    );

    router.fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await confirmReset();
    expect(q("reset-password-error")!.textContent).toBe(enUS.auth.networkError);

    router.on("POST", RESET, () => jsonResponse(200, { nope: true }));
    await confirmReset();
    expect(q("reset-password-error")!.textContent).toBe(
      enUS.account.errors.generic,
    );
    expect(q("reset-password-value")).toBeNull();
  });

  it("lets the admin retry after a failure", async () => {
    router.on("POST", RESET, () => structuredError(500, "boom"));
    await renderDialog();
    await confirmReset();
    expect(q("reset-password-error")).not.toBeNull();

    router.on("POST", RESET, () =>
      jsonResponse(200, { temporary_password: TEMP_1 }),
    );
    await confirmReset();

    expect(q("reset-password-error")).toBeNull();
    expect(q("reset-password-value")!.textContent).toBe(TEMP_1);
  });

  // ── 不落地 ───────────────────────────────────────────────────────────

  it("never puts the password in a toast or browser storage", async () => {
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
    router.on("POST", RESET, () =>
      jsonResponse(200, { temporary_password: TEMP_1 }),
    );
    await renderDialog();
    await confirmReset();
    await click(q("reset-password-copy")!);
    await flush();

    expect(h.toast).not.toHaveBeenCalled();
    expect(h.toast.success).not.toHaveBeenCalled();
    expect(h.toast.error).not.toHaveBeenCalled();
    expect(h.toast.message).not.toHaveBeenCalled();
    expect(storage.setItem).not.toHaveBeenCalled();
  });
});
