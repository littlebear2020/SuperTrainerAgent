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
import { ModelConfigApiError } from "@/core/console/model-config/api";
import {
  useAddModelChannelCredential,
  useCreateModelChannel,
  useDeleteModelChannelCredential,
  useDisableModelChannel,
  useModelChannels,
  useModelConfigForms,
  usePatchModelChannel,
  usePatchModelChannelCredential,
  useProbeModelChannel,
} from "@/core/console/model-config/hooks";
import type {
  ModelConfigChannel,
  ModelConfigCredential,
  ModelConfigForms,
  ModelCredentialCreateBody,
} from "@/core/console/model-config/types";
import { useI18n } from "@/core/i18n/hooks";

import {
  McBadge,
  McField,
  McLoadError,
  McSelect,
  McToggle,
  ModelConfigNotices,
  reportModelConfigError,
} from "./console-model-config-form";

interface Props {
  /** Whether the panel may render at all. Callers must gate on admin. */
  enabled: boolean;
  /** 点击「未定价」提醒时跳到能力配置页签。 */
  onOpenCapabilities?: () => void;
}

interface ChannelDraft {
  name: string;
  protocol_family: string;
  /** "" = 不限预设。 */
  preset: string;
  base_url: string;
  auth_style: string;
  /** auth_style=header 时的鉴权头名。 */
  auth_header_name: string;
  sort_order: string;
  enabled: boolean;
  skillExports: string[];
  /** 编辑时保留渠道配置里的其他键。 */
  otherExtra: Record<string, unknown>;
}

interface CredentialDraft {
  source: "env" | "encrypted";
  env_var: string;
  secret: string;
  label: string;
  activate: boolean;
}

const EMPTY_CHANNEL: ChannelDraft = {
  name: "",
  protocol_family: "",
  preset: "",
  base_url: "",
  auth_style: "bearer",
  auth_header_name: "",
  sort_order: "0",
  enabled: true,
  skillExports: [],
  otherExtra: {},
};

const EMPTY_CREDENTIAL: CredentialDraft = {
  source: "env",
  env_var: "",
  secret: "",
  label: "",
  activate: true,
};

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

function channelDraft(channel: ModelConfigChannel): ChannelDraft {
  const exports = channel.extra_json.skill_env_exports;
  return {
    name: channel.name,
    protocol_family: channel.protocol_family,
    preset: channel.preset ?? "",
    base_url: channel.base_url ?? "",
    auth_style: channel.auth_style,
    auth_header_name:
      typeof channel.extra_json.auth_header_name === "string"
        ? channel.extra_json.auth_header_name
        : "",
    sort_order: String(channel.sort_order),
    enabled: channel.enabled,
    skillExports: Array.isArray(exports) ? (exports as string[]) : [],
    otherExtra: Object.fromEntries(
      Object.entries(channel.extra_json).filter(
        ([key]) => key !== "skill_env_exports" && key !== "auth_header_name",
      ),
    ),
  };
}

/** 协议族下可选的预设与「不限预设」是否合法（后端按已登记组合算好，随表单导出）。 */
function presetChoices(
  families: ModelConfigForms["protocol_families"],
  protocolFamily: string,
): { names: string[]; allowAny: boolean } {
  const family = families.find((item) => item.name === protocolFamily);
  return {
    names: family?.presets ?? [],
    allowAny: family?.any_preset ?? false,
  };
}

/**
 * 选了预设就带上它的默认端点与鉴权方式。端点还是「上一个预设带出来的默认值」（或没填）时跟着预设走；
 * 管理员手填过的一律不覆盖。不比上一个预设的话，A → B 切完会留下「A 的端点 + B 的鉴权方式」。
 */
function withPresetDefaults(
  next: ChannelDraft,
  presets: ModelConfigForms["presets"],
  previousPreset: string = next.preset,
): ChannelDraft {
  const defaultUrlOf = (name: string) =>
    presets.find((preset) => preset.name === name)?.default_base_url ?? "";
  const spec = presets.find((preset) => preset.name === next.preset);
  const followsPreset =
    next.base_url.trim() === defaultUrlOf(previousPreset).trim();
  return {
    ...next,
    base_url: followsPreset ? (spec?.default_base_url ?? "") : next.base_url,
    auth_style: spec?.auth_style ?? next.auth_style,
  };
}

