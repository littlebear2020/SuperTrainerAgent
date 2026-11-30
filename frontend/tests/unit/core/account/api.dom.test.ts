/**
 * 账户 API（计划 Task 6）：经 core/api/fetcher 的封装发请求——自动带 CSRF 与凭据；
 * multipart 不手工设置 Content-Type（浏览器要自己补 boundary）；错误统一成 AccountApiError，
 * 且 nginx 超限返回的 HTML 413 不会变成 JSON 解析异常。
 *
 * 这里不 mock fetcher 本身，而是 stub 全局 fetch + 真实 document.cookie，
 * 这样 CSRF 头注入是真的被验证到。
 */

import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  type Mock,
  vi,
} from "vitest";

import {
  AccountApiError,
  completePasswordSetup,
  createUserByAdmin,
  deleteMyAvatar,
  deleteUserAvatar,
  listUsers,
  resetUserPassword,
  updateMyUsername,
  updateUserUsername,
  uploadMyAvatar,
  uploadUserAvatar,
} from "@/core/account/api";

const USER_ID = "123e4567-e89b-42d3-a456-426614174000";
const USER_JSON = {
  id: USER_ID,
  email: "alice@example.com",
  system_role: "user",
  needs_setup: false,
  must_change_password: false,
  username: "Alice_01",
  avatar_url: null,
};
const ADMIN_USER_JSON = {
  ...USER_JSON,
  created_at: "2026-01-01T00:00:00+00:00",
  status: "normal",
};

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

type FetchMock = Mock<(input: string, init?: RequestInit) => Promise<Response>>;
let fetchMock: FetchMock;

function lastCall(): { url: string; init: RequestInit } {
  const [url, init] = fetchMock.mock.calls.at(-1)!;
  return { url, init: init ?? {} };
}

function headersOf(init: RequestInit): Headers {
  return new Headers(init.headers);
}

/** The request body as the JSON the client serialized (fails loudly if it was not a string). */
function jsonOf(init: RequestInit): unknown {
  expect(typeof init.body).toBe("string");
  return JSON.parse(init.body as string);
}

