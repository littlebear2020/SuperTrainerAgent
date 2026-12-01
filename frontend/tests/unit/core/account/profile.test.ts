/**
 * 共享身份层的纯逻辑（计划 Task 6）：展示名、头像首字、受保护头像 URL 校验、强制改密判定。
 *
 * 头像 URL 由后端生成并带版本号；前端只信完整格式
 * `/api/v1/auth/users/<uuid>/avatar?v=<32hex>`，不是 startsWith——
 * 外部地址、javascript:/data: 伪协议、路径穿越、多余 query 一律拒绝（回落首字）。
 */

import { describe, expect, it } from "vitest";

import {
  codePointLength,
  getAvatarInitial,
  getDisplayName,
  getSafeAvatarUrl,
  requiresPasswordSetup,
  usernameLength,
} from "@/core/account/profile";

const UID = "123e4567-e89b-42d3-a456-426614174000";
const VERSION = "0123456789abcdef0123456789abcdef";
const GOOD_URL = `/api/v1/auth/users/${UID}/avatar?v=${VERSION}`;

describe("codePointLength", () => {
  // The gateway counts Unicode code points (Python `len`, Pydantic `min_length` / `max_length`), so the
  // client has to count the same way or it blocks / lets through what the gateway decides differently.
  it.each([
    ["", 0],
    ["abcdefgh", 8],
    ["张三", 2],
    ["a😀", 2], // one astral character is one, not two UTF-16 units
    ["😀😀😀😀", 4], // 8 UTF-16 units, 4 characters
    ["😀".repeat(8), 8], // 16 UTF-16 units, 8 characters
  ])("counts %j as %i", (value, expected) => {
    expect(codePointLength(value)).toBe(expected);
  });

  it("is the count the username rules use as well", () => {
    for (const value of ["", "ab", "a😀", "😀😀😀😀"]) {
      expect(usernameLength(value)).toBe(codePointLength(value));
    }
  });
});

describe("getDisplayName", () => {
  it("prefers the username over the email prefix", () => {
    expect(
      getDisplayName({ email: "alice@example.com", username: "Alice_01" }),
    ).toBe("Alice_01");
  });

  it("falls back to the email prefix when there is no username", () => {
    expect(getDisplayName({ email: "alice@example.com" })).toBe("alice");
    expect(getDisplayName({ email: "alice@example.com", username: null })).toBe(
      "alice",
    );
    expect(getDisplayName({ email: "alice@example.com", username: "" })).toBe(
      "alice",
    );
    expect(
      getDisplayName({ email: "alice@example.com", username: "   " }),
    ).toBe("alice");
  });

  it("falls back to guest for a missing user or an empty email", () => {
    expect(getDisplayName(null)).toBe("guest");
    expect(getDisplayName(undefined)).toBe("guest");
    expect(getDisplayName({ email: "" })).toBe("guest");
    expect(getDisplayName({ email: "   " })).toBe("guest");
  });

  it("keeps the pre-existing email-prefix rule (first non-empty part of the split)", () => {
    expect(getDisplayName({ email: "  bob@example.com " })).toBe("bob");
    expect(getDisplayName({ email: "@example.com" })).toBe("example.com");
  });
});

describe("getAvatarInitial", () => {
  it("uses the first character, uppercased for ASCII", () => {
    expect(getAvatarInitial({ email: "alice@example.com" })).toBe("A");
    expect(getAvatarInitial({ email: "a@b.co", username: "zoe" })).toBe("Z");
  });

  it("uses the first Han character as is", () => {
    expect(getAvatarInitial({ email: "a@b.co", username: "张三abc" })).toBe(
      "张",
    );
  });

  it("takes the first code point, not the first UTF-16 unit", () => {
    expect(getAvatarInitial({ email: "\u{20000}x@example.com" })).toBe(
      "\u{20000}",
    );
  });

  it("shows ? only for the guest fallback", () => {
    expect(getAvatarInitial(null)).toBe("?");
    expect(getAvatarInitial({ email: "" })).toBe("?");
    // a real user who happens to be named "guest" is not the guest fallback
    expect(getAvatarInitial({ email: "a@b.co", username: "guest" })).toBe("G");
  });
});

