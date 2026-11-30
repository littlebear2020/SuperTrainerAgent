/**
 * userSchema / 结构化错误码（计划 Task 6）。
 *
 * 新字段一律 `.nullish()`，不加 `.default()`：zod 3.x 下 `.default()` 会让 `z.infer`
 * 把字段变成必填，8 个以 `initialUser={{id,email,system_role,needs_setup}}` 内联构造
 * `User` 的 DOM 测试夹具与 server.ts 的 e2e 合成用户会在 tsc 处红（TS2739）。
 * 下面的 `legacyFixture` 就是这条编译期守卫——tsc 覆盖 tests/。
 */

import { describe, expect, it } from "vitest";

import {
  loginResponseSchema,
  parseAuthError,
  type User,
  userSchema,
} from "@/core/auth/types";

// 编译期守卫：旧夹具形态必须仍是合法的 User。
const legacyFixture: User = {
  id: "u-1",
  email: "alice@example.com",
  system_role: "user",
  needs_setup: false,
};

describe("userSchema", () => {
  it("parses the old /me shape without the new fields", () => {
    const parsed = userSchema.parse({
      id: "u-1",
      email: "alice@example.com",
      system_role: "user",
    });
    expect(parsed.needs_setup).toBe(false);
    expect(parsed.must_change_password).toBeUndefined();
    expect(parsed.username).toBeUndefined();
    expect(parsed.avatar_url).toBeUndefined();
    expect(legacyFixture.id).toBe("u-1");
  });

  it("parses the full new shape, including nulls", () => {
    const parsed = userSchema.parse({
      id: "u-1",
      email: "alice@example.com",
      system_role: "admin",
      needs_setup: false,
      must_change_password: true,
      username: null,
      avatar_url: null,
    });
    expect(parsed.must_change_password).toBe(true);
    expect(parsed.username).toBeNull();
    expect(parsed.avatar_url).toBeNull();

    const named = userSchema.parse({
      id: "u-1",
      email: "alice@example.com",
      system_role: "user",
      username: "Alice_01",
      avatar_url: "/api/v1/auth/users/x/avatar?v=y",
    });
    expect(named.username).toBe("Alice_01");
  });

  it("still rejects payloads that are not a user", () => {
    expect(userSchema.safeParse({}).success).toBe(false);
    expect(
      userSchema.safeParse({
        id: "u-1",
        email: "not-an-email",
        system_role: "user",
      }).success,
    ).toBe(false);
    expect(
      userSchema.safeParse({ id: "u-1", email: "a@b.co", system_role: "root" })
        .success,
    ).toBe(false);
    expect(
      userSchema.safeParse({
        id: "u-1",
        email: "a@b.co",
        system_role: "user",
        username: 123,
      }).success,
    ).toBe(false);
  });
});

describe("parseAuthError knows the profile error codes", () => {
  it.each([
    "username_invalid",
    "username_taken",
    "avatar_too_large",
    "avatar_unsupported_type",
    "avatar_invalid",
    "avatar_not_found",
  ])("keeps %s from the FastAPI detail envelope", (code) => {
    expect(
      parseAuthError({ detail: { code, message: "server text" } }),
    ).toEqual({ code, message: "server text" });
  });

  it("still maps an unknown code to the generic failure", () => {
    expect(
      parseAuthError({ detail: { code: "made_up", message: "x" } }).code,
    ).toBe("invalid_credentials");
  });
});

describe("parseAuthError knows the account-creation and forced-password codes", () => {
  it.each([
    "email_required",
    "initial_password_invalid",
    "admin_target_forbidden",
    "password_change_required",
    "password_setup_not_required",
    "password_reuse",
    "password_state_conflict",
  ])("keeps %s from the FastAPI detail envelope", (code) => {
    expect(
      parseAuthError({ detail: { code, message: "server text" } }),
    ).toEqual({ code, message: "server text" });
  });
});

describe("loginResponseSchema", () => {
  it("reads both forced-change flags from the login response", () => {
    expect(
      loginResponseSchema.parse({
        expires_in: 604800,
        needs_setup: false,
        must_change_password: true,
      }),
    ).toMatchObject({ must_change_password: true, needs_setup: false });
  });

  it("accepts the pre-upgrade shape that has no must_change_password", () => {
    const parsed = loginResponseSchema.parse({
      expires_in: 604800,
      needs_setup: true,
    });
    expect(parsed.needs_setup).toBe(true);
    expect(parsed.must_change_password).toBeUndefined();
  });

  it("also accepts the register response, which is a user and has no expires_in", () => {
    expect(
      loginResponseSchema.safeParse({
        id: "u-1",
        email: "a@b.co",
        system_role: "user",
        needs_setup: false,
        must_change_password: false,
      }).success,
    ).toBe(true);
  });

  it("rejects something that is not an object", () => {
    expect(loginResponseSchema.safeParse(null).success).toBe(false);
    expect(loginResponseSchema.safeParse("ok").success).toBe(false);
  });
});
