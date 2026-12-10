"use client";

import { useState, type ReactNode } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ModelConfigApiError } from "@/core/console/model-config/api";
import { useModelConfigRegistry } from "@/core/console/model-config/hooks";
import {
  extraKeysText,
  isPlainObject,
  listSchemaFields,
  parseExtraJson,
  type ExtraJsonResult,
  type SchemaField,
} from "@/core/console/model-config/schema-form";
import type {
  ModelConfigChannel,
  ModelConfigJsonSchema,
} from "@/core/console/model-config/types";
import { useI18n } from "@/core/i18n/hooks";

/** 本文件用到的 console 文案键（与 locales/types.ts 的 `console` 段对齐）。 */
type ModelConfigCopy = ReturnType<typeof useI18n>["t"]["console"];

type BadgeTone = "neutral" | "ok" | "warn" | "bad" | "info";

const TONE_CLASS: Record<BadgeTone, string> = {
  neutral: "bg-muted text-muted-foreground",
  ok: "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400",
  warn: "bg-amber-500/10 text-amber-600 dark:text-amber-400",
  bad: "bg-red-500/10 text-red-600 dark:text-red-400",
  info: "bg-sky-500/10 text-sky-600 dark:text-sky-400",
};

const CONTROL =
  "h-7 rounded-md border bg-background px-2 text-xs disabled:opacity-50";

