/**
 * 模型配置写请求的 CSRF 头（model-config 批次 1a）。
 *
 * 用**真实的** `core/api/fetcher` + 桩掉的 `globalThis.fetch`：断言的是「Cookie 里的
 * csrf_token → 写请求的 X-CSRF-Token」这条链在模型配置的调用点上真的通。
 * 需要读 `document.cookie`，所以落 dom 档（唯一不 render 的例外，原因即此）。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  createModelChannel,
  disableModelChannel,
  fetchModelChannels,
} from "@/core/console/model-config/api";

const nativeFetch = vi.fn();

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("model-config 写请求带 CSRF 头", () => {
  beforeEach(() => {
    nativeFetch.mockReset();
    vi.stubGlobal("fetch", nativeFetch);
    document.cookie = "csrf_token=model-config-csrf; path=/";
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    document.cookie =
      "csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
  });

  it("POST 带 X-CSRF-Token 与 credentials", async () => {
    nativeFetch.mockResolvedValue(jsonResponse({ id: "c1" }, 201));
    await createModelChannel({ name: "360", protocol_family: "openai_chat" });

    const init = nativeFetch.mock.calls[0]?.[1] as RequestInit;
    const headers = new Headers(init.headers);
    expect(headers.get("X-CSRF-Token")).toBe("model-config-csrf");
    expect(init.credentials).toBe("include");
  });

  it("DELETE 带 X-CSRF-Token", async () => {
    nativeFetch.mockResolvedValue(jsonResponse({ enabled: false }));
    await disableModelChannel("c1", 1);

    const headers = new Headers(
      (nativeFetch.mock.calls[0]?.[1] as RequestInit).headers,
    );
    expect(headers.get("X-CSRF-Token")).toBe("model-config-csrf");
  });

  it("GET 不带 CSRF 头（与网关 should_check_csrf 的口径一致）", async () => {
    nativeFetch.mockResolvedValue(
      jsonResponse({ channels: [], registry_version: 0 }),
    );
    await fetchModelChannels();

    const init = nativeFetch.mock.calls[0]?.[1] as RequestInit;
    expect(new Headers(init.headers).has("X-CSRF-Token")).toBe(false);
    expect(init.credentials).toBe("include");
  });
});
