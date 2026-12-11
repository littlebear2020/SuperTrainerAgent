"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { consoleErrorMessage } from "@/core/console/errors";
import { useConsoleDataScope } from "@/core/console/hooks";
import {
  addModelChannelCredential,
  createCapabilityBinding,
  createModelChannel,
  disableModelChannel,
  ModelConfigApiError,
  patchCapabilityBinding,
  probeModelChannel,
} from "@/core/console/model-config/api";
import {
  useCapabilityBindings,
  useChannelModels,
  useModelChannels,
  useModelConfigForms,
} from "@/core/console/model-config/hooks";
import {
  buildParams,
  combosForChannel,
  initialParams,
  isEmptyValue,
  listSchemaFields,
} from "@/core/console/model-config/schema-form";
import type {
  CapabilityBindingCreateBody,
  ModelConfigBinding,
  ModelConfigCapability,
  ModelConfigChannel,
  ModelConfigCombo,
  ModelConfigForms,
  ModelConfigJsonSchema,
  ModelConfigProviderSlot,
  ModelCredentialCreateBody,
} from "@/core/console/model-config/types";
import { useI18n } from "@/core/i18n/hooks";

import {
  channelKeyText,
  McField,
  McLoadError,
  McSelect,
  McToggle,
  modelConfigErrorDetail,
  ParamEditor,
} from "./console-model-config-form";

/**
 * 探活撞 10 秒冷却后等多久再自动重试一次。
 *
 * 后端冷却 10 秒，留 0.5 秒余量——保存序列里探活排在建绑定之后，等得比冷却略长
 * 才不会把第二次也撞在冷却窗口里。
 */
export const PROBE_COOLDOWN_RETRY_MS = 10_500;

/** 后端对绑定名的长度上限（对话绑定另有「不含空白与斜杠」）。 */
const NAME_MAX = 64;

/** 后端对绑定参数 `display_name` 的长度上限。 */
const DISPLAY_NAME_MAX = 64;

/** 「新建一个账号」在复用单选里的取值（其余取值是渠道 id）。 */
const NEW_ACCOUNT = "new";

/** 同能力按优先级回退的能力：保存后提示排第几位。 */
const RANKED_CAPABILITIES: readonly ModelConfigCapability[] = [
  "search",
  "fetch",
  "asr",
  "ocr",
];

function isCode(error: unknown, code: string): boolean {
  return error instanceof ModelConfigApiError && error.code === code;
}

/** 上游模型 / 音色 id 里有没有空白：后端对非显示名组合一律 422，保存前先拦下。 */
function hasInnerSpace(value: string): boolean {
  return /\s/.test(value);
}

/**
 * 重发同一个请求体还会被拒：4xx 里除了会话 / 授权态（401 登录过期、403 权限或 CSRF 态）与
 * 暂时性拒绝（408 超时、429 限流），其余（422 校验、409 冲突、404 不存在……）都是确定性拒绝，
 * 结果页不该给一个注定失败的「重试失败项」。401 实际会被共享 fetch 包装重定向到登录页、
 * 到不了这里；仍一并排除，让判定不依赖调用方。
 */
