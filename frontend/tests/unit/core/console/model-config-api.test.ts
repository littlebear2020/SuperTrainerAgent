/**
 * 模型配置 API 层（model-config 批次 1a）。
 *
 * 三件事：① 每个调用点都走 `core/api/fetcher` 的包装（没有裸 fetch）；
 * ② URL / 方法 / 请求体与网关路由一致；③ 业务拒绝的 `{detail: {code, message, details}}`
 * 被拆成 `ModelConfigApiError` 的字段，面板据此分支。
 */

import { afterEach, describe, expect, it, vi } from "vitest";

const fetchMock = vi.fn();

vi.mock("@/core/api/fetcher", () => ({
  fetch: (...args: unknown[]) => fetchMock(...args),
}));

import {
  ModelConfigApiError,
  addModelChannelCredential,
  createCapabilityBinding,
  createModelChannel,
  deleteModelChannelCredential,
  disableCapabilityBinding,
  disableModelChannel,
  fetchCapabilityBindings,
  fetchChannelModels,
  fetchModelChannels,
  fetchModelConfigAudit,
  fetchModelConfigForms,
  patchCapabilityBinding,
  patchModelChannel,
  patchModelChannelCredential,
  probeCapabilityBinding,
  probeModelChannel,
  reorderCapabilityBindings,
} from "@/core/console/model-config/api";