export function McBadge({
  tone = "neutral",
  children,
}: {
  tone?: BadgeTone;
  children: ReactNode;
}) {
  return (
    <span
      data-testid="mc-badge"
      data-tone={tone}
      className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${TONE_CLASS[tone]}`}
    >
      {children}
    </span>
  );
}

export function McField({
  label,
  hint,
  children,
  testId,
}: {
  label: string;
  hint?: ReactNode;
  children: ReactNode;
  testId?: string;
}) {
  return (
    <div className="flex flex-col gap-1 text-xs" data-testid={testId}>
      <span className="text-muted-foreground font-medium">{label}</span>
      {children}
      {hint ? (
        <span className="text-muted-foreground text-[10px]">{hint}</span>
      ) : null}
    </div>
  );
}

export function McSelect({
  value,
  onChange,
  options,
  disabled,
  testId,
  "aria-label": ariaLabel,
}: {
  value: string;
  onChange: (value: string) => void;
  options: Array<{ value: string; label: string; disabled?: boolean }>;
  disabled?: boolean;
  testId?: string;
  "aria-label"?: string;
}) {
  return (
    <select
      aria-label={ariaLabel}
      data-testid={testId}
      className={`${CONTROL} w-full`}
      value={value}
      disabled={disabled}
      onChange={(event) => onChange(event.target.value)}
    >
      {options.map((option) => (
        <option
          key={option.value}
          value={option.value}
          disabled={option.disabled}
        >
          {option.label}
        </option>
      ))}
    </select>
  );
}

export function McToggle({
  checked,
  onChange,
  label,
  disabled,
  testId,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: ReactNode;
  disabled?: boolean;
  testId?: string;
}) {
  return (
    <label className="flex items-center gap-1.5 text-xs">
      <input
        type="checkbox"
        data-testid={testId}
        className="size-3.5"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      {label}
    </label>
  );
}

/**
 * 账号的密钥摘要：环境变量名 / 末四位 / 无需密钥 / 未配置。
 *
 * 账号卡片与添加向导的「用已有账号」单选共用，口径只有一处。
 */
export function channelKeyText(
  channel: Pick<ModelConfigChannel, "auth_style" | "credentials">,
  c: ModelConfigCopy,
): string {
  const credential = channel.credentials.find((item) => item.active) ?? null;
  if (credential) {
    return credential.source === "env"
      ? c.mmKeyEnv(credential.env_var ?? "—")
      : c.mmKeyMasked(credential.secret_last4 ?? "");
  }
  return channel.auth_style === "none" ? c.mmNoKeyNeeded : c.mmKeyMissing;
}

/**
 * 草稿留在本地的受控文本框（手写 JSON 用）。
 *
 * 来源值被**外部**改写时重置草稿；本控件刚冒泡上去的值绕一圈回到来源时不算外部改写——
 * 否则用户刚敲到合法 JSON，草稿就被重排成格式化文本，光标跳位、第二个键没法接着写。
 * 在渲染期比较上一次的来源，而不是在 effect 里 setState。
 */
function useDraftText<S>(source: string, cleanStatus: S) {
  const [state, setState] = useState({
    source,
    draft: source,
    status: cleanStatus,
  });
  if (state.source !== source) {
    setState({ source, draft: source, status: cleanStatus });
  }
  return {
    draft: state.draft,
    status: state.status,
    /**
     * 记一次输入。`nextSource` 是这次输入将让来源变成的文本：传了就把来源对齐到它
     * （父级随后渲染出来的正是这个值）；没冒泡（非法输入）传 null，沿用上一次的来源。
     */
    edit: (draft: string, nextSource: string | null, status: S) =>
      setState((prev) => ({
        source: nextSource ?? prev.source,
        draft,
        status,
      })),
  };
}

/** 对象 / 任意 JSON 的编辑框：草稿留在本地，解析合法才向上冒泡。 */
function JsonInput({
  value,
  onChange,
  placeholder,
  rows = 3,
  invalidMessage,
}: {
  value: unknown;
  onChange: (next: unknown) => void;
  placeholder?: string;
  rows?: number;
  invalidMessage: string;
}) {
  const text = isPlainObject(value) ? JSON.stringify(value, null, 2) : "";
  const { draft, status: invalid, edit } = useDraftText(text, false);

  return (
    <div className="flex flex-col gap-1">
      <textarea
        data-testid="mc-json-input"
        className="bg-background w-full rounded-md border p-2 font-mono text-xs"
        rows={rows}
        spellCheck={false}
        aria-invalid={invalid}
        placeholder={placeholder}
        value={draft}
        onChange={(event) => {
          const raw = event.target.value;
          if (raw.trim() === "") {
            edit(raw, "", false);
            onChange(null);
            return;
          }
          try {
            const parsed: unknown = JSON.parse(raw);
            if (!isPlainObject(parsed)) {
              edit(raw, null, true);
              return;
            }
            // 来源即将变成格式化后的 parsed：先把来源对齐到它，父级重渲染时才不会把草稿重排
            edit(raw, JSON.stringify(parsed, null, 2), false);
            onChange(parsed);
          } catch {
            edit(raw, null, true);
          }
        }}
      />
      {invalid ? (
        <span className="text-[10px] text-red-600 dark:text-red-400">
          {invalidMessage}
        </span>
      ) : null}
    </div>
  );
}

function FieldInput({
  field,
  value,
  onChange,
  defaultLabel,
  invalidMessage,
}: {
  field: SchemaField;
  value: unknown;
  onChange: (value: unknown) => void;
  /** enum 未选时的占位（= 用默认值）。 */
  defaultLabel: string;
  invalidMessage: string;
}) {
  switch (field.kind) {
    case "boolean":
      return (
        <input
          type="checkbox"
          className="size-3.5"
          checked={value === true}
          onChange={(event) => onChange(event.target.checked)}
        />
      );
    case "enum":
      return (
        <McSelect
          value={typeof value === "string" ? value : ""}
          onChange={(next) => onChange(next === "" ? null : next)}
          options={[
            ...(field.required ? [] : [{ value: "", label: defaultLabel }]),
            ...(field.options ?? []).map((option) => ({
              value: option,
              label: option,
            })),
          ]}
        />
      );
    case "multi-enum": {
      const selected = Array.isArray(value) ? (value as string[]) : [];
      return (
        <div className="flex flex-wrap gap-3">
          {(field.options ?? []).map((option) => (
            <McToggle
              key={option}
              checked={selected.includes(option)}
              onChange={(checked) =>
                onChange(
                  checked
                    ? [...selected, option]
                    : selected.filter((item) => item !== option),
                )
              }
              label={option}
              testId={`mc-param-${field.name}-${option}`}
            />
          ))}
        </div>
      );
    }
    case "number":
      return (
        <Input
          type="number"
          className="h-7 w-32 text-xs tabular-nums"
          min={field.minimum ?? undefined}
          max={field.maximum ?? undefined}
          value={typeof value === "number" ? String(value) : ""}
          onChange={(event) =>
            onChange(
              event.target.value === "" ? null : Number(event.target.value),
            )
          }
        />
      );
    case "json":
      return (
        <JsonInput
          value={value}
          onChange={onChange}
          invalidMessage={invalidMessage}
        />
      );
    default:
      return (
        <Input
          className="h-7 text-xs"
          value={typeof value === "string" ? value : ""}
          onChange={(event) =>
            onChange(event.target.value === "" ? null : event.target.value)
          }
        />
      );
  }
}

/** 高级参数解析失败的原因文案。 */
function extraJsonError(
  result: Extract<ExtraJsonResult, { ok: false }>,
  c: ModelConfigCopy,
): string {
  if (result.reason === "secret") {
    return c.mcAdvancedJsonSecret(result.keys.join(", "));
  }
  if (result.reason === "declared") {
    return c.mcAdvancedJsonDeclared(result.keys.join(", "));
  }
  return c.mcAdvancedJsonInvalid;
}

/**
 * 绑定参数编辑器：schema 声明的字段逐个渲染（控件类型由 schema 决定），
 * 未声明的键走「高级参数 JSON」区。
 */
export function ParamEditor({
  schema,
  value,
  onChange,
}: {
  schema: ModelConfigJsonSchema;
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
}) {
  const { t } = useI18n();
  const c = t.console;
  const fields = listSchemaFields(schema);
  const declared = Object.keys(schema.properties ?? {});
  const allowExtra = schema.additionalProperties !== false;
  const extraText = extraKeysText(schema, value);
  const {
    draft,
    status: extraError,
    edit,
  } = useDraftText<string | null>(extraText, null);
  // 只留声明字段的工具函数：高级参数区的每次输入都从「声明字段」出发重建 params
  const declaredOnly = () =>
    Object.fromEntries(
      Object.entries(value).filter(([key]) => declared.includes(key)),
    );

  return (
    <div className="flex flex-col gap-3" data-testid="mc-param-editor">
      <div className="grid gap-3 sm:grid-cols-2">
        {fields.map((field) => (
          <McField
            key={field.name}
            label={field.name}
            hint={field.description}
            testId={`mc-param-${field.name}`}
          >
            <FieldInput
              field={field}
              value={value[field.name]}
              onChange={(next) => onChange({ ...value, [field.name]: next })}
              defaultLabel={c.mcFieldDefault}
              invalidMessage={c.mcAdvancedJsonInvalid}
            />
          </McField>
        ))}
      </div>
      {allowExtra ? (
        <McField
          label={c.mcAdvancedJson}
          hint={c.mcAdvancedJsonHint}
          testId="mc-param-extra"
        >
          <textarea
            data-testid="mc-param-extra-input"
            className="bg-background w-full rounded-md border p-2 font-mono text-xs"
            rows={3}
            spellCheck={false}
            aria-invalid={extraError !== null}
            value={draft}
            onChange={(event) => {
              const raw = event.target.value;
              if (raw.trim() === "") {
                edit(raw, "", null);
                onChange(declaredOnly());
                return;
              }
              const result = parseExtraJson(schema, raw);
              if (!result.ok) {
                edit(raw, null, extraJsonError(result, c));
                return;
              }
              // 来源即将变成这些额外键的格式化文本：先把来源对齐到它，父级重渲染时才不会把草稿重排
              edit(
                raw,
                Object.keys(result.extra).length === 0
                  ? ""
                  : JSON.stringify(result.extra, null, 2),
                null,
              );
              onChange({ ...declaredOnly(), ...result.extra });
            }}
          />
          {extraError ? (
            <span
              data-testid="mc-param-extra-error"
              className="text-[10px] text-red-600 dark:text-red-400"
            >
              {extraError}
            </span>
          ) : null}
        </McField>
      ) : null}
    </div>
  );
}

/** 网关带了拒绝理由就原样转述；识别不了的错不猜原因，给一句通用的。 */
export function modelConfigErrorDetail(
  error: unknown,
  c: ModelConfigCopy,
): string {
  return error instanceof ModelConfigApiError ? error.message : c.mcSaveError;
}

/** 写入失败的统一提示：409 版本冲突刷新后让用户重试，其余原样转述网关的拒绝理由。 */
export function reportModelConfigError(
  error: unknown,
  c: ModelConfigCopy,
  onConflict?: () => void,
): void {
  if (error instanceof ModelConfigApiError) {
    if (error.code === "version_conflict") {
      toast.error(c.mcVersionConflict);
      onConflict?.();
      return;
    }
  }
  toast.error(modelConfigErrorDetail(error, c));
}

/** 读取失败的统一行：一句话 + 重试。两个面板的表单 schema / 审计 / 渠道列表共用。 */
export function McLoadError({
  message,
  onRetry,
  testId,
}: {
  message: string;
  onRetry: () => void;
  testId: string;
}) {
  const { t } = useI18n();
  const c = t.console;
  return (
    <div
      data-testid={testId}
      className="flex items-center justify-center gap-2 rounded-xl border p-4 text-xs"
    >
      <span className="text-muted-foreground">{message}</span>
      <Button variant="outline" size="sm" onClick={onRetry}>
        {c.retry}
      </Button>
    </div>
  );
}

/**
 * 运行时名册此刻读的是哪里——读不到、降级、读 yaml、读库四种状态只出一条。
 * 读不到时同样要说话：否则「降级中」的红条会跟着请求一起消失，管理员以为一切正常。
 */
function SourceNotice({
  failed,
  degraded,
  fromYaml,
  reason,
  onRetry,
}: {
  failed: boolean;
  degraded: boolean;
  fromYaml: boolean;
  reason: ReactNode;
  onRetry: () => void;
}) {
  const { t } = useI18n();
  const c = t.console;
  if (failed) {
    return (
      <div
        data-testid="mc-notice-error"
        className="flex items-center justify-between gap-2 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs"
      >
        <span>{c.mcRegistryError}</span>
        <Button
          variant="outline"
          size="sm"
          className="h-6 text-[11px]"
          onClick={onRetry}
        >
          {c.retry}
        </Button>
      </div>
    );
  }
  if (degraded) {
    return (
      <div
        data-testid="mc-notice-degraded"
        className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs"
      >
        <p>{c.mcSourceDegraded}</p>
        {reason}
      </div>
    );
  }
  if (fromYaml) {
    return (
      <div
        data-testid="mc-notice-yaml"
        className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs"
      >
        {c.mcSourceYamlNotice}
      </div>
    );
  }
  return (
    <div data-testid="mc-notice-live" className="text-muted-foreground text-xs">
      {c.mcRegistryLive}
    </div>
  );
}

/**
 * 两个面板共用的顶部提醒：运行时名册此刻读的是哪里、最近一次构建有没有失败、
 * 首次导入留下的提醒、物化时跳过了什么、生图 / 生视频是否待重启、未定价的绑定。
 * 这些都是「不提示就会被当成已生效」的事实，所以放在面板最上面而不是折进详情。
 * 名册状态读不到时同样要说话：否则「降级中」的红条会跟着请求一起消失，管理员以为一切正常。
 */
export function ModelConfigNotices({
  enabled,
  onOpenCapabilities,
}: {
  enabled: boolean;
  onOpenCapabilities?: () => void;
}) {
  const { t } = useI18n();
  const c = t.console;
  const registryQuery = useModelConfigRegistry(enabled);
  // 读失败时 React Query 仍留着上一次的 data：那份快照已经不代表现状，「读不到」之外一概不再提示
  const failed = registryQuery.isError;
  const registry = failed ? undefined : registryQuery.data;
  const unpriced = registry?.unpriced_bindings?.length ?? 0;
  const seedWarnings = registry?.seed?.warnings ?? [];
  // 物化提醒与首次导入提醒是后端拼好的中文句子（带注册名等运行期信息），不走 i18n——
  // 与本控制台其余「网关返回的说明」同一取舍；改成结构化 code + params 的事记在 findings-backlog
  const materializeWarnings = registry?.materialize_warnings ?? [];
  const registryError = registry?.registry_error ?? null;
  const degraded = registry?.registry_source === "yaml-degraded";
  // 降级横幅自己带原因；其余情况下带着失败 = 上一份名册还在服务，但库里的新改动没进去。
  const stale = registryError !== null && registry != null && !degraded;
  const reason =
    registryError === null ? null : (
      <p className="text-muted-foreground mt-1">
        {c.mcRegistryErrorDetail(registryError)}
      </p>
    );

  return (
    <div className="flex flex-col gap-2" data-testid="mc-notices">
      {registryQuery.isError || registry ? (
        <SourceNotice
          failed={failed}
          degraded={degraded}
          fromYaml={registry?.registry_source === "yaml"}
          reason={reason}
          onRetry={() => void registryQuery.refetch()}
        />
      ) : null}
      {stale && (
        <div
          data-testid="mc-notice-stale"
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs"
        >
          <p>{c.mcRegistryStale}</p>
          {reason}
        </div>
      )}
      {registry?.media_restart_pending && (
        <div
          data-testid="mc-notice-restart"
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs"
        >
          {c.mcMediaRestartPending}
        </div>
      )}
      {materializeWarnings.length > 0 && (
        <div
          data-testid="mc-notice-materialize"
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs"
        >
          <p className="font-medium">
            {c.mcMaterializeWarnings(materializeWarnings.length)}
          </p>
          <ul className="text-muted-foreground list-disc pl-4">
            {materializeWarnings.map((warning, index) => (
              <li key={`${index}-${warning}`}>{warning}</li>
            ))}
          </ul>
        </div>
      )}
      {seedWarnings.length > 0 && (
        <div
          data-testid="mc-notice-seed-warnings"
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs"
        >
          <p className="font-medium">{c.mcSeedWarnings(seedWarnings.length)}</p>
          <ul className="text-muted-foreground list-disc pl-4">
            {seedWarnings.map((warning, index) => (
              <li key={`${index}-${warning}`}>{warning}</li>
            ))}
          </ul>
        </div>
      )}
      {unpriced > 0 && (
        <div
          data-testid="mc-notice-unpriced"
          className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs"
        >
          <span>{c.mcUnpricedWarning(unpriced)}</span>
          {onOpenCapabilities ? (
            <Button
              variant="outline"
              size="sm"
              className="h-6 text-[11px]"
              onClick={onOpenCapabilities}
            >
              {c.mcOpenCapabilities}
            </Button>
          ) : null}
        </div>
      )}
    </div>
  );
}
