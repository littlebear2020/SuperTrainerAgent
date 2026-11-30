"use client";

import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  deleteMyAvatar,
  updateMyUsername,
  uploadMyAvatar,
} from "@/core/account/api";
import { describeAccountError } from "@/core/account/messages";
import {
  USERNAME_MAX_LENGTH,
  USERNAME_MIN_LENGTH,
  usernameLength,
} from "@/core/account/profile";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

import { SettingsSection } from "./settings-section";
import { UserAvatar } from "./user-avatar";

// Only a hint for the file picker; the gateway decides by the real image format.
const AVATAR_ACCEPT = "image/jpeg,image/png,image/webp";

type Notice = { kind: "success" | "error"; text: string };

/**
 * Settings → Account → Profile: avatar, username, and the (read-only) email and role.
 *
 * Every successful write is followed by `refreshUser()` so the sidebar and this page switch to the
 * new identity at once — there is no second copy of the user here. The username field shows
 * `draft ?? user.username` rather than being synced from the user in an effect: an untouched
 * field simply follows the user, and a save resets the draft.
 */
export function ProfileSettingsSection() {
  const { t } = useI18n();
  const { user, isAdmin, refreshUser } = useAuth();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);

  const currentUsername = user?.username ?? "";
  const value = draft ?? currentUsername;
  const dirty = draft !== null && draft.trim() !== currentUsername;
  const hasAvatar = Boolean(user?.avatar_url);

  async function run(
    action: () => Promise<unknown>,
    successText: string,
    afterRefresh?: () => void,
  ) {
    setBusy(true);
    setNotice(null);
    try {
      await action();
      await refreshUser();
      // Only now: dropping the draft earlier would flash the old username back into the field.
      afterRefresh?.();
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
      () => updateMyUsername(username),
      t.account.profile.usernameSaved,
      () => setDraft(null),
    );
  }

  async function handlePickFile(event: React.ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget;
    const file = input.files?.[0];
    input.value = ""; // picking the same file again must fire `change` again
    if (!file || busy) return;
    await run(() => uploadMyAvatar(file), t.account.profile.avatarUpdated);
  }

  async function handleRemoveAvatar() {
    if (busy) return;
    await run(() => deleteMyAvatar(), t.account.profile.avatarRemoved);
  }

  return (
    <SettingsSection title={t.account.profile.title}>
      <div className="space-y-6">
        <div className="space-y-2">
          <span className="text-sm font-medium">
            {t.account.profile.avatar}
          </span>
          <div className="flex items-center gap-4">
            <UserAvatar user={user} className="size-16 text-2xl" />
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
          <label htmlFor="profile-username" className="text-sm font-medium">
            {t.account.profile.username}
          </label>
          <div className="flex gap-2">
            <Input
              id="profile-username"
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

        <div className="space-y-2">
          <div className="grid grid-cols-[max-content_max-content] items-center gap-x-4 gap-y-2">
            <span className="text-muted-foreground text-sm">
              {t.auth.email}
            </span>
            <span className="text-sm font-medium" data-testid="profile-email">
              {user?.email ?? "—"}
            </span>
            <span className="text-muted-foreground text-sm">
              {t.account.profile.role}
            </span>
            <span className="text-sm font-medium" data-testid="profile-role">
              {user
                ? isAdmin
                  ? t.sidebar.roleAdmin
                  : t.sidebar.roleUser
                : "—"}
            </span>
          </div>
          <p className="text-muted-foreground text-xs">
            {t.account.profile.emailHint}
          </p>
        </div>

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
    </SettingsSection>
  );
}
