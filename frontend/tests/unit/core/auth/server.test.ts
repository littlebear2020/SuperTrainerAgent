/**
 * getServerSideUser（计划 Task 6）：强制改密标记必须让 SSR 返回 `needs_setup` 标签。
 *
 * 保留 tagged union 名称以减少扩散——`needs_setup` 标签现在表示
 * `needs_setup || must_change_password`（管理员预建/重置账号 + 旧 CLI 产生的 needs_setup）。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({ cookie: undefined as string | undefined }));

vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) =>
      name === "access_token" && h.cookie
        ? { name, value: h.cookie }
        : undefined,
  }),
}));

vi.mock("@/core/auth/gateway-config", () => ({
  getGatewayConfig: () => ({
    internalGatewayUrl: "http://gateway.test",
    trustedOrigins: ["http://localhost:3000"],
  }),
}));

import { getServerSideUser } from "@/core/auth/server";

const BASE_USER = {
  id: "u-1",
  email: "alice@example.com",
  system_role: "user" as const,
  needs_setup: false,
};

function stubGateway(
  meBody: unknown,
  opts: { status?: number; setupStatus?: unknown } = {},
) {
  const fetchMock = vi.fn(async (input: string, _init?: RequestInit) => {
    if (input.endsWith("/api/v1/auth/setup-status")) {
      return new Response(JSON.stringify(opts.setupStatus ?? {}), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    return new Response(JSON.stringify(meBody), {
      status: opts.status ?? 200,
      headers: { "content-type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("getServerSideUser", () => {
  beforeEach(() => {
    h.cookie = "session-jwt";
    delete process.env.DEER_FLOW_AUTH_DISABLED;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("returns authenticated for a normal user and forwards the session cookie", async () => {
    const fetchMock = stubGateway({
      ...BASE_USER,
      must_change_password: false,
      username: "Alice_01",
      avatar_url: null,
    });

    const result = await getServerSideUser();

    expect(result.tag).toBe("authenticated");
    expect(result.tag === "authenticated" && result.user.username).toBe(
      "Alice_01",
    );
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("http://gateway.test/api/v1/auth/me");
    expect((init?.headers as Record<string, string>).Cookie).toBe(
      "access_token=session-jwt",
    );
  });

  it("treats a must_change_password session as needs_setup", async () => {
    stubGateway({ ...BASE_USER, must_change_password: true });
    const result = await getServerSideUser();
    expect(result.tag).toBe("needs_setup");
    expect(
      result.tag === "needs_setup" && result.user.must_change_password,
    ).toBe(true);
  });

  it("still treats a legacy needs_setup session as needs_setup", async () => {
    stubGateway({ ...BASE_USER, needs_setup: true });
    expect((await getServerSideUser()).tag).toBe("needs_setup");
  });

  it("accepts the old /me shape without any of the new fields", async () => {
    stubGateway({ id: "u-1", email: "alice@example.com", system_role: "user" });
    const result = await getServerSideUser();
    expect(result.tag).toBe("authenticated");
  });

  it("reports a malformed /me payload as gateway_unavailable", async () => {
    stubGateway({ id: "u-1", system_role: "user" });
    expect((await getServerSideUser()).tag).toBe("gateway_unavailable");
  });

  it("maps 401 to unauthenticated", async () => {
    stubGateway({ detail: "nope" }, { status: 401 });
    expect((await getServerSideUser()).tag).toBe("unauthenticated");
  });

  it("without a session asks setup-status and reports system_setup_required", async () => {
    h.cookie = undefined;
    stubGateway({}, { setupStatus: { needs_setup: true } });
    expect((await getServerSideUser()).tag).toBe("system_setup_required");
  });
});
