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
import { ConsoleModelsPanel } from "./console-models-panel";
import { ConsoleOverviewPanel } from "./console-overview-panel";
import { ConsolePricingPanel } from "./console-pricing-panel";
import { ALL_STATUS_VALUE, ConsoleRunsPanel } from "./console-runs-panel";
import { ALL_USERS_VALUE, ConsoleUserPicker } from "./console-user-picker";

const WINDOW_OPTIONS = [7, 14, 30, 90];

type ConsoleTab =
  | "models"
  | "overview"
  | "runs"
  | "cost"
  | "pricing"
  | "advanced";
type AdvancedTab = "channels" | "capabilities" | "pricing";
type PricingSection = "model" | "media";

const tabButtonClass = (active: boolean): string =>
  `rounded px-3 py-1.5 text-xs font-medium transition-colors ${
    active
      ? "bg-primary text-primary-foreground"
      : "text-muted-foreground hover:bg-muted"
  }`;

/**
 * Admin operations console.
 *
 * Route-level gating lives in `ConsoleRolePage`; this component only renders
 * for admins and organizes platform data into top-level modules. Admins land
 * on 「模型」 (account cards + the add-model wizard) and find the three
 * model-config screens — channels / capability bindings / pricing — under
 * 「高级配置」; regular users (defensive branch, they are redirected away by
 * `ConsoleRolePage`) keep the four original modules with pricing on top.
 * Query ownership lives inside each module panel so unmounted modules do not
 * fire network requests.
 */
export function ConsolePage() {
  const { t } = useI18n();
  const c = t.console;

  // 默认落点用渲染期推导，不写 effect：管理员先看到「模型」，其余情况（普通用户，
  // 或停在已对当前身份不可见的页签上）回落到总览。ConsolePage 只在已登录时挂载、
  // initialUser 来自服务端守卫，所以首帧 isAdmin 已定，不会先闪一下总览；身份中途
  // 变化时推导值自动回落。
  const [picked, setPicked] = useState<ConsoleTab | null>(null);
  const [advancedTab, setAdvancedTab] = useState<AdvancedTab>("channels");
  const [selectedUser, setSelectedUser] = useState(ALL_USERS_VALUE);
  const [days, setDays] = useState(7);
  const [status, setStatus] = useState(ALL_STATUS_VALUE);
  const [sortBy, setSortBy] = useState<ConsoleRunSortKey>("created_at");
  const [sortDir, setSortDir] = useState<SortDirection>("desc");
  const [offset, setOffset] = useState(0);
  const [pricingSection, setPricingSection] = useState<PricingSection>("model");
  const [capability, setCapability] = useState<ModelConfigCapability>("llm");

  // 「模型」/「高级配置」只对管理员可见。本组件已由 ConsoleRolePage 做角色门控，
  // 这里再判一次是为了让页签清单自己成立，不依赖外层调用方。
  const isAdmin = useIsConsoleAdmin();

  const tabs: Array<{ key: ConsoleTab; label: string }> = isAdmin
    ? [
        { key: "models", label: c.tabModels },
        { key: "overview", label: c.tabOverview },
        { key: "runs", label: c.tabRuns },
        { key: "cost", label: c.tabCost },
        { key: "advanced", label: c.tabAdvanced },
      ]
    : [
        { key: "overview", label: c.tabOverview },
        { key: "runs", label: c.tabRuns },
        { key: "cost", label: c.tabCost },
        { key: "pricing", label: c.tabPricing },
      ];
  const advancedTabs: Array<{ key: AdvancedTab; label: string }> = [
    { key: "channels", label: c.tabChannels },
    { key: "capabilities", label: c.tabCapabilities },
    { key: "pricing", label: c.tabPricing },
  ];

  const fallbackTab: ConsoleTab = isAdmin ? "models" : "overview";
  const activeTab: ConsoleTab =
    picked !== null && tabs.some((tab) => tab.key === picked)
      ? picked
      : fallbackTab;
  const isModelConfigTab = activeTab === "models" || activeTab === "advanced";

  const userId = selectedUser !== ALL_USERS_VALUE ? selectedUser : undefined;
  const showUserPicker = activeTab !== "pricing" && !isModelConfigTab;
  const showWindowPicker = activeTab === "overview" || activeTab === "cost";

  // Currency for the runs cost column. /console/runs has no currency field, so
  // the page (always mounted while on this route) subscribes to the same
  // windowed stats key the overview uses. That keeps one shared cache entry:
  // switching tabs never re-subscribes, and pricing / model-config tabs (which
  // need no currency) disable the subscription entirely.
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
    setPicked("runs");
  };

  const handleOpenPricing = (section?: PricingSection) => {
    if (section) {
      setPricingSection(section);
    }
    if (isAdmin) {
      // 管理员的定价管理收在「高级配置」下面
      setAdvancedTab("pricing");
      setPicked("advanced");
      return;
    }
    setPicked("pricing");
  };

  const handleOpenCapabilities = (next?: ModelConfigCapability) => {
    if (next) {
      setCapability(next);
    }
    // 渠道面板本身只对管理员渲染，非管理员分支只是防御：什么都不发生
    if (!isAdmin) {
      return;
    }
    setAdvancedTab("capabilities");
    setPicked("advanced");
  };

  const handleSelectUser = (nextUserId: string) => {
    setSelectedUser(nextUserId);
    setStatus(ALL_STATUS_VALUE);
    setOffset(0);
    setPicked("runs");
  };

  const pricingPanel = (
    <ConsolePricingPanel
      enabled={true}
      section={pricingSection}
      onSectionChange={setPricingSection}
    />
  );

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
            onClick={() => setPicked(tab.key)}
            className={tabButtonClass(activeTab === tab.key)}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {activeTab === "advanced" && isAdmin && (
        <div
          className="flex flex-wrap gap-1"
          data-testid="console-advanced-tabs"
        >
          {advancedTabs.map((tab) => (
            <button
              key={tab.key}
              data-testid={`console-tab-${tab.key}`}
              onClick={() => setAdvancedTab(tab.key)}
              className={tabButtonClass(advancedTab === tab.key)}
            >
              {tab.label}
            </button>
          ))}
        </div>
      )}

      {activeTab === "models" && isAdmin && (
        <ConsoleModelsPanel
          enabled={isAdmin}
          onOpenCapabilities={handleOpenCapabilities}
          onOpenPricing={handleOpenPricing}
        />
      )}
      {activeTab === "overview" && (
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
      {activeTab === "pricing" && pricingPanel}
      {activeTab === "advanced" && isAdmin && (
        <>
          {advancedTab === "channels" && (
            <ConsoleChannelsPanel
              enabled={isAdmin}
              onOpenCapabilities={() => handleOpenCapabilities()}
            />
          )}
          {advancedTab === "capabilities" && (
            <ConsoleCapabilitiesPanel
              enabled={isAdmin}
              capability={capability}
              onCapabilityChange={setCapability}
            />
          )}
          {advancedTab === "pricing" && pricingPanel}
        </>
      )}
    </div>
  );
}