describe("getSafeAvatarUrl", () => {
  it("accepts exactly the protected, versioned avatar URL", () => {
    expect(getSafeAvatarUrl({ avatar_url: GOOD_URL })).toBe(GOOD_URL);
    expect(
      getSafeAvatarUrl({
        avatar_url: `/api/v1/auth/users/${UID.toUpperCase()}/avatar?v=${VERSION}`,
      }),
    ).not.toBeNull();
  });

  it("returns null when there is no avatar", () => {
    expect(getSafeAvatarUrl(null)).toBeNull();
    expect(getSafeAvatarUrl(undefined)).toBeNull();
    expect(getSafeAvatarUrl({})).toBeNull();
    expect(getSafeAvatarUrl({ avatar_url: null })).toBeNull();
    expect(getSafeAvatarUrl({ avatar_url: "" })).toBeNull();
  });

  it.each([
    ["external URL", "https://evil.example/avatar.png"],
    ["protocol-relative URL", `//evil.example${GOOD_URL}`],
    ["javascript: URL", "javascript:alert(1)"],
    ["data: URL", "data:image/png;base64,AAAA"],
    ["path traversal", `/api/v1/auth/users/../../x/avatar?v=${VERSION}`],
    [
      "traversal after the id",
      `/api/v1/auth/users/${UID}/../avatar?v=${VERSION}`,
    ],
    ["extra query parameter", `${GOOD_URL}&x=1`],
    [
      "extra query before v",
      `/api/v1/auth/users/${UID}/avatar?x=1&v=${VERSION}`,
    ],
    ["missing version", `/api/v1/auth/users/${UID}/avatar`],
    ["empty version", `/api/v1/auth/users/${UID}/avatar?v=`],
    ["short version", `/api/v1/auth/users/${UID}/avatar?v=${VERSION.slice(1)}`],
    ["long version", `/api/v1/auth/users/${UID}/avatar?v=${VERSION}0`],
    [
      "uppercase version",
      `/api/v1/auth/users/${UID}/avatar?v=${VERSION.toUpperCase()}`,
    ],
    ["non-hex version", `/api/v1/auth/users/${UID}/avatar?v=${"g".repeat(32)}`],
    ["fragment", `${GOOD_URL}#x`],
    ["trailing newline", `${GOOD_URL}\n`],
    ["leading space", ` ${GOOD_URL}`],
    ["other path", `/api/v1/auth/users/${UID}/avatar2?v=${VERSION}`],
    ["non-uuid id", `/api/v1/auth/users/abc/avatar?v=${VERSION}`],
    ["extra path segment", `/api/v1/auth/users/${UID}/x/avatar?v=${VERSION}`],
    ["backslash", `/api/v1/auth/users\\${UID}/avatar?v=${VERSION}`],
    ["absolute prefix only", "/api/v1/auth/users/"],
  ])("rejects %s", (_name, url) => {
    expect(getSafeAvatarUrl({ avatar_url: url })).toBeNull();
  });
});

describe("requiresPasswordSetup", () => {
  it("is true when either forced-change marker is set", () => {
    expect(requiresPasswordSetup({ needs_setup: true })).toBe(true);
    expect(requiresPasswordSetup({ must_change_password: true })).toBe(true);
    expect(
      requiresPasswordSetup({ needs_setup: true, must_change_password: true }),
    ).toBe(true);
  });

  it("is false for normal users, including old-shape payloads without the new field", () => {
    expect(requiresPasswordSetup({ needs_setup: false })).toBe(false);
    expect(
      requiresPasswordSetup({
        needs_setup: false,
        must_change_password: false,
      }),
    ).toBe(false);
    expect(requiresPasswordSetup({})).toBe(false);
    expect(requiresPasswordSetup({ must_change_password: null })).toBe(false);
    expect(requiresPasswordSetup(null)).toBe(false);
    expect(requiresPasswordSetup(undefined)).toBe(false);
  });
});
