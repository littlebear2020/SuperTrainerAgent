"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { useConsoleDataScope } from "@/core/console/hooks";

import {
  addModelChannelCredential,
  createCapabilityBinding,
  createModelChannel,
  deleteModelChannelCredential,
  disableCapabilityBinding,
  disableModelChannel,
  patchCapabilityBinding,
  patchModelChannel,
  patchModelChannelCredential,
  probeCapabilityBinding,
  probeModelChannel,
  reorderCapabilityBindings,
  fetchCapabilityBindings,
  fetchChannelModels,
  fetchModelChannels,
  fetchModelConfigAudit,
  fetchModelConfigForms,
  fetchModelConfigRegistry,
} from "./api";
import { EMPTY_FORMS } from "./constants";
import type {
  CapabilityBindingCreateBody,
  CapabilityBindingPatchBody,
  ModelConfigCapability,
  ModelConfigForms,
  ModelConfigProbeTier,
  ModelChannelCreateBody,
  ModelChannelPatchBody,
  ModelCredentialCreateBody,
  ModelCredentialPatchBody,
} from "./types";

/**
 * 模型配置的查询与写入。
 *
 * - 每个 query 都带 `enabled`：非管理员不得触发请求（网关会 403），与定价面板同一口径。
 * - 缓存键带数据范围：换账号 / 换角色后不复用另一范围的缓存。
 * - 所有写成功后统一失效 `["console", scope, "model-config"]`：渠道、绑定、名册状态与审计
 *   互相牵连（改一条绑定会动 unpriced 列表与审计流水），整体重取比逐个维护便宜也更不容易漏。
 */

const STALE_TIME_MS = 30_000;
const ROOT = "model-config";

function useModelConfigScope(): string {
  return useConsoleDataScope();
}

export function useModelConfigForms(enabled: boolean) {
  const scope = useModelConfigScope();
  return useQuery({
    queryKey: ["console", scope, ROOT, "forms"],
    queryFn: fetchModelConfigForms,
    // 防御合并下沉到这一层：网关回残缺形状时，面板与向导拿到的都是完整 forms。
    select: (data: ModelConfigForms) => ({ ...EMPTY_FORMS, ...data }),
    staleTime: 5 * 60_000,
    enabled,
  });
}

export function useModelConfigRegistry(enabled: boolean) {
  const scope = useModelConfigScope();
  return useQuery({
    queryKey: ["console", scope, ROOT, "registry"],
    queryFn: fetchModelConfigRegistry,
    staleTime: STALE_TIME_MS,
    enabled,
  });
}

export function useModelChannels(enabled: boolean) {
  const scope = useModelConfigScope();
  return useQuery({
    queryKey: ["console", scope, ROOT, "channels"],
    queryFn: fetchModelChannels,
    staleTime: STALE_TIME_MS,
    enabled,
  });
}

export function useCapabilityBindings(
  capability: ModelConfigCapability | null | undefined,
  enabled: boolean,
) {
  const scope = useModelConfigScope();
  return useQuery({
    // undefined = 全部能力（「模型」页按账号分组用）；null 维持「不查」。
    // 两者必须落在不同的键上：不查的那一侧一旦与「全部能力」共用缓存，就会把别的能力的绑定读成自己的。
    queryKey: [
      "console",
      scope,
      ROOT,
      "bindings",
      capability === null ? null : (capability ?? "all"),
    ],
    queryFn: () => fetchCapabilityBindings(capability ?? undefined),
    staleTime: STALE_TIME_MS,
    enabled: enabled && capability !== null,
  });
}

/**
 * 渠道的上游模型列表：向导里点了「获取模型列表」才发请求，按 `channelId` 缓存。
 *
 * 失败不重试——拉不到就退回手动填模型 id，连点重试只会把上游打成 429。
 * 缓存键刻意放在 `model-config` 命名空间**之外**：绑定侧的写入不该让「上游声明了哪些
 * 模型」这份名单失效——向导保存后若还停在部分失败的结果页，列表被重拉会把上游再打一次，
 * 拉失败还会把已经选好的列表换成报错。
 * 渠道侧的写入（改端点、增删换密钥）另走定向失效（见 `useWrite` 的 `staleChannelModels`）：
 * 换了上游还拿旧名单给管理员选，等于让他配出一个上游根本没有的模型。
 */
