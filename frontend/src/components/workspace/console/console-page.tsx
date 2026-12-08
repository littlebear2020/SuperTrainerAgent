"use client";

import { useState } from "react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useConsoleStats, useIsConsoleAdmin } from "@/core/console/hooks";
import type { ModelConfigCapability } from "@/core/console/model-config/types";
import type { ConsoleRunSortKey, SortDirection } from "@/core/console/types";
import { useI18n } from "@/core/i18n/hooks";

import { ConsoleCapabilitiesPanel } from "./console-capabilities-panel";
import { ConsoleChannelsPanel } from "./console-channels-panel";
import { ConsoleCostPanel } from "./console-cost-panel";
import { ConsoleOverviewPanel } from "./console-overview-panel";
import { ConsolePricingPanel } from "./console-pricing-panel";
import { ALL_STATUS_VALUE, ConsoleRunsPanel } from "./console-runs-panel";
import { ALL_USERS_VALUE, ConsoleUserPicker } from "./console-user-picker";

const WINDOW_OPTIONS = [7, 14, 30, 90];

type ConsoleTab =
  | "overview"
  | "runs"
  | "cost"
  | "pricing"
  | "channels"
  | "capabilities";
type PricingSection = "model" | "media";

/**
 * Admin operations console.
 *
 * Route-level gating lives in `ConsoleRolePage`; this component only renders
 * for admins and organizes platform data into four modules (overview / runs /
 * cost / pricing) plus two model-config tabs that are admin-only on their own
 * (model channels / capabilities). Query ownership lives inside each module
 * panel so unmounted modules do not fire network requests.
 */
