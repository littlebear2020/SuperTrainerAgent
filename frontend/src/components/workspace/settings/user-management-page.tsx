"use client";

import { PlusIcon, SearchIcon, XIcon } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { listUsers } from "@/core/account/api";
import { describeAccountError } from "@/core/account/messages";
import { type AdminUser, type AdminUserList } from "@/core/account/types";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

import { CreateUserDialog } from "./create-user-dialog";
import { EditUserDialog } from "./edit-user-dialog";
import { ResetPasswordDialog } from "./reset-password-dialog";
import { SettingsSection } from "./settings-section";
import { UserAvatar } from "./user-avatar";

/** Fixed page size (the gateway allows 1..100; the UI always asks for 20). */
const PAGE_SIZE = 20;

/** The outcome of one list request, tagged with the request it answers. */
type Loaded =
  | { key: string; status: "ready"; result: AdminUserList }
  | { key: string; status: "error"; error: unknown };

function formatCreatedAt(iso: string, locale: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(locale, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/**
 * Settings → User management (admin only): every account, searchable and paged, with a dialog to
 * correct a user's username and avatar, one to create a plain-user account and one to reset a
 * plain user's password.
 *
 * The list holds **every user's email**, and the dialogs hold an initial or temporary password, so
 * none of it may outlive the admin who loaded it. It all lives in plain component state (no query
 * cache, no storage) inside `UserList`, which is keyed by the signed-in user's id: when the acting
 * account changes — even while this page stays mounted — React unmounts the old list *and every
 * dialog open on it* in the same commit (dropping their data and passwords, aborting the list and
 * reset requests — the create request is not cancellable, but its late answer only reaches the
 * unmounted list) and mounts a fresh list for the new admin.
 */
export function UserManagementPage() {
  const { user } = useAuth();
  return <UserList key={user?.id ?? "anonymous"} />;
}

function UserList() {
  const { t, locale } = useI18n();
  const [searchInput, setSearchInput] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [reload, setReload] = useState(0);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  // The reset dialog gets a snapshot, not an id looked up in `items`: a list refresh that no longer
  // contains the row must not tear down a dialog that is showing a one-time password.
  const [resetTarget, setResetTarget] = useState<AdminUser | null>(null);
  // The login email of the account just created, from the gateway's answer (never what was typed).
  const [createdEmail, setCreatedEmail] = useState<string | null>(null);

  // What is shown is derived: data counts only if it answers the *current* request, otherwise the
  // list is "loading". That keeps every setState out of the effect body (only the async result
  // sets state) and means a stale answer can never be displayed.
  const requestKey = `${query}\u0000${page}\u0000${reload}`;
  const settled = loaded?.key === requestKey ? loaded : null;
  const items = settled?.status === "ready" ? settled.result.items : [];
  const editing: AdminUser | null =
    items.find((item) => item.id === editingId) ?? null;

  useEffect(() => {
    const controller = new AbortController();
    void listUsers(
      { q: query, page, pageSize: PAGE_SIZE },
      controller.signal,
    ).then(
      (result) => {
        if (!controller.signal.aborted) {
          setLoaded({ key: requestKey, status: "ready", result });
        }
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setLoaded({ key: requestKey, status: "error", error });
        }
      },
    );
    return () => controller.abort();
  }, [query, page, requestKey]);

  function handleSearch(event: React.FormEvent) {
    event.preventDefault();
    const term = searchInput.trim();
    if (term === query && page === 1) {
      setReload((n) => n + 1); // same search again: just refresh it
      return;
    }
    setQuery(term);
    setPage(1);
  }

  function handleUpdated(updated: AdminUser) {
    // Replace the row in place — no refetch, so the page (and its order) doesn't jump under the editor.
    setLoaded((prev) =>
      prev?.status === "ready"
        ? {
            ...prev,
            result: {
              ...prev.result,
              items: prev.result.items.map((item) =>
                item.id === updated.id ? updated : item,
              ),
            },
          }
        : prev,
    );
  }

  function handleCreated(created: AdminUser) {
    setCreating(false);
    setCreatedEmail(created.email);
    setReload((n) => n + 1); // the current search and page again, now with the new account (and total)
  }

  const totalPages =
    settled?.status === "ready" ? settled.result.total_pages : 1;
  const total = settled?.status === "ready" ? settled.result.total : 0;

  return (
    <SettingsSection
      title={t.account.users.title}
      description={t.account.users.description}
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <form
            onSubmit={handleSearch}
            data-testid="users-search-form"
            className="flex max-w-md flex-1 gap-2"
          >
            <Input
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder={t.account.users.searchPlaceholder}
              aria-label={t.account.users.searchPlaceholder}
              data-testid="users-search-input"
              autoComplete="off"
            />
            <Button
              type="submit"
              variant="outline"
              size="sm"
              className="gap-1"
              data-testid="users-search-submit"
            >
              <SearchIcon className="size-4" />
              {t.account.users.search}
            </Button>
          </form>
          <Button
            type="button"
            size="sm"
            className="gap-1"
            data-testid="users-create"
            onClick={() => setCreating(true)}
          >
            <PlusIcon className="size-4" />
            {t.account.users.create}
          </Button>
        </div>

        {createdEmail && (
          <div
            role="status"
            data-testid="users-created-notice"
            className="flex items-start justify-between gap-2 rounded-md border border-green-500/30 bg-green-500/10 px-3 py-2 text-sm"
          >
            <span>{t.account.users.createdNotice(createdEmail)}</span>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={t.common.close}
              data-testid="users-created-notice-dismiss"
              onClick={() => setCreatedEmail(null)}
            >
              <XIcon className="size-4" />
            </Button>
          </div>
        )}

        {settled === null && (
          <p
            className="text-muted-foreground text-sm"
            data-testid="users-loading"
          >
            {t.common.loading}
          </p>
        )}

        {settled?.status === "error" && (
          <div className="space-y-2" data-testid="users-error">
            <p role="alert" className="text-sm text-red-500">
              {describeAccountError(settled.error, t)}
            </p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid="users-retry"
              onClick={() => setReload((n) => n + 1)}
            >
              {t.account.users.retry}
            </Button>
          </div>
        )}

        {settled?.status === "ready" && items.length === 0 && (
          <p
            className="text-muted-foreground text-sm"
            data-testid="users-empty"
          >
            {t.account.users.empty}
          </p>
        )}

        {settled?.status === "ready" && items.length > 0 && (
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-sm" data-testid="users-table">
              <thead className="bg-muted/50 text-muted-foreground text-left">
                <tr>
                  {(
                    [
                      ["user", t.account.users.columns.user],
                      ["email", t.account.users.columns.email],
                      ["role", t.account.users.columns.role],
                      ["createdAt", t.account.users.columns.createdAt],
                      ["status", t.account.users.columns.status],
                      ["actions", t.account.users.columns.actions],
                    ] as const
                  ).map(([key, label]) => (
                    <th key={key} className="px-3 py-2 font-medium">
                      {label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {items.map((item) => {
                  const hasName = Boolean(item.username?.trim());
                  return (
                    <tr
                      key={item.id}
                      data-testid="user-row"
                      data-user-id={item.id}
                      className="border-t"
                    >
                      <td className="px-3 py-2" data-testid="user-row-name">
                        <div className="flex items-center gap-2">
                          <UserAvatar user={item} />
                          <span
                            className={cn(!hasName && "text-muted-foreground")}
                          >
                            {hasName
                              ? item.username
                              : t.account.users.usernameNotSet}
                          </span>
                        </div>
                      </td>
                      <td className="px-3 py-2" data-testid="user-row-email">
                        {item.email}
                      </td>
                      <td className="px-3 py-2" data-testid="user-row-role">
                        {item.system_role === "admin"
                          ? t.sidebar.roleAdmin
                          : t.sidebar.roleUser}
                      </td>
                      <td
                        className="px-3 py-2 whitespace-nowrap"
                        data-testid="user-row-created"
                      >
                        <time dateTime={item.created_at}>
                          {formatCreatedAt(item.created_at, locale)}
                        </time>
                      </td>
                      <td className="px-3 py-2" data-testid="user-row-status">
                        {item.status === "normal"
                          ? t.account.users.statusNormal
                          : item.status}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex gap-1">
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            data-testid="user-row-edit"
                            onClick={() => setEditingId(item.id)}
                          >
                            {t.account.users.edit}
                          </Button>
                          {item.system_role === "user" && (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              data-testid="user-row-reset"
                              onClick={() => setResetTarget(item)}
                            >
                              {t.account.users.reset}
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {settled?.status === "ready" && (
          <div className="flex items-center justify-between gap-3">
            <span
              className="text-muted-foreground text-xs"
              data-testid="users-page-info"
            >
              {t.account.users.pageInfo(page, totalPages, total)}
            </span>
            <div className="flex gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="users-prev"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                {t.account.users.pagePrev}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="users-next"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => p + 1)}
              >
                {t.account.users.pageNext}
              </Button>
            </div>
          </div>
        )}
      </div>

      {editing && (
        <EditUserDialog
          key={editing.id}
          target={editing}
          onClose={() => setEditingId(null)}
          onUpdated={handleUpdated}
        />
      )}
      {creating && (
        <CreateUserDialog
          onClose={() => setCreating(false)}
          onCreated={handleCreated}
        />
      )}
      {resetTarget && (
        <ResetPasswordDialog
          key={resetTarget.id}
          target={resetTarget}
          onClose={() => setResetTarget(null)}
        />
      )}
    </SettingsSection>
  );
}
