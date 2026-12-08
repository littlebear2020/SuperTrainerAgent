"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  buildConfirmOptions,
  useConfirm,
} from "@/components/workspace/dialog-provider";
import { consoleErrorMessage } from "@/core/console/errors";
import { ModelConfigApiError } from "@/core/console/model-config/api";
import {
  useCapabilityBindings,
  useCreateCapabilityBinding,
  useDisableCapabilityBinding,
  useModelChannels,
  useModelConfigAudit,
  useModelConfigForms,
  usePatchCapabilityBinding,
  useProbeCapabilityBinding,
  useReorderCapabilityBindings,
} from "@/core/console/model-config/hooks";
import {
  buildParams,
  channelsForCapability,
  combosForChannel,
  describeChanges,
  describeParams,
  initialParams,
  movedId,
} from "@/core/console/model-config/schema-form";
import type {
  ModelConfigAuditRow,
  ModelConfigBinding,
  ModelConfigCapability,
  ModelConfigForms,
  ModelConfigProbeResult,
  ModelConfigProbeTier,
} from "@/core/console/model-config/types";
import { useI18n } from "@/core/i18n/hooks";

import {
  McBadge,
  McField,
  McSelect,
  McToggle,
  ModelConfigNotices,
  ParamEditor,
  reportModelConfigError,
} from "./console-model-config-form";

interface Props {
  /** Whether the panel may render at all. Callers must gate on admin. */
  enabled: boolean;
  /** 当前选中的能力；由页面持有，切换页签回来不丢。 */
  capability?: ModelConfigCapability;
  onCapabilityChange?: (next: ModelConfigCapability) => void;
}

interface BindingDraft {
  channelId: string;
  name: string;
  upstreamModel: string;
  params: Record<string, unknown>;
  enabled: boolean;
  visibleToUsers: boolean;
  systemDefault: boolean;
  /** "" = 不回退。 */
  fallbackBindingId: string;
  probeFirst: boolean;
}

const EMPTY_FORMS: ModelConfigForms = {
  capabilities: [],
  protocol_families: [],
  presets: [],
  combos: [],
  auth_styles: [],
  probe_statuses: [],
  credential_sources: [],
  skill_export_env_names: [],
  master_key_configured: false,
};

/** 审计行的可读摘要：字段级变更优先，其次网关写的说明，再次对象类型。 */
function auditSummary(row: ModelConfigAuditRow): string {
  const changes = describeChanges(row.changes);
  if (changes !== "") return changes;
  return row.detail ?? row.object_type;
}

function emptyDraft(): BindingDraft {
  return {
    channelId: "",
    name: "",
    upstreamModel: "",
    params: {},
    enabled: true,
    visibleToUsers: false,
    systemDefault: false,
    fallbackBindingId: "",
    probeFirst: true,
  };
}

/**
 * 能力配置（管理员专用）：八种能力各自绑定多条渠道，按优先级回退。
 *
 * - 参数表单由后端导出的 JSON Schema 驱动（`ParamEditor`），不在前端硬编码字段。
 * - 「保存后探活，未通过则保持停用」：先按停用建出来 → 探活 → 通过才启用；
 *   协议族还没接探针时不拦（无法判断就不替管理员做决定）。
 * - 重排走 `/reorder` 全量提交：`(capability, priority)` 有唯一约束，逐行改会撞。
 */
