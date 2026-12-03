"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { consoleErrorMessage } from "@/core/console/errors";
import {
  formatCompactNumber,
  formatCost,
  formatInteger,
} from "@/core/console/format";
import type {
  ConsoleExternalCallsResponse,
  ConsoleUsage,
} from "@/core/console/types";
import { useI18n } from "@/core/i18n/hooks";

import { ConsoleExternalCallsPanel } from "./console-external-calls-panel";

type CompositionTab = "model" | "provider" | "type";

interface Props {
  days: number;
  userId?: string;
  usage: ConsoleUsage | undefined;
  usageLoading: boolean;
  usageError?: unknown;
  onRetryUsage?: () => void;
  externalCalls: ConsoleExternalCallsResponse | undefined;
  externalLoading: boolean;
  externalError?: unknown;
  onRetryExternal?: () => void;
}

export function ConsoleCompositionPanel({
  days,
  userId,
  usage,
  usageLoading,
  usageError,
  onRetryUsage,
  externalCalls,
  externalLoading,
  externalError,
  onRetryExternal,
}: Props) {
  const { t } = useI18n();
  const c = t.console;
  const [tab, setTab] = useState<CompositionTab>("model");

  const currency = usage?.currency;

  const tabs: { key: CompositionTab; label: string }[] = [
    { key: "model", label: c.compositionByModel },
    { key: "provider", label: c.compositionByProvider },
    { key: "type", label: c.compositionByType },
  ];

  const modelRows = Object.entries(usage?.by_model ?? {})
    .map(([model, entry]) => ({ model, ...entry }))
    .sort((a, b) => (b.cost ?? 0) - (a.cost ?? 0) || b.tokens - a.tokens);
  const peak = Math.max(...modelRows.map((r) => r.tokens), 0);

  const typeRows = externalCalls?.by_type ?? [];

  return (
    <div
      data-testid="composition-panel"
      className="bg-card/60 rounded-xl border p-4"
    >
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-medium">{c.byModel}</h3>
        <span className="text-muted-foreground text-[11px]">
          {c.compositionScopeNote}
        </span>
      </div>

      <div className="mb-3 flex gap-1">
        {tabs.map(({ key, label }) => (
          <button
            key={key}
            data-testid={`composition-tab-${key}`}
            onClick={() => setTab(key)}
            className={`rounded px-2 py-1 text-xs font-medium transition-colors ${
              tab === key
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-muted"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === "model" && (
        <div data-testid="composition-model">
          {usageLoading && !usage ? (
            <Skeleton className="h-40 rounded-lg" />
          ) : Boolean(usageError) && !usage ? (
            <div
              data-testid="composition-model-error"
              className="flex items-center justify-center gap-2 rounded-lg border py-8 text-xs"
            >
              <span className="text-muted-foreground">
                {consoleErrorMessage(usageError, c)}
              </span>
              {onRetryUsage && (
                <Button variant="outline" size="sm" onClick={onRetryUsage}>
                  {c.retry}
                </Button>
              )}
            </div>
          ) : modelRows.length === 0 ? (
            <p className="text-muted-foreground py-10 text-center text-xs">
              {c.emptyNoData}
            </p>
          ) : (
            <ul className="flex flex-col gap-2.5">
              {modelRows.map((row) => (
                <li key={row.model} className="flex flex-col gap-1">
                  <div className="flex items-baseline justify-between gap-2 text-xs">
                    <span className="truncate font-medium" title={row.model}>
                      {row.model}
                    </span>
                    <span className="text-muted-foreground shrink-0 tabular-nums">
                      <span title={formatInteger(row.tokens)}>
                        {formatCompactNumber(row.tokens)}
                      </span>
                      {" · "}
                      {formatCost(row.cost, currency)}
                    </span>
                  </div>
                  <div className="bg-muted h-1.5 w-full overflow-hidden rounded-full">
                    <div
                      className="bg-primary/60 h-full rounded-full"
                      style={{
                        width: `${peak > 0 ? Math.max((row.tokens / peak) * 100, 1) : 0}%`,
                      }}
                    />
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {tab === "provider" && (
        <div data-testid="composition-provider">
          <ConsoleExternalCallsPanel
            days={days}
            userId={userId}
            currency={currency}
          />
        </div>
      )}

      {tab === "type" && (
        <div data-testid="composition-type">
          {externalLoading && !externalCalls ? (
            <Skeleton className="h-40 rounded-lg" />
          ) : Boolean(externalError) && !externalCalls ? (
            <div
              data-testid="composition-type-error"
              className="flex items-center justify-center gap-2 rounded-lg border py-8 text-xs"
            >
              <span className="text-muted-foreground">
                {consoleErrorMessage(externalError, c)}
              </span>
              {onRetryExternal && (
                <Button variant="outline" size="sm" onClick={onRetryExternal}>
                  {c.retry}
                </Button>
              )}
            </div>
          ) : typeRows.length === 0 ? (
            <p className="text-muted-foreground py-10 text-center text-xs">
              {c.emptyNoData}
            </p>
          ) : (
            <ul className="flex flex-col gap-2.5">
              {typeRows.map((row) => (
                <li
                  key={row.media_type}
                  className="flex items-baseline justify-between gap-2 text-xs"
                >
                  <span className="font-medium">
                    {row.media_type === "image"
                      ? c.externalCallsTabImage
                      : row.media_type === "video"
                        ? c.externalCallsTabVideo
                        : row.media_type === "tts"
                          ? c.externalCallsTabTts
                          : row.media_type}
                  </span>
                  <span className="text-muted-foreground tabular-nums">
                    {formatCompactNumber(row.calls)} {c.callsSuffix}
                    {row.cost != null && ` · ${formatCost(row.cost, currency)}`}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
