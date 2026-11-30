"use client";

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  deleteUserAvatar,
  updateUserUsername,
  uploadUserAvatar,
} from "@/core/account/api";
import { type AdminUser } from "@/core/account/types";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

import { ProfileEditor } from "./profile-editor";

/**
 * An admin correcting another account's username and avatar. Email, role and status are shown but
 * can't be changed here (or anywhere in this release).
 *
 * Mounted only while editing, so every session starts with a clean draft and no leftover message —
 * nothing is kept in storage. A write that succeeds hands the returned user to the parent (which
 * replaces that row); a write that fails changes nothing and leaves the dialog open. When the target
 * is the signed-in admin, `refreshUser()` runs too so the sidebar follows at once.
 */
export function EditUserDialog({
  target,
  onClose,
  onUpdated,
}: {
  target: AdminUser;
  onClose: () => void;
  onUpdated: (user: AdminUser) => void;
}) {
  const { t } = useI18n();
  const { user: me, refreshUser } = useAuth();

  async function applyWrite(updated: AdminUser) {
    onUpdated(updated);
    if (me?.id === updated.id) await refreshUser();
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent className="sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{t.account.users.editTitle}</DialogTitle>
          <DialogDescription>
            {t.account.users.editDescription}
          </DialogDescription>
        </DialogHeader>

        <ProfileEditor
          subject={target}
          onSaveUsername={async (username) =>
            applyWrite(await updateUserUsername(target.id, username))
          }
          onUploadAvatar={async (file) =>
            applyWrite(await uploadUserAvatar(target.id, file))
          }
          onRemoveAvatar={async () =>
            applyWrite(await deleteUserAvatar(target.id))
          }
        />

        <div className="grid grid-cols-[max-content_max-content] items-center gap-x-4 gap-y-2">
          <span className="text-muted-foreground text-sm">{t.auth.email}</span>
          <span className="text-sm font-medium" data-testid="edit-user-email">
            {target.email}
          </span>
          <span className="text-muted-foreground text-sm">
            {t.account.profile.role}
          </span>
          <span className="text-sm font-medium" data-testid="edit-user-role">
            {target.system_role === "admin"
              ? t.sidebar.roleAdmin
              : t.sidebar.roleUser}
          </span>
        </div>
      </DialogContent>
    </Dialog>
  );
}
