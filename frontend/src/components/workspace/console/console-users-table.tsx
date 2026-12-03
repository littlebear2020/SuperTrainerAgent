"use client";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { consoleErrorMessage } from "@/core/console/errors";
import { formatCompactNumber, formatInteger } from "@/core/console/format";
import type { ConsoleUser } from "@/core/console/types";
import { useI18n } from "@/core/i18n/hooks";

interface Props {
  users: ConsoleUser[] | undefined;
  isLoading: boolean;
  error?: unknown;
  onRetry?: () => void;
  onSelectUser?: (userId: string) => void;
}

export function ConsoleUsersTable({
  users,
  isLoading,
  error,
  onRetry,
  onSelectUser,
}: Props) {
  const { t } = useI18n();
  const c = t.console;

  return (
    <section
      data-testid="console-users-table"
      className="bg-card/60 flex flex-col gap-3 rounded-xl border p-4"
    >
      <div>
        <h2 className="text-sm font-medium">{c.usersTableTitle}</h2>
        <p className="text-muted-foreground text-xs">{c.usersTableSubtitle}</p>
      </div>

      {isLoading && !users ? (
        <Skeleton className="h-24 rounded-lg" />
      ) : error && !users ? (
        <div
          data-testid="users-table-error"
          className="flex items-center justify-center gap-2 rounded-lg border py-6 text-xs"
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
      ) : !users || users.length === 0 ? (
        <p className="text-muted-foreground py-6 text-center text-xs">
          {c.usersTableEmpty}
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="text-muted-foreground border-b">
              <tr>
                <th className="py-2 pr-3 font-medium">{c.colUser}</th>
                <th className="py-2 pr-3 font-medium">{c.usersTableColRole}</th>
                <th className="py-2 pr-3 text-right font-medium">
                  {c.runsLabel}
                </th>
                <th className="py-2 text-right font-medium">{c.tokensLabel}</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {users.map((user) => (
                <tr key={user.user_id} className="hover:bg-muted/40">
                  <td className="py-2 pr-3">
                    {onSelectUser ? (
                      <button
                        type="button"
                        data-testid={`console-user-row-${user.user_id}`}
                        onClick={() => onSelectUser(user.user_id)}
                        className="text-primary hover:underline"
                      >
                        {user.email ?? user.user_id}
                      </button>
                    ) : (
                      <span>{user.email ?? user.user_id}</span>
                    )}
                  </td>
                  <td className="text-muted-foreground py-2 pr-3">
                    {user.system_role}
                  </td>
                  <td className="py-2 pr-3 text-right tabular-nums">
                    {formatInteger(user.total_runs)}
                  </td>
                  <td
                    className="py-2 text-right tabular-nums"
                    title={formatInteger(user.total_tokens)}
                  >
                    {formatCompactNumber(user.total_tokens)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
