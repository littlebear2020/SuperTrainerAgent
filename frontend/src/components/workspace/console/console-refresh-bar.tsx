"use client";

import { useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { useI18n } from "@/core/i18n/hooks";

function freshnessLabel(
  dataUpdatedAt: number,
  c: { dataFreshness: string; justNow: string; minutesAgo: string },
): string {
  if (!dataUpdatedAt) return "";
  const minutes = Math.max(0, Math.round((Date.now() - dataUpdatedAt) / 60000));
  if (minutes < 1) return c.justNow;
  return c.dataFreshness.replace(
    "{n}",
    c.minutesAgo.replace("{n}", String(minutes)),
  );
}

export function ConsoleRefreshBar({
  queries,
}: {
  queries: Array<{ dataUpdatedAt: number }>;
}) {
  const { t } = useI18n();
  const c = t.console;
  const queryClient = useQueryClient();

  const latestUpdatedAt = queries.reduce(
    (max, q) => (q.dataUpdatedAt > max ? q.dataUpdatedAt : max),
    0,
  );
  const freshness = freshnessLabel(latestUpdatedAt, c);

  const handleRefresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["console"] });
  };

  return (
    <div className="flex items-center justify-end gap-2">
      <span
        data-testid="console-freshness"
        className="text-muted-foreground text-[11px] tabular-nums"
      >
        {freshness && <>· {freshness}</>}
      </span>
      <Button
        variant="outline"
        size="sm"
        className="h-8 text-xs"
        onClick={handleRefresh}
        data-testid="console-refresh"
      >
        {c.refreshNow}
      </Button>
    </div>
  );
}
