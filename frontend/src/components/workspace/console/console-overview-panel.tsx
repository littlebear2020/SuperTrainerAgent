"use client";

import { useState } from "react";

import {
  useConsoleExternalCalls,
  useConsoleStats,
  useConsoleUsage,
  useConsoleUsers,
} from "@/core/console/hooks";
import type { ConsoleRunSortKey, SortDirection } from "@/core/console/types";
import { useI18n } from "@/core/i18n/hooks";

import { ConsoleCostChart } from "./console-cost-chart";
import { ConsoleRefreshBar } from "./console-refresh-bar";
import { ConsoleStatCards } from "./console-stat-cards";
import { ConsoleUsageChart } from "./console-usage-chart";
import { ConsoleUsersTable } from "./console-users-table";

type ChartTab = "usage" | "cost";

export interface ConsoleOverviewPanelProps {
  days: number;
  userId?: string;
  onOpenRuns?: (preset?: {
    sortBy: ConsoleRunSortKey;
    sortDir: SortDirection;
  }) => void;
  onOpenPricing?: (section?: "model" | "media") => void;
  onSelectUser?: (userId: string) => void;
}

export function ConsoleOverviewPanel({
  days,
  userId,
  onOpenRuns,
  onOpenPricing,
  onSelectUser,
}: ConsoleOverviewPanelProps) {
  const { t } = useI18n();
  const c = t.console;
  const [chartTab, setChartTab] = useState<ChartTab>("usage");

  const statsQuery = useConsoleStats(userId, days);
  const usageQuery = useConsoleUsage({ days, userId });
  const externalCallsQuery = useConsoleExternalCalls({ days, userId });
  const usersQuery = useConsoleUsers(true);

  const currency = statsQuery.data?.currency ?? usageQuery.data?.currency;
  const dailyCost = externalCallsQuery.data?.by_date ?? [];

  return (
    <div className="flex flex-col gap-4">
      <ConsoleRefreshBar
        queries={[statsQuery, usageQuery, externalCallsQuery, usersQuery]}
      />

      <ConsoleStatCards
        stats={statsQuery.data}
        isLoading={statsQuery.isLoading}
        error={statsQuery.error}
        onRetry={() => statsQuery.refetch()}
      />

      <div
        data-testid="runs-panel-headline"
        className="bg-card/40 text-muted-foreground flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-2.5 text-[11px]"
      >
        <div className="flex flex-wrap items-center gap-4">
          <div className="flex flex-wrap items-center gap-2">
            <span>
              {c.runsPanelFailed.replace(
                "{n}",
                String(statsQuery.data?.failed_runs ?? 0),
              ) + ` · ${c.lastNDays.replace("{n}", String(days))}`}
            </span>
            {onOpenRuns && (
              <button
                type="button"
                data-testid="overview-action-failed"
                onClick={() => onOpenRuns()}
                title={c.overviewFailedActionHint}
                className="text-primary font-medium hover:underline"
              >
                {c.overviewGoAllTimeRuns}
              </button>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span>
              {c.runsPanelThreshold.replace(
                "{n}",
                String(statsQuery.data?.over_threshold_runs ?? 0),
              ) + ` · ${c.lastNDays.replace("{n}", String(days))}`}
            </span>
            {onOpenRuns && (
              <button
                type="button"
                data-testid="overview-action-high-token"
                onClick={() =>
                  onOpenRuns({ sortBy: "total_tokens", sortDir: "desc" })
                }
                title={c.overviewHighTokenActionHint}
                className="text-primary font-medium hover:underline"
              >
                {c.overviewGoAllTimeRuns}
              </button>
            )}
          </div>
        </div>
        {onOpenPricing && (
          <button
            type="button"
            data-testid="overview-action-unpriced"
            onClick={() => onOpenPricing("media")}
            className="text-primary font-medium hover:underline"
          >
            {c.overviewUnpricedAction}
          </button>
        )}
      </div>

      <div className="bg-card/60 rounded-xl border p-4">
        <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
          <div className="flex gap-1">
            {(["usage", "cost"] as ChartTab[]).map((key) => (
              <button
                key={key}
                data-testid={`chart-tab-${key}`}
                onClick={() => setChartTab(key)}
                className={`rounded px-2 py-1 text-xs font-medium transition-colors ${
                  chartTab === key
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:bg-muted"
                }`}
              >
                {key === "usage" ? c.chartTabUsage : c.chartTabCost}
              </button>
            ))}
          </div>
          <span
            className="text-muted-foreground text-[11px]"
            data-testid="chart-panel-note"
          >
            {chartTab === "cost" ? c.costPanelNote : c.usagePanelNote}
          </span>
        </div>
        {chartTab === "usage" ? (
          <ConsoleUsageChart
            usage={usageQuery.data}
            isLoading={usageQuery.isLoading}
            error={usageQuery.error}
            onRetry={() => usageQuery.refetch()}
          />
        ) : (
          <div className="flex flex-col gap-1">
            <ConsoleCostChart
              data={dailyCost}
              currency={currency}
              isLoading={externalCallsQuery.isLoading}
              error={externalCallsQuery.error}
              onRetry={() => externalCallsQuery.refetch()}
            />
            <p className="text-muted-foreground text-[11px]">
              {c.priceFixBoundaryNote}
            </p>
          </div>
        )}
      </div>

      <ConsoleUsersTable
        users={usersQuery.data?.users}
        isLoading={usersQuery.isLoading}
        error={usersQuery.error}
        onRetry={() => usersQuery.refetch()}
        onSelectUser={onSelectUser}
      />
    </div>
  );
}
