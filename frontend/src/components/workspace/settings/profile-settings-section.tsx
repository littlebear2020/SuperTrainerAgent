"use client";

import {
  deleteMyAvatar,
  updateMyUsername,
  uploadMyAvatar,
} from "@/core/account/api";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

import { ProfileEditor } from "./profile-editor";
import { SettingsSection } from "./settings-section";

const NO_SUBJECT = {};

/**
 * Settings → Account → Profile: the signed-in user's avatar and username (via the shared
 * `ProfileEditor`) plus their read-only email and role.
 *
 * Every successful write is followed by `refreshUser()` so the sidebar and this page switch to the
 * new identity at once — there is no second copy of the user here.
 */
export function ProfileSettingsSection() {
  const { t } = useI18n();
  const { user, isAdmin, refreshUser } = useAuth();

  return (
    <SettingsSection title={t.account.profile.title}>
      <div className="space-y-6">
        <ProfileEditor
          subject={user ?? NO_SUBJECT}
          onSaveUsername={async (username) => {
            await updateMyUsername(username);
            await refreshUser();
          }}
          onUploadAvatar={async (file) => {
            await uploadMyAvatar(file);
            await refreshUser();
          }}
          onRemoveAvatar={async () => {
            await deleteMyAvatar();
            await refreshUser();
          }}
        />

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
      </div>
    </SettingsSection>
  );
}
