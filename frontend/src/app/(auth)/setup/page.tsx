"use client";

import { useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { FlickeringGrid } from "@/components/ui/flickering-grid";
import { Input } from "@/components/ui/input";
import {
  AccountApiError,
  completePasswordSetup,
  REQUEST_FAILED,
} from "@/core/account/api";
import { describeAccountError } from "@/core/account/messages";
import { codePointLength, requiresPasswordSetup } from "@/core/account/profile";
import { useAuth } from "@/core/auth/AuthProvider";
import { looksLikeEmail } from "@/core/auth/email";
import { navigateToFreshPage } from "@/core/auth/navigation";
import { parseAuthError } from "@/core/auth/types";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

/**
 * `init_admin` — an unauthenticated visitor on a system with no administrator yet: create the first one.
 * `forced_password` — an account that must set a new password before anything else (created or reset
 * by an administrator or the CLI): new password + confirmation, nothing else.
 */
type SetupMode = "loading" | "init_admin" | "forced_password";

export default function SetupPage() {
  const { t } = useI18n();
  const router = useRouter();
  const { user, isAuthenticated } = useAuth();
  const { theme, resolvedTheme } = useTheme();
  const [mode, setMode] = useState<SetupMode>("loading");

  // --- Shared state ---
  const [email, setEmail] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  // DSN-003a（2026-09-14）：受控校验（去 required 原生气泡，站内红字 + 描边）
  const [fieldErrors, setFieldErrors] = useState<{
    email?: string;
    password?: string;
    confirmPassword?: string;
  }>({});
  const [loading, setLoading] = useState(false);

  // --- Forced-password mode only ---
  // The session died under the form (an admin reset the account again, or it signed out elsewhere):
  // the form is replaced by an explanation, because nothing typed into it can be submitted any more.
  const [sessionEnded, setSessionEnded] = useState(false);

  useEffect(() => {
    let cancelled = false;

    if (isAuthenticated && requiresPasswordSetup(user)) {
      setMode("forced_password");
    } else if (!isAuthenticated) {
      // Check if the system has no users yet
      void fetch("/api/v1/auth/setup-status")
        .then((r) => {
          if (r.status === 429) {
            // Rate limited — assume still needs setup; backend /initialize validates on submit
            return { needs_setup: true } as const;
          }
          return r.json() as Promise<{ needs_setup?: boolean }>;
        })
        .then((data: { needs_setup?: boolean }) => {
          if (cancelled) return;
          if (data.needs_setup) {
            setMode("init_admin");
          } else {
            // System already set up and user is not logged in — go to login
            router.push("/login");
          }
        })
        .catch(() => {
          // Network error (gateway unreachable, DNS failure, etc.)
          // Allow init attempt — backend /initialize will reject if system already initialized
          if (!cancelled) setMode("init_admin");
        });
    } else {
      // Authenticated and nothing left to set up
      router.push("/workspace");
    }

    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, user, router]);

  // ── Init-admin handler ─────────────────────────────────────────────
  const handleInitAdmin = async (e: React.SubmitEvent) => {
    e.preventDefault();
    setError("");

    // DSN-003a：受控校验
    const errs: typeof fieldErrors = {};
    if (!email.trim()) {
      errs.email = t.auth.emailRequired;
    } else if (!looksLikeEmail(email)) {
      errs.email = t.auth.emailInvalid;
    }
    // Counted like `/initialize` does (code points, not UTF-16 units) — same as the forced form below.
    if (codePointLength(newPassword) < 8) {
      errs.password = t.auth.passwordMin(8);
    }
    if (confirmPassword !== newPassword) {
      errs.confirmPassword = t.auth.passwordMismatch;
    }
    setFieldErrors(errs);
    if (errs.email || errs.password || errs.confirmPassword) return;

    setLoading(true);
    try {
      const res = await fetch("/api/v1/auth/initialize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({
          email,
          password: newPassword,
        }),
      });

      if (!res.ok) {
        const data = await res.json();
        const authError = parseAuthError(data);
        setError(authError.message);
        return;
      }

      router.push("/workspace");
    } catch {
      setError(t.auth.networkError);
    } finally {
      setLoading(false);
    }
  };

  // ── Forced password change handler ─────────────────────────────────
  // The session is the proof of identity, so only the new password is asked for and sent.
  // Going on to the workspace does not refresh the user held by this layout's AuthProvider: the
  // workspace renders its own provider from the server's view of the new session, so there is nothing
  // to gain — and a refresh that failed would clear the user here and send an account whose password
  // was just changed back to /login (the effect above reads "no user" as "nobody is signed in").
  const handleCompleteSetup = async (e: React.SubmitEvent) => {
    e.preventDefault();
    if (loading) return;
    setError("");

    const errs: typeof fieldErrors = {};
    // The gateway counts characters (code points), not UTF-16 units: 4 emoji are 4 long, not 8.
    if (codePointLength(newPassword) < 8) {
      errs.password = t.auth.passwordMin(8);
    }
    if (confirmPassword !== newPassword) {
      errs.confirmPassword = t.auth.passwordMismatch;
    }
    setFieldErrors(errs);
    if (errs.password || errs.confirmPassword) return;

    setLoading(true);
    try {
      await completePasswordSetup(newPassword);
    } catch (failure) {
      setLoading(false);
      if (failure instanceof AccountApiError) {
        if (
          failure.status === 401 ||
          failure.code === "password_state_conflict"
        ) {
          // An administrator reset the account again, or it signed out elsewhere: this session is gone.
          setSessionEnded(true);
          return;
        }
        if (failure.code === "password_setup_not_required") {
          router.push("/workspace"); // already done (another tab): nothing left to ask
          return;
        }
        if (failure.status === 422 && failure.code === REQUEST_FAILED) {
          // The list-shaped 422 of the gateway's password validator. The length is checked above in
          // the gateway's own unit, so what is left to refuse here is the blocklist of common passwords.
          setError(t.auth.passwordTooCommon);
          return;
        }
      }
      setError(describeAccountError(failure, t));
      return;
    }
    router.push("/workspace");
    setLoading(false);
  };

  const actualTheme = theme === "system" ? resolvedTheme : theme;

  const clearField = (key: keyof typeof fieldErrors) =>
    setFieldErrors((f) => (f[key] ? { ...f, [key]: undefined } : f));

  if (mode === "loading") {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <p className="text-muted-foreground text-sm">{t.auth.loading}</p>
      </div>
    );
  }

  // ── Admin initialization form ──────────────────────────────────────
  if (mode === "init_admin") {
    return (
      <div className="bg-background flex min-h-screen items-center justify-center">
        <FlickeringGrid
          className="absolute inset-0 z-0 mask-[url(/images/deer.svg)] mask-size-[180vw] mask-center mask-no-repeat md:mask-size-[130vh]"
          squareSize={4}
          gridGap={4}
          color={actualTheme === "dark" ? "white" : "black"}
          maxOpacity={0.3}
          flickerChance={0.25}
        />
        <div className="border-border/20 bg-background/5 w-full max-w-md space-y-6 rounded-3xl border p-8 backdrop-blur-sm">
          <div className="text-center">
            <img
              src={
                actualTheme === "dark"
                  ? "/images/trainer-ai-mark-inverse.svg"
                  : "/images/trainer-ai-mark.svg"
              }
              alt=""
              aria-hidden="true"
              className="mx-auto mb-3 h-10 w-10"
            />
            <h1
              className="text-3xl font-bold"
              style={{
                background: "linear-gradient(135deg, #6366f1, #ec4899)",
                WebkitBackgroundClip: "text",
                WebkitTextFillColor: "transparent",
              }}
            >
              Trainer AI
            </h1>
            <p className="text-muted-foreground mt-2">
              {t.auth.createAdminSubtitle}
            </p>
            <p className="text-muted-foreground mt-1 text-xs">
              {t.auth.createAdminHint}
            </p>
          </div>
          <form onSubmit={handleInitAdmin} className="space-y-2">
            <div className="flex flex-col space-y-1">
              <label htmlFor="email" className="text-sm font-medium">
                {t.auth.email}
              </label>
              <Input
                id="email"
                type="email"
                placeholder={t.auth.emailPlaceholder}
                value={email}
                onChange={(e) => {
                  setEmail(e.target.value);
                  clearField("email");
                }}
                aria-invalid={!!fieldErrors.email}
                className={cn(fieldErrors.email && "border-destructive")}
              />
              {fieldErrors.email && (
                <p className="text-xs text-red-500">{fieldErrors.email}</p>
              )}
            </div>
            <div className="flex flex-col space-y-1">
              <label htmlFor="password" className="text-sm font-medium">
                {t.auth.password}
              </label>
              <Input
                id="password"
                type="password"
                placeholder={t.auth.passwordMin8Placeholder}
                value={newPassword}
                onChange={(e) => {
                  setNewPassword(e.target.value);
                  clearField("password");
                }}
                aria-invalid={!!fieldErrors.password}
                className={cn(fieldErrors.password && "border-destructive")}
              />
              {fieldErrors.password && (
                <p className="text-xs text-red-500">{fieldErrors.password}</p>
              )}
            </div>
            <div className="flex flex-col space-y-1">
              <label htmlFor="confirmPassword" className="text-sm font-medium">
                {t.auth.confirmPassword}
              </label>
              <Input
                id="confirmPassword"
                type="password"
                placeholder={t.auth.confirmPlaceholder}
                value={confirmPassword}
                onChange={(e) => {
                  setConfirmPassword(e.target.value);
                  clearField("confirmPassword");
                }}
                aria-invalid={!!fieldErrors.confirmPassword}
                className={cn(
                  fieldErrors.confirmPassword && "border-destructive",
                )}
              />
              {fieldErrors.confirmPassword && (
                <p className="text-xs text-red-500">
                  {fieldErrors.confirmPassword}
                </p>
              )}
            </div>
            {error && <p className="ms-1 text-sm text-red-500">{error}</p>}
            <Button type="submit" className="w-full" disabled={loading}>
              {loading ? t.auth.creating : t.auth.createAdminAccount}
            </Button>
          </form>
        </div>
      </div>
    );
  }

  // ── Forced password change (admin-created / admin-reset / legacy needs_setup) ──
  return (
    <div className="bg-background flex min-h-screen items-center justify-center">
      <FlickeringGrid
        className="absolute inset-0 z-0 mask-[url(/images/deer.svg)] mask-size-[180vw] mask-center mask-no-repeat md:mask-size-[130vh]"
        squareSize={4}
        gridGap={4}
        color={actualTheme === "dark" ? "white" : "black"}
        maxOpacity={0.3}
        flickerChance={0.25}
      />
      <div className="border-border/20 bg-background/5 w-full max-w-md space-y-6 rounded-3xl border p-8 backdrop-blur-sm">
        <div className="text-center">
          <img
            src={
              actualTheme === "dark"
                ? "/images/trainer-ai-mark-inverse.svg"
                : "/images/trainer-ai-mark.svg"
            }
            alt=""
            aria-hidden="true"
            className="mx-auto mb-3 h-10 w-10"
          />
          <h1 className="font-serif text-3xl">Trainer AI</h1>
          {!sessionEnded && (
            <>
              <p className="text-muted-foreground mt-2">
                {t.auth.completeSetupSubtitle}
              </p>
              <p className="text-muted-foreground mt-1 text-xs">
                {t.auth.completeSetupHint}
              </p>
            </>
          )}
        </div>
        {sessionEnded ? (
          <div
            role="alert"
            data-testid="setup-session-ended"
            className="space-y-4 text-center"
          >
            <p className="font-medium">{t.auth.sessionEndedTitle}</p>
            <p className="text-muted-foreground text-sm">
              {t.auth.sessionEndedHint}
            </p>
            <Button
              type="button"
              className="w-full"
              data-testid="setup-sign-in-again"
              onClick={() => navigateToFreshPage("/login")}
            >
              {t.auth.signInAgain}
            </Button>
          </div>
        ) : (
          <form
            onSubmit={handleCompleteSetup}
            data-testid="setup-forced-form"
            className="space-y-4"
            noValidate
          >
            <div className="flex flex-col space-y-1">
              <Input
                type="password"
                autoComplete="new-password"
                data-testid="setup-new-password"
                aria-label={t.auth.newPasswordPlaceholder}
                placeholder={t.auth.newPasswordPlaceholder}
                value={newPassword}
                onChange={(e) => {
                  setNewPassword(e.target.value);
                  clearField("password");
                }}
                aria-invalid={!!fieldErrors.password}
                className={cn(fieldErrors.password && "border-destructive")}
              />
              {fieldErrors.password && (
                <p
                  data-testid="setup-password-error"
                  className="text-xs text-red-500"
                >
                  {fieldErrors.password}
                </p>
              )}
            </div>
            <div className="flex flex-col space-y-1">
              <Input
                type="password"
                autoComplete="new-password"
                data-testid="setup-confirm-password"
                aria-label={t.auth.confirmNewPlaceholder}
                placeholder={t.auth.confirmNewPlaceholder}
                value={confirmPassword}
                onChange={(e) => {
                  setConfirmPassword(e.target.value);
                  clearField("confirmPassword");
                }}
                aria-invalid={!!fieldErrors.confirmPassword}
                className={cn(
                  fieldErrors.confirmPassword && "border-destructive",
                )}
              />
              {fieldErrors.confirmPassword && (
                <p
                  data-testid="setup-confirm-error"
                  className="text-xs text-red-500"
                >
                  {fieldErrors.confirmPassword}
                </p>
              )}
            </div>
            {error && (
              <p
                role="alert"
                data-testid="setup-error"
                className="text-sm text-red-500"
              >
                {error}
              </p>
            )}
            <Button
              type="submit"
              className="w-full"
              data-testid="setup-submit"
              disabled={loading}
            >
              {loading ? t.auth.settingUp : t.auth.completeSetup}
            </Button>
          </form>
        )}
      </div>
    </div>
  );
}