function credentialRef(credential: ModelConfigCredential): string {
  return credential.source === "env"
    ? (credential.env_var ?? "—")
    : `****${credential.secret_last4 ?? ""}`;
}

/**
 * 模型渠道（管理员专用）。渠道 = 一个账号 / 一把 key + 默认端点 + 协议族。
 *
 * 凭据保存后**不回显**：读视图只有来源、env 名 / 末四位与时间。加密凭据依赖
 * `CREDENTIAL_ENCRYPTION_KEY`，主密钥未配置时表单直接禁用加密来源并说明原因。
 */
export function ConsoleChannelsPanel({ enabled, onOpenCapabilities }: Props) {
  const { t } = useI18n();
  const c = t.console;
  const confirmDialog = useConfirm();
  /** 表单会话号：每打开一张表单（渠道或凭据）就 +1。保存回调是异步回来的，靠它认出「我这张表单还在不在」，
   * 免得在途期间另开的表单被迟到的回调关掉、已填内容（含密钥输入）被清掉。 */
  const formSession = useRef(0);

  const formsQuery = useModelConfigForms(enabled);
  const channelsQuery = useModelChannels(enabled);
  const createMutation = useCreateModelChannel();
  const patchMutation = usePatchModelChannel();
  const disableMutation = useDisableModelChannel();
  const addCredentialMutation = useAddModelChannelCredential();
  const activateCredentialMutation = usePatchModelChannelCredential();
  const deleteCredentialMutation = useDeleteModelChannelCredential();
  const probeMutation = useProbeModelChannel();

  const [editing, setEditing] = useState<"new" | string | null>(null);
  const [draft, setDraft] = useState<ChannelDraft>(EMPTY_CHANNEL);
  /** 正在添加凭据的渠道。 */
  const [credentialFor, setCredentialFor] = useState<ModelConfigChannel | null>(
    null,
  );
  const [credentialDraft, setCredentialDraft] =
    useState<CredentialDraft>(EMPTY_CREDENTIAL);

  // 响应形状异常（如网关回了 {}）时按「空表单」处理，不让一个 undefined 炸掉整页
  const forms: ModelConfigForms = formsQuery.data
    ? { ...EMPTY_FORMS, ...formsQuery.data }
    : EMPTY_FORMS;
  const channels = channelsQuery.data?.channels ?? [];
  // 编辑中的渠道已从列表消失（被另一位管理员改动后重取）：表单跟着关，不去拿 version=0 撞乐观锁。
  // 「新建」态不对应列表里的任何一行，恒有效
  const editingId =
    editing === "new" ||
    (editing !== null &&
      (channelsQuery.data === undefined ||
        channels.some((channel) => channel.id === editing)))
      ? editing
      : null;
  const { presets } = forms;
  const families = (forms.protocol_families ?? []).filter(
    (family) => family.available && (family.capabilities ?? []).length > 0,
  );
  // 任何写请求在途都锁住其余的行内写（启停 / 强制停用 / 探活 / 凭据增删）：两个写各带各的 version，
  // 后到的那个要么撞乐观锁，要么把先到的结果盖掉。列表重取在途也算：此刻行上的 version 还是旧的
  //（写刚成功、另一位管理员可能刚改过），按旧数据发出去只会撞 409
  const busy =
    createMutation.isPending ||
    patchMutation.isPending ||
    disableMutation.isPending ||
    probeMutation.isPending ||
    addCredentialMutation.isPending ||
    activateCredentialMutation.isPending ||
    deleteCredentialMutation.isPending ||
    channelsQuery.isFetching;

  const updateDraft = (patch: Partial<ChannelDraft>) =>
    setDraft((prev) => ({ ...prev, ...patch }));

  // 版本冲突（409）后刷新列表：否则列表里还是旧 version，用户再点一次还是 409
  const reportError = (error: unknown) =>
    reportModelConfigError(error, c, () => void channelsQuery.refetch());

  const familyLabel = (name: string) =>
    families.find((family) => family.name === name)?.label ?? name;
  const presetLabel = (name: string) =>
    presets.find((preset) => preset.name === name)?.label ?? name;
  const authLabel = (style: string) =>
    ({
      bearer: c.mcAuthBearer,
      raw: c.mcAuthRaw,
      header: c.mcAuthHeader,
      none: c.mcAuthNone,
    })[style as "bearer" | "raw" | "header" | "none"] ?? style;

  /** 选定协议族后的草稿：该协议族只有一种预设可建、且没有「任意预设」的组合时，直接替管理员选上。 */
  const withFamily = (
    next: ChannelDraft,
    protocol_family: string,
  ): ChannelDraft => {
    const { names, allowAny } = presetChoices(families, protocol_family);
    const preset = !allowAny && names.length === 1 ? (names[0] ?? "") : "";
    return withPresetDefaults(
      { ...next, protocol_family, preset },
      presets,
      next.preset,
    );
  };

  const applyFamily = (protocol_family: string) =>
    setDraft((prev) => withFamily(prev, protocol_family));

  const applyPreset = (preset: string) =>
    setDraft((prev) =>
      withPresetDefaults({ ...prev, preset }, presets, prev.preset),
    );

  const startCreate = () => {
    formSession.current += 1;
    setCredentialFor(null);
    // 受控下拉会把第一项显示出来：state 里也得是它，否则「看着是 OpenAI 兼容对话、提交的是空串」被 422 拒绝
    const family = families[0]?.name ?? "";
    setDraft(family ? withFamily(EMPTY_CHANNEL, family) : EMPTY_CHANNEL);
    setEditing("new");
  };

  const startEdit = (channel: ModelConfigChannel) => {
    formSession.current += 1;
    setCredentialFor(null);
    setDraft(channelDraft(channel));
    setEditing(channel.id);
  };

  const closeForm = () => {
    setEditing(null);
    setDraft(EMPTY_CHANNEL);
  };

  const handleSubmit = () => {
    const extra: Record<string, unknown> = { ...draft.otherExtra };
    if (draft.skillExports.length > 0) {
      extra.skill_env_exports = draft.skillExports;
    }
    if (draft.auth_style === "header") {
      extra.auth_header_name = draft.auth_header_name.trim();
    }
    const body = {
      name: draft.name.trim(),
      protocol_family: draft.protocol_family,
      base_url: draft.base_url.trim() || null,
      auth_style: draft.auth_style,
      preset: draft.preset || null,
      enabled: draft.enabled,
      extra_json: extra,
      sort_order: Number(draft.sort_order) || 0,
    };
    const onError = reportError;
    // 回调是异步回来的：按会话号只关自己这一张，在途期间另开的表单不受影响
    const session = formSession.current;
    const saved = () => {
      toast.success(c.mcSaved);
      if (formSession.current === session) closeForm();
    };
    if (editingId === "new") {
      createMutation.mutate(body, {
        onSuccess: saved,
        onError,
      });
      return;
    }
    const current = channels.find((channel) => channel.id === editingId);
    if (!current) return;
    patchMutation.mutate(
      {
        channelId: current.id,
        body: { version: current.version, ...body },
      },
      {
        onSuccess: saved,
        onError,
      },
    );
  };

  /** 停用渠道 = 其下绑定不再生效（绑定行保持启用，恢复渠道即恢复）：被生效的绑定当作回退目标时要先确认。 */
  const handleToggle = (channel: ModelConfigChannel, enabledNext: boolean) => {
    patchMutation.mutate(
      {
        channelId: channel.id,
        body: { version: channel.version, enabled: enabledNext },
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
                  channelId: channel.id,
                  version: channel.version,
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

  const handleProbe = (channel: ModelConfigChannel) =>
    probeMutation.mutate(channel.id, {
      onSuccess: (probe) => {
        if (probe.ok) toast.success(c.mcProbePassed);
        else
          toast.error(
            c.mcProbeFailed(probe.error ?? `HTTP ${probe.http_status}`),
          );
      },
      onError: reportError,
    });

  const openCredentialForm = (channel: ModelConfigChannel) => {
    formSession.current += 1;
    setEditing(null);
    setDraft(EMPTY_CHANNEL);
    setCredentialDraft({
      ...EMPTY_CREDENTIAL,
      env_var:
        presets.find((preset) => preset.name === channel.preset)
          ?.suggested_env_var ?? "",
    });
    setCredentialFor(channel);
  };

  const handleCredentialSubmit = () => {
    if (!credentialFor) return;
    const label = credentialDraft.label.trim();
    const body: ModelCredentialCreateBody =
      credentialDraft.source === "env"
        ? {
            source: "env",
            env_var: credentialDraft.env_var.trim(),
            label,
            activate: credentialDraft.activate,
          }
        : {
            source: "encrypted",
            secret: credentialDraft.secret,
            label,
            activate: credentialDraft.activate,
          };
    // 回调是异步回来的：按会话号只收自己这一张，在途期间另开的凭据表单（连同里面已填的密钥）不受影响
    const session = formSession.current;
    addCredentialMutation.mutate(
      { channelId: credentialFor.id, body },
      {
        onSuccess: () => {
          toast.success(c.mcSaved);
          if (formSession.current !== session) return;
          // 密钥值不留在任何 state 里
          setCredentialDraft(EMPTY_CREDENTIAL);
          setCredentialFor(null);
        },
        onError: reportError,
      },
    );
  };

  const handleActivateCredential = (
    channel: ModelConfigChannel,
    credential: ModelConfigCredential,
  ) =>
    activateCredentialMutation.mutate(
      {
        channelId: channel.id,
        credentialId: credential.id,
        body: { version: credential.version, active: true },
      },
      {
        onSuccess: () => toast.success(c.mcSaved),
        onError: reportError,
      },
    );

  /** 删除是硬删且密钥不回显、找不回：先确认，再带读取时的 version 发（同样受乐观锁约束）。 */
  const handleDeleteCredential = (
    channel: ModelConfigChannel,
    credential: ModelConfigCredential,
  ) => {
    void (async () => {
      if (
        !(await confirmDialog(
          buildConfirmOptions(c.mcCredentialDeleteConfirm, {
            variant: "destructive",
          }),
        ))
      ) {
        return;
      }
      deleteCredentialMutation.mutate(
        {
          channelId: channel.id,
          credentialId: credential.id,
          version: credential.version,
        },
        {
          onSuccess: () => toast.success(c.mcSaved),
          onError: reportError,
        },
      );
    })();
  };

  if (formsQuery.isError) {
    // 没有 schema 就没有可建的协议族 / 预设：给错误与重试，不渲染成「还没有渠道」的空态
    return (
      <section
        data-testid="model-channels-panel"
        className="flex flex-col gap-3"
      >
        <ModelConfigNotices
          enabled={enabled}
          onOpenCapabilities={onOpenCapabilities}
        />
        <McLoadError
          testId="mc-forms-error"
          message={consoleErrorMessage(formsQuery.error, c)}
          onRetry={() => void formsQuery.refetch()}
        />
      </section>
    );
  }

  const familyOptions = families.map((family) => ({
    value: family.name,
    label: family.label,
  }));
  // 编辑老渠道时它当前的协议族可能已不可用（未登记，或已没有任何能力组合）：保留为可选并标注。
  // 少了这一项，受控 <select> 会显示成第一项，管理员一保存就把存量值悄悄改掉
  if (
    draft.protocol_family &&
    !families.some((family) => family.name === draft.protocol_family)
  ) {
    familyOptions.push({
      value: draft.protocol_family,
      label: `${familyLabel(draft.protocol_family)}（${c.mcUnavailable}）`,
    });
  }
  const { names: offered, allowAny } = presetChoices(
    families,
    draft.protocol_family,
  );
  // 编辑老渠道时它当前的预设可能不在可选清单里（清单随后端登记变化）：保留为可选，别把存量值悄悄改掉
  const presetNames =
    draft.preset && !offered.includes(draft.preset)
      ? [draft.preset, ...offered]
      : offered;
  const presetOptions = [
    { value: "", label: c.mcPresetAny, disabled: !allowAny },
    ...presetNames.map((name) => ({
      value: name,
      label: presetLabel(name),
      disabled: false,
    })),
  ];

  return (
    <section data-testid="model-channels-panel" className="flex flex-col gap-3">
      <ModelConfigNotices
        enabled={enabled}
        onOpenCapabilities={onOpenCapabilities}
      />

      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-medium">{c.mcChannelsTitle}</h2>
          <p className="text-muted-foreground text-xs">
            {c.mcChannelsSubtitle}
          </p>
        </div>
        {editingId === null && credentialFor === null && (
          <Button
            size="sm"
            variant="outline"
            data-testid="mc-channel-new"
            onClick={startCreate}
          >
            {c.mcNewChannel}
          </Button>
        )}
      </div>

      {editingId !== null && (
        <div
          data-testid="mc-channel-form"
          className="flex flex-col gap-3 rounded-xl border p-3"
        >
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <McField label={c.mcName} testId="mc-field-name">
              <Input
                data-testid="mc-channel-name-input"
                className="h-7 text-xs"
                value={draft.name}
                onChange={(event) => updateDraft({ name: event.target.value })}
              />
            </McField>
            <McField label={c.mcProtocolFamily} testId="mc-field-family">
              <McSelect
                value={draft.protocol_family}
                onChange={applyFamily}
                options={familyOptions}
                disabled={editingId !== "new"}
              />
            </McField>
            <McField label={c.mcPreset} testId="mc-field-preset">
              <McSelect
                value={draft.preset}
                onChange={applyPreset}
                options={presetOptions}
              />
            </McField>
            <McField label={c.mcBaseUrl} testId="mc-field-base-url">
              <Input
                data-testid="mc-channel-base-url-input"
                className="h-7 font-mono text-xs"
                placeholder="https://"
                value={draft.base_url}
                onChange={(event) =>
                  updateDraft({ base_url: event.target.value })
                }
              />
            </McField>
            <McField label={c.mcAuthStyle} testId="mc-field-auth-style">
              <McSelect
                value={draft.auth_style}
                onChange={(auth_style) => updateDraft({ auth_style })}
                options={(forms.auth_styles ?? []).map((style) => ({
                  value: style,
                  label: authLabel(style),
                }))}
              />
            </McField>
            <McField label={c.mcSortOrder} testId="mc-field-sort-order">
              <Input
                data-testid="mc-channel-sort-order-input"
                type="number"
                className="h-7 w-24 text-xs tabular-nums"
                value={draft.sort_order}
                onChange={(event) =>
                  updateDraft({ sort_order: event.target.value })
                }
              />
            </McField>
            {draft.auth_style === "header" && (
              <McField label={c.mcAuthHeaderName} testId="mc-field-auth-header">
                <Input
                  data-testid="mc-channel-auth-header-input"
                  className="h-7 font-mono text-xs"
                  value={draft.auth_header_name}
                  onChange={(event) =>
                    updateDraft({ auth_header_name: event.target.value })
                  }
                />
              </McField>
            )}
          </div>

          <div className="flex flex-col gap-2">
            <McToggle
              checked={draft.enabled}
              onChange={(enabled) => updateDraft({ enabled })}
              label={c.mcEnabled}
              testId="mc-channel-enabled-input"
            />
            {(forms.skill_export_env_names ?? []).length > 0 && (
              <div
                className="flex flex-col gap-1 text-xs"
                data-testid="mc-field-skill-exports"
              >
                <span className="text-muted-foreground font-medium">
                  {c.mcSkillExports}
                </span>
                <div className="flex flex-wrap gap-3">
                  {(forms.skill_export_env_names ?? []).map((name) => (
                    <McToggle
                      key={name}
                      checked={draft.skillExports.includes(name)}
                      onChange={(checked) =>
                        updateDraft({
                          skillExports: checked
                            ? [...draft.skillExports, name]
                            : draft.skillExports.filter(
                                (item) => item !== name,
                              ),
                        })
                      }
                      label={name}
                    />
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="flex gap-2">
            <Button
              size="sm"
              data-testid="mc-channel-save"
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

      {credentialFor !== null && (
        <div
          data-testid="mc-credential-form"
          className="flex flex-col gap-3 rounded-xl border p-3"
        >
          <h3 className="text-xs font-medium">
            {c.mcAddCredentialFor(credentialFor.name)}
          </h3>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <McField
              label={c.mcCredentialSource}
              testId="mc-field-credential-source"
            >
              <McSelect
                value={credentialDraft.source}
                onChange={(source) =>
                  setCredentialDraft((prev) => ({
                    ...prev,
                    source: source === "encrypted" ? "encrypted" : "env",
                  }))
                }
                options={[
                  { value: "env", label: c.mcSourceEnv, disabled: false },
                  {
                    value: "encrypted",
                    label: c.mcSourceEncrypted,
                    disabled: !forms.master_key_configured,
                  },
                ]}
              />
            </McField>
            {credentialDraft.source === "env" ? (
              <McField
                label={c.mcCredentialEnvVar}
                hint={c.mcCredentialEnvVarHint}
                testId="mc-field-credential-env"
              >
                <Input
                  data-testid="mc-credential-env-input"
                  className="h-7 font-mono text-xs"
                  placeholder="QIHU_API_KEY"
                  value={credentialDraft.env_var}
                  onChange={(event) =>
                    setCredentialDraft((prev) => ({
                      ...prev,
                      env_var: event.target.value,
                    }))
                  }
                />
              </McField>
            ) : (
              <McField
                label={c.mcCredentialSecret}
                hint={c.mcSecretNeverShown}
                testId="mc-field-credential-secret"
              >
                <Input
                  data-testid="mc-credential-secret-input"
                  type="password"
                  autoComplete="new-password"
                  className="h-7 font-mono text-xs"
                  value={credentialDraft.secret}
                  onChange={(event) =>
                    setCredentialDraft((prev) => ({
                      ...prev,
                      secret: event.target.value,
                    }))
                  }
                />
              </McField>
            )}
            <McField
              label={c.mcCredentialLabel}
              testId="mc-field-credential-label"
            >
              <Input
                data-testid="mc-credential-label-input"
                className="h-7 text-xs"
                value={credentialDraft.label}
                onChange={(event) =>
                  setCredentialDraft((prev) => ({
                    ...prev,
                    label: event.target.value,
                  }))
                }
              />
            </McField>
          </div>
          {!forms.master_key_configured && (
            <p className="text-[10px] text-amber-600 dark:text-amber-400">
              {c.mcMasterKeyMissing}
            </p>
          )}
          <div className="flex items-center gap-4">
            <McToggle
              checked={credentialDraft.activate}
              onChange={(activate) =>
                setCredentialDraft((prev) => ({ ...prev, activate }))
              }
              label={c.mcCredentialActivate}
              testId="mc-credential-activate-input"
            />
            <Button
              size="sm"
              data-testid="mc-credential-save"
              disabled={busy}
              onClick={handleCredentialSubmit}
            >
              {c.mcSave}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setCredentialDraft(EMPTY_CREDENTIAL);
                setCredentialFor(null);
              }}
            >
              {c.mcCancel}
            </Button>
          </div>
        </div>
      )}

      {channelsQuery.isLoading ? (
        <div className="text-muted-foreground rounded-xl border p-4 text-xs">
          {c.loading}
        </div>
      ) : channelsQuery.error ? (
        <div className="flex items-center justify-center gap-2 rounded-xl border p-4 text-xs">
          <span className="text-muted-foreground">
            {consoleErrorMessage(channelsQuery.error, c)}
          </span>
          <Button
            variant="outline"
            size="sm"
            onClick={() => channelsQuery.refetch()}
          >
            {c.retry}
          </Button>
        </div>
      ) : channels.length === 0 ? (
        <div
          data-testid="mc-channels-empty"
          className="text-muted-foreground rounded-xl border p-4 text-xs"
        >
          {c.mcNoChannels}
        </div>
      ) : (
        <div className="bg-card/60 overflow-hidden rounded-xl border">
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-muted-foreground border-b">
                <tr>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcName}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcProtocolFamily}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcBaseUrl}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcAuthStyle}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcCredentials}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcEnabled}
                  </th>
                  <th className="px-3 py-2.5 text-left font-medium">
                    {c.mcActions}
                  </th>
                </tr>
              </thead>
              <tbody>
                {channels.map((channel) => (
                  <tr
                    key={channel.id}
                    className="border-b last:border-0"
                    data-testid={`mc-channel-row-${channel.id}`}
                  >
                    <td className="px-3 py-2">
                      <div className="flex flex-col">
                        <span className="font-medium">{channel.name}</span>
                        <span className="text-muted-foreground text-[10px]">
                          {channel.preset
                            ? presetLabel(channel.preset)
                            : c.mcPresetAny}
                          {channel.extra_json.seeded_from
                            ? ` · ${c.mcSeedFromYaml}`
                            : ""}
                        </span>
                      </div>
                    </td>
                    <td className="px-3 py-2">
                      {familyLabel(channel.protocol_family)}
                    </td>
                    <td className="text-muted-foreground px-3 py-2 font-mono text-[10px]">
                      {channel.base_url ?? "—"}
                    </td>
                    <td className="px-3 py-2">
                      {authLabel(channel.auth_style)}
                    </td>
                    <td className="px-3 py-2">
                      <div className="flex flex-col gap-1">
                        {channel.credentials.length === 0 && (
                          <span className="text-muted-foreground text-[10px]">
                            —
                          </span>
                        )}
                        {channel.credentials.map((credential) => (
                          <div
                            key={credential.id}
                            className="flex items-center gap-1.5"
                            data-testid={`mc-credential-${credential.id}`}
                          >
                            <McBadge
                              tone={credential.active ? "ok" : "neutral"}
                            >
                              {credential.source === "env"
                                ? c.mcSourceEnv
                                : c.mcSourceEncrypted}{" "}
                              · {credentialRef(credential)}
                            </McBadge>
                            {!credential.active && (
                              <button
                                type="button"
                                className="text-[10px] underline"
                                data-testid={`mc-credential-activate-${credential.id}`}
                                disabled={busy}
                                onClick={() =>
                                  handleActivateCredential(channel, credential)
                                }
                              >
                                {c.mcSetActive}
                              </button>
                            )}
                            <button
                              type="button"
                              className="text-[10px] text-red-600 underline dark:text-red-400"
                              data-testid={`mc-credential-delete-${credential.id}`}
                              disabled={busy}
                              onClick={() =>
                                handleDeleteCredential(channel, credential)
                              }
                            >
                              {c.mcDeleteCredential}
                            </button>
                            {credential.label && (
                              <span
                                className="text-muted-foreground text-[10px]"
                                title={credential.label}
                              >
                                {credential.label}
                              </span>
                            )}
                          </div>
                        ))}
                      </div>
                    </td>
                    <td className="px-3 py-2">
                      <input
                        type="checkbox"
                        className="size-3.5"
                        data-testid={`mc-channel-enabled-${channel.id}`}
                        aria-label={c.mcEnabled}
                        checked={channel.enabled}
                        disabled={busy}
                        onChange={(event) =>
                          handleToggle(channel, event.target.checked)
                        }
                      />
                    </td>
                    <td className="px-3 py-2">
                      <div className="flex flex-wrap gap-2">
                        <button
                          type="button"
                          className="text-[10px] underline"
                          data-testid={`mc-channel-edit-${channel.id}`}
                          onClick={() => startEdit(channel)}
                        >
                          {c.mcEdit}
                        </button>
                        <button
                          type="button"
                          className="text-[10px] underline"
                          data-testid={`mc-channel-credential-${channel.id}`}
                          onClick={() => openCredentialForm(channel)}
                        >
                          {c.mcAddCredential}
                        </button>
                        {/* 渠道级探活只有连通档：协议族不在后端导出的白名单里时点下去必然 422，索性不渲染 */}
                        {forms.channel_probe_families.includes(
                          channel.protocol_family,
                        ) && (
                          <button
                            type="button"
                            className="text-[10px] underline"
                            data-testid={`mc-channel-probe-${channel.id}`}
                            disabled={busy}
                            onClick={() => handleProbe(channel)}
                          >
                            {c.mcProbeConnect}
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
