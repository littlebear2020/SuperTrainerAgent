"use client";

import {
  useConsoleExternalCalls,
  useConsoleLlmUsage,
  useConsoleUsage,
} from "@/core/console/hooks";

import { ConsoleCompositionPanel } from "./console-composition-panel";
import { ConsoleLlmUsagePanel } from "./console-llm-usage-panel";
import { ConsoleRefreshBar } from "./console-refresh-bar";

export interface ConsoleCostPanelProps {
  days: number;
  userId?: string;
  onOpenPricing?: (section?: "model" | "media") => void;
}

export function ConsoleCostPanel({ days, userId }: ConsoleCostPanelProps) {
  const usageQuery = useConsoleUsage({ days, userId });
  const externalCallsQuery = useConsoleExternalCalls({ days, userId });
  const llmUsageQuery = useConsoleLlmUsage({ days, userId });

  return (
    <div className="flex flex-col gap-4">
      <ConsoleRefreshBar
        queries={[usageQuery, externalCallsQuery, llmUsageQuery]}
      />

      <ConsoleCompositionPanel
        days={days}
        userId={userId}
        usage={usageQuery.data}
        usageLoading={usageQuery.isLoading}
        usageError={usageQuery.error}
        onRetryUsage={() => usageQuery.refetch()}
        externalCalls={externalCallsQuery.data}
        externalLoading={externalCallsQuery.isLoading}
        externalError={externalCallsQuery.error}
        onRetryExternal={() => externalCallsQuery.refetch()}
      />

      <ConsoleLlmUsagePanel days={days} userId={userId} />
    </div>
  );
}
