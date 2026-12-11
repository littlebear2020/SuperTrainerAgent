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
import { formatCost, formatDateTime } from "@/core/console/format";
import { ModelConfigApiError } from "@/core/console/model-config/api";
import { EMPTY_FORMS } from "@/core/console/model-config/constants";
import {
  useAddModelChannelCredential,
  useCapabilityBindings,
  useChannelProbe,
  useDisableCapabilityBinding,
  useDisableModelChannel,
  useModelChannels,
  useModelConfigForms,
  usePatchCapabilityBinding,
  usePatchModelChannel,
  useProbeCapabilityBinding,
  useProbeModelChannel,
} from "@/core/console/model-config/hooks";
import {
  combosForChannel,
  describeParams,
} from "@/core/console/model-config/schema-form";
import type {
  ModelConfigAuditRow,
  ModelConfigBinding,
  ModelConfigCapability,
  ModelConfigChannel,
  ModelConfigCombo,
  ModelConfigForms,
  ModelConfigProbeResult,
  ModelCredentialCreateBody,
} from "@/core/console/model-config/types";
import { useI18n } from "@/core/i18n/hooks";

import { ConsoleAddModelDialog } from "./console-add-model-dialog";
import {
  channelKeyText,
  McBadge,
  McField,
  McLoadError,
  McSelect,
  ModelConfigNotices,
  reportModelConfigError,
} from "./console-model-config-form";

/** 同能力按优先级回退的能力：行上显示名次（对话 / 生图 / 生视频 / 语音合成不走回退链）。 */
const RANKED_CAPABILITIES: readonly ModelConfigCapability[] = [
  "search",
  "fetch",
  "asr",
  "ocr",
];
/** 运行时同能力最多尝试的条数：名次超过它的绑定不会被调用。 */
const RANK_LIMIT = 2;
/** 失败原因在卡片 / 行上最多显示多少字；全文放 title。 */
const DETAIL_MAX = 80;

type PricingSection = "model" | "media";

function isCode(error: unknown, code: string): error is ModelConfigApiError {
  return error instanceof ModelConfigApiError && error.code === code;
}

