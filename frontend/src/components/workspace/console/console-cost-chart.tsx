"use client";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { consoleErrorMessage } from "@/core/console/errors";
import { currencySymbol } from "@/core/console/format";
import type { ConsoleExternalCallsDailyItem } from "@/core/console/types";
import { useI18n } from "@/core/i18n/hooks";

/**
 * Simple stacked bar chart for daily media cost (real + estimated).
 * Never assumes CNY when currency is missing.
 */
export function ConsoleCostChart({
  data,
  currency,
  isLoading,
  error,
  onRetry,
}: {
  data: ConsoleExternalCallsDailyItem[];
  currency: string | null | undefined;
  isLoading?: boolean;
  error?: unknown;
  onRetry?: () => void;
}) {
  const { t } = useI18n();
  const c = t.console;
  const symbol = currency ? currencySymbol(currency) : "";

  if (isLoading && data.length === 0) {
    return <Skeleton className="h-24 rounded-lg" />;
  }

  if (Boolean(error) && data.length === 0) {
    return (
      <div
        data-testid="cost-chart-error"
        className="flex h-24 items-center justify-center gap-2 rounded-lg border px-4 text-xs"
      >
        <span className="text-muted-foreground">
          {consoleErrorMessage(error, c)}
        </span>
        {onRetry && (
          <Button variant="outline" size="sm" onClick={onRetry}>
            {c.retry}
          </Button>
        )}
      </div>
    );
  }

  if (!data.length) {
    return (
      <p
        data-testid="cost-chart-empty"
        className="text-muted-foreground py-8 text-center text-xs"
      >
        {c.emptyNoData}
      </p>
    );
  }

  const maxValue = Math.max(
    ...data.map((d) => d.cost_real + d.cost_estimated),
    0.01,
  );

  return (
    <div className="flex flex-col gap-1.5">
      <div
        data-testid="console-cost-chart"
        className="border-border/50 flex items-end gap-[2px] rounded-lg border p-2"
        style={{ height: "80px" }}
      >
        {data.map((d) => {
          const total = d.cost_real + d.cost_estimated;
          const heightPct = (total / maxValue) * 100;
          const realPct = total > 0 ? (d.cost_real / total) * 100 : 0;
          return (
            <div
              key={d.date}
              className="group relative flex flex-1 flex-col justify-end"
              style={{ height: "100%" }}
              title={`${d.date}: ${symbol}${total.toFixed(2)} (${c.costChartReal} ${symbol}${d.cost_real.toFixed(2)} + ${c.costChartEstimated} ${symbol}${d.cost_estimated.toFixed(2)})`}
            >
              <div
                className="w-full overflow-hidden rounded-sm transition-all"
                style={{
                  height: `${heightPct}%`,
                  minHeight: total > 0 ? "2px" : "0",
                }}
              >
                <div className="bg-primary" style={{ height: `${realPct}%` }} />
                <div
                  className="bg-primary/30"
                  style={{ height: `${100 - realPct}%` }}
                />
              </div>
            </div>
          );
        })}
      </div>
      <p
        data-testid="cost-chart-legend"
        className="text-muted-foreground flex flex-wrap items-center gap-3 text-[11px]"
      >
        <span className="flex items-center gap-1">
          <span className="bg-primary inline-block h-2 w-3 rounded-sm" />
          {c.costChartReal}
        </span>
        <span className="flex items-center gap-1">
          <span className="bg-primary/30 inline-block h-2 w-3 rounded-sm" />
          {c.costChartEstimated}
        </span>
        {!currency && <span>· {c.currencyUnknown}</span>}
      </p>
    </div>
  );
}
