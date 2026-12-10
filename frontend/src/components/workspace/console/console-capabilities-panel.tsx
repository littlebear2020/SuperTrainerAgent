"use client";

import { useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  buildConfirmOptions,
  useConfirm,
} from "@/components/workspace/dialog-provider";
import { consoleErrorMessage } from "@/core/console/errors";
import { formatCost } from "@/core/console/format";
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
  CapabilityBindingPatchBody,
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
  McLoadError,
  McSelect,
  McToggle,
  ModelConfigNotices,
  ParamEditor,
  modelConfigErrorDetail,
  reportModelConfigError,
} from "./console-model-config-form";

/** 只有对话模型有「不出钱的只读端点」（`GET /models`）；搜索 / 抓取 / 识别 / 合成的探活都是一次最小的真实调用。 */
const hasFreeProbeTier = (capability: ModelConfigCapability): boolean =>
  capability === "llm";

/** 「探活通过」的提示：带了估算花费就一并报出来——真实调用档是真花钱的。花费按网关给的币种走 console 的格式化。 */
const probePassedMessage = (
  probe: ModelConfigProbeResult,
  passed: string,
  cost: (value: string) => string,
): string =>
  probe.estimated_cost !== null && probe.estimated_cost !== undefined
    ? `${passed} ${cost(formatCost(probe.estimated_cost, probe.estimated_cost_currency))}`
    : passed;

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
  channel_probe_families: [],
  probe_families: [],
  provider_slots: { image: [], video: [] },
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
  /** 表单会话号：每打开 / 关闭一次表单就 +1。「保存后探活」的回调是异步链，回来时靠它认出那张表单还在不在。 */
  const formSession = useRef(0);

  const formsQuery = useModelConfigForms(enabled);
  const channelsQuery = useModelChannels(enabled);
  const auditQuery = useModelConfigAudit(enabled);

  const [internalCapability, setInternalCapability] =
    useState<ModelConfigCapability>("llm");
  const activeCapability = capability ?? internalCapability;
  const handleCapabilityChange = (next: ModelConfigCapability) => {
    formSession.current += 1;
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
  // 编辑中的绑定已从列表消失（被另一位管理员改动后重取、或组合已不可用）：表单跟着关，
  // 不留一个「保存了没反应」的表单。「新建」态不对应列表里的任何一行，恒有效
  const editingId =
    editing === "new" ||
    (editing !== null &&
      (bindingsQuery.data === undefined ||
        bindings.some((binding) => binding.id === editing)))
      ? editing
      : null;
  const capabilities = forms.capabilities ?? [];
  const isLlm = activeCapability === "llm";
  const spec = capabilities.find((item) => item.name === activeCapability);
  // 任何写请求在途都锁住其余的行内写（启停 / 强制停用 / 探活 / 重排）：两个写各带各的 version，
  // 后到的那个要么撞乐观锁，要么把先到的结果盖掉。列表重取在途也算：此刻行上的 version 与 id 序列
  // 都还是旧的（写刚成功、另一条绑定可能刚被建出来），按旧数据发出去只会撞 409 / 422
  const busy =
    createMutation.isPending ||
    patchMutation.isPending ||
    disableMutation.isPending ||
    probeMutation.isPending ||
    reorderMutation.isPending ||
    bindingsQuery.isFetching;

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
  // 表单当前选的渠道在这个能力下的组合；null = 该组合已不可用（保存按钮禁用并说明原因）
  const editingCombo = comboFor(draft.channelId);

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
    openForm("new");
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
    openForm(binding.id);
  };

  const openForm = (next: "new" | string | null) => {
    formSession.current += 1;
    setEditing(next);
  };
  // 正在编辑的就是当前系统默认（列表里读到的，不看草稿）
  const isCurrentDefault =
    isLlm &&
    editingId !== "new" &&
    bindings.some(
      (binding) => binding.id === editingId && binding.is_system_default,
    );
  const closeForm = () => openForm(null);

  // 版本冲突（409）后刷新列表：否则列表里还是旧 version，用户再点一次还是 409
  const reportError = (error: unknown) =>
    reportModelConfigError(error, c, () => void bindingsQuery.refetch());

  const patch = (
    binding: ModelConfigBinding,
    body: Omit<CapabilityBindingPatchBody, "version">,
    onSuccess?: () => void,
  ) =>
    patchMutation.mutate(
      { bindingId: binding.id, body: { version: binding.version, ...body } },
      {
        onSuccess: () => {
          onSuccess?.();
        },
        onError: reportError,
      },
    );

  const handleSubmit = async () => {
    // 没有可用组合时保存按钮已禁用（见下方 editingCombo），这里只是兜底
    if (!editingCombo) return;
    const params = buildParams(editingCombo.params_schema, draft.params);
    const editable = {
      name: draft.name.trim(),
      upstream_model: draft.upstreamModel.trim(),
      params,
      visible_to_users: isLlm ? false : draft.visibleToUsers,
      // 系统默认必须是一条启用的绑定（后端会拒「停用的默认」）：表单里关掉「启用」时默认位不随保存提交。
      // 已经是默认的那条恒为 true：后端不允许直接摘掉默认（要先把默认改到另一条启用的绑定），
      // 表单里能取消勾选的话，取消再保存只会让整次保存连同其他修改一起被拒
      is_system_default:
        isLlm && (isCurrentDefault || (draft.systemDefault && draft.enabled)),
      fallback_binding_id:
        isLlm && draft.fallbackBindingId ? draft.fallbackBindingId : null,
    };

    // 「保存后探活」是一条异步链（建 → 探 → 启用）：回调回来时管理员可能已经切到别的能力、
    // 开了另一张表单——按会话号只关自己这一张，请求本身照常走完
    const session = formSession.current;
    const closeThisForm = () => {
      if (formSession.current === session) closeForm();
    };
    const saved = () => {
      toast.success(c.mcSaved);
      closeThisForm();
    };

    if (editingId !== "new") {
      const current = bindings.find((binding) => binding.id === editingId);
      if (!current) return;
      // 编辑只送可修改字段：渠道与能力建完后不可改，后端 BindingPatch 是 extra=forbid，
      // 多带一个 channel_id / capability 整个请求都会被拒
      const body: CapabilityBindingPatchBody = {
        version: current.version,
        ...editable,
        // 表单里的「启用」开关是可改的：不随保存提交的话，关掉再保存看起来成功了、实际没停
        enabled: draft.enabled,
      };
      patchMutation.mutate(
        { bindingId: current.id, body },
        { onSuccess: saved, onError: reportError },
      );
      return;
    }

    const create = {
      channel_id: draft.channelId,
      capability: activeCapability,
    };
    if (!draft.probeFirst || !draft.enabled) {
      // 不探活、或本来就保存为停用：直接建
      createMutation.mutate(
        { ...create, ...editable, enabled: draft.enabled },
        { onSuccess: saved, onError: reportError },
      );
      return;
    }

    // 「保存后探活，未通过则保持停用」：先停用建出来 → 探活 → 通过才启用。
    // 系统默认必须是一条启用的绑定：默认位不随创建落，等探活通过后在同一次保存里「启用 + 设为默认」。
    //
    // 这条链的每一步都 `await mutateAsync`，不能用 `mutate(..., { onSuccess })`：
    // query-core 的 MutationObserver 只在还有监听者（面板还挂着）时才调 per-call 回调，
    // 管理员在探活在途时切走页签，链会被静默掐断——留下一条「探活通过却仍停用、还零提示」的绑定。
    let created: ModelConfigBinding;
    try {
      created = await createMutation.mutateAsync({
        ...create,
        ...editable,
        is_system_default: false,
        enabled: false,
      });
    } catch (error) {
      reportError(error);
      return;
    }

    // 工具类能力没有不出钱的只读端点：探活只能是一次最小的真实调用（网关对它们的连通档直接拒绝）
    let probe: ModelConfigProbeResult | null = null;
    try {
      probe = await probeMutation.mutateAsync({
        bindingId: created.id,
        tier: hasFreeProbeTier(activeCapability) ? "connect" : "generate",
      });
    } catch (error) {
      if (
        !(
          error instanceof ModelConfigApiError &&
          error.code === "probe_unsupported"
        )
      ) {
        // 绑定已经建出来了（按停用）：说清楚，别只报探活的错、让人以为没保存再去建一条
        closeThisForm();
        toast.warning(
          c.mcProbeErrorKeptDisabled(modelConfigErrorDetail(error, c)),
        );
        return;
      }
      // 协议族还没接探针：不拦，无法判断就不替管理员做决定，照常启用
    }

    if (probe !== null && !probe.ok) {
      closeThisForm();
      toast.warning(
        c.mcProbeFirstFailed(probe.error ?? `HTTP ${probe.http_status}`),
      );
      return;
    }

    const body: CapabilityBindingPatchBody = draft.systemDefault
      ? { version: created.version, enabled: true, is_system_default: true }
      : { version: created.version, enabled: true };
    try {
      await patchMutation.mutateAsync({ bindingId: created.id, body });
    } catch (error) {
      // 绑定已经建出来了（按停用）：启用这一步失败不等于没保存，说清楚再去列表里启用
      closeThisForm();
      reportError(error);
      toast.warning(
        c.mcEnableFailedKeptDisabled(modelConfigErrorDetail(error, c)),
      );
      return;
    }
    if (probe === null) {
      saved();
      return;
    }
    closeThisForm();
    toast.success(probePassedMessage(probe, c.mcProbePassed, c.mcProbeCost));
  };

  const handleMove = (index: number, direction: -1 | 1) => {
    const orderedIds = movedId(bindings, index, direction);
    if (!orderedIds) return;
    reorderMutation.mutate(
      { capability: activeCapability, orderedIds },
      { onError: reportError },
    );
  };

  const reportProbe = (probe: ModelConfigProbeResult) => {
    if (probe.ok) {
      toast.success(probePassedMessage(probe, c.mcProbePassed, c.mcProbeCost));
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
        onSuccess: (result) => reportProbe(result),
        onError: reportError,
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
                { onError: reportError },
              );
            })();
            return;
          }
          reportError(error);
        },
      },
    );
  };

  /**
   * 回退目标候选：排除自身，以及「不生效」的绑定——自身停用或所属渠道已停用的绑定不进运行时
   * 名册，挂上去这条回退也不会生效。渠道状态用绑定行自带的 channel_enabled，不新增接口。
   * 当前已选中的值即使不生效也留着并标出原因：下拉里凭空少一项，管理员看不出这条回退为什么
   * 没生效（后端写入口只拦「新挂上 / 改成」，存量脏数据靠这里与物化层的提醒兜底）。
   */
  const fallbackOptionsFor = (selfId: string | null, currentId: string) =>
    bindings
      .filter((binding) => binding.id !== selfId)
      .flatMap((binding) => {
        const inactiveReason = !binding.enabled
          ? c.mcFallbackTargetInactive
          : binding.channel_enabled === false
            ? c.mcChannelDisabled
            : null;
        if (inactiveReason && binding.id !== currentId) return [];
        return [
          {
            value: binding.id,
            label: inactiveReason
              ? `${binding.name}（${inactiveReason}）`
              : binding.name,
            disabled: inactiveReason !== null,
          },
        ];
      });

  /** 探活状态的徽章颜色与文案一处定义，颜色与文字才不会错位。 */
  const probeMeta = (binding: ModelConfigBinding) => {
    if (binding.probe_status === "pass") {
      return { tone: "ok" as const, label: c.mcProbeStatusPass };
    }
    if (binding.probe_status === "fail") {
      return { tone: "bad" as const, label: c.mcProbeStatusFail };
    }
    return { tone: "neutral" as const, label: c.mcProbeStatusUnverified };
  };

  if (formsQuery.isError) {
    // 表单 schema 读不到就没有可渲染的能力页签与参数表单：给错误与重试，不渲染成「没有渠道」的空态
    return (
      <section
        data-testid="model-capabilities-panel"
        className="flex flex-col gap-3"
      >
        <ModelConfigNotices enabled={enabled} />
        <McLoadError
          testId="mc-forms-error"
          message={consoleErrorMessage(formsQuery.error, c)}
          onRetry={() => void formsQuery.refetch()}
        />
      </section>
    );
  }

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
        {editingId === null && channelOptions.length > 0 && (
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

      {editingId !== null && (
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
                disabled={editingId !== "new"}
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

          {/* 这个组合自带说明时逐条列出来（来自后端）：「无时间戳 / 无语速 / 单段 120 秒」这类限制要显式可见 */}
          {editingCombo && editingCombo.notes.length > 0 && (
            <ul
              className="text-muted-foreground list-disc space-y-0.5 pl-4 text-[10px]"
              data-testid="mc-combo-notes"
            >
              {editingCombo.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}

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
                checked={isCurrentDefault || draft.systemDefault}
                onChange={(systemDefault) => updateDraft({ systemDefault })}
                label={c.mcSystemDefault}
                disabled={isCurrentDefault || !draft.enabled}
                testId="mc-binding-default-input"
              />
            )}
            {editingId === "new" && (
              <>
                <McToggle
                  checked={draft.probeFirst}
                  onChange={(probeFirst) => updateDraft({ probeFirst })}
                  label={c.mcProbeFirst}
                  disabled={!draft.enabled}
                  testId="mc-binding-probe-first"
                />
                {/* 这类能力的探活是一次真实调用：先说清楚会产生费用 */}
                {!hasFreeProbeTier(activeCapability) && (
                  <p
                    className="text-muted-foreground text-[10px]"
                    data-testid="mc-binding-probe-first-paid"
                  >
                    {c.mcProbeFirstPaid}
                  </p>
                )}
              </>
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
                  ...fallbackOptionsFor(editingId, draft.fallbackBindingId),
                ]}
              />
            </McField>
          )}

          <div className="flex flex-col gap-2">
            <div className="flex gap-2">
              <Button
                size="sm"
                data-testid="mc-binding-save"
                disabled={busy || !editingCombo}
                onClick={handleSubmit}
              >
                {c.mcSave}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                data-testid="mc-binding-cancel"
                onClick={closeForm}
              >
                {c.mcCancel}
              </Button>
            </div>
            {/* 老绑定的组合随后端登记变化消失：保存必然被拒，明说原因而不是让按钮点了没反应 */}
            {!editingCombo && (
              <p
                data-testid="mc-combo-unavailable"
                className="text-[10px] text-amber-600 dark:text-amber-400"
              >
                {c.mcComboUnavailable}
              </p>
            )}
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
                            disabled={index === 0 || busy}
                            onClick={() => handleMove(index, -1)}
                          >
                            ↑
                          </button>
                          <button
                            type="button"
                            aria-label={c.mcMoveDown}
                            data-testid={`mc-binding-down-${binding.id}`}
                            disabled={index === bindings.length - 1 || busy}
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
                          <McBadge tone={probeMeta(binding).tone}>
                            {probeMeta(binding).label}
                          </McBadge>
                          <div className="flex gap-2">
                            {/* 连通 / 鉴权档只对对话模型存在：别的能力没有不出钱的只读端点 */}
                            {hasFreeProbeTier(activeCapability) && (
                              <button
                                type="button"
                                className="text-[10px] underline"
                                data-testid={`mc-binding-probe-${binding.id}`}
                                disabled={busy}
                                onClick={() => handleProbe(binding, "connect")}
                              >
                                {c.mcProbeConnect}
                              </button>
                            )}
                            <button
                              type="button"
                              className="text-[10px] underline"
                              data-testid={`mc-binding-generate-${binding.id}`}
                              disabled={busy}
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
                            disabled={busy}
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
                              disabled={busy}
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
                              ...fallbackOptionsFor(
                                binding.id,
                                binding.fallback_binding_id ?? "",
                              ),
                            ]}
                            disabled={busy}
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
                              // 后端拒绝「停用的默认」：停用的绑定先启用，才谈得上设为默认
                              disabled={busy || !binding.enabled}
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
        {auditQuery.isError ? (
          <McLoadError
            testId="mc-audit-error"
            message={consoleErrorMessage(auditQuery.error, c)}
            onRetry={() => void auditQuery.refetch()}
          />
        ) : auditQuery.data && (auditQuery.data.items ?? []).length > 0 ? (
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