function truncate(text: string, max = DETAIL_MAX): string {
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

/**
 * ISO 时间串 → 毫秒；缺失或解析不了返回 null。
 *
 * 不带时区后缀的串按 UTC 解析：后端 `_now()` 写的就是 UTC，SQLite 读回来会丢掉时区后缀。
 */
function epoch(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const ms = Date.parse(/[zZ]|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`);
  return Number.isNaN(ms) ? null : ms;
}

/**
 * 账号级探活结论是否已过期：探活记录早于渠道或生效凭据的最后变更时间。
 *
 * 换了密钥、改了端点之后，旧的「连接正常 / 失败」都不再算数，按「未验证」渲染，等管理员重新探活。
 * 已知偏宽：改渠道名、调整排序、编辑凭据标签这类无关编辑也会抬高变更时间。
 */
function probeIsStale(
  record: ModelConfigAuditRow,
  channel: ModelConfigChannel,
): boolean {
  const probedAt = epoch(record.created_at);
  if (probedAt === null) return false;
  const changedAt = [
    epoch(channel.updated_at),
    ...channel.credentials
      .filter((item) => item.active)
      .map((item) => epoch(item.updated_at)),
  ].reduce<number>((latest, value) => Math.max(latest, value ?? 0), 0);
  return changedAt > probedAt;
}

/** 某渠道（协议族 × 预设）在某能力下的组合；组合已随后端登记变化消失时为 null。 */
function comboFor(
  forms: ModelConfigForms,
  channel: Pick<ModelConfigChannel, "protocol_family" | "preset">,
  capability: ModelConfigCapability,
): ModelConfigCombo | null {
  return (
    combosForChannel(forms, channel).find(
      (combo) => combo.capability === capability,
    ) ?? null
  );
}

/** 绑定在同能力「会生效」的绑定里按 priority 的名次（1 起）；自身不生效返回 null。 */
function rankOf(
  bindings: ModelConfigBinding[],
  binding: ModelConfigBinding,
): number | null {
  if (!binding.enabled || binding.channel_enabled === false) return null;
  const live = bindings
    .filter(
      (item) =>
        item.capability === binding.capability &&
        item.enabled &&
        item.channel_enabled !== false,
    )
    .sort(
      (left, right) =>
        left.priority - right.priority || left.id.localeCompare(right.id),
    );
  const index = live.findIndex((item) => item.id === binding.id);
  return index < 0 ? null : index + 1;
}

/** 未定价跳到定价管理的哪一节：对话模型在模型价目，其余能力在媒体价目。 */
function pricingSectionFor(capability: ModelConfigCapability): PricingSection {
  return capability === "llm" ? "model" : "media";
}

interface KeyForm {
  mode: "secret" | "env";
  secret: string;
  envVar: string;
}

/** 没有加密主密钥时只能走环境变量名（网关会拒绝加密来源）。 */
function newKeyForm(
  forms: ModelConfigForms,
  channel: ModelConfigChannel,
): KeyForm {
  return {
    mode: forms.master_key_configured ? "secret" : "env",
    secret: "",
    envVar:
      forms.presets.find((preset) => preset.name === channel.preset)
        ?.suggested_env_var ?? "",
  };
}

/** 面板持有的写操作：卡片与行只管渲染，写入统一在这里（同一把「在途」锁）。 */
interface PanelActions {
  toggleChannel: (channel: ModelConfigChannel, next: boolean) => Promise<void>;
  reprobe: (channel: ModelConfigChannel) => Promise<void>;
  saveKey: (
    channel: ModelConfigChannel,
    body: ModelCredentialCreateBody,
  ) => Promise<boolean>;
  saveEndpoint: (
    channel: ModelConfigChannel,
    baseUrl: string,
  ) => Promise<boolean>;
  toggleBinding: (binding: ModelConfigBinding, next: boolean) => Promise<void>;
  testBinding: (
    binding: ModelConfigBinding,
    combo: ModelConfigCombo | null,
  ) => Promise<void>;
  setDefault: (binding: ModelConfigBinding) => Promise<void>;
  setListed: (binding: ModelConfigBinding, listed: boolean) => Promise<void>;
}

interface Props {
  /** Whether the panel may render at all. Callers must gate on admin. */
  enabled: boolean;
  /** 「去调整顺序」：跳到高级配置 → 能力配置并选中该能力。 */
  onOpenCapabilities?: (capability: ModelConfigCapability) => void;
  /** 「去定价」：跳到高级配置 → 定价管理并选中对应的一节。 */
  onOpenPricing?: (section: PricingSection) => void;
}

/**
 * 「模型」页（管理员专用）：一个账号（渠道）一张卡片，卡片下按能力列出它的模型。
 *
 * - 账号级状态只对有免费探活的协议族（对话）显示，来源是该渠道审计流水里最新一条账号级探活；
 *   其余协议族没有不出钱的连通档，显示行级汇总。
 * - 行级「测试」是一次真实调用（验「这把 key + 这个端点 + 这个模型 id」），计费组合先确认。
 * - 停用 / 启用一律带读取时的 version；被网关拒绝时显示后端原话，回退引用要二次确认。
 */
export function ConsoleModelsPanel({
  enabled,
  onOpenCapabilities,
  onOpenPricing,
}: Props) {
  const { t } = useI18n();
  const c = t.console;
  const confirmDialog = useConfirm();

  const formsQuery = useModelConfigForms(enabled);
  const channelsQuery = useModelChannels(enabled);
  const bindingsQuery = useCapabilityBindings(undefined, enabled);

  const patchChannel = usePatchModelChannel();
  const disableChannel = useDisableModelChannel();
  const addCredential = useAddModelChannelCredential();
  const probeChannel = useProbeModelChannel();
  const patchBinding = usePatchCapabilityBinding();
  const disableBinding = useDisableCapabilityBinding();
  const probeBinding = useProbeCapabilityBinding();

  /** 向导：channelId 非空 = 从某张卡片点进来（跳过步骤 ①）。 */
  const [wizard, setWizard] = useState<{
    open: boolean;
    channelId: string | null;
  }>({ open: false, channelId: null });

  // 响应形状异常（如网关回了 {}）时按「空表单」处理，不让一个 undefined 炸掉整页
  const forms: ModelConfigForms = formsQuery.data
    ? { ...EMPTY_FORMS, ...formsQuery.data }
    : EMPTY_FORMS;
  const channels = channelsQuery.data?.channels ?? [];
  const bindings = bindingsQuery.data?.bindings ?? [];

  // 任何写请求在途都锁住其余的行内写：两个写各带各的 version，后到的要么撞乐观锁，要么盖掉先到的结果。
  // 列表重取在途也算：此刻行上的 version 还是旧的
  const busy =
    patchChannel.isPending ||
    disableChannel.isPending ||
    addCredential.isPending ||
    probeChannel.isPending ||
    patchBinding.isPending ||
    disableBinding.isPending ||
    probeBinding.isPending ||
    channelsQuery.isFetching ||
    bindingsQuery.isFetching;

  const refreshAll = () => {
    void bindingsQuery.refetch();
    void channelsQuery.refetch();
  };
  // 版本冲突（409）后刷新列表：否则列表里还是旧 version，再点一次还是 409
  const reportError = (error: unknown) =>
    reportModelConfigError(error, c, refreshAll);

  const reportProbe = (probe: ModelConfigProbeResult) => {
    if (!probe.ok) {
      toast.error(c.mcProbeFailed(probe.error ?? `HTTP ${probe.http_status}`));
      return;
    }
    const cost =
      probe.estimated_cost === null || probe.estimated_cost === undefined
        ? ""
        : ` ${c.mcProbeCost(formatCost(probe.estimated_cost, probe.estimated_cost_currency))}`;
    toast.success(`${c.mcProbePassed}${cost}`);
  };

  /** 停用 / 启用账号：其下绑定不再生效（行保持启用，恢复账号即恢复）；被生效的绑定当作回退目标时要先确认。 */
  const handleToggleChannel = async (
    channel: ModelConfigChannel,
    next: boolean,
  ) => {
    try {
      await patchChannel.mutateAsync({
        channelId: channel.id,
        body: { version: channel.version, enabled: next },
      });
      toast.success(c.mcSaved);
    } catch (error) {
      if (isCode(error, "fallback_in_use") && !next) {
        const confirmed = await confirmDialog(
          buildConfirmOptions(error.message, { variant: "destructive" }),
        );
        if (!confirmed) return;
        try {
          await disableChannel.mutateAsync({
            channelId: channel.id,
            version: channel.version,
            confirmFallback: true,
          });
          toast.success(c.mcSaved);
        } catch (retryError) {
          reportError(retryError);
        }
        return;
      }
      reportError(error);
    }
  };

  /** 账号级探活：只验端点 + key（免费），不验模型 id。 */
  const handleReprobe = async (channel: ModelConfigChannel) => {
    try {
      reportProbe(await probeChannel.mutateAsync(channel.id));
    } catch (error) {
      reportError(error);
    }
  };

  const handleSaveKey = async (
    channel: ModelConfigChannel,
    body: ModelCredentialCreateBody,
  ): Promise<boolean> => {
    try {
      await addCredential.mutateAsync({ channelId: channel.id, body });
      toast.success(c.mcSaved);
      return true;
    } catch (error) {
      reportError(error);
      return false;
    }
  };

  const handleSaveEndpoint = async (
    channel: ModelConfigChannel,
    baseUrl: string,
  ): Promise<boolean> => {
    try {
      await patchChannel.mutateAsync({
        channelId: channel.id,
        body: { version: channel.version, base_url: baseUrl.trim() || null },
      });
      toast.success(c.mcSaved);
      return true;
    } catch (error) {
      reportError(error);
      return false;
    }
  };

  /** 停用 / 启用一条绑定：被引用的对话模型、系统默认会被网关拒绝并把理由带回来；是别人的回退目标时要先确认。 */
  const handleToggleBinding = async (
    binding: ModelConfigBinding,
    next: boolean,
  ) => {
    const send = (version: number) =>
      next
        ? patchBinding.mutateAsync({
            bindingId: binding.id,
            body: { version, enabled: true },
          })
        : disableBinding.mutateAsync({ bindingId: binding.id, version });
    try {
      await send(binding.version);
      toast.success(c.mcSaved);
    } catch (error) {
      if (isCode(error, "version_conflict")) {
        // 乐观锁冲突：列表里还是旧 version，先刷新再按新 version 重试一次
        const fresh = await bindingsQuery.refetch();
        const current = fresh.data?.bindings.find(
          (item) => item.id === binding.id,
        );
        if (!current || current.version === binding.version) {
          reportError(error);
          return;
        }
        try {
          await send(current.version);
          toast.success(c.mcSaved);
        } catch (retryError) {
          reportError(retryError);
        }
        return;
      }
      if (isCode(error, "fallback_in_use") && !next) {
        const confirmed = await confirmDialog(
          buildConfirmOptions(error.message, { variant: "destructive" }),
        );
        if (!confirmed) return;
        try {
          await disableBinding.mutateAsync({
            bindingId: binding.id,
            version: binding.version,
            confirmFallback: true,
          });
          toast.success(c.mcSaved);
        } catch (retryError) {
          reportError(retryError);
        }
        return;
      }
      reportError(error);
    }
  };

  /** 行级「测试」：一次最小的真实调用，计费组合先说清楚。 */
  const handleTest = async (
    binding: ModelConfigBinding,
    combo: ModelConfigCombo | null,
  ) => {
    if (combo && !combo.unmetered) {
      const confirmed = await confirmDialog(
        buildConfirmOptions(c.mmTestCostConfirm(combo.notes.join("；"))),
      );
      if (!confirmed) return;
    }
    try {
      reportProbe(
        await probeBinding.mutateAsync({
          bindingId: binding.id,
          tier: "generate",
        }),
      );
    } catch (error) {
      reportError(error);
    }
  };

  const handleSetDefault = async (binding: ModelConfigBinding) => {
    const current = bindings.find(
      (item) => item.capability === "llm" && item.is_system_default,
    );
    const confirmed = await confirmDialog(
      buildConfirmOptions(
        c.mmSetDefaultConfirm(current?.name ?? "—", binding.name),
      ),
    );
    if (!confirmed) return;
    try {
      await patchBinding.mutateAsync({
        bindingId: binding.id,
        body: { version: binding.version, is_system_default: true },
      });
      toast.success(c.mcSaved);
    } catch (error) {
      reportError(error);
    }
  };

  const handleSetListed = async (
    binding: ModelConfigBinding,
    listed: boolean,
  ) => {
    try {
      await patchBinding.mutateAsync({
        bindingId: binding.id,
        body: { version: binding.version, visible_to_users: listed },
      });
      toast.success(c.mcSaved);
    } catch (error) {
      reportError(error);
    }
  };

  const actions: PanelActions = {
    toggleChannel: handleToggleChannel,
    reprobe: handleReprobe,
    saveKey: handleSaveKey,
    saveEndpoint: handleSaveEndpoint,
    toggleBinding: handleToggleBinding,
    testBinding: handleTest,
    setDefault: handleSetDefault,
    setListed: handleSetListed,
  };

  const loadError = formsQuery.isError
    ? formsQuery.error
    : channelsQuery.isError
      ? channelsQuery.error
      : bindingsQuery.isError
        ? bindingsQuery.error
        : null;

  if (loadError) {
    // 读不到列表时不能渲染成「还没有账号」的空态：管理员会以为该去新建一个
    return (
      <section data-testid="models-panel" className="flex flex-col gap-3">
        <ModelConfigNotices enabled={enabled} />
        <McLoadError
          testId="models-load-error"
          message={consoleErrorMessage(loadError, c)}
          onRetry={refreshAll}
        />
      </section>
    );
  }

  const openWizard = (channelId: string | null) =>
    setWizard({ open: true, channelId });

  return (
    <section data-testid="models-panel" className="flex flex-col gap-3">
      <ModelConfigNotices
        enabled={enabled}
        onOpenCapabilities={
          onOpenCapabilities ? () => onOpenCapabilities("llm") : undefined
        }
      />

      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-medium">{c.mmTitle}</h2>
          <p className="text-muted-foreground text-xs">{c.mmSubtitle}</p>
        </div>
        <Button
          size="sm"
          data-testid="models-add"
          disabled={!formsQuery.data}
          onClick={() => openWizard(null)}
        >
          {c.mmAddModel}
        </Button>
      </div>

      {channelsQuery.isLoading || bindingsQuery.isLoading ? (
        <div className="text-muted-foreground rounded-xl border p-4 text-xs">
          {c.loading}
        </div>
      ) : channels.length === 0 ? (
        <div
          data-testid="models-empty"
          className="flex flex-col items-start gap-2 rounded-xl border p-4 text-xs"
        >
          <p className="font-medium">{c.mmEmptyTitle}</p>
          <p className="text-muted-foreground">{c.mmEmptyHint}</p>
          <Button
            size="sm"
            data-testid="models-empty-add"
            onClick={() => openWizard(null)}
          >
            {c.mmAddModel}
          </Button>
        </div>
      ) : (
        channels.map((channel) => (
          <AccountCard
            key={channel.id}
            channel={channel}
            forms={forms}
            bindings={bindings}
            enabled={enabled}
            busy={busy}
            actions={actions}
            onAddModel={() => openWizard(channel.id)}
            onOpenCapabilities={onOpenCapabilities}
            onOpenPricing={onOpenPricing}
          />
        ))
      )}

      <ConsoleAddModelDialog
        open={wizard.open}
        channelId={wizard.channelId}
        onOpenChange={(open) => setWizard((prev) => ({ ...prev, open }))}
      />
    </section>
  );
}

interface CardProps {
  channel: ModelConfigChannel;
  forms: ModelConfigForms;
  /** 全部能力的绑定：卡片只渲染自己名下的，名次要在全局算。 */
  bindings: ModelConfigBinding[];
  enabled: boolean;
  busy: boolean;
  actions: PanelActions;
  onAddModel: () => void;
  onOpenCapabilities?: (capability: ModelConfigCapability) => void;
  onOpenPricing?: (section: PricingSection) => void;
}

/** 一个账号（渠道）一张卡片：厂商 · 能力、端点、密钥、账号级探活 + 展开区的模型行。 */
function AccountCard({
  channel,
  forms,
  bindings,
  enabled,
  busy,
  actions,
  onAddModel,
  onOpenCapabilities,
  onOpenPricing,
}: CardProps) {
  const { t } = useI18n();
  const c = t.console;
  const probeQuery = useChannelProbe(channel.id, enabled);
  const [collapsed, setCollapsed] = useState(false);
  const [keyForm, setKeyForm] = useState<KeyForm | null>(null);
  const [endpointDraft, setEndpointDraft] = useState<string | null>(null);

  const rows = bindings.filter((binding) => binding.channel_id === channel.id);
  const family = forms.protocol_families.find(
    (item) => item.name === channel.protocol_family,
  );
  const preset = forms.presets.find((item) => item.name === channel.preset);
  // 厂商标签：预设优先；渠道没挂预设（OpenAI 兼容网关之类）就退回协议族标签
  const vendor = preset?.label ?? family?.label ?? channel.protocol_family;
  // 能力标签：有绑定看绑定涉及的能力，没有就看这个协议族能建什么
  const capabilityLabels = forms.capabilities
    .filter((item) =>
      rows.length > 0
        ? rows.some((row) => row.capability === item.name)
        : (family?.capabilities ?? []).includes(item.name),
    )
    .map((item) => item.label);
  const title =
    capabilityLabels.length > 0
      ? `${vendor} · ${capabilityLabels.join(" / ")}`
      : vendor;

  const keyMissing =
    !channel.credentials.some((item) => item.active) &&
    channel.auth_style !== "none";
  const keyText = channelKeyText(channel, c);

  // 只有对话协议族有不出钱的账号级探活；其余协议族给行级汇总
  const channelProbeSupported = forms.channel_probe_families.includes(
    channel.protocol_family,
  );
  const record = probeQuery.data ?? null;
  // 换密钥 / 改端点之后旧的探活结论不再算数（见 probeIsStale）；没有生效凭据时同样不算数——
  // 停用 / 删除唯一密钥后 `changedAt` 落回渠道自己的变更时间，旧的「连接正常」会留在卡片上
  const stale =
    record !== null && (keyMissing || probeIsStale(record, channel));
  const detail = record?.detail ?? "";
  const passed = rows.filter((row) => row.probe_status === "pass").length;
  const failed = rows.filter((row) => row.probe_status === "fail").length;
  const summaryText =
    passed + failed > 0
      ? `${c.mmProbeByModel} · ${c.mmProbeSummary(passed, failed)}`
      : c.mmProbeByModel;
  const probeText = !channelProbeSupported
    ? summaryText
    : record === null || stale
      ? c.mmProbeUnverified
      : detail === ""
        ? c.mmProbeOk(
            record.duration_ms ?? 0,
            formatDateTime(record.created_at),
          )
        : `${truncate(detail)} · ${formatDateTime(record.created_at)}`;
  const probeTone =
    !channelProbeSupported || record === null || stale
      ? "text-muted-foreground"
      : detail === ""
        ? "text-emerald-600 dark:text-emerald-400"
        : "text-red-600 dark:text-red-400";

  const submitKey = async () => {
    if (!keyForm) return;
    const body: ModelCredentialCreateBody =
      keyForm.mode === "env"
        ? {
            source: "env",
            env_var: keyForm.envVar.trim(),
            label: "",
            activate: true,
          }
        : {
            source: "encrypted",
            secret: keyForm.secret,
            label: "",
            activate: true,
          };
    if (await actions.saveKey(channel, body)) {
      // 密钥值不留在任何 state 里
      setKeyForm(null);
    }
  };

  const submitEndpoint = async () => {
    if (endpointDraft === null) return;
    if (await actions.saveEndpoint(channel, endpointDraft)) {
      setEndpointDraft(null);
    }
  };

  // 能力分组的顺序跟着后端的能力清单走；清单里没有的能力（历史数据）排在后面
  const ordered = forms.capabilities
    .map((item) => item.name)
    .concat(
      [...new Set(rows.map((row) => row.capability))].filter(
        (name) => !forms.capabilities.some((item) => item.name === name),
      ),
    );
  const groups = ordered
    .map((capability) => ({
      capability,
      rows: rows
        .filter((row) => row.capability === capability)
        .sort(
          (left, right) =>
            left.priority - right.priority ||
            left.name.localeCompare(right.name),
        ),
    }))
    .filter((group) => group.rows.length > 0);
  const capabilityLabel = (capability: ModelConfigCapability) =>
    forms.capabilities.find((item) => item.name === capability)?.label ??
    capability;

  return (
    <div
      data-testid={`account-card-${channel.id}`}
      className="bg-card/60 rounded-xl border"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 p-3">
        <div className="flex min-w-0 flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="text-muted-foreground text-xs"
              aria-expanded={!collapsed}
              aria-label={collapsed ? c.mmExpand : c.mmCollapse}
              data-testid={`account-collapse-${channel.id}`}
              onClick={() => setCollapsed((prev) => !prev)}
            >
              {collapsed ? "▸" : "▾"}
            </button>
            <h3
              className="text-sm font-medium"
              data-testid={`account-title-${channel.id}`}
            >
              {title}
            </h3>
            <McBadge tone={channel.enabled ? "ok" : "bad"}>
              {channel.enabled ? c.mmAccountActive : c.mmAccountDisabled}
            </McBadge>
          </div>
          <p
            className="text-muted-foreground text-xs break-all"
            data-testid={`account-subtitle-${channel.id}`}
          >
            {channel.name} · {channel.base_url ?? c.mmNoEndpoint}
          </p>
          <p
            className={`text-xs ${keyMissing ? "text-red-600 dark:text-red-400" : "text-muted-foreground"}`}
            data-testid={`account-key-${channel.id}`}
          >
            {keyText}
          </p>
          <p
            className={`text-xs ${probeTone}`}
            data-testid={`account-probe-${channel.id}`}
            title={
              channelProbeSupported && !stale && record?.detail
                ? record.detail
                : undefined
            }
          >
            {probeText}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            data-testid={`account-add-${channel.id}`}
            disabled={busy || !channel.enabled}
            title={channel.enabled ? undefined : c.mmAddDisabledHint}
            onClick={onAddModel}
          >
            {c.mmAddModel}
          </Button>
          <Button
            size="sm"
            variant="outline"
            data-testid={`account-key-btn-${channel.id}`}
            disabled={busy}
            onClick={() => {
              setEndpointDraft(null);
              setKeyForm((prev) => (prev ? null : newKeyForm(forms, channel)));
            }}
          >
            {c.mmReplaceKey}
          </Button>
          <Button
            size="sm"
            variant="outline"
            data-testid={`account-endpoint-btn-${channel.id}`}
            disabled={busy}
            onClick={() => {
              setKeyForm(null);
              setEndpointDraft((prev) =>
                prev === null ? (channel.base_url ?? "") : null,
              );
            }}
          >
            {c.mmChangeEndpoint}
          </Button>
          {channelProbeSupported && (
            <Button
              size="sm"
              variant="outline"
              data-testid={`account-reprobe-${channel.id}`}
              disabled={busy}
              onClick={() => void actions.reprobe(channel)}
            >
              {c.mmReprobe}
            </Button>
          )}
          <button
            type="button"
            className="text-xs underline"
            data-testid={`account-toggle-${channel.id}`}
            disabled={busy}
            onClick={() =>
              void actions.toggleChannel(channel, !channel.enabled)
            }
          >
            {channel.enabled ? c.mmDisableAccount : c.mmEnableAccount}
          </button>
        </div>
      </div>

      {keyForm && (
        <div
          className="flex flex-wrap items-end gap-2 border-t px-3 py-2"
          data-testid={`account-key-form-${channel.id}`}
        >
          {forms.master_key_configured && (
            <McField
              label={c.mcCredentialSource}
              testId={`account-key-mode-${channel.id}`}
            >
              <McSelect
                aria-label={c.mcCredentialSource}
                value={keyForm.mode}
                onChange={(mode) =>
                  setKeyForm((prev) =>
                    prev
                      ? { ...prev, mode: mode === "env" ? "env" : "secret" }
                      : prev,
                  )
                }
                options={[
                  { value: "secret", label: c.mcSourceEncrypted },
                  { value: "env", label: c.mcSourceEnv },
                ]}
              />
            </McField>
          )}
          {keyForm.mode === "secret" ? (
            <McField label={c.mcCredentialSecret} hint={c.mcSecretNeverShown}>
              <Input
                type="password"
                className="h-7 w-56 text-xs"
                data-testid={`account-key-secret-${channel.id}`}
                value={keyForm.secret}
                onChange={(event) =>
                  setKeyForm((prev) =>
                    prev ? { ...prev, secret: event.target.value } : prev,
                  )
                }
              />
            </McField>
          ) : (
            <McField
              label={c.mcCredentialEnvVar}
              hint={c.mcCredentialEnvVarHint}
            >
              <Input
                className="h-7 w-56 font-mono text-xs"
                data-testid={`account-key-env-${channel.id}`}
                value={keyForm.envVar}
                onChange={(event) =>
                  setKeyForm((prev) =>
                    prev ? { ...prev, envVar: event.target.value } : prev,
                  )
                }
              />
            </McField>
          )}
          <Button
            size="sm"
            data-testid={`account-key-save-${channel.id}`}
            disabled={
              busy ||
              (keyForm.mode === "secret"
                ? keyForm.secret === ""
                : keyForm.envVar.trim() === "")
            }
            onClick={() => void submitKey()}
          >
            {c.mcSave}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            data-testid={`account-key-cancel-${channel.id}`}
            onClick={() => setKeyForm(null)}
          >
            {c.mcCancel}
          </Button>
        </div>
      )}

      {endpointDraft !== null && (
        <div
          className="flex flex-wrap items-end gap-2 border-t px-3 py-2"
          data-testid={`account-endpoint-form-${channel.id}`}
        >
          <McField label={c.mcBaseUrl}>
            <Input
              className="h-7 w-72 font-mono text-xs"
              data-testid={`account-endpoint-input-${channel.id}`}
              value={endpointDraft}
              onChange={(event) => setEndpointDraft(event.target.value)}
            />
          </McField>
          <Button
            size="sm"
            data-testid={`account-endpoint-save-${channel.id}`}
            disabled={busy}
            onClick={() => void submitEndpoint()}
          >
            {c.mcSave}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            data-testid={`account-endpoint-cancel-${channel.id}`}
            onClick={() => setEndpointDraft(null)}
          >
            {c.mcCancel}
          </Button>
        </div>
      )}

      {!collapsed &&
        (groups.length === 0 ? (
          <p className="text-muted-foreground border-t px-3 py-2 text-xs">
            {c.mmNoModels}
          </p>
        ) : (
          groups.map((group) => (
            <div
              key={group.capability}
              data-testid={`model-group-${channel.id}-${group.capability}`}
            >
              <h4 className="text-muted-foreground bg-muted/40 border-t px-3 py-1.5 text-[11px] font-medium">
                {capabilityLabel(group.capability)}
              </h4>
              {group.rows.map((binding) => (
                <ModelRow
                  key={binding.id}
                  binding={binding}
                  channel={channel}
                  forms={forms}
                  bindings={bindings}
                  busy={busy}
                  actions={actions}
                  onOpenCapabilities={onOpenCapabilities}
                  onOpenPricing={onOpenPricing}
                />
              ))}
            </div>
          ))
        ))}
    </div>
  );
}

interface RowProps {
  binding: ModelConfigBinding;
  channel: ModelConfigChannel;
  forms: ModelConfigForms;
  bindings: ModelConfigBinding[];
  busy: boolean;
  actions: PanelActions;
  onOpenCapabilities?: (capability: ModelConfigCapability) => void;
  onOpenPricing?: (section: PricingSection) => void;
}

/** 一条模型（绑定）：名称、徽标、参数摘要、名次与行级操作。 */
function ModelRow({
  binding,
  channel,
  forms,
  bindings,
  busy,
  actions,
  onOpenCapabilities,
  onOpenPricing,
}: RowProps) {
  const { t } = useI18n();
  const c = t.console;
  const combo = comboFor(forms, channel, binding.capability);
  const summary = describeParams(binding);
  const displayName =
    binding.capability === "llm" &&
    typeof binding.params.display_name === "string" &&
    binding.params.display_name !== ""
      ? binding.params.display_name
      : binding.name;
  const probe =
    binding.probe_status === "pass"
      ? { tone: "ok" as const, label: c.mcProbeStatusPass }
      : binding.probe_status === "fail"
        ? { tone: "bad" as const, label: c.mcProbeStatusFail }
        : { tone: "neutral" as const, label: c.mmProbeUnverified };
  const probeSupported = forms.probe_families.includes(
    binding.protocol_family ?? "",
  );
  const rank = RANKED_CAPABILITIES.includes(binding.capability)
    ? rankOf(bindings, binding)
    : null;
  const notCalled = rank !== null && rank > RANK_LIMIT;

  return (
    <div
      data-testid={`model-row-${binding.id}`}
      className="flex flex-wrap items-center gap-2 border-t px-3 py-2 text-xs"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium">{displayName}</span>
          {displayName !== binding.name && (
            <span className="text-muted-foreground text-[10px]">
              {binding.name}
            </span>
          )}
          <span className="text-muted-foreground font-mono text-[10px]">
            {binding.upstream_model}
          </span>
          {!binding.enabled && <McBadge>{c.mmBadgeDisabled}</McBadge>}
          {binding.channel_enabled === false && (
            <McBadge tone="bad">{c.mcChannelDisabled}</McBadge>
          )}
          <McBadge tone={probe.tone}>{probe.label}</McBadge>
          {binding.restart_required && (
            <McBadge tone="warn">{c.mmRestartRequired}</McBadge>
          )}
          {binding.is_system_default && (
            <McBadge tone="info">{c.mcSystemDefault}</McBadge>
          )}
          {binding.capability === "tts" && (
            <McBadge tone={binding.visible_to_users ? "ok" : "neutral"}>
              {binding.visible_to_users ? c.mmTtsListed : c.mmTtsUnlisted}
            </McBadge>
          )}
          {binding.unpriced && (
            <button
              type="button"
              className="flex items-center gap-1"
              data-testid={`model-unpriced-${binding.id}`}
              onClick={() =>
                onOpenPricing?.(pricingSectionFor(binding.capability))
              }
            >
              <McBadge tone="warn">{c.mcUnpriced}</McBadge>
              <span className="text-[10px] underline">{c.mmGoPricing}</span>
            </button>
          )}
        </div>
        {!summary.hidden && (
          <span className="text-muted-foreground text-[10px]">
            {summary.text}
          </span>
        )}
        {binding.probe_status === "fail" && binding.last_probe_error && (
          <span
            className="text-[10px] text-red-600 dark:text-red-400"
            title={binding.last_probe_error}
          >
            {truncate(binding.last_probe_error)}
          </span>
        )}
        {rank !== null && (
          <span
            data-testid={`model-rank-${binding.id}`}
            className={
              notCalled
                ? "text-[10px] text-amber-600 dark:text-amber-400"
                : "text-muted-foreground text-[10px]"
            }
          >
            {c.mmRank(rank)}
            {notCalled ? ` · ${c.mmRankNotCalled}` : ""}
            {notCalled && onOpenCapabilities && (
              <button
                type="button"
                className="ml-2 underline"
                data-testid={`model-order-${binding.id}`}
                onClick={() => onOpenCapabilities(binding.capability)}
              >
                {c.mmGoOrder}
              </button>
            )}
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {probeSupported ? (
          <button
            type="button"
            className="text-[10px] underline"
            data-testid={`model-test-${binding.id}`}
            disabled={busy}
            onClick={() => void actions.testBinding(binding, combo)}
          >
            {c.mmTest}
          </button>
        ) : (
          <span
            className="text-muted-foreground text-[10px]"
            data-testid={`model-test-unsupported-${binding.id}`}
          >
            {c.mmTestUnsupported}
          </span>
        )}
        {binding.capability === "llm" &&
          binding.enabled &&
          !binding.is_system_default && (
            <button
              type="button"
              className="text-[10px] underline"
              data-testid={`model-default-${binding.id}`}
              disabled={busy}
              onClick={() => void actions.setDefault(binding)}
            >
              {c.mmSetDefault}
            </button>
          )}
        {binding.capability === "tts" && (
          <button
            type="button"
            className="text-[10px] underline"
            data-testid={`model-list-${binding.id}`}
            disabled={busy}
            onClick={() =>
              void actions.setListed(binding, !binding.visible_to_users)
            }
          >
            {binding.visible_to_users ? c.mmUnlist : c.mmList}
          </button>
        )}
        <button
          type="button"
          className="text-[10px] underline"
          data-testid={`model-toggle-${binding.id}`}
          disabled={busy}
          onClick={() => void actions.toggleBinding(binding, !binding.enabled)}
        >
          {binding.enabled ? c.mmDisable : c.mmEnable}
        </button>
      </div>
    </div>
  );
}
