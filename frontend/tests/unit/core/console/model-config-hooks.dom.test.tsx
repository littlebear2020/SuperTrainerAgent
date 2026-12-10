/**
 * `core/console/model-config/hooks` 的缓存键、形状与失效口径（model-config easy-setup 批次，
 * AI 评审第 1–3 轮）。
 *
 * - `useCapabilityBindings`：`undefined` = 全部能力；`null` = 「不查」（调用方还没决定查哪个
 *   能力）。两者不能落在同一个缓存键上，否则不查的那一侧会读到「全部能力」的缓存，把别的
 *   能力的绑定当成自己的。
 * - `useChannelModels`：缓存键刻意放在 `model-config` 命名空间之外——绑定侧的写入不该让
 *   「上游声明了哪些模型」这份名单失效（向导保存后若停在部分失败的结果页，重拉会把上游再
 *   打一次）。但渠道侧的写入（改端点、增删换密钥）会让这份名单过期，必须定向失效；窗口
 *   重新可见 / 网络重连也不该重拉（拉失败会把已经选好的列表换成报错态）。
 * - `useModelConfigForms`：网关回了残缺的 forms 时由 hook 兜成完整形状——面板与向导都不该
 *   各自做一遍防御合并。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  addModelChannelCredential,
  createCapabilityBinding,
  deleteModelChannelCredential,
  fetchCapabilityBindings,
  fetchChannelModels,
  fetchModelConfigForms,
  patchModelChannel,
  patchModelChannelCredential,
} from "@/core/console/model-config/api";
import {
  useAddModelChannelCredential,
  useCapabilityBindings,
  useChannelModels,
  useCreateCapabilityBinding,
  useDeleteModelChannelCredential,
  useModelConfigForms,
  usePatchModelChannel,
  usePatchModelChannelCredential,
} from "@/core/console/model-config/hooks";
import type {
  ModelConfigBinding,
  ModelConfigChannel,
  ModelConfigCredential,
  ModelConfigForms,
} from "@/core/console/model-config/types";

vi.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ isAdmin: true, user: { id: "admin-1" } }),
}));

vi.mock("@/core/console/model-config/api", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "@/core/console/model-config/api",
  );
  return {
    ...actual,
    fetchCapabilityBindings: vi.fn(),
    fetchChannelModels: vi.fn(),
    fetchModelConfigForms: vi.fn(),
    patchModelChannel: vi.fn(),
    addModelChannelCredential: vi.fn(),
    patchModelChannelCredential: vi.fn(),
    deleteModelChannelCredential: vi.fn(),
    createCapabilityBinding: vi.fn(),
  };
});

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

/** 把定时器与 react-query 的异步回调排空（happy-dom 下 act 不会自己等它们）。 */
async function settle(times = 6): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

function Probe() {
  const all = useCapabilityBindings(undefined, true);
  const none = useCapabilityBindings(null, true);
  return (
    <>
      <output data-testid="all">{all.data?.bindings.length ?? "empty"}</output>
      <output data-testid="none">
        {none.data?.bindings.length ?? "empty"}
      </output>
    </>
  );
}

function FormsProbe() {
  const forms = useModelConfigForms(true);
  const data = forms.data as ModelConfigForms | undefined;
  return (
    <output data-testid="caps">
      {data === undefined
        ? "loading"
        : String(data.capabilities?.length ?? "missing")}
    </output>
  );
}

type WriteKind =
  | "channel"
  | "add-credential"
  | "patch-credential"
  | "delete-credential"
  | "binding";

/** 一边挂着渠道的上游模型列表，一边发一条写入——看写入成功后这份名单会不会重拉。 */
function WriteProbe({ kind }: { kind: WriteKind }) {
  const models = useChannelModels("c1", true);
  const channel = usePatchModelChannel();
  const addCredential = useAddModelChannelCredential();
  const patchCredential = usePatchModelChannelCredential();
  const deleteCredential = useDeleteModelChannelCredential();
  const binding = useCreateCapabilityBinding();
  const run = () => {
    switch (kind) {
      case "channel":
        channel.mutate({
          channelId: "c1",
          body: { version: 3, base_url: "https://new.example/v1" },
        });
        break;
      case "add-credential":
        addCredential.mutate({
          channelId: "c1",
          body: { source: "env", env_var: "NEW_KEY", activate: true },
        });
        break;
      case "patch-credential":
        patchCredential.mutate({
          channelId: "c1",
          credentialId: "k1",
          body: { version: 1, active: true },
        });
        break;
      case "delete-credential":
        deleteCredential.mutate({
          channelId: "c1",
          credentialId: "k1",
          version: 1,
        });
        break;
      default:
        binding.mutate({
          channel_id: "c1",
          capability: "llm",
          name: "qwen-max",
          upstream_model: "qwen-max",
        });
    }
  };
  return (
    <>
      <output data-testid="models">
        {models.data?.models.length ?? "empty"}
      </output>
      <button type="button" data-testid="write" onClick={run}>
        write
      </button>
    </>
  );
}

