"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { consoleErrorMessage } from "@/core/console/errors";
import { formatCompactNumber, formatCost } from "@/core/console/format";
import { useConsoleExternalCalls } from "@/core/console/hooks";
import { providerLabel } from "@/core/console/provider-labels";
import { useI18n } from "@/core/i18n/hooks";

type TypeTab = "all" | "image" | "video" | "tts";

interface Props {
  days: number;
  userId?: string;
  currency?: string | null;
}

function summarizeColumn(values: Array<number | null | undefined>) {
  let sum = 0;
  let pricedCount = 0;
  let excludedCount = 0;
  for (const v of values) {
    if (v != null) {
      sum += v;
      pricedCount += 1;
    } else {
      excludedCount += 1;
    }
  }
  return { sum, pricedCount, excludedCount };
}

export function ConsoleExternalCallsPanel({ days, userId, currency }: Props) {
  const { t } = useI18n();
  const c = t.console;
  const query = useConsoleExternalCalls({ days, userId });
  const [activeTab, setActiveTab] = useState<TypeTab>("all");

  if (query.isLoading && !query.data) {
    return <Skeleton className="h-48 rounded-xl" />;
  }

  if (query.error && !query.data) {
    return (
      <section
        data-testid="external-calls-panel"
        className="flex flex-col gap-2"
      >
        <div>
          <h2 className="text-sm font-medium">{c.externalCallsTitle}</h2>
          <p className="text-muted-foreground text-xs">{c.costPanelNote}</p>
        </div>
        <div
          data-testid="external-calls-error"
          className="bg-card/60 flex items-center justify-center gap-2 rounded-xl border px-4 py-6"
        >
          <p className="text-muted-foreground text-xs">
            {consoleErrorMessage(query.error, c)}
          </p>
          <Button variant="outline" size="sm" onClick={() => query.refetch()}>
            {c.retry}
          </Button>
        </div>
      </section>
    );
  }

  const allProviders = query.data?.by_provider ?? [];
  const typeLabel = (mediaType: string | undefined) =>
    mediaType === "image"
      ? c.externalCallsTabImage
      : mediaType === "video"
        ? c.externalCallsTabVideo
        : mediaType === "tts"
          ? c.externalCallsTabTts
          : (mediaType ?? "—");

  const providers = allProviders.filter((p) => {
    if (activeTab === "all") return true;
    return p.media_type === activeTab;
  });

  const filteredCalls = providers.reduce((sum, p) => sum + p.calls, 0);
  const realSummary = summarizeColumn(providers.map((p) => p.cost_real));
  const estSummary = summarizeColumn(providers.map((p) => p.cost_estimated));
  const accountedSummary = summarizeColumn(providers.map((p) => p.cost));

  const renderSubtotalCell = (summary: ReturnType<typeof summarizeColumn>) => {
    if (summary.pricedCount === 0) {
      return "—";
    }
    return (
      <span className="inline-flex flex-col items-end">
        <span>{formatCost(summary.sum, currency)}</span>
        {summary.excludedCount > 0 && (
          <span className="text-muted-foreground text-[10px] font-normal">
            {c.subtotalExcludesRows.replace(
              "{n}",
              String(summary.excludedCount),
            )}
          </span>
        )}
      </span>
    );
  };

  return (
    <section data-testid="external-calls-panel" className="flex flex-col gap-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h2 className="text-sm font-medium">{c.externalCallsTitle}</h2>
          <p className="text-muted-foreground text-xs">{c.costPanelNote}</p>
        </div>
        {!currency && (
          <span className="text-muted-foreground text-[11px]">
            {c.currencyUnknown}
          </span>
        )}
      </div>

      <div className="flex gap-1">
        {(["all", "image", "video", "tts"] as TypeTab[]).map((tab) => (
          <button
            key={tab}
            data-testid={`external-calls-tab-${tab}`}
            onClick={() => setActiveTab(tab)}
            className={`rounded px-2 py-1 text-xs font-medium transition-colors ${
              activeTab === tab
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-muted"
            }`}
          >
            {tab === "all"
              ? c.externalCallsTabAll
              : tab === "image"
                ? c.externalCallsTabImage
                : tab === "video"
                  ? c.externalCallsTabVideo
                  : c.externalCallsTabTts}
          </button>
        ))}
      </div>

      <div className="bg-card/60 overflow-hidden rounded-xl border">
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="text-muted-foreground border-b">
              <tr>
                <th className="px-3 py-2.5 text-left font-medium">
                  {c.externalCallsProvider}
                </th>
                <th className="px-3 py-2.5 text-left font-medium">
                  {c.externalCallsColType}
                </th>
                <th className="px-3 py-2.5 text-right font-medium">
                  {c.externalCallsTotal}
                </th>
                <th className="px-3 py-2.5 text-right font-medium">
                  {c.externalCallsColReal}
                </th>
                <th className="px-3 py-2.5 text-right font-medium">
                  {c.externalCallsColEstimated}
                </th>
                <th className="px-3 py-2.5 text-right font-medium">
                  {c.externalCallsColAccounted}
                </th>
              </tr>
            </thead>
            <tbody>
              {providers.length === 0 ? (
                <tr>
                  <td
                    colSpan={6}
                    data-testid="external-calls-empty"
                    className="text-muted-foreground px-3 py-6 text-center"
                  >
                    {allProviders.length === 0
                      ? c.emptyNoData
                      : c.emptyTypeNoCalls}
                  </td>
                </tr>
              ) : (
                providers.map((p) => (
                  <tr
                    key={`${p.provider}:${p.media_type}`}
                    className="border-b last:border-0"
                  >
                    <td className="px-3 py-2">
                      {providerLabel(p.provider, c)}
                    </td>
                    <td className="text-muted-foreground px-3 py-2">
                      {typeLabel(p.media_type)}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">
                      {formatCompactNumber(p.calls)}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">
                      {p.cost_real != null ? (
                        formatCost(p.cost_real, currency)
                      ) : (
                        <span
                          className="text-muted-foreground"
                          title={c.mediaRealNone}
                        >
                          —
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">
                      {p.cost_estimated != null ? (
                        formatCost(p.cost_estimated, currency)
                      ) : (
                        <span
                          className="text-muted-foreground"
                          title={c.mediaEstimatedNone}
                        >
                          —
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">
                      {p.cost != null ? (
                        <span>
                          {formatCost(p.cost, currency)}
                          {p.cost_estimated != null && p.cost_real == null && (
                            <span className="text-muted-foreground"> *</span>
                          )}
                        </span>
                      ) : (
                        <span
                          className="text-muted-foreground"
                          title={c.mediaCostNone}
                        >
                          —
                        </span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
            {providers.length > 0 && (
              <tfoot className="border-t font-medium">
                <tr>
                  <td className="px-3 py-2">{c.externalCallsSubtotal}</td>
                  <td className="px-3 py-2" />
                  <td className="px-3 py-2 text-right tabular-nums">
                    {formatCompactNumber(filteredCalls)}
                  </td>
                  <td className="px-3 py-2 text-right tabular-nums">
                    {renderSubtotalCell(realSummary)}
                  </td>
                  <td className="px-3 py-2 text-right tabular-nums">
                    {renderSubtotalCell(estSummary)}
                  </td>
                  <td className="px-3 py-2 text-right tabular-nums">
                    {renderSubtotalCell(accountedSummary)}
                  </td>
                </tr>
              </tfoot>
            )}
          </table>
        </div>
      </div>

      <p className="text-muted-foreground text-[11px]">{c.providerCostNote}</p>
    </section>
  );
}