function isFinalRejection(error: unknown): boolean {
  return (
    error instanceof ModelConfigApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 401 &&
    error.status !== 403 &&
    error.status !== 408 &&
    error.status !== 429
  );
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** base + suffix 不超过 64：超了就砍 base。 */
function withSuffix(base: string, suffix: string): string {
  const room = NAME_MAX - suffix.length;
  return `${base.slice(0, Math.max(room, 0))}${suffix}`;
}

/**
 * 对话注册名的清洗：空白与 `/` `\` 换成 `-`、截到 64。
 *
 * 自动名（模型 id）与手填名走同一个口径——后端 `_LLM_NAME_RE` 不接受空白与斜杠、长度上限 64。
 */
function sanitizeChatName(raw: string): string {
  return raw
    .trim()
    .replace(/[\s/\\]+/g, "-")
    .slice(0, NAME_MAX);
}

/**
 * 对话绑定的注册名：模型 id 清洗后与已有对话绑定或本次其他选中项重名 → 追加 `-{预设}`；
 * 仍重名 → `-2`、`-3`…
 */
function chatNameFor(
  id: string,
  reserved: Set<string>,
  preset: string | null,
): string {
  const base = sanitizeChatName(id);
  if (!reserved.has(base)) return base;
  const stem = preset ? withSuffix(base, `-${preset}`) : base;
  if (!reserved.has(stem)) return stem;
  for (let index = 2; index <= NAME_MAX; index += 1) {
    const candidate = withSuffix(stem, `-${index}`);
    if (!reserved.has(candidate)) return candidate;
  }
  return withSuffix(stem, `-${NAME_MAX}`);
}

function presetFor(forms: ModelConfigForms, name: string | null) {
  return forms.presets.find((item) => item.name === name) ?? null;
}

function familyFor(forms: ModelConfigForms, name: string) {
  return forms.protocol_families.find((item) => item.name === name) ?? null;
}

/** 步骤 ① 的一个「厂商 / 接入方式」选项：由 `forms` 推导，不硬编码厂商名。 */
interface VendorOption {
  key: string;
  protocol_family: string;
  preset: string | null;
  label: string;
  combo: ModelConfigCombo;
}

/**
 * 某能力下可选的接入方式。
 *
 * `combo.preset` 有值的每条组合是一个选项；为空的（任意预设）把该协议族登记的预设逐个展开，
 * 展开后与「预设 × 协议族」一一对应，账号才能带上厂商默认端点与鉴权方式。
 */
function vendorOptions(
  forms: ModelConfigForms,
  capability: ModelConfigCapability,
): VendorOption[] {
  const options: VendorOption[] = [];
  for (const combo of forms.combos) {
    if (combo.capability !== capability) continue;
    if (combo.preset !== null) {
      options.push({
        key: `${combo.protocol_family}|${combo.preset}`,
        protocol_family: combo.protocol_family,
        preset: combo.preset,
        label: combo.label,
        combo,
      });
      continue;
    }
    const presets = familyFor(forms, combo.protocol_family)?.presets ?? [];
    if (presets.length === 0) {
      options.push({
        key: `${combo.protocol_family}|`,
        protocol_family: combo.protocol_family,
        preset: null,
        label: combo.label,
        combo,
      });
      continue;
    }
    for (const name of presets) {
      const preset = presetFor(forms, name);
      options.push({
        key: `${combo.protocol_family}|${name}`,
        protocol_family: combo.protocol_family,
        preset: name,
        label: `${preset?.label ?? name} · ${combo.label}`,
        combo,
      });
    }
  }
  return options;
}

/** 能直接复用（给当前能力加模型）的已有账号：启用中、同协议族同预设、该能力有登记组合。 */
function reusableChannels(
  forms: ModelConfigForms,
  channels: ModelConfigChannel[],
  option: VendorOption,
): ModelConfigChannel[] {
  return channels.filter(
    (channel) =>
      channel.enabled &&
      channel.protocol_family === option.protocol_family &&
      channel.preset === option.preset &&
      combosForChannel(forms, channel).some(
        (combo) => combo.capability === option.combo.capability,
      ),
  );
}

/** 账号自动命名：预设-能力（如 `qihu-llm` / `ddg-search`）。 */
function autoAccountName(
  option: VendorOption,
  capability: ModelConfigCapability,
): string {
  return `${option.preset ?? option.protocol_family}-${capability}`;
}

/** 必填参数的裁剪子 schema：只留必填字段（槽位选择器顶掉的 `provider` 不算）。 */
function requiredSchema(
  combo: ModelConfigCombo | null,
  withSlots: boolean,
): ModelConfigJsonSchema {
  const schema = combo?.params_schema ?? {};
  const declared = schema.properties ?? {};
  const required = (
    Array.isArray(schema.required) ? schema.required : []
  ).filter((name) => !(withSlots && name === "provider"));
  const properties: Record<string, ModelConfigJsonSchema> = {};
  for (const name of required) {
    const prop = declared[name];
    if (prop !== undefined) properties[name] = prop;
  }
  return { type: "object", properties, required, additionalProperties: false };
}

/**
 * 高级选项的子 schema：去掉有专门控件的字段（显示名 / 可见档位 / 槽位 provider）
 * 与全部必填字段（必填参数已在上面单独渲染），其余原样交给 `ParamEditor`。
 */
function advancedSchema(
  combo: ModelConfigCombo | null,
  withSlots: boolean,
): ModelConfigJsonSchema {
  const schema = combo?.params_schema ?? {};
  const required = new Set(
    Array.isArray(schema.required) ? schema.required : [],
  );
  const properties: Record<string, ModelConfigJsonSchema> = {};
  for (const [name, prop] of Object.entries(schema.properties ?? {})) {
    if (required.has(name)) continue;
    if (name === "display_name" || name === "modes") continue;
    if (name === "provider" && withSlots) continue;
    properties[name] = prop;
  }
  return { ...schema, properties, required: [] };
}

/** 对话组合的可见档位候选（schema 里 `modes` 的 enum）。 */
function modeOptionsFor(combo: ModelConfigCombo | null): string[] {
  if (combo === null) return [];
  const field = listSchemaFields(combo.params_schema).find(
    (item) => item.name === "modes",
  );
  return field?.options ?? [];
}

/** 生图 / 生视频才有槽位选择器，其余能力没有。 */
function slotsFor(
  forms: ModelConfigForms,
  capability: ModelConfigCapability,
): ModelConfigProviderSlot[] {
  if (capability === "image") return forms.provider_slots.image;
  if (capability === "video") return forms.provider_slots.video;
  return [];
}

/** 某绑定在同能力启用绑定里的名次（按 priority，再按 id 稳定排序）。 */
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

// ── 向导外壳 ────────────────────────────────────────────────────────────────

/**
 * 添加模型的两步向导：① 账号（端点 + 密钥，可复用同厂商的已有账号）→ ② 模型。
 *
 * `channelId` 非空 = 从某个账号卡片进来，跳过步骤 ① 直接给这个账号加模型。
 * 写成后一个 key 的子组件：换账号时整份表单状态重置，不带着上一个账号的草稿。
 */
export function ConsoleAddModelDialog({
  open,
  channelId,
  onOpenChange,
}: {
  open: boolean;
  channelId: string | null;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const c = t.console;
  // 步骤里的「在途 / 待处理」：保存序列在途、或账号已建好但密钥没存上时，Esc 与点遮罩
  // 关不掉向导（口径同重置密码弹窗）——中途关掉，管理员以为取消了，后台却还在探活、启用。
  const [dismissBlocked, setDismissBlocked] = useState(false);
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && dismissBlocked) return;
        onOpenChange(next);
      }}
    >
      <DialogContent
        data-testid="add-model-dialog"
        showCloseButton={false}
        className="max-h-[90vh] overflow-y-auto sm:max-w-2xl"
      >
        <DialogHeader>
          <DialogTitle>{c.mwTitle}</DialogTitle>
          <DialogDescription>{c.mwSubtitle}</DialogDescription>
        </DialogHeader>
        {open ? (
          <AddModelWizard
            key={channelId ?? "account"}
            channelId={channelId}
            onClose={() => onOpenChange(false)}
            onBlockedChange={setDismissBlocked}
          />
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function AddModelWizard({
  channelId,
  onClose,
  onBlockedChange,
}: {
  channelId: string | null;
  onClose: () => void;
  /** 步骤把自己的「在途 / 待处理」状态报给外壳，外壳据此拦住 Esc 与点遮罩。 */
  onBlockedChange: (blocked: boolean) => void;
}) {
  const { t } = useI18n();
  const c = t.console;
  const scope = useConsoleDataScope();
  const queryClient = useQueryClient();
  const formsQuery = useModelConfigForms(true);
  const channelsQuery = useModelChannels(true);
  const bindingsQuery = useCapabilityBindings(undefined, true);

  const [accountId, setAccountId] = useState<string | null>(channelId);
  const [snapshot, setSnapshot] = useState<ModelConfigChannel | null>(null);
  const [createdByWizard, setCreatedByWizard] = useState(false);
  // 步骤 ① 选的能力：步骤 ② 默认停在它上面。账号的协议族支持多能力时尤其要紧——
  // 选「生视频」进来，步骤 ② 不该落回账号的第一个能力「生图」。
  const [step1Capability, setStep1Capability] =
    useState<ModelConfigCapability | null>(null);

  // 写入直接打 api（保存序列要按顺序做「建 → 探活 → 启用」，mutation 的 onSuccess 时机不够用），
  // 成功后统一失效 model-config 命名空间，与 hooks 里的写入出口同一口径。
  const invalidate = () => {
    void queryClient.invalidateQueries({
      queryKey: ["console", scope, "model-config"],
    });
  };
  const refetchBindings = async (): Promise<ModelConfigBinding[]> =>
    (await bindingsQuery.refetch()).data?.bindings ?? [];

  if (formsQuery.isError || channelsQuery.isError || bindingsQuery.isError) {
    const error =
      formsQuery.error ?? channelsQuery.error ?? bindingsQuery.error;
    return (
      <McLoadError
        message={consoleErrorMessage(error, c)}
        onRetry={() => {
          void formsQuery.refetch();
          void channelsQuery.refetch();
          void bindingsQuery.refetch();
        }}
        testId="wizard-load-error"
      />
    );
  }

  const forms = formsQuery.data;
  const channels = channelsQuery.data?.channels ?? [];
  const bindings = bindingsQuery.data?.bindings ?? [];
  const ready =
    forms !== undefined &&
    channelsQuery.data !== undefined &&
    bindingsQuery.data !== undefined;
  const account =
    accountId === null
      ? null
      : (channels.find((item) => item.id === accountId) ?? snapshot);
  const step = accountId === null ? "account" : "models";

  return (
    <div className="flex flex-col gap-4">
      <ol className="flex items-center gap-3 text-xs">
        <li
          data-testid="wizard-step-account"
          data-active={step === "account" ? "true" : "false"}
          className={
            step === "account"
              ? "text-foreground font-medium"
              : "text-muted-foreground"
          }
        >
          ① {c.mwStepAccount}
        </li>
        <li
          data-testid="wizard-step-models"
          data-active={step === "models" ? "true" : "false"}
          className={
            step === "models"
              ? "text-foreground font-medium"
              : "text-muted-foreground"
          }
        >
          ② {c.mwStepModels}
        </li>
      </ol>
      {!ready || forms === undefined ? (
        <p className="text-muted-foreground text-xs">{c.loading}</p>
      ) : step === "account" ? (
        <AccountStep
          forms={forms}
          channels={channels}
          invalidate={invalidate}
          onClose={onClose}
          onBlockedChange={onBlockedChange}
          onReady={(channel, created, capability) => {
            setSnapshot(channel);
            setCreatedByWizard(created);
            setStep1Capability(capability);
            setAccountId(channel.id);
          }}
        />
      ) : account === null ? (
        // 账号列表已经回来了、却没有这个账号（被删了 / 当前范围看不到）：给说法和回步骤 ① 的入口，
        // 不能停在「加载中」——那是个永远等不到的状态
        <div className="flex flex-col items-start gap-3">
          <p
            data-testid="wizard-account-missing"
            className="text-xs text-red-600 dark:text-red-400"
          >
            {c.mwAccountMissing}
          </p>
          <Button
            variant="outline"
            data-testid="wizard-back-to-account"
            onClick={() => setAccountId(null)}
          >
            {c.mwBackToAccount}
          </Button>
        </div>
      ) : (
        <ModelsStep
          key={account.id}
          account={account}
          forms={forms}
          bindings={bindings}
          createdByWizard={createdByWizard}
          initialCapability={step1Capability}
          refetchBindings={refetchBindings}
          invalidate={invalidate}
          onClose={onClose}
          onBlockedChange={onBlockedChange}
        />
      )}
    </div>
  );
}

// ── 步骤 ①：账号 ────────────────────────────────────────────────────────────

interface Draft {
  capability: ModelConfigCapability;
  vendorKey: string;
  reuse: string;
  endpoint: string;
  keyMode: "secret" | "env";
  envVar: string;
  authStyle: string;
}

function defaultCapability(forms: ModelConfigForms): ModelConfigCapability {
  return forms.capabilities.some((item) => item.name === "llm")
    ? "llm"
    : (forms.capabilities[0]?.name ?? "llm");
}

function defaultDraft(
  forms: ModelConfigForms,
  channels: ModelConfigChannel[],
  capability: ModelConfigCapability,
  vendorKey?: string,
): Draft {
  const options = vendorOptions(forms, capability);
  const option =
    options.find((item) => item.key === vendorKey) ?? options[0] ?? null;
  const reusable = option ? reusableChannels(forms, channels, option) : [];
  const preset = option ? presetFor(forms, option.preset) : null;
  return {
    capability,
    vendorKey: option?.key ?? "",
    reuse: reusable[0]?.id ?? NEW_ACCOUNT,
    endpoint: preset?.default_base_url ?? "",
    keyMode: forms.master_key_configured ? "secret" : "env",
    envVar: preset?.suggested_env_var ?? "",
    authStyle: "",
  };
}

function AccountStep({
  forms,
  channels,
  invalidate,
  onClose,
  onBlockedChange,
  onReady,
}: {
  forms: ModelConfigForms;
  channels: ModelConfigChannel[];
  invalidate: () => void;
  onClose: () => void;
  onBlockedChange: (blocked: boolean) => void;
  onReady: (
    channel: ModelConfigChannel,
    created: boolean,
    capability: ModelConfigCapability,
  ) => void;
}) {
  const { t } = useI18n();
  const c = t.console;
  const [draft, setDraft] = useState<Draft>(() =>
    defaultDraft(forms, channels, defaultCapability(forms)),
  );
  const [accountName, setAccountName] = useState("");
  const [authHeaderName, setAuthHeaderName] = useState("");
  const [secret, setSecret] = useState("");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<{
    channel: ModelConfigChannel;
    body: ModelCredentialCreateBody;
    reason: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [focusTick, setFocusTick] = useState(0);
  const busyRef = useRef(false);
  const nameRef = useRef<HTMLInputElement>(null);

  // 撞名后展开「高级选项」并把焦点放到「账号名称」——同一批状态更新后输入框才在 DOM 里
  useEffect(() => {
    if (focusTick > 0) nameRef.current?.focus();
  }, [focusTick]);

  // 在途、或账号已建好但密钥没存上时，不给 Esc / 点遮罩关闭（见外壳的 dismissBlocked）
  useEffect(() => {
    onBlockedChange(busy || pending !== null);
    return () => onBlockedChange(false);
  }, [busy, pending, onBlockedChange]);

  const options = vendorOptions(forms, draft.capability);
  const option = options.find((item) => item.key === draft.vendorKey) ?? null;
  const preset = option ? presetFor(forms, option.preset) : null;
  const reusable = option ? reusableChannels(forms, channels, option) : [];
  const reuse = reusable.some((item) => item.id === draft.reuse)
    ? draft.reuse
    : NEW_ACCOUNT;
  // 空串 = 没手动改过鉴权方式，跟着预设走
  const authStyle =
    draft.authStyle !== "" ? draft.authStyle : (preset?.auth_style ?? "bearer");
  const keyRequired = authStyle !== "none";
  const keyMode = forms.master_key_configured ? draft.keyMode : "env";
  // 端点必填：鉴权方式要带密钥（没有端点就无处可发）、预设没给默认端点、
  // 或该协议族要在渠道行上探活——只有「不用密钥也不探活」的接入方式可以留空
  const endpointRequired =
    authStyle !== "none" ||
    (preset?.default_base_url ?? null) !== null ||
    (option !== null &&
      forms.channel_probe_families.includes(option.protocol_family));
  const autoName = option ? autoAccountName(option, draft.capability) : "";
  const notes = [
    ...(option?.combo.notes ?? []),
    ...(forms.capabilities.find((item) => item.name === draft.capability)
      ?.notes ?? []),
  ];

  const resetDraft = (next: Draft) => {
    setDraft(next);
    setAccountName("");
    setAuthHeaderName("");
    setSecret("");
    setError(null);
  };

  const submit = async () => {
    if (busyRef.current || option === null) return;
    if (reuse !== NEW_ACCOUNT) {
      const channel = reusable.find((item) => item.id === reuse);
      if (channel) onReady(channel, false, draft.capability);
      return;
    }
    const endpoint = draft.endpoint.trim();
    if (endpointRequired && endpoint === "") {
      setError(c.mwEndpointRequired);
      return;
    }
    const keyBody: ModelCredentialCreateBody | null = !keyRequired
      ? null
      : keyMode === "secret"
        ? {
            source: "encrypted",
            secret: secret.trim(),
            label: "",
            activate: true,
          }
        : {
            source: "env",
            env_var: draft.envVar.trim(),
            label: "",
            activate: true,
          };
    if (keyBody?.source === "encrypted" && (keyBody.secret ?? "") === "") {
      setError(c.mwApiKeyRequired);
      return;
    }
    if (keyBody?.source === "env" && (keyBody.env_var ?? "") === "") {
      setError(c.mwEnvVarRequired);
      return;
    }
    const header = authStyle === "header" ? authHeaderName.trim() : "";
    if (authStyle === "header" && header === "") {
      setError(c.mwAuthHeaderRequired);
      return;
    }

    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const custom = accountName.trim();
      const names =
        custom !== ""
          ? [custom]
          : [
              autoName,
              `${autoName}-2`,
              `${autoName}-3`,
              `${autoName}-4`,
              `${autoName}-5`,
            ];
      let created: ModelConfigChannel | null = null;
      let lastError: unknown = null;
      for (const name of names) {
        try {
          created = await createModelChannel({
            name,
            protocol_family: option.protocol_family,
            base_url: endpoint === "" ? null : endpoint,
            auth_style: authStyle,
            preset: option.preset,
            enabled: true,
            extra_json: header === "" ? {} : { auth_header_name: header },
            sort_order: 0,
          });
          break;
        } catch (createError) {
          lastError = createError;
          if (!isCode(createError, "name_taken")) break;
        }
      }
      if (created === null) {
        setError(modelConfigErrorDetail(lastError, c));
        if (isCode(lastError, "name_taken")) {
          setAdvancedOpen(true);
          setFocusTick((tick) => tick + 1);
        }
        return;
      }
      invalidate();
      if (keyBody === null) {
        onReady(created, true, draft.capability);
        return;
      }
      try {
        await addModelChannelCredential(created.id, keyBody);
        invalidate();
        onReady(created, true, draft.capability);
      } catch (keyError) {
        // 账号建好了、密钥没存上：留在 ① 给「重试保存密钥 / 停用这个账号」
        setPending({
          channel: created,
          body: keyBody,
          reason: modelConfigErrorDetail(keyError, c),
        });
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  const retryKey = async () => {
    if (busyRef.current || pending === null) return;
    busyRef.current = true;
    setBusy(true);
    try {
      await addModelChannelCredential(pending.channel.id, pending.body);
      invalidate();
      onReady(pending.channel, true, draft.capability);
    } catch (keyError) {
      setPending({
        ...pending,
        reason: modelConfigErrorDetail(keyError, c),
      });
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  const disablePending = async () => {
    if (busyRef.current || pending === null) return;
    busyRef.current = true;
    setBusy(true);
    try {
      await disableModelChannel(
        pending.channel.id,
        pending.channel.version,
        false,
      );
      invalidate();
      onClose();
    } catch (disableError) {
      setPending({
        ...pending,
        reason: modelConfigErrorDetail(disableError, c),
      });
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  if (pending !== null) {
    // 账号已经启用、只是没密钥：只有两条出路——把密钥存上，或把它停用掉。
    // 不给「取消」：取消会留下一个启用着但没有密钥的账号。
    return (
      <div className="flex flex-col gap-3">
        <p
          data-testid="wizard-key-error"
          className="text-xs text-red-600 dark:text-red-400"
        >
          {c.mwAccountCreatedKeyFailed(pending.reason)}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button
            data-testid="wizard-retry-key"
            disabled={busy}
            onClick={() => void retryKey()}
          >
            {c.mwRetryKey}
          </Button>
          <Button
            variant="outline"
            data-testid="wizard-disable-account"
            disabled={busy}
            onClick={() => void disablePending()}
          >
            {c.mwDisableAccount}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <McField label={c.mwCapability} testId="wizard-capability-field">
        <McSelect
          testId="wizard-capability"
          aria-label={c.mwCapability}
          value={draft.capability}
          onChange={(value) =>
            resetDraft(
              defaultDraft(forms, channels, value as ModelConfigCapability),
            )
          }
          options={forms.capabilities.map((item) => ({
            value: item.name,
            label: item.label,
          }))}
        />
      </McField>

      {option === null ? (
        <p
          data-testid="wizard-no-vendor"
          className="text-muted-foreground text-xs"
        >
          {c.mwNoVendor}
        </p>
      ) : (
        <>
          <McField label={c.mwVendor} testId="wizard-vendor-field">
            <McSelect
              testId="wizard-vendor"
              aria-label={c.mwVendor}
              value={draft.vendorKey}
              onChange={(value) =>
                resetDraft(
                  defaultDraft(forms, channels, draft.capability, value),
                )
              }
              options={options.map((item) => ({
                value: item.key,
                label: item.label,
              }))}
            />
          </McField>

          {notes.length > 0 ? (
            <ul className="text-muted-foreground list-disc pl-4 text-[11px]">
              {notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          ) : null}

          {reusable.length > 0 ? (
            <div className="flex flex-col gap-1.5 text-xs">
              {reusable.map((channel) => (
                <label key={channel.id} className="flex items-center gap-1.5">
                  <input
                    type="radio"
                    name="wizard-reuse"
                    data-testid={`wizard-reuse-${channel.id}`}
                    className="size-3.5"
                    checked={reuse === channel.id}
                    onChange={() =>
                      setDraft((prev) => ({ ...prev, reuse: channel.id }))
                    }
                  />
                  {c.mwReuseOption(channel.name, channelKeyText(channel, c))}
                </label>
              ))}
              <label className="flex items-center gap-1.5">
                <input
                  type="radio"
                  name="wizard-reuse"
                  data-testid="wizard-new-account"
                  className="size-3.5"
                  checked={reuse === NEW_ACCOUNT}
                  onChange={() =>
                    setDraft((prev) => ({ ...prev, reuse: NEW_ACCOUNT }))
                  }
                />
                {c.mwNewAccount}
              </label>
            </div>
          ) : null}

          {reuse === NEW_ACCOUNT ? (
            <>
              <McField
                label={c.mwEndpoint}
                hint={endpointRequired ? undefined : c.mwEndpointOptional}
                testId="wizard-endpoint-field"
              >
                <Input
                  data-testid="wizard-endpoint"
                  className="h-8 text-xs"
                  value={draft.endpoint}
                  onChange={(event) =>
                    setDraft((prev) => ({
                      ...prev,
                      endpoint: event.target.value,
                    }))
                  }
                />
              </McField>
              {!keyRequired ? (
                <p
                  data-testid="wizard-no-key"
                  className="text-muted-foreground text-xs"
                >
                  {c.mwNoKeyNeeded}
                </p>
              ) : keyMode === "secret" ? (
                <McField
                  label={c.mwApiKey}
                  hint={c.mcSecretNeverShown}
                  testId="wizard-secret-field"
                >
                  <Input
                    data-testid="wizard-secret"
                    type="password"
                    className="h-8 text-xs"
                    value={secret}
                    onChange={(event) => setSecret(event.target.value)}
                  />
                </McField>
              ) : (
                <McField
                  label={c.mwEnvVar}
                  hint={
                    forms.master_key_configured ? undefined : c.mwNoMasterKey
                  }
                  testId="wizard-env-field"
                >
                  <Input
                    data-testid="wizard-env"
                    className="h-8 text-xs"
                    value={draft.envVar}
                    onChange={(event) =>
                      setDraft((prev) => ({
                        ...prev,
                        envVar: event.target.value,
                      }))
                    }
                  />
                </McField>
              )}

              <div className="flex flex-col gap-2">
                <button
                  type="button"
                  data-testid="wizard-advanced"
                  className="text-muted-foreground w-fit cursor-pointer text-xs underline"
                  onClick={() => setAdvancedOpen((open) => !open)}
                >
                  {c.mwAdvanced}
                </button>
                {advancedOpen ? (
                  <div className="flex flex-col gap-3 rounded-lg border p-3">
                    <McField
                      label={c.mwAccountName}
                      hint={c.mwAccountNameHint(autoName)}
                      testId="wizard-account-name-field"
                    >
                      <Input
                        ref={nameRef}
                        data-testid="wizard-account-name"
                        className="h-8 text-xs"
                        value={accountName}
                        onChange={(event) => setAccountName(event.target.value)}
                      />
                    </McField>
                    {keyRequired && forms.master_key_configured ? (
                      <McField
                        label={c.mwKeyMode}
                        testId="wizard-key-mode-field"
                      >
                        <McSelect
                          testId="wizard-key-mode"
                          aria-label={c.mwKeyMode}
                          value={keyMode}
                          onChange={(value) =>
                            setDraft((prev) => ({
                              ...prev,
                              keyMode: value === "env" ? "env" : "secret",
                            }))
                          }
                          options={[
                            { value: "secret", label: c.mwKeyModeSecret },
                            { value: "env", label: c.mwKeyModeEnv },
                          ]}
                        />
                      </McField>
                    ) : null}
                    <McField
                      label={c.mwAuthStyle}
                      testId="wizard-auth-style-field"
                    >
                      <McSelect
                        testId="wizard-auth-style"
                        aria-label={c.mwAuthStyle}
                        value={authStyle}
                        onChange={(value) =>
                          setDraft((prev) => ({ ...prev, authStyle: value }))
                        }
                        options={forms.auth_styles.map((style) => ({
                          value: style,
                          label: style,
                        }))}
                      />
                    </McField>
                    {authStyle === "header" ? (
                      <McField
                        label={c.mwAuthHeaderName}
                        testId="wizard-auth-header-field"
                      >
                        <Input
                          data-testid="wizard-auth-header"
                          className="h-8 text-xs"
                          value={authHeaderName}
                          onChange={(event) =>
                            setAuthHeaderName(event.target.value)
                          }
                        />
                      </McField>
                    ) : null}
                  </div>
                ) : null}
              </div>
            </>
          ) : null}
        </>
      )}

      {error !== null ? (
        <p
          data-testid="wizard-account-error"
          className="text-xs text-red-600 dark:text-red-400"
        >
          {error}
        </p>
      ) : null}

      <DialogFooter>
        <Button
          variant="outline"
          data-testid="wizard-cancel"
          disabled={busy}
          onClick={onClose}
        >
          {c.mcCancel}
        </Button>
        <Button
          data-testid="wizard-next"
          disabled={busy || option === null}
          onClick={() => void submit()}
        >
          {busy ? c.mwSaving : c.mwNext}
        </Button>
      </DialogFooter>
    </div>
  );
}

// ── 步骤 ②：模型 ────────────────────────────────────────────────────────────

/** 步骤 ② 的表单值跟着能力走：换能力 = 换一份 schema，整份重置。 */
interface CapState {
  capability: ModelConfigCapability;
  slot: string | null;
  upstream: string;
  required: Record<string, unknown>;
  advanced: Record<string, unknown>;
  bindingName: string;
  ttsVisible: boolean;
  modes: string[];
}

function initialCapState(
  forms: ModelConfigForms,
  combos: ModelConfigCombo[],
  capability: ModelConfigCapability,
): CapState {
  const combo = combos.find((item) => item.capability === capability) ?? null;
  const withSlots = slotsFor(forms, capability).length > 0;
  return {
    capability,
    slot: null,
    upstream: combo?.model_is_label === true ? combo.label : "",
    required: initialParams(requiredSchema(combo, withSlots)),
    advanced: initialParams(advancedSchema(combo, withSlots)),
    bindingName: "",
    ttsVisible: false,
    modes: modeOptionsFor(combo),
  };
}

interface Item {
  key: string;
  label: string;
  body: CapabilityBindingCreateBody;
}

type OutcomeStatus = "created" | "disabled" | "failed";

/** 一条选中项的保存结果：要么建成并启用，要么建成但保持停用，要么失败。 */
interface Outcome {
  key: string;
  label: string;
  upstream: string;
  status: OutcomeStatus;
  reason: string | null;
  /** false = 重试也没用（如 `model_taken`），结果页上标出来。 */
  retryable: boolean;
  /** 不可重试时该换什么：撞注册名与撞 id 的提示不一样。 */
  hint: string | null;
  binding: ModelConfigBinding | null;
  body: CapabilityBindingCreateBody;
}

function ModelsStep({
  account,
  forms,
  bindings,
  createdByWizard,
  initialCapability,
  refetchBindings,
  invalidate,
  onClose,
  onBlockedChange,
}: {
  account: ModelConfigChannel;
  forms: ModelConfigForms;
  bindings: ModelConfigBinding[];
  createdByWizard: boolean;
  /** 步骤 ① 选的能力；从账号卡片直接进来时为 null（落到账号的第一个能力）。 */
  initialCapability: ModelConfigCapability | null;
  refetchBindings: () => Promise<ModelConfigBinding[]>;
  invalidate: () => void;
  onClose: () => void;
  onBlockedChange: (blocked: boolean) => void;
}) {
  const { t } = useI18n();
  const c = t.console;
  const combos = combosForChannel(forms, account);
  const capabilities = forms.capabilities.filter((item) =>
    combos.some((combo) => combo.capability === item.name),
  );
  const [capState, setCapState] = useState<CapState>(() =>
    initialCapState(
      forms,
      combos,
      initialCapability !== null &&
        capabilities.some((item) => item.name === initialCapability)
        ? initialCapability
        : (capabilities[0]?.name ?? "llm"),
    ),
  );
  const capability = capState.capability;
  const combo = combos.find((item) => item.capability === capability) ?? null;
  const isChat = combo?.protocol_family === "openai_chat";
  const slots = slotsFor(forms, capability);
  const reqSchema = requiredSchema(combo, slots.length > 0);
  const advSchema = advancedSchema(combo, slots.length > 0);
  const requiredFields = listSchemaFields(reqSchema).filter(
    (field) => field.required,
  );
  const modeOptions = modeOptionsFor(combo);

  const [selected, setSelected] = useState<string[]>([]);
  const [manualIds, setManualIds] = useState<string[]>([]);
  const [chatName, setChatName] = useState("");
  const [chatDisplayName, setChatDisplayName] = useState("");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [listRequested, setListRequested] = useState(false);
  const [search, setSearch] = useState("");
  const [manualId, setManualId] = useState("");
  const [manualTaken, setManualTaken] = useState<ModelConfigBinding | null>(
    null,
  );
  /** 手动填的 id 带空白：当场红字，不加入选中（后端必拒）。 */
  const [manualInvalid, setManualInvalid] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [results, setResults] = useState<Outcome[] | null>(null);
  const [disableError, setDisableError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  // 保存序列是「建绑定 → 探活 → 逐条启用」。向导在途中被关掉（父级卸载、路由跳走）后
  // 没有人看着结果：到此为止，不再探活、不再启用，只失效缓存让列表重取。
  const unmountedRef = useRef(false);

  // 在途时不给 Esc / 点遮罩关闭（见外壳的 dismissBlocked）
  useEffect(() => {
    onBlockedChange(busy);
    return () => onBlockedChange(false);
  }, [busy, onBlockedChange]);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
    };
  }, []);

  const modelsQuery = useChannelModels(account.id, listRequested && isChat);
  const list = modelsQuery.data ?? null;
  const listIds = list?.models ?? [];
  const keyword = search.trim().toLowerCase();
  const visibleIds =
    keyword === ""
      ? listIds
      : listIds.filter((id) => id.toLowerCase().includes(keyword));

  // 上游模型 id 的占用是全库的（任何账号、含停用）：后端 `model_taken` 不分渠道
  const takenMap = new Map<string, ModelConfigBinding>();
  for (const binding of bindings) {
    if (binding.capability !== "llm") continue;
    if (!takenMap.has(binding.upstream_model)) {
      takenMap.set(binding.upstream_model, binding);
    }
  }

  // 槽位按密钥来源厂商分组（forms 里的顺序即分组顺序）
  const grouped = new Map<string, ModelConfigProviderSlot[]>();
  for (const slot of slots) {
    grouped.set(slot.vendor, [...(grouped.get(slot.vendor) ?? []), slot]);
  }
  const slotGroups = [...grouped.entries()].map(([vendor, groupSlots]) => ({
    vendor,
    slots: groupSlots,
  }));
  const selectedSlot = slots.find((slot) => slot.id === capState.slot) ?? null;
  // 槽位占用也是全库的：同一能力下启用且账号启用的绑定用了同一个 params.provider
  const occupiedBy = (slotId: string): ModelConfigBinding | null =>
    bindings.find(
      (binding) =>
        binding.capability === capability &&
        binding.enabled &&
        binding.channel_enabled !== false &&
        binding.params.provider === slotId,
    ) ?? null;
  // 厂商锁定只对预设写死的渠道生效（方舟 / 360 统一网关）；其余预设（含 OpenAI 兼容网关）不过滤
  const vendorLocked = account.preset === "ark" || account.preset === "qihu";
  const presetLabel =
    presetFor(forms, account.preset)?.label ?? account.preset ?? "";
  const familyLabel =
    familyFor(forms, account.protocol_family)?.label ?? account.protocol_family;

  const slotHints = (slot: ModelConfigProviderSlot): string[] => {
    const hints = [c.mwSlotCredential(slot.credential_field)];
    if (!slot.uses_endpoint) hints.push(c.mwSlotNoEndpoint);
    if (!slot.model_editable && slot.fixed_model !== null) {
      hints.push(c.mwSlotFixedModel);
    }
    const occupier = occupiedBy(slot.id);
    if (occupier) hints.push(c.mwSlotOccupied(occupier.name));
    if (vendorLocked && slot.vendor !== account.preset) {
      hints.push(c.mwSlotVendorMismatch(presetLabel));
    }
    return hints;
  };
  const slotDisabled = (slot: ModelConfigProviderSlot): boolean =>
    occupiedBy(slot.id) !== null ||
    (vendorLocked && slot.vendor !== account.preset);

  const upstreamHints: string[] = [...(combo?.notes ?? [])];
  if (capability === "tts") upstreamHints.push(c.mcUpstreamVoiceHint);
  if (selectedSlot !== null) {
    if (!selectedSlot.model_editable && selectedSlot.fixed_model === null) {
      upstreamHints.push(c.mwSlotIdHint);
    } else if (
      selectedSlot.model_editable &&
      selectedSlot.default_model !== null
    ) {
      upstreamHints.push(c.mwSlotDefaultModelHint);
    }
  }

  const updateCap = (patch: Partial<CapState>) => {
    setCapState((prev) => ({ ...prev, ...patch }));
  };

  const selectSlot = (slot: ModelConfigProviderSlot) => {
    updateCap({
      slot: slot.id,
      upstream: slot.model_editable
        ? (slot.default_model ?? "")
        : (slot.fixed_model ?? slot.id),
    });
  };

  const toggleModel = (id: string, checked: boolean) => {
    setSelected((prev) =>
      checked ? [...prev, id] : prev.filter((item) => item !== id),
    );
  };

  const removeManual = (id: string) => {
    setSelected((prev) => prev.filter((item) => item !== id));
    setManualIds((prev) => prev.filter((item) => item !== id));
  };

  const addManual = () => {
    const id = manualId.trim();
    if (id === "") return;
    setManualTaken(null);
    if (hasInnerSpace(id)) {
      setManualInvalid(true);
      return;
    }
    setManualInvalid(false);
    const taken = takenMap.get(id);
    if (taken !== undefined) {
      setManualTaken(taken);
      return;
    }
    setManualId("");
    if (selected.includes(id)) return;
    setSelected((prev) => [...prev, id]);
    if (!listIds.includes(id)) setManualIds((prev) => [...prev, id]);
  };

  const buildItems = (): Item[] | null => {
    setFormError(null);
    if (combo === null) return null;
    if (isChat) {
      if (selected.length === 0) {
        setFormError(c.mwSelectAtLeastOne);
        return null;
      }
      // 带空白的 id 后端必拒（对话组合不是显示名）：保存前拦下，别让结果页给一个注定失败的重试
      if (selected.some(hasInnerSpace)) {
        setFormError(c.mwModelIdSpace);
        return null;
      }
      const reserved = new Set(
        bindings
          .filter((binding) => binding.capability === "llm")
          .map((binding) => binding.name),
      );
      const single = selected.length === 1;
      const custom = single ? sanitizeChatName(chatName) : "";
      const display = single ? chatDisplayName.trim() : "";
      const modes = modeOptions.filter((mode) => capState.modes.includes(mode));
      // 手填名撞上已有注册名：当场拦下。发出去只会吃一个不可重试的 name_taken，
      // 结果页又没有改注册名的入口，管理员只能从头再来。
      if (custom !== "" && reserved.has(custom)) {
        setFormError(c.mwChatNameTaken(custom));
        return null;
      }
      const items: Item[] = [];
      for (const id of selected) {
        const name =
          custom !== "" ? custom : chatNameFor(id, reserved, account.preset);
        reserved.add(name);
        const params: Record<string, unknown> = {
          ...buildParams(advSchema, capState.advanced),
          // 显示名默认取模型 id；后端上限 64，超长的 id 截断后再发
          display_name: (display !== "" ? display : id).slice(
            0,
            DISPLAY_NAME_MAX,
          ),
        };
        if (modes.length > 0) params.modes = modes;
        items.push({
          key: id,
          label: id,
          body: {
            channel_id: account.id,
            capability,
            name,
            upstream_model: id,
            params,
            // 先停用建出：探活通过再逐条启用，避免没验证的模型被成员用到
            enabled: false,
          },
        });
      }
      return items;
    }

    if (slots.length > 0 && selectedSlot === null) {
      setFormError(c.mwSlotRequired);
      return null;
    }
    const upstream = capState.upstream.trim();
    if (upstream === "") {
      setFormError(c.mwModelRequired);
      return null;
    }
    // 显示名组合的上游模型只是标签（取组合名，可以带空白）；其余组合的 id 带空白后端必拒
    if (combo.model_is_label !== true && hasInnerSpace(upstream)) {
      setFormError(c.mwModelIdSpace);
      return null;
    }
    for (const field of requiredFields) {
      if (isEmptyValue(capState.required[field.name])) {
        setFormError(c.mwParamRequired(field.name));
        return null;
      }
    }
    const params: Record<string, unknown> = {
      ...buildParams(advSchema, capState.advanced),
      ...buildParams(reqSchema, capState.required),
    };
    if (selectedSlot !== null) params.provider = selectedSlot.id;
    const name = capState.bindingName.trim() || upstream.slice(0, NAME_MAX);
    const body: CapabilityBindingCreateBody = {
      channel_id: account.id,
      capability,
      name,
      upstream_model: upstream,
      enabled: true,
      visible_to_users: capability === "tts" ? capState.ttsVisible : false,
    };
    if (Object.keys(params).length > 0) body.params = params;
    return [{ key: upstream, label: name, body }];
  };

  const probeAccount = async (): Promise<string | null> => {
    for (let attempt = 0; attempt < 2; attempt += 1) {
      try {
        const probe = await probeModelChannel(account.id);
        if (probe.ok) return null;
        return c.mcProbeFailed(probe.error ?? `HTTP ${probe.http_status}`);
      } catch (error) {
        if (attempt === 0 && isCode(error, "probe_cooldown")) {
          await wait(PROBE_COOLDOWN_RETRY_MS);
          // 等完向导已经关了：不再发第二次探活（调用方紧接着检查 unmountedRef，不会据此启用）
          if (unmountedRef.current) break;
          continue;
        }
        return modelConfigErrorDetail(error, c);
      }
    }
    return null;
  };

  const enableBinding = async (outcome: Outcome): Promise<Outcome> => {
    const binding = outcome.binding;
    if (binding === null) return outcome;
    try {
      const patched = await patchCapabilityBinding(binding.id, {
        version: binding.version,
        enabled: true,
      });
      return { ...outcome, status: "created", reason: null, binding: patched };
    } catch (error) {
      if (!isCode(error, "version_conflict")) {
        return { ...outcome, reason: modelConfigErrorDetail(error, c) };
      }
      // 撞乐观锁：重拉绑定拿新 version 再试一次
      const fresh = await refetchBindings();
      const current = fresh.find((item) => item.id === binding.id);
      if (current === undefined) {
        return { ...outcome, reason: modelConfigErrorDetail(error, c) };
      }
      try {
        const patched = await patchCapabilityBinding(current.id, {
          version: current.version,
          enabled: true,
        });
        return {
          ...outcome,
          status: "created",
          reason: null,
          binding: patched,
        };
      } catch (retryError) {
        return { ...outcome, reason: modelConfigErrorDetail(retryError, c) };
      }
    }
  };

  /** 有「建成但停用」的条目才探活：账号连得上才逐条启用。 */
  const enableCreated = async (outcomes: Outcome[]): Promise<Outcome[]> => {
    if (!outcomes.some((outcome) => outcome.status === "disabled")) {
      return outcomes;
    }
    const failure = await probeAccount();
    if (unmountedRef.current) return outcomes;
    if (failure !== null) {
      return outcomes.map((outcome) =>
        outcome.status === "disabled"
          ? { ...outcome, reason: failure }
          : outcome,
      );
    }
    const next: Outcome[] = [];
    for (const outcome of outcomes) {
      // 向导已关：剩下的保持原样，不启用
      if (unmountedRef.current) {
        next.push(outcome);
        continue;
      }
      next.push(
        outcome.status === "disabled" ? await enableBinding(outcome) : outcome,
      );
    }
    return next;
  };

  const createAll = async (items: Item[]): Promise<Outcome[]> => {
    const outcomes: Outcome[] = [];
    for (const item of items) {
      // 向导被父级关掉后不再往下建：剩下的条目没建就是没建，别在管理员看不见时继续写库。
      if (unmountedRef.current) break;
      try {
        const binding = await createCapabilityBinding(item.body);
        outcomes.push({
          key: item.key,
          label: item.label,
          upstream: item.body.upstream_model,
          status: isChat ? "disabled" : "created",
          reason: null,
          retryable: true,
          hint: null,
          binding,
          body: item.body,
        });
      } catch (error) {
        outcomes.push({
          key: item.key,
          label: item.label,
          upstream: item.body.upstream_model,
          status: "failed",
          reason: modelConfigErrorDetail(error, c),
          // 撞名（同一个 model、注册名已被占）与校验类 4xx 重发同一个请求体还是被拒：
          // 标成不可重试，等管理员换 id / 改参数。
          retryable: !isFinalRejection(error),
          hint: isCode(error, "name_taken")
            ? c.mwNameNotRetryable
            : isCode(error, "model_taken")
              ? c.mwNotRetryable
              : isFinalRejection(error)
                ? c.mwRequestRejected
                : null,
          binding: null,
          body: item.body,
        });
      }
    }
    return outcomes;
  };

  const lowestRank = (outcomes: Outcome[]): number | null => {
    const created = outcomes.flatMap((outcome) =>
      outcome.binding === null ? [] : [outcome.binding],
    );
    const byId = new Map<string, ModelConfigBinding>();
    for (const binding of [...bindings, ...created])
      byId.set(binding.id, binding);
    const all = [...byId.values()];
    const ranks = created
      .map((binding) => rankOf(all, binding))
      .filter((rank): rank is number => rank !== null);
    return ranks.length > 0 ? Math.min(...ranks) : null;
  };

  const finish = (outcomes: Outcome[]) => {
    invalidate();
    if (outcomes.every((outcome) => outcome.status === "created")) {
      const notes: string[] = [];
      if (combo?.restart_required === true) notes.push(c.mwNoteRestart);
      if (RANKED_CAPABILITIES.includes(capability)) {
        const rank = lowestRank(outcomes);
        if (rank !== null) notes.push(c.mwNoteRank(rank));
      }
      if (capability === "tts") notes.push(c.mwNoteTts);
      toast.success([c.mwAdded(outcomes.length), ...notes].join(" "));
      onClose();
      return;
    }
    setResults(outcomes);
    setSelected([]);
  };

  /**
   * 建绑定 → 探活 → 启用 → 收尾；`carry` 是重试时带上的已建成条目。
   *
   * 每个 await 之后都看一眼向导是否已被关掉：关掉就只失效缓存，不再往下写。
   */
  /** 向导已被父级关掉：建出来却没启用的对话绑定留在库里，得让管理员知道。 */
  const warnLeftDisabled = (outcomes: Outcome[]) => {
    const pending = outcomes.filter(
      (outcome) => outcome.status === "disabled",
    ).length;
    if (pending > 0) toast.warning(c.mwCreatedButDisabled(pending));
  };

  const runSave = async (items: Item[], carry: Outcome[] = []) => {
    const outcomes = [...carry, ...(await createAll(items))];
    if (unmountedRef.current) {
      warnLeftDisabled(outcomes);
      invalidate();
      return;
    }
    const enabled = await enableCreated(outcomes);
    if (unmountedRef.current) {
      warnLeftDisabled(enabled);
      invalidate();
      return;
    }
    finish(enabled);
  };

  const submit = async () => {
    if (busyRef.current) return;
    const items = buildItems();
    if (items === null) return;
    busyRef.current = true;
    setBusy(true);
    try {
      await runSave(items);
    } finally {
      busyRef.current = false;
      if (!unmountedRef.current) setBusy(false);
    }
  };

  const retry = async () => {
    if (busyRef.current || results === null) return;
    busyRef.current = true;
    setBusy(true);
    setDisableError(null);
    try {
      // 先重拉绑定：上一轮「响应丢了但库里其实建成了」的条目不能再建一条
      const fresh = await refetchBindings();
      if (unmountedRef.current) return;
      const carry = results.filter(
        (outcome) =>
          outcome.status === "created" ||
          (outcome.status === "failed" && !outcome.retryable),
      );
      const pending = results.filter(
        (outcome) =>
          outcome.status === "disabled" ||
          (outcome.status === "failed" && outcome.retryable),
      );
      const reused: Outcome[] = [];
      const items: Item[] = [];
      for (const outcome of pending) {
        const existing = isChat
          ? fresh.find(
              (binding) =>
                binding.channel_id === account.id &&
                binding.capability === "llm" &&
                binding.upstream_model === outcome.upstream,
            )
          : fresh.find(
              (binding) =>
                binding.channel_id === account.id &&
                binding.capability === outcome.body.capability &&
                binding.name === outcome.body.name,
            );
        if (existing !== undefined) {
          reused.push({
            ...outcome,
            status: isChat && !existing.enabled ? "disabled" : "created",
            reason: null,
            binding: existing,
          });
          continue;
        }
        items.push({
          key: outcome.key,
          label: outcome.label,
          body: outcome.body,
        });
      }
      await runSave(items, [...carry, ...reused]);
    } finally {
      busyRef.current = false;
      if (!unmountedRef.current) setBusy(false);
    }
  };

  const disableAccount = async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setDisableError(null);
    try {
      await disableModelChannel(account.id, account.version, false);
      invalidate();
      onClose();
    } catch (error) {
      setDisableError(modelConfigErrorDetail(error, c));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  if (combo === null) {
    return (
      <p
        data-testid="wizard-no-combo"
        className="text-muted-foreground text-xs"
      >
        {c.mwNoVendor}
      </p>
    );
  }

  if (results !== null) {
    const statusText = (status: OutcomeStatus): string =>
      status === "created"
        ? c.mwCreated
        : status === "disabled"
          ? c.mwKeptDisabled
          : c.mwFailed;
    const retryable = results.some(
      (outcome) =>
        outcome.status === "disabled" ||
        (outcome.status === "failed" && outcome.retryable),
    );
    return (
      <div data-testid="wizard-result" className="flex flex-col gap-3">
        <p className="text-sm font-medium">{c.mwPartialTitle}</p>
        <ul className="flex flex-col gap-1.5 text-xs">
          {results.map((outcome) => (
            <li
              key={outcome.key}
              data-testid={`wizard-${outcome.status}-${outcome.key}`}
              className="flex flex-col"
            >
              <span>
                {outcome.label} · {statusText(outcome.status)}
                {outcome.status === "failed" && !outcome.retryable
                  ? ` · ${outcome.hint ?? c.mwNotRetryable}`
                  : ""}
              </span>
              {outcome.reason !== null ? (
                <span className="text-muted-foreground text-[10px]">
                  {outcome.reason}
                </span>
              ) : null}
            </li>
          ))}
        </ul>
        {disableError !== null ? (
          <p
            data-testid="wizard-disable-error"
            className="text-xs text-red-600 dark:text-red-400"
          >
            {disableError}
          </p>
        ) : null}
        <div className="flex flex-wrap gap-2">
          {retryable ? (
            <Button
              data-testid="wizard-retry-failed"
              disabled={busy}
              onClick={() => void retry()}
            >
              {c.mwRetryFailed}
            </Button>
          ) : null}
          {createdByWizard ? (
            <Button
              variant="outline"
              data-testid="wizard-disable-account"
              disabled={busy}
              onClick={() => void disableAccount()}
            >
              {c.mwDisableAccount}
            </Button>
          ) : null}
          <Button
            variant="ghost"
            data-testid="wizard-leave"
            disabled={busy}
            onClick={onClose}
          >
            {c.mwLeave}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div
        data-testid="wizard-account-summary"
        className="text-muted-foreground flex flex-wrap items-center gap-2 text-xs"
      >
        <span className="text-foreground font-medium">{account.name}</span>
        <span>
          {presetLabel} · {familyLabel}
        </span>
        <span>{channelKeyText(account, c)}</span>
        <span className="font-mono">{account.base_url ?? c.mmNoEndpoint}</span>
      </div>

      {isChat ? (
        <>
          {!listRequested || modelsQuery.isFetching ? (
            <Button
              variant="outline"
              size="sm"
              className="w-fit"
              data-testid="wizard-fetch-models"
              disabled={modelsQuery.isFetching}
              onClick={() => setListRequested(true)}
            >
              {modelsQuery.isFetching ? c.mwFetchingModels : c.mwFetchModels}
            </Button>
          ) : null}
          {modelsQuery.isError ? (
            <p
              data-testid="wizard-fetch-error"
              className="text-xs text-red-600 dark:text-red-400"
            >
              {c.mwFetchFailed(modelConfigErrorDetail(modelsQuery.error, c))}
            </p>
          ) : null}
          {list !== null ? (
            <>
              <p
                data-testid="wizard-fetched"
                className="text-muted-foreground text-xs"
              >
                {c.mwFetchedModels(list.models.length)}
              </p>
              {list.truncated ? (
                <p
                  data-testid="wizard-truncated"
                  className="text-[10px] text-amber-600 dark:text-amber-400"
                >
                  {c.mwTruncated}
                </p>
              ) : null}
              <McField label={c.mwSearchModels} testId="wizard-search-field">
                <Input
                  data-testid="wizard-model-search"
                  className="h-8 text-xs"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
              </McField>
              <div
                data-testid="wizard-models-list"
                className="flex max-h-56 flex-col gap-1 overflow-y-auto rounded-md border p-2"
              >
                {visibleIds.length === 0 ? (
                  <p className="text-muted-foreground text-xs">{c.mwNoMatch}</p>
                ) : null}
                {visibleIds.map((id) => {
                  const taken = takenMap.get(id);
                  return (
                    <label
                      key={id}
                      data-testid={`wizard-model-${id}`}
                      className="flex items-center gap-1.5 text-xs"
                    >
                      <input
                        type="checkbox"
                        className="size-3.5"
                        checked={selected.includes(id)}
                        disabled={taken !== undefined}
                        onChange={(event) =>
                          toggleModel(id, event.target.checked)
                        }
                      />
                      <span className="font-mono">{id}</span>
                      {taken ? (
                        <span className="text-muted-foreground text-[10px]">
                          {c.mwAlreadyAdded(
                            taken.name,
                            taken.channel_name ?? "—",
                            !taken.enabled || taken.channel_enabled === false,
                          )}
                        </span>
                      ) : null}
                    </label>
                  );
                })}
              </div>
            </>
          ) : null}

          <div className="flex items-end gap-2">
            <div className="flex-1">
              <McField label={c.mwManualId} testId="wizard-manual-id-field">
                <Input
                  data-testid="wizard-manual-id"
                  className="h-8 text-xs"
                  value={manualId}
                  onChange={(event) => {
                    setManualId(event.target.value);
                    // 两条红字说的都是上一个 id：输入框一改就失效
                    setManualTaken(null);
                    setManualInvalid(false);
                  }}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") {
                      event.preventDefault();
                      addManual();
                    }
                  }}
                />
              </McField>
            </div>
            <Button
              variant="outline"
              size="sm"
              data-testid="wizard-manual-add"
              onClick={addManual}
            >
              {c.mwManualAdd}
            </Button>
          </div>
          {manualTaken !== null ? (
            <p
              data-testid="wizard-manual-taken"
              className="text-xs text-red-600 dark:text-red-400"
            >
              {c.mwManualTaken(
                manualTaken.name,
                manualTaken.channel_name ?? account.name,
              )}
            </p>
          ) : null}
          {manualInvalid ? (
            <p
              data-testid="wizard-manual-invalid"
              className="text-xs text-red-600 dark:text-red-400"
            >
              {c.mwModelIdSpace}
            </p>
          ) : null}
          {manualIds.length > 0 ? (
            <ul
              data-testid="wizard-manual-list"
              className="flex flex-col gap-1 text-xs"
            >
              {manualIds.map((id) => (
                <li key={id}>
                  <label
                    data-testid={`wizard-manual-${id}`}
                    className="flex items-center gap-1.5"
                  >
                    <input
                      type="checkbox"
                      className="size-3.5"
                      checked
                      onChange={() => removeManual(id)}
                    />
                    <span className="font-mono">{id}</span>
                    {list !== null && !listIds.includes(id) ? (
                      <span
                        data-testid="wizard-manual-not-in-list"
                        className="text-[10px] text-amber-600 dark:text-amber-400"
                      >
                        {c.mwNotInList}
                      </span>
                    ) : null}
                  </label>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : (
        <>
          {capabilities.length > 1 ? (
            <McField label={c.mwCapability} testId="wizard-capability-2-field">
              <McSelect
                testId="wizard-capability-2"
                aria-label={c.mwCapability}
                value={capability}
                onChange={(value) =>
                  setCapState(
                    initialCapState(
                      forms,
                      combos,
                      value as ModelConfigCapability,
                    ),
                  )
                }
                options={capabilities.map((item) => ({
                  value: item.name,
                  label: item.label,
                }))}
              />
            </McField>
          ) : null}

          {slots.length > 0 ? (
            <div className="flex flex-col gap-2">
              <span className="text-muted-foreground text-xs font-medium">
                {c.mwSlot}
              </span>
              {slotGroups.map((group) => (
                <div
                  key={group.vendor}
                  data-testid={`wizard-slot-group-${group.vendor}`}
                  className="flex flex-col gap-1"
                >
                  <span className="text-muted-foreground text-[10px] uppercase">
                    {group.vendor}
                  </span>
                  {group.slots.map((slot) => (
                    <div key={slot.id} className="flex flex-col">
                      <label className="flex items-center gap-1.5 text-xs">
                        <input
                          type="radio"
                          name="wizard-slot"
                          data-testid={`wizard-slot-${slot.id}`}
                          className="size-3.5"
                          checked={capState.slot === slot.id}
                          disabled={slotDisabled(slot)}
                          onChange={() => selectSlot(slot)}
                        />
                        {slot.label}
                      </label>
                      <span
                        data-testid={`wizard-slot-hint-${slot.id}`}
                        className="text-muted-foreground pl-5 text-[10px]"
                      >
                        {slotHints(slot).join(" · ")}
                      </span>
                    </div>
                  ))}
                </div>
              ))}
            </div>
          ) : null}

          {!combo.model_is_label &&
          (slots.length === 0 || selectedSlot !== null) ? (
            <McField
              label={c.mcUpstreamModel}
              hint={upstreamHints.join(" · ")}
              testId="wizard-upstream-model-field"
            >
              <Input
                data-testid="wizard-upstream-model"
                className="h-8 text-xs"
                readOnly={selectedSlot !== null && !selectedSlot.model_editable}
                value={capState.upstream}
                onChange={(event) =>
                  updateCap({ upstream: event.target.value })
                }
              />
            </McField>
          ) : null}

          {requiredFields.length > 0 ? (
            <div
              data-testid="wizard-required-params"
              className="flex flex-col gap-2"
            >
              <span className="text-muted-foreground text-xs font-medium">
                {c.mwRequiredParams}
              </span>
              <ParamEditor
                schema={reqSchema}
                value={capState.required}
                onChange={(next) => updateCap({ required: next })}
              />
            </div>
          ) : null}

          {capability === "tts" ? (
            <McToggle
              testId="wizard-tts-visible"
              checked={capState.ttsVisible}
              onChange={(checked) => updateCap({ ttsVisible: checked })}
              label={c.mwTtsVisible}
            />
          ) : null}
        </>
      )}

      <div className="flex flex-col gap-2">
        <button
          type="button"
          data-testid="wizard-advanced"
          className="text-muted-foreground w-fit cursor-pointer text-xs underline"
          onClick={() => setAdvancedOpen((open) => !open)}
        >
          {c.mwAdvanced}
        </button>
        {advancedOpen ? (
          <div className="flex flex-col gap-3 rounded-lg border p-3">
            {isChat ? (
              <>
                {selected.length === 1 ? (
                  <>
                    <McField
                      label={c.mwChatName}
                      testId="wizard-chat-name-field"
                    >
                      <Input
                        data-testid="wizard-chat-name"
                        className="h-8 text-xs"
                        maxLength={NAME_MAX}
                        value={chatName}
                        onChange={(event) => setChatName(event.target.value)}
                      />
                    </McField>
                    <McField
                      label={c.mwChatDisplayName}
                      testId="wizard-chat-display-name-field"
                    >
                      <Input
                        data-testid="wizard-chat-display-name"
                        className="h-8 text-xs"
                        maxLength={DISPLAY_NAME_MAX}
                        value={chatDisplayName}
                        onChange={(event) =>
                          setChatDisplayName(
                            event.target.value.slice(0, DISPLAY_NAME_MAX),
                          )
                        }
                      />
                    </McField>
                  </>
                ) : (
                  <p className="text-muted-foreground text-xs">
                    {c.mwChatMultiHint}
                  </p>
                )}
                <McField label={c.mwChatModes} testId="wizard-chat-modes-field">
                  <div className="flex flex-wrap gap-3">
                    {modeOptions.map((mode) => (
                      <McToggle
                        key={mode}
                        testId={`wizard-chat-modes-${mode}`}
                        checked={capState.modes.includes(mode)}
                        onChange={(checked) =>
                          setCapState((prev) => ({
                            ...prev,
                            modes: checked
                              ? [...prev.modes, mode]
                              : prev.modes.filter((item) => item !== mode),
                          }))
                        }
                        label={mode}
                      />
                    ))}
                  </div>
                </McField>
              </>
            ) : (
              <McField
                label={c.mwBindingName}
                testId="wizard-binding-name-field"
              >
                <Input
                  data-testid="wizard-binding-name"
                  className="h-8 text-xs"
                  value={capState.bindingName}
                  onChange={(event) =>
                    updateCap({ bindingName: event.target.value })
                  }
                />
              </McField>
            )}
            <ParamEditor
              schema={advSchema}
              value={capState.advanced}
              onChange={(next) => updateCap({ advanced: next })}
            />
          </div>
        ) : null}
      </div>

      {formError !== null ? (
        <p
          data-testid="wizard-form-error"
          className="text-xs text-red-600 dark:text-red-400"
        >
          {formError}
        </p>
      ) : null}

      <DialogFooter>
        <Button
          variant="outline"
          data-testid="wizard-cancel"
          disabled={busy}
          onClick={onClose}
        >
          {c.mcCancel}
        </Button>
        <Button
          data-testid="wizard-save"
          disabled={busy}
          onClick={() => void submit()}
        >
          {busy ? c.mwSaving : c.mcSave}
        </Button>
      </DialogFooter>
    </div>
  );
}
