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
  fetchModelChannels,
  fetchModelConfigAudit,
  fetchModelConfigForms,
  fetchModelConfigRegistry,
} from "./api";
import type {
  CapabilityBindingCreateBody,
  CapabilityBindingPatchBody,
  ModelConfigCapability,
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
  capability: ModelConfigCapability | null,
  enabled: boolean,
) {
  const scope = useModelConfigScope();
  return useQuery({
    queryKey: ["console", scope, ROOT, "bindings", capability],
    queryFn: () => fetchCapabilityBindings(capability ?? undefined),
    staleTime: STALE_TIME_MS,
    enabled: enabled && capability !== null,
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
) {
  const scope = useModelConfigScope();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: writer,
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["console", scope, ROOT],
      });
    },
  });
}

// 多参的写入一律收成一个对象入参：useMutation 的 variables 是单值，展开成多参会丢类型。

export const useCreateModelChannel = () =>
  useWrite((body: ModelChannelCreateBody) => createModelChannel(body));
export const usePatchModelChannel = () =>
  useWrite((vars: { channelId: string; body: ModelChannelPatchBody }) =>
    patchModelChannel(vars.channelId, vars.body),
  );
/** `confirmFallback` = 确认停用并清掉指向其下绑定的回退设置（首撞 409 `fallback_in_use` 后重发）。 */
export const useDisableModelChannel = () =>
  useWrite(
    (vars: { channelId: string; version: number; confirmFallback?: boolean }) =>
      disableModelChannel(vars.channelId, vars.version, vars.confirmFallback),
  );
export const useAddModelChannelCredential = () =>
  useWrite((vars: { channelId: string; body: ModelCredentialCreateBody }) =>
    addModelChannelCredential(vars.channelId, vars.body),
  );
export const usePatchModelChannelCredential = () =>
  useWrite(
    (vars: {
      channelId: string;
      credentialId: string;
      body: ModelCredentialPatchBody;
    }) =>
      patchModelChannelCredential(vars.channelId, vars.credentialId, vars.body),
  );
export const useDeleteModelChannelCredential = () =>
  useWrite(
    (vars: { channelId: string; credentialId: string; version: number }) =>
      deleteModelChannelCredential(
        vars.channelId,
        vars.credentialId,
        vars.version,
      ),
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
