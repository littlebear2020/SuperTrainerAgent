"use client";

import { useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { describeAccountError } from "@/core/account/messages";
import {
  type IdentityUser,
  USERNAME_MAX_LENGTH,
  USERNAME_MIN_LENGTH,
  usernameLength,
} from "@/core/account/profile";
import { useI18n } from "@/core/i18n/hooks";

import { UserAvatar } from "./user-avatar";

// Only a hint for the file picker; the gateway decides by the real image format.
const AVATAR_ACCEPT = "image/jpeg,image/png,image/webp";

type Notice = { kind: "success" | "error"; text: string };

export interface ProfileEditorProps {
  /** Whose profile this edits: the avatar, the username field and the avatar buttons follow it. */
  subject: IdentityUser;
  /**
   * The three writes. Each must resolve only once the caller has *applied* the result (refreshed the
   * signed-in user, or replaced the row in the admin list): the editor shows success and drops its
   * username draft right after, so resolving early would flash the old value back into the field.
   */
  onSaveUsername: (username: string) => Promise<unknown>;
  onUploadAvatar: (file: File) => Promise<unknown>;
  onRemoveAvatar: () => Promise<unknown>;
}

/**
 * Avatar + username editing, shared by the signed-in user's own profile page and the admin's
 * "edit user" dialog — one set of validation rules, error messages and busy handling for both.
 *
 * The username field shows `draft ?? subject.username` rather than being synced from `subject` in
 * an effect: an untouched field simply follows the subject, and a successful save resets the draft.
 */
export function ProfileEditor({
  subject,
  onSaveUsername,
  onUploadAvatar,
  onRemoveAvatar,
}: ProfileEditorProps) {
  const { t } = useI18n();
  // Per-instance: the profile page and the admin's edit dialog can be mounted at the same time.
  const usernameId = useId();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);

  const currentUsername = subject.username ?? "";
  const value = draft ?? currentUsername;
  const dirty = draft !== null && draft.trim() !== currentUsername;
  const hasAvatar = Boolean(subject.avatar_url);

  async function run(
    action: () => Promise<unknown>,
    successText: string,
    afterWrite?: () => void,
  ) {
    setBusy(true);
    setNotice(null);
    try {
      await action();
      afterWrite?.();
      setNotice({ kind: "success", text: successText });
    } catch (error) {
      setNotice({ kind: "error", text: describeAccountError(error, t) });
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveUsername(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !dirty) return;

    const username = value.trim();
    // The gateway is the authority on the format; this only spares a round trip for the obvious
    // cases. A username can't be cleared, so blank is a message, not a request.
    if (!username) {
      setNotice({ kind: "error", text: t.account.errors.usernameRequired });
      return;
    }
    const length = usernameLength(username);
    if (length < USERNAME_MIN_LENGTH || length > USERNAME_MAX_LENGTH) {
      setNotice({ kind: "error", text: t.account.errors.usernameInvalid });
      return;
    }

    await run(
      () => onSaveUsername(username),
      t.account.profile.usernameSaved,
      () => setDraft(null),
    );
  }

  async function handlePickFile(event: React.ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    const file = input.files?.[0];
    input.value = ""; // picking the same file again must fire `change` again
    if (!file || busy) return;
    await run(() => onUploadAvatar(file), t.account.profile.avatarUpdated);
  }

  async function handleRemoveAvatar() {
    if (busy) return;
    await run(() => onRemoveAvatar(), t.account.profile.avatarRemoved);
  }

  return (
    <div className="space-y-6">
      <div className="space-y-2">
        <span className="text-sm font-medium">{t.account.profile.avatar}</span>
        <div className="flex items-center gap-4">
          <UserAvatar user={subject} className="size-16 text-2xl" />
          <div className="space-y-2">
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="profile-avatar-upload"
                disabled={busy}
                onClick={() => fileInputRef.current?.click()}
              >
                {hasAvatar
                  ? t.account.profile.changeAvatar
                  : t.account.profile.uploadAvatar}
              </Button>
              {hasAvatar && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid="profile-avatar-remove"
                  disabled={busy}
                  onClick={() => void handleRemoveAvatar()}
                >
                  {t.account.profile.removeAvatar}
                </Button>
              )}
            </div>
            <p className="text-muted-foreground text-xs">
              {t.account.profile.avatarHint}
            </p>
          </div>
          <input
            ref={fileInputRef}
            type="file"
            accept={AVATAR_ACCEPT}
            className="hidden"
            tabIndex={-1}
            aria-label={t.account.profile.uploadAvatar}
            data-testid="profile-avatar-file-input"
            onChange={(event) => void handlePickFile(event)}
          />
        </div>
      </div>

      <form
        onSubmit={(event) => void handleSaveUsername(event)}
        className="max-w-sm space-y-2"
      >
        <label htmlFor={usernameId} className="text-sm font-medium">
          {t.account.profile.username}
        </label>
        <div className="flex gap-2">
          <Input
            id={usernameId}
            data-testid="profile-username-input"
            value={value}
            onChange={(event) => setDraft(event.target.value)}
            placeholder={t.account.profile.usernamePlaceholder}
            autoComplete="off"
            spellCheck={false}
          />
          <Button
            type="submit"
            variant="outline"
            size="sm"
            data-testid="profile-username-save"
            disabled={busy || !dirty}
          >
            {busy ? t.auth.pleaseWait : t.common.save}
          </Button>
        </div>
        <p className="text-muted-foreground text-xs">
          {t.account.profile.usernameHint}
        </p>
      </form>

      {notice && (
        <p
          role={notice.kind === "error" ? "alert" : "status"}
          className={
            notice.kind === "error"
              ? "text-sm text-red-500"
              : "text-sm text-green-500"
          }
        >
          {notice.text}
        </p>
      )}
    </div>
  );
}