describe("account api", () => {
  beforeEach(() => {
    document.cookie = "csrf_token=csrf-abc; path=/";
    fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      () => Promise.resolve(jsonResponse(200, USER_JSON)),
    );
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    document.cookie =
      "csrf_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    vi.unstubAllGlobals();
  });

  describe("self-service", () => {
    it("PATCHes the username as JSON with credentials and the CSRF header", async () => {
      const user = await updateMyUsername("Alice_01");

      const { url, init } = lastCall();
      expect(url).toBe("/api/v1/auth/me");
      expect(init.method).toBe("PATCH");
      expect(init.credentials).toBe("include");
      expect(headersOf(init).get("X-CSRF-Token")).toBe("csrf-abc");
      expect(headersOf(init).get("Content-Type")).toBe("application/json");
      expect(jsonOf(init)).toEqual({ username: "Alice_01" });
      expect(user.username).toBe("Alice_01");
    });

    it("uploads the avatar as multipart without setting Content-Type by hand", async () => {
      const file = new File([new Uint8Array([1, 2, 3])], "me.png", {
        type: "image/png",
      });

      await uploadMyAvatar(file);

      const { url, init } = lastCall();
      expect(url).toBe("/api/v1/auth/me/avatar");
      expect(init.method).toBe("POST");
      expect(init.body).toBeInstanceOf(FormData);
      expect((init.body as FormData).get("file")).toBeInstanceOf(File);
      expect(headersOf(init).has("Content-Type")).toBe(false);
      expect(headersOf(init).get("X-CSRF-Token")).toBe("csrf-abc");
      expect(init.credentials).toBe("include");
    });

    it("DELETEs the avatar with the CSRF header", async () => {
      await deleteMyAvatar();
      const { url, init } = lastCall();
      expect(url).toBe("/api/v1/auth/me/avatar");
      expect(init.method).toBe("DELETE");
      expect(headersOf(init).get("X-CSRF-Token")).toBe("csrf-abc");
    });

    it("validates the response instead of trusting it", async () => {
      fetchMock.mockResolvedValueOnce(jsonResponse(200, { nope: true }));
      await expect(updateMyUsername("Alice_01")).rejects.toMatchObject({
        name: "AccountApiError",
        code: "invalid_response",
      });
    });
  });

  describe("admin", () => {
    it("lists users with a trimmed search, paging and no-store", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(200, {
          items: [ADMIN_USER_JSON],
          total: 1,
          page: 2,
          page_size: 20,
          total_pages: 2,
        }),
      );

      const result = await listUsers({ q: "  ali ce ", page: 2, pageSize: 20 });

      const { url, init } = lastCall();
      const parsed = new URL(url, "http://localhost");
      expect(parsed.pathname).toBe("/api/v1/auth/admin/users");
      expect(parsed.searchParams.get("q")).toBe("ali ce");
      expect(parsed.searchParams.get("page")).toBe("2");
      expect(parsed.searchParams.get("page_size")).toBe("20");
      expect(init.method ?? "GET").toBe("GET");
      expect(init.cache).toBe("no-store");
      expect(result.items[0]?.created_at).toBe("2026-01-01T00:00:00+00:00");
      expect(result.total_pages).toBe(2);
    });

    it("omits q when the search is blank", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(200, {
          items: [],
          total: 0,
          page: 1,
          page_size: 20,
          total_pages: 1,
        }),
      );
      await listUsers({ q: "   ", page: 1, pageSize: 20 });
      expect(
        new URL(lastCall().url, "http://localhost").searchParams.has("q"),
      ).toBe(false);
    });

    it("lets the caller cancel a list request", async () => {
      const controller = new AbortController();
      fetchMock.mockResolvedValueOnce(
        jsonResponse(200, {
          items: [],
          total: 0,
          page: 1,
          page_size: 20,
          total_pages: 1,
        }),
      );
      await listUsers({ q: "", page: 1, pageSize: 20 }, controller.signal);
      expect(lastCall().init.signal).toBe(controller.signal);
    });

    it("tolerates a list entry whose email would not pass strict validation", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(200, {
          items: [{ ...ADMIN_USER_JSON, email: "legacy@localhost" }],
          total: 1,
          page: 1,
          page_size: 20,
          total_pages: 1,
        }),
      );
      const result = await listUsers({ q: "", page: 1, pageSize: 20 });
      expect(result.items[0]?.email).toBe("legacy@localhost");
    });

    it("corrects a username, uploads and removes an avatar on behalf of a user", async () => {
      fetchMock.mockImplementation(() =>
        Promise.resolve(jsonResponse(200, ADMIN_USER_JSON)),
      );

      await updateUserUsername(USER_ID, "Alice_01");
      let call = lastCall();
      expect(call.url).toBe(`/api/v1/auth/admin/users/${USER_ID}`);
      expect(call.init.method).toBe("PATCH");
      expect(jsonOf(call.init)).toEqual({ username: "Alice_01" });

      await uploadUserAvatar(
        USER_ID,
        new File([new Uint8Array([1])], "a.png", { type: "image/png" }),
      );
      call = lastCall();
      expect(call.url).toBe(`/api/v1/auth/admin/users/${USER_ID}/avatar`);
      expect(call.init.method).toBe("POST");
      expect(call.init.body).toBeInstanceOf(FormData);
      expect(headersOf(call.init).has("Content-Type")).toBe(false);

      await deleteUserAvatar(USER_ID);
      call = lastCall();
      expect(call.url).toBe(`/api/v1/auth/admin/users/${USER_ID}/avatar`);
      expect(call.init.method).toBe("DELETE");
      expect(headersOf(call.init).get("X-CSRF-Token")).toBe("csrf-abc");
    });

    it("encodes the user id into the path", async () => {
      fetchMock.mockImplementation(() =>
        Promise.resolve(jsonResponse(200, ADMIN_USER_JSON)),
      );
      await updateUserUsername("../x?y", "Alice_01");
      expect(lastCall().url).toBe("/api/v1/auth/admin/users/..%2Fx%3Fy");
    });
  });

  describe("admin: create an account and reset a password", () => {
    const INITIAL = "Init#Pass-2026-x";

    it("POSTs the account as JSON with the CSRF header and returns the password-free user", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(201, {
          ...ADMIN_USER_JSON,
          email: "User@example.com",
          must_change_password: true,
        }),
      );

      const created = await createUserByAdmin({
        email: "User@EXAMPLE.COM",
        initialPassword: INITIAL,
        username: null,
      });

      const { url, init } = lastCall();
      expect(url).toBe("/api/v1/auth/admin/users");
      expect(init.method).toBe("POST");
      expect(init.credentials).toBe("include");
      expect(headersOf(init).get("X-CSRF-Token")).toBe("csrf-abc");
      expect(headersOf(init).get("Content-Type")).toBe("application/json");
      expect(jsonOf(init)).toEqual({
        email: "User@EXAMPLE.COM",
        initial_password: INITIAL,
        username: null,
      });
      expect(created.email).toBe("User@example.com");
      expect(created.must_change_password).toBe(true);
      expect(JSON.stringify(created)).not.toContain(INITIAL);
    });

    it("sends the username when one is given", async () => {
      fetchMock.mockResolvedValueOnce(jsonResponse(201, ADMIN_USER_JSON));
      await createUserByAdmin({
        email: "a@example.com",
        initialPassword: INITIAL,
        username: "Newbie",
      });
      expect(jsonOf(lastCall().init)).toMatchObject({ username: "Newbie" });
    });

    it.each([
      [409, "email_already_exists"],
      [409, "username_taken"],
      [422, "email_required"],
      [422, "initial_password_invalid"],
      [422, "username_invalid"],
    ])(
      "keeps the gateway's %i %s refusal as a structured error",
      async (status, code) => {
        fetchMock.mockResolvedValueOnce(
          jsonResponse(status, { detail: { code, message: "server text" } }),
        );
        await expect(
          createUserByAdmin({
            email: "a@example.com",
            initialPassword: INITIAL,
            username: null,
          }),
        ).rejects.toMatchObject({
          name: "AccountApiError",
          code,
          status,
          message: "server text",
        });
      },
    );

    it("keeps Pydantic's list-shaped 422 as request_failed, without echoing the body", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(422, {
          detail: [
            { type: "value_error", loc: ["body", "email"], msg: "bad email" },
          ],
        }),
      );
      const error = await createUserByAdmin({
        email: "nope",
        initialPassword: INITIAL,
        username: null,
      }).catch((e: unknown) => e);
      expect(error).toMatchObject({ code: "request_failed", status: 422 });
      expect(JSON.stringify(error)).not.toContain(INITIAL);
    });

    it("POSTs the reset with no body and returns only the temporary password", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(200, { temporary_password: "Xk2Xk2Xk2Xk2" }),
      );
      const controller = new AbortController();

      const password = await resetUserPassword(USER_ID, controller.signal);

      expect(password).toBe("Xk2Xk2Xk2Xk2");
      const { url, init } = lastCall();
      expect(url).toBe(`/api/v1/auth/admin/users/${USER_ID}/reset-password`);
      expect(init.method).toBe("POST");
      expect(init.cache).toBe("no-store");
      expect(init.signal).toBe(controller.signal);
      expect(init.body).toBeUndefined();
      expect(headersOf(init).get("X-CSRF-Token")).toBe("csrf-abc");
      expect(init.credentials).toBe("include");
    });

    it("encodes the user id into the reset path", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(200, { temporary_password: "Xk2Xk2Xk2Xk2" }),
      );
      await resetUserPassword("../x?y");
      expect(lastCall().url).toBe(
        "/api/v1/auth/admin/users/..%2Fx%3Fy/reset-password",
      );
    });

    it.each([{}, { temporary_password: "" }, { temporary_password: 12 }])(
      "rejects a reset response without a usable password: %j",
      async (body) => {
        fetchMock.mockResolvedValueOnce(jsonResponse(200, body));
        await expect(resetUserPassword(USER_ID)).rejects.toMatchObject({
          code: "invalid_response",
        });
      },
    );

    it("keeps admin_target_forbidden from the gateway's 403", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(403, {
          detail: { code: "admin_target_forbidden", message: "no" },
        }),
      );
      await expect(resetUserPassword(USER_ID)).rejects.toMatchObject({
        code: "admin_target_forbidden",
        status: 403,
      });
    });
  });

  describe("complete-password-setup", () => {
    const NEW_PASSWORD = "Brand#New-Pass-77";

    it("POSTs only new_password with credentials and the CSRF header", async () => {
      fetchMock.mockResolvedValueOnce(jsonResponse(200, USER_JSON));

      const user = await completePasswordSetup(NEW_PASSWORD);

      const { url, init } = lastCall();
      expect(url).toBe("/api/v1/auth/complete-password-setup");
      expect(init.method).toBe("POST");
      expect(init.credentials).toBe("include");
      expect(headersOf(init).get("X-CSRF-Token")).toBe("csrf-abc");
      expect(headersOf(init).get("Content-Type")).toBe("application/json");
      expect(jsonOf(init)).toEqual({ new_password: NEW_PASSWORD });
      expect(user.email).toBe("alice@example.com");
    });

    it.each([
      [422, "password_reuse"],
      [409, "password_state_conflict"],
      [409, "password_setup_not_required"],
    ])(
      "keeps the gateway's %i %s answer as a structured error",
      async (status, code) => {
        fetchMock.mockResolvedValueOnce(
          jsonResponse(status, { detail: { code, message: "server text" } }),
        );
        await expect(completePasswordSetup(NEW_PASSWORD)).rejects.toMatchObject(
          {
            code,
            status,
          },
        );
      },
    );

    it("hands a 401 back as an error instead of redirecting the page to /login", async () => {
      // The other calls go through the fetcher, which on 401 sends the browser to /login and
      // throws "Unauthorized". Here a dead session is an *expected* answer (an admin reset the
      // account again while the form was open) and the page has to explain it — so the call must
      // stay on the page and report it.
      const before = window.location.href;
      fetchMock.mockResolvedValueOnce(
        jsonResponse(401, {
          detail: {
            code: "token_invalid",
            message: "Token revoked (password changed)",
          },
        }),
      );

      const error = await completePasswordSetup(NEW_PASSWORD).catch(
        (e: unknown) => e,
      );

      expect(error).toBeInstanceOf(AccountApiError);
      expect(error).toMatchObject({ code: "token_invalid", status: 401 });
      expect(window.location.href).toBe(before);
    });

    it("turns a network failure into network_error", async () => {
      fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      await expect(completePasswordSetup(NEW_PASSWORD)).rejects.toMatchObject({
        code: "network_error",
        status: 0,
      });
    });
  });

  describe("errors", () => {
    it("keeps the structured code and status for a 409", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(409, {
          detail: {
            code: "username_taken",
            message: "Username is already taken",
          },
        }),
      );
      const error = await updateMyUsername("Alice_01").catch((e: unknown) => e);
      expect(error).toBeInstanceOf(AccountApiError);
      expect(error).toMatchObject({
        name: "AccountApiError",
        code: "username_taken",
        status: 409,
        message: "Username is already taken",
      });
    });

    it("keeps avatar_too_large from the gateway's own 413", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(413, {
          detail: {
            code: "avatar_too_large",
            message: "Avatar must be 2 MiB or smaller",
          },
        }),
      );
      await expect(
        uploadMyAvatar(new File([new Uint8Array([1])], "a.png")),
      ).rejects.toMatchObject({ code: "avatar_too_large", status: 413 });
    });

    it("survives nginx's HTML 413 without a JSON parse error", async () => {
      fetchMock.mockResolvedValueOnce(
        new Response(
          "<html><body><h1>413 Request Entity Too Large</h1></body></html>",
          {
            status: 413,
            headers: { "content-type": "text/html" },
          },
        ),
      );
      const error = await uploadMyAvatar(
        new File([new Uint8Array([1])], "a.png"),
      ).catch((e: unknown) => e);
      expect(error).toBeInstanceOf(AccountApiError);
      expect(error).toMatchObject({ status: 413, code: "request_failed" });
    });

    it("reports a plain string detail (e.g. the admin 403) by status", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(403, { detail: "Admin access required" }),
      );
      await expect(
        listUsers({ q: "", page: 1, pageSize: 20 }),
      ).rejects.toMatchObject({ code: "request_failed", status: 403 });
    });

    it("does not choke on Pydantic's list-shaped 422", async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(422, {
          detail: [
            {
              type: "extra_forbidden",
              loc: ["body", "x"],
              msg: "Extra inputs are not permitted",
            },
          ],
        }),
      );
      await expect(updateMyUsername("Alice_01")).rejects.toMatchObject({
        code: "request_failed",
        status: 422,
      });
    });

    it("turns a network failure into network_error with status 0", async () => {
      fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      await expect(updateMyUsername("Alice_01")).rejects.toMatchObject({
        name: "AccountApiError",
        code: "network_error",
        status: 0,
      });
    });
  });
});
