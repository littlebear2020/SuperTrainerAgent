"use client";

import {
  useConsoleExternalCalls,
  useConsoleLlmUsage,
  useConsoleUsage,
} from "@/core/console/hooks";

import { ConsoleCompositionPanel } from "./console-composition-panel";
import { ConsoleExternalCallsPanel } from "./console-external-calls-panel";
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

  const currency = usageQuery.data?.currency;

  return (
    <div className="flex flex-col gap-4">
      <ConsoleRefreshBar
        queries={[usageQuery, externalCallsQuery, llmUsageQuery]}
      />

      <ConsoleCompositionPanel
        usage={usageQuery.data}
        externalCalls={externalCallsQuery.data}
        isLoading={usageQuery.isLoading || externalCallsQuery.isLoading}
      />

      <ConsoleLlmUsagePanel days={days} userId={userId} />

      <ConsoleExternalCallsPanel
        days={days}
        userId={userId}
        currency={currency}
      />
    </div>
  );
}