export function ConsolePage() {
  const { t } = useI18n();
  const c = t.console;

  const [activeTab, setActiveTab] = useState<ConsoleTab>("overview");
  const [selectedUser, setSelectedUser] = useState(ALL_USERS_VALUE);
  const [days, setDays] = useState(7);
  const [status, setStatus] = useState(ALL_STATUS_VALUE);
  const [sortBy, setSortBy] = useState<ConsoleRunSortKey>("created_at");
  const [sortDir, setSortDir] = useState<SortDirection>("desc");
  const [offset, setOffset] = useState(0);
  const [pricingSection, setPricingSection] = useState<PricingSection>("model");
  const [capability, setCapability] = useState<ModelConfigCapability>("llm");

  // 模型渠道 / 能力配置只对管理员可见。本组件已由 ConsoleRolePage 做角色门控，
  // 这里再判一次是为了让页签清单自己成立，不依赖外层调用方。
  const isAdmin = useIsConsoleAdmin();
  const isModelConfigTab =
    activeTab === "channels" || activeTab === "capabilities";
  // 当前停在模型配置页签上、但它对现在的身份不可见
  const modelConfigTabHidden = isModelConfigTab && !isAdmin;

  const userId = selectedUser !== ALL_USERS_VALUE ? selectedUser : undefined;
  const showUserPicker = activeTab !== "pricing" && !isModelConfigTab;
  const showWindowPicker = activeTab === "overview" || activeTab === "cost";

  // Currency for the runs cost column. /console/runs has no currency field, so
  // the page (always mounted while on this route) subscribes to the same
  // windowed stats key the overview uses. That keeps one shared cache entry:
  // switching tabs never re-subscribes, and pricing (which needs no currency)
  // disables the subscription entirely.
  const currencyQuery = useConsoleStats(userId, days, {
    enabled: activeTab !== "pricing" && !isModelConfigTab,
  });
  const currency = currencyQuery.data?.currency ?? null;

  const handleSort = (key: ConsoleRunSortKey) => {
    if (key === sortBy) {
      setSortDir((prev) => (prev === "asc" ? "desc" : "asc"));
    } else {
      setSortBy(key);
      setSortDir("desc");
    }
    setOffset(0);
  };

  const resetPaging =
    <T,>(setter: (value: T) => void) =>
    (value: T) => {
      setter(value);
      setOffset(0);
    };

  const handleOpenRuns = (preset?: {
    sortBy: ConsoleRunSortKey;
    sortDir: SortDirection;
  }) => {
    setStatus(ALL_STATUS_VALUE);
    setOffset(0);
    if (preset) {
      setSortBy(preset.sortBy);
      setSortDir(preset.sortDir);
    }
    setActiveTab("runs");
  };

  const handleOpenPricing = (section?: PricingSection) => {
    if (section) {
      setPricingSection(section);
    }
    setActiveTab("pricing");
  };

  const handleSelectUser = (nextUserId: string) => {
    setSelectedUser(nextUserId);
    setStatus(ALL_STATUS_VALUE);
    setOffset(0);
    setActiveTab("runs");
  };

  const tabs: Array<{ key: ConsoleTab; label: string }> = [
    { key: "overview", label: c.tabOverview },
    { key: "runs", label: c.tabRuns },
    { key: "cost", label: c.tabCost },
    { key: "pricing", label: c.tabPricing },
    // 模型配置两个页签紧邻「定价」，仅管理员可见
    ...(isAdmin
      ? [
          { key: "channels" as ConsoleTab, label: c.tabChannels },
          {
            key: "capabilities" as ConsoleTab,
            label: c.tabCapabilities,
          },
        ]
      : []),
  ];

  return (
    <div className="flex size-full flex-col gap-4 overflow-y-auto p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold">{c.titleAdmin}</h1>
          <p className="text-muted-foreground text-xs">{c.subtitleAdmin}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ConsoleUserPicker
            enabled={showUserPicker}
            value={selectedUser}
            onChange={resetPaging(setSelectedUser)}
          />
          {showWindowPicker && (
            <Select
              value={String(days)}
              onValueChange={(value) => setDays(Number(value))}
            >
              <SelectTrigger
                className="h-8 w-[120px] text-xs"
                data-testid="console-window-picker"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {WINDOW_OPTIONS.map((option) => (
                  <SelectItem
                    key={option}
                    value={String(option)}
                    className="text-xs"
                  >
                    {c.lastNDays.replace("{n}", String(option))}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </div>
      </header>

      <div className="flex flex-wrap gap-1" data-testid="console-top-tabs">
        {tabs.map((tab) => (
          <button
            key={tab.key}
            data-testid={`console-tab-${tab.key}`}
            onClick={() => setActiveTab(tab.key)}
            className={`rounded px-3 py-1.5 text-xs font-medium transition-colors ${
              activeTab === tab.key ||
              (tab.key === "overview" && modelConfigTabHidden)
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-muted"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* 管理员身份中途变化时模型配置页签从清单里消失：停在它上面的视图退回总览 */}
      {(activeTab === "overview" || modelConfigTabHidden) && (
        <ConsoleOverviewPanel
          days={days}
          userId={userId}
          onOpenRuns={handleOpenRuns}
          onOpenPricing={handleOpenPricing}
          onSelectUser={handleSelectUser}
        />
      )}
      {activeTab === "runs" && (
        <ConsoleRunsPanel
          userId={userId}
          currency={currency}
          status={status}
          sortBy={sortBy}
          sortDir={sortDir}
          offset={offset}
          onStatusChange={resetPaging(setStatus)}
          onSort={handleSort}
          onPageChange={setOffset}
        />
      )}
      {activeTab === "cost" && (
        <ConsoleCostPanel
          days={days}
          userId={userId}
          onOpenPricing={handleOpenPricing}
        />
      )}
      {activeTab === "pricing" && (
        <ConsolePricingPanel
          enabled={true}
          section={pricingSection}
          onSectionChange={setPricingSection}
        />
      )}
      {activeTab === "channels" && isAdmin && (
        <ConsoleChannelsPanel
          enabled={isAdmin}
          onOpenCapabilities={() => setActiveTab("capabilities")}
        />
      )}
      {activeTab === "capabilities" && isAdmin && (
        <ConsoleCapabilitiesPanel
          enabled={isAdmin}
          capability={capability}
          onCapabilityChange={setCapability}
        />
      )}
    </div>
  );
}
