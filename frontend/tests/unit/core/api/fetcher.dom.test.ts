/**
 * The shared fetcher's contract that the forced password-change form leans on (PR #78 OCR low):
 * `core/account/api.ts` used to carry its own copy of the credentials + CSRF handling to be able to
 * keep a 401; it now asks the fetcher for that instead (`redirectOn401: false`). These tests pin both
 * halves — the default is unchanged, the option hands the 401 back — and that the CSRF header and
 * credentials still come from the one implementation either way.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fetch } from "@/core/api/fetcher";

const URL_UNDER_TEST = "/api/v1/auth/complete-password-setup";

function unauthorized(): Response {
  return new Response("{}", { status: 401 });
}

describe("fetcher 401 handling", () => {
  const raw = vi.fn<typeof globalThis.fetch>();
  let location: { href: string; pathname: string };

  beforeEach(() => {
    raw.mockReset();
    raw.mockImplementation(() => Promise.resolve(unauthorized()));
    vi.stubGlobal("fetch", raw);
    location = { href: "http://localhost/setup", pathname: "/setup" };
    vi.stubGlobal("window", { location });
    document.cookie = "csrf_token=csrf-abc; path=/";
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    document.cookie =
      "csrf_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  });

  it("sends the page to /login and throws on a 401 by default", async () => {
    await expect(fetch(URL_UNDER_TEST, { method: "POST" })).rejects.toThrow(
      "Unauthorized",
    );

    expect(location.href).toContain("/login");
  });

  it("hands a 401 back untouched when asked to (redirectOn401: false)", async () => {
    const response = await fetch(
      URL_UNDER_TEST,
      { method: "POST" },
      { redirectOn401: false },
    );

    expect(response.status).toBe(401);
    expect(location.href).toBe("http://localhost/setup"); // no navigation
  });

  it("keeps redirecting when the option is present but not false", async () => {
    await expect(
      fetch(URL_UNDER_TEST, { method: "POST" }, { redirectOn401: true }),
    ).rejects.toThrow("Unauthorized");
    await expect(fetch(URL_UNDER_TEST, { method: "POST" }, {})).rejects.toThrow(
      "Unauthorized",
    );
  });

  it.each([
    ["by default", undefined],
    ["with redirectOn401: false", { redirectOn401: false }],
  ])(
    "sends credentials and the CSRF header on a write %s",
    async (_label, options) => {
      raw.mockImplementation(() =>
        Promise.resolve(new Response("{}", { status: 200 })),
      );

      await fetch(URL_UNDER_TEST, { method: "POST", body: "{}" }, options);

      const init = raw.mock.calls[0]![1]!;
      expect(init.credentials).toBe("include");
      expect(new Headers(init.headers).get("X-CSRF-Token")).toBe("csrf-abc");
    },
  );

  it("does not put the CSRF header on a read", async () => {
    raw.mockImplementation(() =>
      Promise.resolve(new Response("{}", { status: 200 })),
    );

    await fetch("/api/v1/auth/me");

    const init = raw.mock.calls[0]![1]!;
    expect(new Headers(init.headers).has("X-CSRF-Token")).toBe(false);
  });
});
