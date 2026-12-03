"use client";

import { useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useConsoleRuns } from "@/core/console/hooks";
import type { ConsoleRunSortKey, SortDirection } from "@/core/console/types";
import { useI18n } from "@/core/i18n/hooks";

import { ConsoleRefreshBar } from "./console-refresh-bar";
import { ConsoleRunsTable } from "./console-runs-table";

export const CONSOLE_RUNS_PAGE_SIZE = 20;
export const ALL_STATUS_VALUE = "__all__";

const STATUS_OPTIONS = [
  "success",
  "error",
  "timeout",
  "running",
  "pending",
  "interrupted",
];

export interface ConsoleRunsPanelProps {
  userId?: string;
  status: string;
  sortBy: ConsoleRunSortKey;
  sortDir: SortDirection;
  offset: number;
  onStatusChange: (status: string) => void;
  onSort: (key: ConsoleRunSortKey) => void;
  onPageChange: (offset: number) => void;
}

export function ConsoleRunsPanel({
  userId,
  status,
  sortBy,
  sortDir,
  offset,
  onStatusChange,
  onSort,
  onPageChange,
}: ConsoleRunsPanelProps) {
  const { t } = useI18n();
  const c = t.console;
  const queryClient = useQueryClient();
  const statusFilter = status === ALL_STATUS_VALUE ? undefined : status;

  const runsQuery = useConsoleRuns({
    limit: CONSOLE_RUNS_PAGE_SIZE,
    offset,
    status: statusFilter,
    sortBy,
    sortDir,
    userId,
  });

  // Reuse currency from cached stats/usage without issuing extra queries in runs tab.
  // Query keys are ["console", scope, "stats"|"usage", ...]; scan all console
  // cache entries and take the first one carrying a currency.
  const cachedCurrency = queryClient
    .getQueriesData<{ currency?: string | null }>({ queryKey: ["console"] })
    .find(([, data]) => Boolean(data?.currency))?.[1]?.currency;
  const currency = cachedCurrency ?? null;

  const runsCount = runsQuery.data?.runs.length ?? 0;

  return (
    <section className="flex flex-col gap-3">
      <ConsoleRefreshBar queries={[runsQuery]} />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-medium">{c.runsTitle}</h2>
          <p className="text-muted-foreground text-xs">{c.runsPanelNote}</p>
        </div>
        <Select value={status} onValueChange={onStatusChange}>
          <SelectTrigger className="h-8 w-[150px] text-xs">
            <SelectValue placeholder={c.allStatuses} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL_STATUS_VALUE} className="text-xs">
              {c.allStatuses}
            </SelectItem>
            {STATUS_OPTIONS.map((option) => (
              <SelectItem key={option} value={option} className="text-xs">
                {option}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <ConsoleRunsTable
        page={runsQuery.data}
        isLoading={runsQuery.isLoading}
        isAdmin={true}
        sortBy={sortBy}
        sortDir={sortDir}
        onSort={onSort}
        currency={currency}
        error={runsQuery.error}
        onRetry={() => runsQuery.refetch()}
      />

      <div className="flex items-center justify-between gap-2">
        <span className="text-muted-foreground text-xs tabular-nums">
          {runsQuery.error && !runsQuery.data
            ? ""
            : runsCount === 0
              ? c.noRuns
              : c.showingRange
                  .replace("{from}", String(offset + 1))
                  .replace("{to}", String(offset + runsCount))}
        </span>
        <div className="flex gap-2">
          <Button
            variant="outline"
            size="sm"
            className="h-7 text-xs"
            disabled={offset === 0}
            onClick={() =>
              onPageChange(Math.max(0, offset - CONSOLE_RUNS_PAGE_SIZE))
            }
          >
            {c.previous}
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="h-7 text-xs"
            disabled={!runsQuery.data?.has_more}
            onClick={() => onPageChange(offset + CONSOLE_RUNS_PAGE_SIZE)}
          >
            {c.next}
          </Button>
        </div>
      </div>
    </section>
  );
}