export function ConsoleCapabilitiesPanel({
  enabled,
  capability,
  onCapabilityChange,
}: Props) {
  const { t } = useI18n();
  const c = t.console;
  const confirmDialog = useConfirm();

  const formsQuery = useModelConfigForms(enabled);
  const channelsQuery = useModelChannels(enabled);
  const auditQuery = useModelConfigAudit(enabled);

  const [internalCapability, setInternalCapability] =
    useState<ModelConfigCapability>("llm");
  const activeCapability = capability ?? internalCapability;
  const handleCapabilityChange = (next: ModelConfigCapability) => {
    setEditing(null);
    if (onCapabilityChange) onCapabilityChange(next);
    else setInternalCapability(next);
  };

  const bindingsQuery = useCapabilityBindings(activeCapability, enabled);

  const createMutation = useCreateCapabilityBinding();
  const patchMutation = usePatchCapabilityBinding();
  const disableMutation = useDisableCapabilityBinding();
  const reorderMutation = useReorderCapabilityBindings();
  const probeMutation = useProbeCapabilityBinding();

  const [editing, setEditing] = useState<"new" | string | null>(null);
  const [draft, setDraft] = useState<BindingDraft>(emptyDraft);

  // 响应形状异常（如网关回了 {}）时按「空表单」处理，不让一个 undefined 炸掉整页
  const forms: ModelConfigForms = formsQuery.data
    ? { ...EMPTY_FORMS, ...formsQuery.data }
    : EMPTY_FORMS;
  const channels = channelsQuery.data?.channels ?? [];
  const bindings = bindingsQuery.data?.bindings ?? [];
  const capabilities = forms.capabilities ?? [];
  const isLlm = activeCapability === "llm";
  const spec = capabilities.find((item) => item.name === activeCapability);
  const busy =
    createMutation.isPending ||
    patchMutation.isPending ||
    probeMutation.isPending ||
    reorderMutation.isPending;

  const updateDraft = (patch: Partial<BindingDraft>) =>
    setDraft((prev) => ({ ...prev, ...patch }));

  /** 某渠道在当前能力下的组合（能力 × 协议族 × 预设）。 */
  const comboFor = (channelId: string) => {
    const channel = channels.find((item) => item.id === channelId);
    return channel
      ? (combosForChannel(forms, channel).find(
          (combo) => combo.capability === activeCapability,
        ) ?? null)
      : null;
  };

  const channelOptions = channelsForCapability(
    forms,
    channels,
    activeCapability,
  ).map((channel) => ({
    value: channel.id,
    label: `${channel.name}${channel.enabled ? "" : `（${c.mcChannelDisabled}）`}`,
    disabled: false,
  }));

  const startCreate = () => {
    const channelId = channelOptions[0]?.value ?? "";
    // 参数按 schema 的默认值起手：留空即默认，提交时被 buildParams 丢掉
    const combo = comboFor(channelId);
    setDraft({
      ...emptyDraft(),
      channelId,
      params: combo ? initialParams(combo.params_schema) : {},
    });
    setEditing("new");
  };

  const startEdit = (binding: ModelConfigBinding) => {
    const combo = comboFor(binding.channel_id);
    setDraft({
      channelId: binding.channel_id,
      name: binding.name,
      upstreamModel: binding.upstream_model,
      params: combo
        ? initialParams(combo.params_schema, binding.params)
        : { ...binding.params },
      enabled: binding.enabled,
      visibleToUsers: binding.visible_to_users,
      systemDefault: binding.is_system_default,
      fallbackBindingId: binding.fallback_binding_id ?? "",
      probeFirst: false,
    });
    setEditing(binding.id);
  };

  const closeForm = () => setEditing(null);

  const patch = (
    binding: ModelConfigBinding,
    body: Record<string, unknown>,
    onSuccess?: () => void,
  ) =>
    patchMutation.mutate(
      { bindingId: binding.id, body: { version: binding.version, ...body } },
      {
        onSuccess: () => {
          onSuccess?.();
        },
        onError: (error: unknown) => reportModelConfigError(error, c),
      },
    );

  const handleSubmit = () => {
    const combo = comboFor(draft.channelId);
    if (!combo) return;
    const params = buildParams(combo.params_schema, draft.params);
    const base = {
      channel_id: draft.channelId,
      capability: activeCapability,
      name: draft.name.trim(),
      upstream_model: draft.upstreamModel.trim(),
      params,
      visible_to_users: isLlm ? false : draft.visibleToUsers,
      is_system_default: isLlm && draft.systemDefault,
      fallback_binding_id:
        isLlm && draft.fallbackBindingId ? draft.fallbackBindingId : null,
    };
    const onError = (error: unknown) => reportModelConfigError(error, c);

    if (editing !== "new") {
      const current = bindings.find((binding) => binding.id === editing);
      if (!current) return;
      patchMutation.mutate(
        { bindingId: current.id, body: { version: current.version, ...base } },
        {
          onSuccess: () => {
            toast.success(c.mcSaved);
            closeForm();
          },
          onError,
        },
      );
      return;
    }

    if (!draft.probeFirst || !draft.enabled) {
      // 不探活、或本来就保存为停用：直接建
      createMutation.mutate(
        { ...base, enabled: draft.enabled },
        {
          onSuccess: () => {
            toast.success(c.mcSaved);
            closeForm();
          },
          onError,
        },
      );
      return;
    }

    // 「保存后探活，未通过则保持停用」：先停用建出来 → 探活 → 通过才启用
    createMutation.mutate(
      { ...base, enabled: false },
      {
        onSuccess: (created) => {
          const binding = created as ModelConfigBinding;
          probeMutation.mutate(
            { bindingId: binding.id, tier: "connect" },
            {
              onSuccess: (result) => {
                const probe = result as ModelConfigProbeResult;
                if (probe.ok) {
                  patch(binding, { enabled: true }, () => {
                    closeForm();
                    toast.success(c.mcProbePassed);
                  });
                  return;
                }
                closeForm();
                toast.warning(
                  c.mcProbeFirstFailed(
                    probe.error ?? `HTTP ${probe.http_status}`,
                  ),
                );
              },
              onError: (error: unknown) => {
                if (
                  error instanceof ModelConfigApiError &&
                  error.code === "probe_unsupported"
                ) {
                  patch(binding, { enabled: true }, closeForm);
                  return;
                }
                closeForm();
                reportModelConfigError(error, c);
              },
            },
          );
        },
        onError,
      },
    );
  };

  const handleMove = (index: number, direction: -1 | 1) => {
    const orderedIds = movedId(bindings, index, direction);
    if (!orderedIds) return;
    reorderMutation.mutate(
      { capability: activeCapability, orderedIds },
      { onError: (error: unknown) => reportModelConfigError(error, c) },
    );
  };

  const reportProbe = (probe: ModelConfigProbeResult) => {
    if (probe.ok) {
      const cost =
        probe.estimated_cost !== null && probe.estimated_cost !== undefined
          ? ` ${c.mcProbeCost(probe.estimated_cost)}`
          : "";
      toast.success(`${c.mcProbePassed}${cost}`);
    } else {
      toast.error(c.mcProbeFailed(probe.error ?? `HTTP ${probe.http_status}`));
    }
  };

  const handleProbe = (
    binding: ModelConfigBinding,
    tier: ModelConfigProbeTier,
  ) =>
    probeMutation.mutate(
      { bindingId: binding.id, tier },
      {
        onSuccess: (result) => reportProbe(result as ModelConfigProbeResult),
        onError: (error: unknown) => reportModelConfigError(error, c),
      },
    );

  /** 停用：被引用的对话模型、系统默认会被网关拒绝并把理由带回来；是别人的回退目标时要先确认。 */
  const handleToggle = (binding: ModelConfigBinding, enabledNext: boolean) => {
    patchMutation.mutate(
      {
        bindingId: binding.id,
        body: { version: binding.version, enabled: enabledNext },
      },
      {
        onError: (error) => {
          if (
            error instanceof ModelConfigApiError &&
            error.code === "fallback_in_use"
          ) {
            void (async () => {
              if (
                !(await confirmDialog(
                  buildConfirmOptions(error.message, {
                    variant: "destructive",
                  }),
                ))
              ) {
                return;
              }
              disableMutation.mutate(
                {
                  bindingId: binding.id,
                  version: binding.version,
                  confirmFallback: true,
                },
                { onError: (next: unknown) => reportModelConfigError(next, c) },
              );
            })();
            return;
          }
          reportModelConfigError(error, c);
        },
      },
    );
  };

  const editingCombo = comboFor(draft.channelId);
  const fallbackOptions = bindings
    .filter((binding) => binding.id !== editing && binding.enabled)
    .map((binding) => ({
      value: binding.id,
      label: binding.name,
      disabled: false,
    }));

  return (
    <section
      data-testid="model-capabilities-panel"
      className="flex flex-col gap-3"
    >
      <ModelConfigNotices enabled={enabled} />

      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-medium">{c.mcCapabilitiesTitle}</h2>
          <p className="text-muted-foreground text-xs">
            {c.mcCapabilitiesSubtitle}
          </p>
          {/* 能力级说明来自后端（如「沿用启动快照：保存后需重启才生效」）*/}
          {(spec?.notes ?? []).length > 0 && (
            <p
              className="text-muted-foreground text-[10px]"
              data-testid="mc-capability-notes"
            >
              {spec?.notes.join(" ")}
            </p>
          )}
        </div>
        {editing === null && channelOptions.length > 0 && (
          <Button
            size="sm"
            variant="outline"
            data-testid="mc-binding-new"
            onClick={startCreate}
          >
            {c.mcNewBinding}
          </Button>
        )}
      </div>

      <div className="flex flex-wrap gap-1" data-testid="mc-capability-tabs">
        {capabilities.map((item) => (
          <button
            key={item.name}
            type="button"
            data-testid={`mc-capability-tab-${item.name}`}
            onClick={() => handleCapabilityChange(item.name)}
            className={`rounded px-3 py-1.5 text-xs font-medium transition-colors ${
              activeCapability === item.name
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-muted"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>

      {editing !== null && (
        <div
          data-testid="mc-binding-form"
          className="flex flex-col gap-3 rounded-xl border p-3"
        >
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <McField label={c.mcChannel} testId="mc-field-binding-channel">
              <McSelect
                value={draft.channelId}
                onChange={(channelId) => {
                  const combo = comboFor(channelId);
                  updateDraft({
                    channelId,
                    params: combo ? initialParams(combo.params_schema) : {},
                  });
                }}
                options={channelOptions}
                disabled={editing !== "new"}
              />
            </McField>
            <McField
              label={c.mcBindingName}
              hint={isLlm ? c.mcBindingNameHint : undefined}
              testId="mc-field-binding-name"
            >
              <Input
                data-testid="mc-binding-name-input"
                className="h-7 text-xs"
                value={draft.name}
                onChange={(event) => updateDraft({ name: event.target.value })}
              />
            </McField>
            <McField
              label={c.mcUpstreamModel}
              hint={
                activeCapability === "tts" ? c.mcUpstreamVoiceHint : undefined
              }
              testId="mc-field-binding-model"
            >
              <Input
                data-testid="mc-binding-model-input"
                className="h-7 font-mono text-xs"
                value={draft.upstreamModel}
                onChange={(event) =>
                  updateDraft({ upstreamModel: event.target.value })
                }
              />
            </McField>
          </div>

          {editingCombo && (
            <ParamEditor
              schema={editingCombo.params_schema}
              value={draft.params}
              onChange={(params) => updateDraft({ params })}
            />
          )}

          <div className="flex flex-wrap items-center gap-4">
            <McToggle
              checked={draft.enabled}
              onChange={(enabled) => updateDraft({ enabled })}
              label={c.mcEnabled}
              testId="mc-binding-enabled-input"
            />
            {!isLlm && (
              <McToggle
                checked={draft.visibleToUsers}
                onChange={(visibleToUsers) => updateDraft({ visibleToUsers })}
                label={c.mcVisibleToUsers}
                testId="mc-binding-visible-input"
              />
            )}
            {isLlm && (
              <McToggle
                checked={draft.systemDefault}
                onChange={(systemDefault) => updateDraft({ systemDefault })}
                label={c.mcSystemDefault}
                testId="mc-binding-default-input"
              />
            )}
            {editing === "new" && (
              <McToggle
                checked={draft.probeFirst}
                onChange={(probeFirst) => updateDraft({ probeFirst })}
                label={c.mcProbeFirst}
                disabled={!draft.enabled}
                testId="mc-binding-probe-first"
              />
            )}
          </div>

          {isLlm && (
            <McField
              label={c.mcFallback}
              hint={c.mcFallbackHint}
              testId="mc-field-binding-fallback"
            >
              <McSelect
                value={draft.fallbackBindingId}
                onChange={(fallbackBindingId) =>
                  updateDraft({ fallbackBindingId })
                }
                options={[
                  { value: "", label: c.mcFallbackNone, disabled: false },
                  ...fallbackOptions,
                ]}
              />
            </McField>
          )}

          <div className="flex gap-2">
            <Button
              size="sm"
              data-testid="mc-binding-save"
              disabled={busy}
              onClick={handleSubmit}
            >
              {c.mcSave}
            </Button>
            <Button size="sm" variant="ghost" onClick={closeForm}>
              {c.mcCancel}
            </Button>
          </div>
        </div>
      )}

      {bindingsQuery.isLoading ? (
        <div className="text-muted-foreground rounded-xl border p-4 text-xs">
          {c.loading}
        </div>
      ) : bindingsQuery.error ? (
        <div className="flex items-center justify-center gap-2 rounded-xl border p-4 text-xs">
          <span className="text-muted-foreground">
            {consoleErrorMessage(bindingsQuery.error, c)}
          </span>
          <Button
            variant="outline"
            size="sm"
            onClick={() => bindingsQuery.refetch()}
          >
            {c.retry}
          </Button>
        </div>
      ) : bindings.length === 0 ? (
        <div
          data-testid="mc-bindings-empty"
          className="text-muted-foreground rounded-xl border p-4 text-xs"
        >
          {channelOptions.length > 0
            ? c.mcNoBindings
            : c.mcCapabilityUnavailable}
        </div>
      ) : (
        <div className="bg-card/60 overflow-hidden rounded-xl border">
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-muted-foreground border-b">
                <tr>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcPriority}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcBindingName}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcUpstreamModel}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcChannel}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcParams}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcProbe}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcEnabled}
                  </th>
                  {isLlm && (
                    <th className="px-3 py-2.5 text-left font-medium">
                      {c.mcFallback}
                    </th>
                  )}
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcActions}
                  </th>
                </tr>
              </thead>
              <tbody>
                {bindings.map((binding, index) => {
                  const summary = describeParams(binding);
                  return (
                    <tr
                      key={binding.id}
                      className="border-b last:border-0"
                      data-testid={`mc-binding-row-${binding.id}`}
                    >
                      <td className="px-3 py-2">
                        <div className="flex items-center gap-1">
                          <span className="w-4 text-center tabular-nums">
                            {index + 1}
                          </span>
                          <button
                            type="button"
                            aria-label={c.mcMoveUp}
                            data-testid={`mc-binding-up-${binding.id}`}
                            disabled={index === 0 || reorderMutation.isPending}
                            onClick={() => handleMove(index, -1)}
                          >
                            ↑
                          </button>
                          <button
                            type="button"
                            aria-label={c.mcMoveDown}
                            data-testid={`mc-binding-down-${binding.id}`}
                            disabled={
                              index === bindings.length - 1 ||
                              reorderMutation.isPending
                            }
                            onClick={() => handleMove(index, 1)}
                          >
                            ↓
                          </button>
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-col gap-1">
                          <span className="font-medium">{binding.name}</span>
                          <div className="flex flex-wrap gap-1">
                            {binding.is_system_default && (
                              <McBadge tone="info">{c.mcSystemDefault}</McBadge>
                            )}
                            {binding.unpriced && (
                              <McBadge tone="warn">{c.mcUnpriced}</McBadge>
                            )}
                            {binding.restart_required && (
                              <McBadge tone="warn">
                                {c.mcRestartRequired}
                              </McBadge>
                            )}
                            {summary.hidden && (
                              <McBadge>{c.mcHiddenFromUsers}</McBadge>
                            )}
                            {binding.channel_enabled === false && (
                              <McBadge tone="bad">
                                {c.mcChannelDisabled}
                              </McBadge>
                            )}
                          </div>
                        </div>
                      </td>
                      <td className="px-3 py-2 font-mono text-[10px]">
                        {binding.upstream_model}
                      </td>
                      <td className="px-3 py-2">
                        {binding.channel_name ?? "—"}
                      </td>
                      <td className="text-muted-foreground px-3 py-2 text-[10px]">
                        {summary.text || "—"}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-col items-start gap-1">
                          <McBadge
                            tone={
                              binding.probe_status === "pass"
                                ? "ok"
                                : binding.probe_status === "fail"
                                  ? "bad"
                                  : "neutral"
                            }
                          >
                            {binding.probe_status === "pass"
                              ? c.mcProbeStatusPass
                              : binding.probe_status === "fail"
                                ? c.mcProbeStatusFail
                                : c.mcProbeStatusUnverified}
                          </McBadge>
                          <div className="flex gap-2">
                            <button
                              type="button"
                              className="text-[10px] underline"
                              data-testid={`mc-binding-probe-${binding.id}`}
                              disabled={probeMutation.isPending}
                              onClick={() => handleProbe(binding, "connect")}
                            >
                              {c.mcProbeConnect}
                            </button>
                            <button
                              type="button"
                              className="text-[10px] underline"
                              data-testid={`mc-binding-generate-${binding.id}`}
                              disabled={probeMutation.isPending}
                              onClick={() => handleProbe(binding, "generate")}
                            >
                              {c.mcProbeGenerate}
                            </button>
                          </div>
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-col gap-1.5">
                          <input
                            type="checkbox"
                            className="size-3.5"
                            data-testid={`mc-binding-enabled-${binding.id}`}
                            aria-label={c.mcEnabled}
                            checked={binding.enabled}
                            disabled={patchMutation.isPending}
                            onChange={(event) =>
                              handleToggle(binding, event.target.checked)
                            }
                          />
                          {!isLlm && (
                            <McToggle
                              checked={binding.visible_to_users}
                              onChange={(visible) =>
                                patch(binding, { visible_to_users: visible })
                              }
                              label={c.mcVisibleToUsers}
                              disabled={patchMutation.isPending}
                              testId={`mc-binding-visible-${binding.id}`}
                            />
                          )}
                        </div>
                      </td>
                      {isLlm && (
                        <td className="px-3 py-2">
                          <McSelect
                            value={binding.fallback_binding_id ?? ""}
                            onChange={(fallbackBindingId) =>
                              patch(binding, {
                                fallback_binding_id: fallbackBindingId || null,
                              })
                            }
                            options={[
                              {
                                value: "",
                                label: c.mcFallbackNone,
                                disabled: false,
                              },
                              ...bindings
                                .filter(
                                  (other) =>
                                    other.id !== binding.id && other.enabled,
                                )
                                .map((other) => ({
                                  value: other.id,
                                  label: other.name,
                                  disabled: false,
                                })),
                            ]}
                          />
                        </td>
                      )}
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap gap-2">
                          <button
                            type="button"
                            className="text-[10px] underline"
                            data-testid={`mc-binding-edit-${binding.id}`}
                            onClick={() => startEdit(binding)}
                          >
                            {c.mcEdit}
                          </button>
                          {isLlm && !binding.is_system_default && (
                            <button
                              type="button"
                              className="text-[10px] underline"
                              data-testid={`mc-binding-default-${binding.id}`}
                              disabled={patchMutation.isPending}
                              onClick={() =>
                                patch(
                                  binding,
                                  { is_system_default: true },
                                  () => toast.success(c.mcSaved),
                                )
                              }
                            >
                              {c.mcSetSystemDefault}
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div className="rounded-xl border p-3" data-testid="mc-audit">
        <h3 className="text-xs font-medium">{c.mcAuditTitle}</h3>
        {auditQuery.data && (auditQuery.data.items ?? []).length > 0 ? (
          <ul className="mt-1.5 flex flex-col">
            {auditQuery.data.items.map((row) => (
              <li
                key={row.id}
                className="flex flex-wrap items-center gap-x-3 border-b py-1.5 last:border-0"
                data-testid={`mc-audit-${row.id}`}
              >
                <span className="text-muted-foreground w-40 shrink-0 font-mono text-[10px]">
                  {row.created_at
                    ? new Date(row.created_at).toLocaleString()
                    : "—"}
                </span>
                <span className="font-mono text-[10px]">{row.action}</span>
                <span className="text-muted-foreground text-[10px]">
                  {c.mcAuditActor} {row.actor || "—"}
                </span>
                <span className="text-[10px] break-all">
                  {auditSummary(row)}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-muted-foreground mt-1 text-[10px]">
            {c.mcAuditEmpty}
          </p>
        )}
      </div>
    </section>
  );
}