export function useChannelModels(channelId: string | null, enabled: boolean) {
  const scope = useModelConfigScope();
  return useQuery({
    queryKey: ["console", scope, "channel-models", channelId],
    queryFn: () => fetchChannelModels(channelId ?? ""),
    staleTime: STALE_TIME_MS,
    enabled: enabled && channelId !== null,
    retry: false,
    // 焦点 / 重连重拉会在管理员无感知时打上游，拉失败还会把已经选好的列表换成报错态；
    // 这份名单只由渠道侧写入的定向失效驱动（见 `useWrite` 的 `staleChannelModels`）。
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
}

/**
 * 账号卡片的探活状态：该渠道审计流水里最新的一条**账号级** `action === "probe"`。
 *
 * 后端审计没有 action 过滤（按时间倒序），所以留一个 50 条的窗口在客户端筛。
 * 行级「测试」同样写 `action === "probe"`（`object_type = "binding"`，也带 `channel_id`），
 * 只认账号级那条，否则一次行级测试失败会把整个账号标成连不上。
 * 读不到只当「未验证」，不拦卡片渲染。
 */
export function useChannelProbe(channelId: string, enabled = true) {
  const scope = useModelConfigScope();
  return useQuery({
    queryKey: ["console", scope, ROOT, "channel-probe", channelId],
    queryFn: async () => {
      const audit = await fetchModelConfigAudit({ channelId, limit: 50 });
      return (
        audit.items.find(
          (row) => row.action === "probe" && row.object_type === "channel",
        ) ?? null
      );
    },
    staleTime: 0,
    enabled,
  });
}

export function useModelConfigAudit(enabled: boolean, limit = 20) {
  const scope = useModelConfigScope();
  return useQuery({
    queryKey: ["console", scope, ROOT, "audit", limit],
    queryFn: () => fetchModelConfigAudit({ limit }),
    staleTime: 0,
    enabled,
  });
}

/** 写入统一出口：成功后失效整个 model-config 命名空间。返回类型跟着 writer 走，调用点不用断言。 */
function useWrite<TVariables, TResult>(
  writer: (variables: TVariables) => Promise<TResult>,
  /**
   * 这次写入让哪个渠道的「上游模型列表」过期（改端点、增删换密钥）——命中就定向失效那份
   * 名单。绑定侧的写入不传：名单与绑定无关，重拉只会白打一次上游。
   */
  staleChannelModels?: (variables: TVariables) => string,
) {
  const scope = useModelConfigScope();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: writer,
    onSuccess: (_result, variables) => {
      void queryClient.invalidateQueries({
        queryKey: ["console", scope, ROOT],
      });
      if (staleChannelModels) {
        void queryClient.invalidateQueries({
          queryKey: [
            "console",
            scope,
            "channel-models",
            staleChannelModels(variables),
          ],
        });
      }
    },
  });
}

// 多参的写入一律收成一个对象入参：useMutation 的 variables 是单值，展开成多参会丢类型。

export const useCreateModelChannel = () =>
  useWrite((body: ModelChannelCreateBody) => createModelChannel(body));
export const usePatchModelChannel = () =>
  useWrite(
    (vars: { channelId: string; body: ModelChannelPatchBody }) =>
      patchModelChannel(vars.channelId, vars.body),
    (vars) => vars.channelId,
  );
/** `confirmFallback` = 确认停用并清掉指向其下绑定的回退设置（首撞 409 `fallback_in_use` 后重发）。 */
export const useDisableModelChannel = () =>
  useWrite(
    (vars: { channelId: string; version: number; confirmFallback?: boolean }) =>
      disableModelChannel(vars.channelId, vars.version, vars.confirmFallback),
  );
export const useAddModelChannelCredential = () =>
  useWrite(
    (vars: { channelId: string; body: ModelCredentialCreateBody }) =>
      addModelChannelCredential(vars.channelId, vars.body),
    (vars) => vars.channelId,
  );
export const usePatchModelChannelCredential = () =>
  useWrite(
    (vars: {
      channelId: string;
      credentialId: string;
      body: ModelCredentialPatchBody;
    }) =>
      patchModelChannelCredential(vars.channelId, vars.credentialId, vars.body),
    (vars) => vars.channelId,
  );
export const useDeleteModelChannelCredential = () =>
  useWrite(
    (vars: { channelId: string; credentialId: string; version: number }) =>
      deleteModelChannelCredential(
        vars.channelId,
        vars.credentialId,
        vars.version,
      ),
    (vars) => vars.channelId,
  );
export const useProbeModelChannel = () =>
  useWrite((channelId: string) => probeModelChannel(channelId));

export const useCreateCapabilityBinding = () =>
  useWrite((body: CapabilityBindingCreateBody) =>
    createCapabilityBinding(body),
  );
export const usePatchCapabilityBinding = () =>
  useWrite((vars: { bindingId: string; body: CapabilityBindingPatchBody }) =>
    patchCapabilityBinding(vars.bindingId, vars.body),
  );
/** `confirmFallback` = 确认停用并清掉指向本绑定的回退设置（首撞 409 `fallback_in_use` 后重发）。 */
export const useDisableCapabilityBinding = () =>
  useWrite(
    (vars: { bindingId: string; version: number; confirmFallback?: boolean }) =>
      disableCapabilityBinding(
        vars.bindingId,
        vars.version,
        vars.confirmFallback,
      ),
  );
/** `orderedIds` 必须恰好包含该能力下的全部绑定。 */
export const useReorderCapabilityBindings = () =>
  useWrite(
    (vars: { capability: ModelConfigCapability; orderedIds: string[] }) =>
      reorderCapabilityBindings(vars.capability, vars.orderedIds),
  );
export const useProbeCapabilityBinding = () =>
  useWrite((vars: { bindingId: string; tier: ModelConfigProbeTier }) =>
    probeCapabilityBinding(vars.bindingId, vars.tier),
  );