function ok(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** 请求体是 JSON 字符串；不是字符串就让测试在这里红。 */
function bodyOf(init: RequestInit | undefined): unknown {
  if (typeof init?.body !== "string")
    throw new Error("request body is not a string");
  return JSON.parse(init.body);
}

function lastCall(): { url: string; init: RequestInit | undefined } {
  const call = fetchMock.mock.calls.at(-1);
  if (!call) throw new Error("fetch was not called");
  return { url: String(call[0]), init: call[1] as RequestInit | undefined };
}

describe("读接口", () => {
  afterEach(() => fetchMock.mockReset());

  it("列渠道 / 表单 / 审计 都是 GET，审计带查询参数", async () => {
    fetchMock.mockImplementation(async () => ok({}));
    await fetchModelConfigForms();
    await fetchModelChannels();
    await fetchCapabilityBindings("llm");
    await fetchModelConfigAudit({ limit: 20, channelId: "c1" });

    const calls = fetchMock.mock.calls.map((call) => [
      String(call[0]),
      (call[1] as RequestInit | undefined)?.method,
    ]);
    expect(calls).toEqual([
      ["/api/admin/model-config/forms", undefined],
      ["/api/admin/model-channels", undefined],
      ["/api/admin/capability-bindings?capability=llm", undefined],
      ["/api/admin/model-config/audit?limit=20&channel_id=c1", undefined],
    ]);
  });

  it("空的可选参数不进查询串", async () => {
    fetchMock.mockImplementation(async () => ok({}));
    await fetchModelConfigAudit();
    expect(lastCall().url).toBe("/api/admin/model-config/audit");
  });

  it("渠道模型列表：只读 GET，id 编码，原样带回上游声明的 id", async () => {
    fetchMock.mockResolvedValueOnce(
      ok({
        models: ["a", "b"],
        endpoint: "https://api.example/v1/models",
        duration_ms: 12,
        truncated: false,
      }),
    );
    await expect(fetchChannelModels("c/1")).resolves.toEqual({
      models: ["a", "b"],
      endpoint: "https://api.example/v1/models",
      duration_ms: 12,
      truncated: false,
    });
    const call = lastCall();
    expect(call.url).toBe("/api/admin/model-channels/c%2F1/models");
    // 只读：没有方法就没有 CSRF 头，也不会带请求体
    expect(call.init?.method).toBeUndefined();
    expect(call.init?.body).toBeUndefined();
  });

  it("渠道模型列表失败走同一套错误契约（502 models_list_failed）", async () => {
    fetchMock.mockResolvedValueOnce(
      ok(
        {
          detail: {
            code: "models_list_failed",
            message: "鉴权失败（HTTP 401）",
            details: null,
          },
        },
        502,
      ),
    );
    const error = (await fetchChannelModels("c1").catch(
      (e: unknown) => e,
    )) as ModelConfigApiError;
    expect(error).toBeInstanceOf(ModelConfigApiError);
    expect(error).toMatchObject({
      status: 502,
      code: "models_list_failed",
      message: "鉴权失败（HTTP 401）",
    });
  });
});

describe("写接口：方法、路径、请求体", () => {
  afterEach(() => fetchMock.mockReset());

  it("新建 / 修改渠道", async () => {
    fetchMock.mockImplementation(async () => ok({ id: "c1" }, 201));
    await createModelChannel({ name: "360", protocol_family: "openai_chat" });
    expect(lastCall()).toMatchObject({
      url: "/api/admin/model-channels",
      init: {
        method: "POST",
        body: JSON.stringify({ name: "360", protocol_family: "openai_chat" }),
      },
    });

    await patchModelChannel("c1", { version: 3, base_url: null });
    const call = lastCall();
    expect(call.url).toBe("/api/admin/model-channels/c1");
    expect(call.init?.method).toBe("PATCH");
    // 显式 null 必须留在请求体里：它表示「清空端点」
    expect(bodyOf(call.init)).toEqual({
      version: 3,
      base_url: null,
    });
  });

  it("DELETE 即停用：version 与确认位走查询串", async () => {
    fetchMock.mockImplementation(async () => ok({ enabled: false }));
    await disableModelChannel("c1", 7);
    expect(lastCall().url).toBe(
      "/api/admin/model-channels/c1?version=7&confirm_fallback=false",
    );

    await disableCapabilityBinding("b1", 2, true);
    expect(lastCall().url).toBe(
      "/api/admin/capability-bindings/b1?version=2&confirm_fallback=true",
    );
  });

  it("凭据：新增 / 修改 / 删除", async () => {
    fetchMock.mockResolvedValueOnce(ok({ id: "k1" }, 201));
    await addModelChannelCredential("c1", {
      source: "encrypted",
      secret: "fake-value",
      label: "生产",
    });
    expect(lastCall().url).toBe("/api/admin/model-channels/c1/credentials");
    expect(bodyOf(lastCall().init)).toEqual({
      source: "encrypted",
      secret: "fake-value",
      label: "生产",
    });

    fetchMock.mockResolvedValueOnce(ok({ id: "k1" }));
    await patchModelChannelCredential("c1", "k1", { version: 1, active: true });
    expect(lastCall().url).toBe("/api/admin/model-channels/c1/credentials/k1");
    expect(lastCall().init?.method).toBe("PATCH");

    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await expect(
      deleteModelChannelCredential("c1", "k1", 3),
    ).resolves.toBeUndefined();
    // 删除凭据同样带乐观锁的 version
    expect(lastCall().url).toBe(
      "/api/admin/model-channels/c1/credentials/k1?version=3",
    );
    expect(lastCall().init?.method).toBe("DELETE");
    expect(lastCall().init?.body).toBeUndefined();
  });

  it("路径里的 id 做 URL 编码：含 / 或 ? 的 id 不会改写路由", async () => {
    fetchMock.mockResolvedValue(ok({ id: "k1" }));
    await patchModelChannelCredential("c/1", "k?1", {
      version: 1,
      active: true,
    });
    expect(lastCall().url).toBe(
      "/api/admin/model-channels/c%2F1/credentials/k%3F1",
    );
  });

  it("绑定：新建 / 修改 / 重排 / 探针", async () => {
    fetchMock.mockImplementation(async () => ok({}));
    await createCapabilityBinding({
      channel_id: "c1",
      capability: "llm",
      name: "m-a",
      upstream_model: "up-a",
      params: { modes: ["flash"] },
    });
    expect(lastCall().url).toBe("/api/admin/capability-bindings");
    expect(bodyOf(lastCall().init)).toEqual({
      channel_id: "c1",
      capability: "llm",
      name: "m-a",
      upstream_model: "up-a",
      params: { modes: ["flash"] },
    });

    await patchCapabilityBinding("b1", { version: 2, enabled: true });
    expect(lastCall()).toMatchObject({
      url: "/api/admin/capability-bindings/b1",
      init: { method: "PATCH" },
    });

    // /reorder 在 /{binding_id} 之前声明，POST 不会被当成 id 路由
    await reorderCapabilityBindings("llm", ["b2", "b1"]);
    expect(lastCall().url).toBe("/api/admin/capability-bindings/reorder");
    expect(bodyOf(lastCall().init)).toEqual({
      capability: "llm",
      ordered_ids: ["b2", "b1"],
    });

    await probeCapabilityBinding("b1");
    expect(lastCall()).toMatchObject({
      url: "/api/admin/capability-bindings/b1/probe?tier=connect",
      init: { method: "POST" },
    });
    await probeCapabilityBinding("b1", "generate");
    expect(lastCall().url).toBe(
      "/api/admin/capability-bindings/b1/probe?tier=generate",
    );

    await probeModelChannel("c1");
    expect(lastCall().url).toBe("/api/admin/model-channels/c1/probe");
  });
});

describe("错误契约", () => {
  afterEach(() => fetchMock.mockReset());

  it("业务拒绝拆出 code / message / details", async () => {
    fetchMock.mockResolvedValue(
      ok(
        {
          detail: {
            code: "version_conflict",
            message: "数据已被其他人修改，请刷新后重试。",
            details: { current_version: 4 },
          },
        },
        409,
      ),
    );
    const error = await patchModelChannel("c1", { version: 3 }).catch(
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(ModelConfigApiError);
    expect(error).toMatchObject({
      status: 409,
      code: "version_conflict",
      message: "数据已被其他人修改，请刷新后重试。",
      details: { current_version: 4 },
    });
  });

  it("脱敏后的校验错误（只有 type / loc / msg）拼成一句，且不带 input", async () => {
    fetchMock.mockResolvedValue(
      ok(
        {
          detail: [
            {
              type: "missing",
              loc: ["body", "version"],
              msg: "Field required",
            },
          ],
        },
        422,
      ),
    );
    const error = (await patchModelChannel("c1", { version: 3 }).catch(
      (e: unknown) => e,
    )) as ModelConfigApiError;
    expect(error).toBeInstanceOf(ModelConfigApiError);
    expect(error.status).toBe(422);
    expect(error.code).toBeNull();
    expect(error.message).toContain("Field required");
    expect(error.message).not.toContain("input");
  });

  it("非 JSON 的错误体回退到状态码", async () => {
    fetchMock.mockResolvedValue(new Response("Bad Gateway", { status: 502 }));
    const error = (await fetchModelChannels().catch(
      (e: unknown) => e,
    )) as ModelConfigApiError;
    expect(error.status).toBe(502);
    expect(error.message).toBe("HTTP 502");
  });
});
