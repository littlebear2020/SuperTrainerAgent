"use client";

import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";

import {
  SidebarGroup,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import { BetaBadge } from "@/components/workspace/beta-badge";
import { useIsConsoleAdmin } from "@/core/console/hooks";
import { useI18n } from "@/core/i18n/hooks";
import {
  isNavItemActive,
  navItemsForRole,
} from "@/core/workspace/nav-routes";

export function WorkspaceNavChatList() {
  const { t } = useI18n();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const isConsoleAdmin = useIsConsoleAdmin();
  const navItems = navItemsForRole(isConsoleAdmin);
  return (
    <SidebarGroup className="pt-1">
      <SidebarGroupLabel className="text-muted-foreground text-[10px] font-semibold tracking-[1.2px] uppercase">
        {t.sidebar.mySpace}
      </SidebarGroupLabel>
      <SidebarMenu>
        {/* DSN-002（2026-09-14）：从 nav-routes 单一事实源 map 渲染（⌘K 同源）。 */}
        {navItems.map((item) => {
          const label = t.sidebar[item.labelKey];
          const Icon = item.icon;
          return (
            <SidebarMenuItem key={item.href}>
              <SidebarMenuButton
                isActive={isNavItemActive(item, pathname, searchParams)}
                asChild
              >
                <Link className="text-muted-foreground" href={item.href}>
                  <Icon size={16} />
                  <span>{label}</span>
                  {item.badge === "beta" && <BetaBadge />}
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          );
        })}
      </SidebarMenu>
    </SidebarGroup>
  );
}
