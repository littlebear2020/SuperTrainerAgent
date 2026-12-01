"use client";

import { Settings2Icon } from "lucide-react";
import { useState } from "react";

import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar";
import { GUEST_NAME, getDisplayName } from "@/core/account/profile";
import { useAuth, type User } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

import { SettingsDialog } from "./settings";
import { UserAvatar } from "./settings/user-avatar";

function NavUserContent({
  user,
  isAdmin,
  isSidebarOpen,
  t,
}: {
  user: User | null;
  isAdmin: boolean;
  isSidebarOpen: boolean;
  t: ReturnType<typeof useI18n>["t"];
}) {
  const displayName = getDisplayName(user);
  const email = user?.email ?? "";
  const avatar = <UserAvatar user={user} />;

  if (!isSidebarOpen) {
    return (
      <div className="flex size-full items-center justify-center">{avatar}</div>
    );
  }

  return (
    <div
      // The tooltip is the real email (the name above may be a chosen username); guest has none.
      title={email.trim() ? email : GUEST_NAME}
      className="flex min-w-0 flex-1 items-center gap-2.5 text-left text-sm"
    >
      {avatar}
      <div className="flex min-w-0 flex-col">
        <span className="text-foreground truncate text-[13px] font-medium">
          {displayName}
        </span>
        <span className="text-muted-foreground text-[10px]">
          {isAdmin ? t.sidebar.roleAdmin : t.sidebar.roleUser}
        </span>
      </div>
    </div>
  );
}

export function WorkspaceNavMenu() {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const { open: isSidebarOpen } = useSidebar();
  const { t } = useI18n();
  const { user, isAdmin } = useAuth();

  return (
    <>
      <SettingsDialog
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        defaultSection="appearance"
      />
      <SidebarMenu className="w-full">
        <SidebarMenuItem className="flex items-center gap-1">
          <NavUserContent
            user={user}
            isAdmin={isAdmin}
            isSidebarOpen={isSidebarOpen}
            t={t}
          />
          {isSidebarOpen && (
            <SidebarMenuButton
              aria-label={t.common.settings}
              className="size-8 shrink-0"
              onClick={() => setSettingsOpen(true)}
            >
              <Settings2Icon />
            </SidebarMenuButton>
          )}
        </SidebarMenuItem>
      </SidebarMenu>
    </>
  );
}
