/**
 * `describeAccountError`：网关结构化错误码 / HTTP 状态 → 本地化文案的唯一映射（计划 Task 7、11）。
 *
 * 表驱动：每个码在中英两套文案下都有明确、互不相同的归属，未知情形才落到通用文案。
 */

import { describe, expect, it } from "vitest";

import { AccountApiError } from "@/core/account/api";
import { describeAccountError } from "@/core/account/messages";
import { enUS } from "@/core/i18n/locales/en-US";
import { zhCN } from "@/core/i18n/locales/zh-CN";

const LOCALES = [
  ["en-US", enUS],
  ["zh-CN", zhCN],
] as const;

describe.each(LOCALES)("describeAccountError (%s)", (_name, t) => {
  const fail = (code: string, status = 400) =>
    new AccountApiError(code, status, "server text, never shown");

  it.each([
    ["username_invalid", () => t.account.errors.usernameInvalid],
    ["username_taken", () => t.account.errors.usernameTaken],
    ["avatar_too_large", () => t.account.errors.avatarTooLarge],
    ["avatar_unsupported_type", () => t.account.errors.avatarUnsupportedType],
    ["avatar_invalid", () => t.account.errors.avatarInvalid],
    ["user_not_found", () => t.account.errors.notFound],
    ["network_error", () => t.auth.networkError],
    ["email_required", () => t.auth.emailRequired],
    ["initial_password_invalid", () => t.account.errors.initialPasswordInvalid],
    ["email_already_exists", () => t.account.errors.emailAlreadyExists],
    ["admin_target_forbidden", () => t.account.errors.adminTargetForbidden],
    ["password_reuse", () => t.auth.passwordReuse],
  ])("maps %s to its own message", (code, expected) => {
    expect(describeAccountError(fail(code), t)).toBe(expected());
  });

  it("falls back on the HTTP status when the gateway sent no structured code", () => {
    expect(describeAccountError(fail("request_failed", 413), t)).toBe(
      t.account.errors.avatarTooLarge,
    );
    expect(describeAccountError(fail("request_failed", 403), t)).toBe(
      t.account.errors.forbidden,
    );
    expect(describeAccountError(fail("request_failed", 404), t)).toBe(
      t.account.errors.notFound,
    );
  });

  it("uses the generic message for anything it does not recognise", () => {
    expect(describeAccountError(fail("something_new", 500), t)).toBe(
      t.account.errors.generic,
    );
    expect(describeAccountError(new Error("boom"), t)).toBe(
      t.account.errors.generic,
    );
    expect(describeAccountError("not even an error", t)).toBe(
      t.account.errors.generic,
    );
  });

  it("never shows the server's own wording", () => {
    for (const code of [
      "email_already_exists",
      "initial_password_invalid",
      "admin_target_forbidden",
    ]) {
      expect(describeAccountError(fail(code), t)).not.toContain("server text");
    }
  });
});

describe("the new messages are real, distinct sentences in both locales", () => {
  it("has non-empty text that differs between the two languages", () => {
    for (const pick of [
      (t: typeof enUS) => t.account.errors.initialPasswordInvalid,
      (t: typeof enUS) => t.account.errors.emailAlreadyExists,
      (t: typeof enUS) => t.account.errors.adminTargetForbidden,
      (t: typeof enUS) => t.auth.passwordReuse,
    ]) {
      expect(pick(enUS).length).toBeGreaterThan(8);
      expect(pick(zhCN).length).toBeGreaterThan(4);
      expect(pick(enUS)).not.toBe(pick(zhCN));
    }
  });
});
