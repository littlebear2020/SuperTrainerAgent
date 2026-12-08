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
  type SchemaField,
} from "@/core/console/model-config/schema-form";
import type { ModelConfigJsonSchema } from "@/core/console/model-config/types";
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
  "aria-label": ariaLabel,
}: {
  value: string;
  onChange: (value: string) => void;
  options: Array<{ value: string; label: string; disabled?: boolean }>;
  disabled?: boolean;
  "aria-label"?: string;
}) {
  return (
    <select
      aria-label={ariaLabel}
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
  // 来源值变了才重置草稿：在渲染期比较上一次的来源，而不是在 effect 里 setState
  const [state, setState] = useState({
    synced: text,
    draft: text,
    invalid: false,
  });
  if (state.synced !== text)
    setState({ synced: text, draft: text, invalid: false });
  const draft = state.draft;

  return (
    <div className="flex flex-col gap-1">
      <textarea
        data-testid="mc-json-input"
        className="bg-background w-full rounded-md border p-2 font-mono text-xs"
        rows={rows}
        spellCheck={false}
        aria-invalid={state.invalid}
        placeholder={placeholder}
        value={draft}
        onChange={(event) => {
          const raw = event.target.value;
          if (raw.trim() === "") {
            setState({ synced: state.synced, draft: raw, invalid: false });
            onChange(null);
            return;
          }
          try {
            const parsed: unknown = JSON.parse(raw);
            if (!isPlainObject(parsed)) {
              setState({ synced: state.synced, draft: raw, invalid: true });
              return;
            }
            setState({ synced: state.synced, draft: raw, invalid: false });
            onChange(parsed);
          } catch {
            setState({ synced: state.synced, draft: raw, invalid: true });
          }
        }}
      />
      {state.invalid ? (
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
  const [extra, setExtra] = useState({
    synced: extraText,
    draft: extraText,
    error: null as string | null,
  });
  if (extra.synced !== extraText)
    setExtra({ synced: extraText, draft: extraText, error: null });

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
            aria-invalid={extra.error !== null}
            value={extra.draft}
            onChange={(event) => {
              const raw = event.target.value;
              const sync = (error: string | null) =>
                setExtra({ synced: extra.synced, draft: raw, error });
              setExtra({
                synced: extra.synced,
                draft: raw,
                error: extra.error,
              });
              if (raw.trim() === "") {
                sync(null);
                onChange(
                  Object.fromEntries(
                    Object.entries(value).filter(([key]) =>
                      declared.includes(key),
                    ),
                  ),
                );
                return;
              }
              const result = parseExtraJson(schema, raw);
              if (!result.ok) {
                sync(
                  result.reason === "invalid"
                    ? c.mcAdvancedJsonInvalid
                    : result.reason === "secret"
                      ? c.mcAdvancedJsonSecret(result.keys.join(", "))
                      : c.mcAdvancedJsonDeclared(result.keys.join(", ")),
                );
                return;
              }
              sync(null);
              onChange({
                ...Object.fromEntries(
                  Object.entries(value).filter(([key]) =>
                    declared.includes(key),
                  ),
                ),
                ...result.extra,
              });
            }}
          />
          {extra.error ? (
            <span
              data-testid="mc-param-extra-error"
              className="text-[10px] text-red-600 dark:text-red-400"
            >
              {extra.error}
            </span>
          ) : null}
        </McField>
      ) : null}
    </div>
  );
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
    toast.error(error.message);
    return;
  }
  toast.error(c.mcSaveError);
}

/**
 * 两个面板共用的顶部提醒：运行时名册此刻读的是哪里、首次导入留下的提醒、未定价的绑定。
 * 这些都是「不提示就会被当成已生效」的事实，所以放在面板最上面而不是折进详情。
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
  const registry = registryQuery.data;
  if (!registry) return null;
  const unpriced = registry.unpriced_bindings?.length ?? 0;
  const seedWarnings = registry.seed?.warnings ?? [];

  return (
    <div className="flex flex-col gap-2" data-testid="mc-notices">
      {registry.registry_source === "yaml-degraded" ? (
        <div
          data-testid="mc-notice-degraded"
          className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs"
        >
          {c.mcSourceDegraded}
        </div>
      ) : registry.registry_source === "yaml" ? (
        <div
          data-testid="mc-notice-yaml"
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs"
        >
          {c.mcSourceYamlNotice}
        </div>
      ) : (
        <div
          data-testid="mc-notice-live"
          className="text-muted-foreground text-xs"
        >
          {c.mcRegistryLive}
        </div>
      )}
      {seedWarnings.length > 0 && (
        <div
          data-testid="mc-notice-seed-warnings"
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs"
        >
          <p className="font-medium">{c.mcSeedWarnings(seedWarnings.length)}</p>
          <ul className="text-muted-foreground list-disc pl-4">
            {seedWarnings.map((warning) => (
              <li key={warning}>{warning}</li>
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