describe("useCapabilityBindings", () => {
  let container: HTMLDivElement;
  let root: Root;
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.mocked(fetchCapabilityBindings).mockReset();
    vi.mocked(fetchCapabilityBindings).mockResolvedValue({
      bindings: [{ id: "b1" }] as ModelConfigBinding[],
      registry_version: 7,
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    queryClient.clear();
  });

  it("capability=null（不查）不读 capability=undefined（全部能力）的缓存", async () => {
    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <Probe />
        </QueryClientProvider>,
      );
    });
    await settle();

    const value = (testId: string): string | null | undefined =>
      container.querySelector(`[data-testid="${testId}"]`)?.textContent;
    expect(value("all")).toBe("1");
    expect(value("none")).toBe("empty");
    // 只有「全部能力」那一侧发请求
    expect(fetchCapabilityBindings).toHaveBeenCalledTimes(1);
    expect(fetchCapabilityBindings).toHaveBeenCalledWith(undefined);
  });
});

describe("useChannelModels 的失效", () => {
  let container: HTMLDivElement;
  let root: Root;
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.mocked(fetchChannelModels).mockReset();
    vi.mocked(fetchChannelModels).mockResolvedValue({
      models: ["a", "b"],
      endpoint: "https://api.example/v1/models",
      duration_ms: 12,
      truncated: false,
    });
    vi.mocked(patchModelChannel).mockReset();
    vi.mocked(patchModelChannel).mockResolvedValue({
      id: "c1",
    } as ModelConfigChannel);
    vi.mocked(addModelChannelCredential).mockReset();
    vi.mocked(addModelChannelCredential).mockResolvedValue({
      id: "k2",
    } as ModelConfigCredential);
    vi.mocked(patchModelChannelCredential).mockReset();
    vi.mocked(patchModelChannelCredential).mockResolvedValue({
      id: "k1",
    } as ModelConfigCredential);
    vi.mocked(deleteModelChannelCredential).mockReset();
    vi.mocked(deleteModelChannelCredential).mockResolvedValue(undefined);
    vi.mocked(createCapabilityBinding).mockReset();
    vi.mocked(createCapabilityBinding).mockResolvedValue({
      id: "b-new",
    } as ModelConfigBinding);

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    queryClient.clear();
  });

  /** 挂上模型列表（首拉一次）→ 发一条写入 → 等它成功。 */
  const runWrite = async (kind: WriteKind) => {
    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <WriteProbe kind={kind} />
        </QueryClientProvider>,
      );
    });
    await settle();
    expect(container.querySelector('[data-testid="models"]')?.textContent).toBe(
      "2",
    );
    expect(fetchChannelModels).toHaveBeenCalledTimes(1);

    await act(async () => {
      container
        .querySelector<HTMLButtonElement>('[data-testid="write"]')
        ?.click();
    });
    await settle();
  };

  it.each([
    "channel",
    "add-credential",
    "patch-credential",
    "delete-credential",
  ] as const)("渠道侧写入（%s）成功后，上游模型列表重拉", async (kind) => {
    await runWrite(kind);
    expect(fetchChannelModels).toHaveBeenCalledTimes(2);
  });

  it("绑定侧写入成功后，上游模型列表不重拉（停在结果页时别把上游再打一次）", async () => {
    await runWrite("binding");
    expect(createCapabilityBinding).toHaveBeenCalledTimes(1);
    expect(fetchChannelModels).toHaveBeenCalledTimes(1);
  });

  it("切走再切回（已过 staleTime）不重拉上游模型列表", async () => {
    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <WriteProbe kind="binding" />
        </QueryClientProvider>,
      );
    });
    await settle();
    expect(fetchChannelModels).toHaveBeenCalledTimes(1);

    // 管理员拉好列表、勾了模型，切到别的窗口核对 id，30 秒后回来（窗口重新可见）。
    // react-query 的 focusManager 监听 window 上的 visibilitychange，且 queryCache.onFocus()
    // 排在 client 的 `await resumePausedMutations()` 之后——趁假时钟还在把微任务排空，
    // 否则恢复真实时钟后 staleness 又按真实时间算，测不出「已过 staleTime」。
    vi.useFakeTimers();
    try {
      vi.advanceTimersByTime(31_000);
      window.dispatchEvent(new Event("visibilitychange"));
      for (let index = 0; index < 6; index += 1) {
        await Promise.resolve();
      }
    } finally {
      vi.useRealTimers();
    }
    await settle();

    expect(fetchChannelModels).toHaveBeenCalledTimes(1);
  });
});

describe("useModelConfigForms", () => {
  let container: HTMLDivElement;
  let root: Root;
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.mocked(fetchModelConfigForms).mockReset();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    queryClient.clear();
  });

  it("网关回了残缺的 forms（缺 capabilities）时仍给出完整形状", async () => {
    vi.mocked(fetchModelConfigForms).mockResolvedValue({} as ModelConfigForms);
    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <FormsProbe />
        </QueryClientProvider>,
      );
    });
    await settle();

    expect(container.querySelector('[data-testid="caps"]')?.textContent).toBe(
      "0",
    );
  });
});
