"use client";

import { LogOutIcon } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fetch, getCsrfHeaders } from "@/core/api/fetcher";
import { useAuth } from "@/core/auth/AuthProvider";
import { parseAuthError } from "@/core/auth/types";
import { useI18n } from "@/core/i18n/hooks";

import { ProfileSettingsSection } from "./profile-settings-section";
import { SettingsSection } from "./settings-section";

interface InviteConfig {
  enabled: boolean;
  code_masked: string;
  max_uses: number | null;
  current_uses: number;
  expires_at: string | null;
}

export function AccountSettingsPage() {
  const { t } = useI18n();
  const { user, logout } = useAuth();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  // Invite code state
  const isAdmin = user?.system_role === "admin";
  const [inviteEnabled, setInviteEnabled] = useState(false);
  const [inviteCode, setInviteCode] = useState("");
  const [inviteMaxUses, setInviteMaxUses] = useState("");
  const [inviteExpiresAt, setInviteExpiresAt] = useState("");
  const [inviteCurrentUses, setInviteCurrentUses] = useState(0);
  const [inviteMasked, setInviteMasked] = useState("");
  const [inviteLoading, setInviteLoading] = useState(false);
  const [inviteMessage, setInviteMessage] = useState("");
  const [inviteError, setInviteError] = useState("");

  useEffect(() => {
    if (!isAdmin) return;
    fetch("/api/v1/auth/invite-config")
      .then((r) => r.json())
      .then((data: InviteConfig) => {
        setInviteEnabled(data.enabled);
        setInviteMasked(data.code_masked);
        setInviteMaxUses(data.max_uses?.toString() ?? "");
        setInviteCurrentUses(data.current_uses);
        if (data.expires_at) {
          setInviteExpiresAt(
            new Date(data.expires_at).toISOString().slice(0, 16),
          );
        }
      })
      .catch((error) => {
        console.error("Failed to fetch invite config:", error);
      });
  }, [isAdmin]);

  const handleSaveInvite = async (e: React.FormEvent) => {
    e.preventDefault();
    setInviteError("");
    setInviteMessage("");
    setInviteLoading(true);

    try {
      const res = await fetch("/api/v1/auth/invite-config", {
        method: "PUT",
        headers: { "Content-Type": "application/json", ...getCsrfHeaders() },
        body: JSON.stringify({
          enabled: inviteEnabled,
          code: inviteCode,
          max_uses: inviteMaxUses ? parseInt(inviteMaxUses, 10) : null,
          expires_at: inviteExpiresAt
            ? new Date(inviteExpiresAt).toISOString()
            : null,
        }),
      });

      if (!res.ok) {
        const data = await res.json();
        const authError = parseAuthError(data);
        setInviteError(authError.message);
        return;
      }

      const data: InviteConfig = await res.json();
      setInviteEnabled(data.enabled);
      setInviteMasked(data.code_masked);
      setInviteCurrentUses(data.current_uses);
      setInviteCode("");
      setInviteMessage(t.account.invite.saved);
    } catch {
      setInviteError(t.auth.networkError);
    } finally {
      setInviteLoading(false);
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setMessage("");

    if (newPassword !== confirmPassword) {
      setError(t.auth.passwordMismatch);
      return;
    }
    if (newPassword.length < 8) {
      setError(t.auth.passwordMin(8));
      return;
    }

    setLoading(true);
    try {
      const res = await fetch("/api/v1/auth/change-password", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...getCsrfHeaders(),
        },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });

      if (!res.ok) {
        const data = await res.json();
        const authError = parseAuthError(data);
        setError(authError.message);
        return;
      }

      setMessage(t.account.password.updated);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
    } catch {
      setError(t.auth.networkError);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-8">
      <ProfileSettingsSection />

      {isAdmin && (
        <SettingsSection
          title={t.account.invite.title}
          description={t.account.invite.description}
        >
          <form
            onSubmit={handleSaveInvite}
            className="max-w-sm space-y-3"
            data-testid="account-invite-form"
          >
            <div className="flex items-center gap-2">
              <input
                id="invite-enabled"
                type="checkbox"
                checked={inviteEnabled}
                onChange={(e) => setInviteEnabled(e.target.checked)}
                className="size-4"
              />
              <label htmlFor="invite-enabled" className="text-sm font-medium">
                {t.account.invite.enable}
              </label>
            </div>

            <div className="space-y-1">
              <label className="text-sm font-medium">
                {t.account.invite.codeLabel}{" "}
                {inviteMasked && (
                  <span className="text-muted-foreground">
                    {t.account.invite.current(inviteMasked)}
                  </span>
                )}
              </label>
              <Input
                type="text"
                value={inviteCode}
                onChange={(e) => setInviteCode(e.target.value)}
                placeholder={t.account.invite.codePlaceholder}
                minLength={6}
                data-testid="invite-code-input"
              />
            </div>

            <div className="space-y-1">
              <label className="text-sm font-medium">
                {t.account.invite.maxUses}
              </label>
              <Input
                type="number"
                value={inviteMaxUses}
                onChange={(e) => setInviteMaxUses(e.target.value)}
                placeholder={t.account.invite.unlimited}
                min={1}
                data-testid="invite-max-uses-input"
              />
            </div>

            <div className="space-y-1">
              <label className="text-sm font-medium">
                {t.account.invite.expiresAt}
              </label>
              <Input
                type="datetime-local"
                value={inviteExpiresAt}
                onChange={(e) => setInviteExpiresAt(e.target.value)}
                data-testid="invite-expires-input"
              />
            </div>

            <p className="text-muted-foreground text-xs">
              {t.account.invite.used(inviteCurrentUses, inviteMaxUses)}
            </p>

            {inviteError && (
              <p role="alert" className="text-sm text-red-500">
                {inviteError}
              </p>
            )}
            {inviteMessage && (
              <p role="status" className="text-sm text-green-500">
                {inviteMessage}
              </p>
            )}
            <Button
              type="submit"
              variant="outline"
              size="sm"
              disabled={inviteLoading}
              data-testid="invite-save"
            >
              {inviteLoading ? t.account.invite.saving : t.account.invite.save}
            </Button>
          </form>
        </SettingsSection>
      )}

      <SettingsSection
        title={t.account.password.title}
        description={t.account.password.description}
      >
        <form
          onSubmit={handleChangePassword}
          className="max-w-sm space-y-3"
          data-testid="account-password-form"
        >
          <Input
            type="password"
            placeholder={t.auth.currentPasswordPlaceholder}
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
            required
            data-testid="password-current-input"
          />
          <Input
            type="password"
            placeholder={t.auth.newPasswordPlaceholder}
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            required
            minLength={8}
            data-testid="password-new-input"
          />
          <Input
            type="password"
            placeholder={t.auth.confirmNewPlaceholder}
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            required
            minLength={8}
            data-testid="password-confirm-input"
          />
          {error && (
            <p role="alert" className="text-sm text-red-500">
              {error}
            </p>
          )}
          {message && (
            <p role="status" className="text-sm text-green-500">
              {message}
            </p>
          )}
          <Button
            type="submit"
            variant="outline"
            size="sm"
            disabled={loading}
            data-testid="password-submit"
          >
            {loading ? t.account.password.updating : t.account.password.update}
          </Button>
        </form>
      </SettingsSection>

      <SettingsSection title="" description="">
        <Button
          variant="destructive"
          size="sm"
          onClick={logout}
          className="gap-2"
          data-testid="account-sign-out"
        >
          <LogOutIcon className="size-4" />
          {t.account.signOut}
        </Button>
      </SettingsSection>
    </div>
  );
}
