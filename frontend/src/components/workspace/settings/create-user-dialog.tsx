"use client";

import { useState } from "react";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  AccountApiError,
  createUserByAdmin,
  REQUEST_FAILED,
} from "@/core/account/api";
import { describeAccountError } from "@/core/account/messages";
import {
  codePointLength,
  USERNAME_MAX_LENGTH,
  USERNAME_MIN_LENGTH,
  usernameLength,
} from "@/core/account/profile";
import { type AdminUser } from "@/core/account/types";
import { looksLikeEmail } from "@/core/auth/email";
import { useI18n } from "@/core/i18n/hooks";
import { type Translations } from "@/core/i18n/locales/types";
import { cn } from "@/lib/utils";

/**
 * Mirrors the gateway's minimum for a password (it also rejects common ones; it is the authority).
 * Keep in step with `MIN_PASSWORD_LENGTH` in `backend/app/gateway/auth/password.py` — each side has a
 * test on the number (backend: `test_password_blocklist_keeps_short_passwords_for_length_check`;
 * here: the minimum-length boundary test in `create-user-dialog.dom.test.tsx`).
 */
const PASSWORD_MIN_LENGTH = 8;

type FieldErrors = { email?: string; password?: string; username?: string };

/**
 * Create a plain-user account (admin only). The admin chooses the initial password; the user has to
 * change it at first sign-in. There is no role field (it is always a regular user) and no invite code.
 *
 * Submitting does not send anything: it first shows the typed email address in a confirmation —
 * an account created with a wrong address can neither be edited nor deleted, so this is the one
 * place a typo can still be caught. Cancelling returns to the form with everything still typed in.
 *
 * The initial password lives only in this component's state. It is never rendered back (the
 * confirmation shows the email only), never put in a toast or storage, and never passed to the
 * parent: on success `onCreated` receives the account the gateway returned, which has no password.
 * The parent closes the dialog by unmounting it, which drops every input.
 *
 * The request is deliberately **not** cancelled when the dialog is unmounted mid-flight: once it is
 * sent the account may already exist, and the parent still has to hear about it — it shows the
 * normalized login email (the only way the admin learns the exact address) and refreshes the list.
 * A late success after that unmount therefore still reaches `onCreated`, with the password-free
 * account only (pinned by the "never re-mounts after it was closed" test). If the parent itself
 * went away (the signed-in admin changed), that call lands on an unmounted component and is dropped.
 *
 * While the request is in flight the admin **cannot** dismiss the dialog — Cancel is disabled, the ×
 * is not rendered, Escape and a press outside do nothing — the same rule as `ResetPasswordDialog`,
 * for a different reason. Nothing secret is at stake here; but `onCreated` makes the parent clear its
 * `creating` flag, i.e. close "the" dialog, so an answer that lands after the admin closed this one
 * and re-opened another would tear down the new one half filled in and overwrite the notice with the
 * previous account. Keeping the admin in until the answer or a failure arrives is what makes "only
 * the parent unmounts us mid-flight" true, which the late-answer handling above relies on.
 */
export function CreateUserDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (user: AdminUser) => void;
}) {
  const { t } = useI18n();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [username, setUsername] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function validate(): FieldErrors {
    const errors: FieldErrors = {};
    if (!email.trim()) errors.email = t.auth.emailRequired;
    else if (!looksLikeEmail(email)) errors.email = t.auth.emailInvalid;

    if (!password) errors.password = t.auth.passwordRequired;
    else if (codePointLength(password) < PASSWORD_MIN_LENGTH) {
      errors.password = t.auth.passwordMin(PASSWORD_MIN_LENGTH);
    }

    const name = username.trim();
    if (name) {
      const length = usernameLength(name);
      if (length < USERNAME_MIN_LENGTH || length > USERNAME_MAX_LENGTH) {
        errors.username = t.account.errors.usernameInvalid;
      }
    }
    return errors;
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (submitting) return;
    setError(null);
    const errors = validate();
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) return;
    setConfirming(true); // nothing is sent until the address has been confirmed
  }

  async function createAccount() {
    setConfirming(false);
    setSubmitting(true);
    setError(null);
    try {
      const created = await createUserByAdmin({
        email: email.trim(),
        initialPassword: password,
        username: username.trim() || null,
      });
      // Done with every secret: drop them before anything else happens (the parent unmounts us next).
      setPassword("");
      setEmail("");
      setUsername("");
      onCreated(created);
    } catch (failure) {
      setError(describeCreateError(failure, t));
    } finally {
      setSubmitting(false);
    }
  }

  function clearField(field: keyof FieldErrors) {
    setFieldErrors((current) =>
      current[field] ? { ...current, [field]: undefined } : current,
    );
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        // Escape, a press outside and the × all arrive here; none may drop a dialog whose answer is still on its way.
        if (!open && !submitting) onClose();
      }}
    >
      <DialogContent className="sm:max-w-lg" showCloseButton={!submitting}>
        <DialogHeader>
          <DialogTitle>{t.account.users.create}</DialogTitle>
          <DialogDescription>
            {t.account.users.createDescription}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="space-y-4" noValidate>
          <div className="space-y-1">
            <label htmlFor="create-user-email" className="text-sm font-medium">
              {t.auth.email}
            </label>
            <Input
              id="create-user-email"
              data-testid="create-user-email"
              type="email"
              autoComplete="off"
              spellCheck={false}
              placeholder={t.auth.emailPlaceholder}
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
                clearField("email");
              }}
              aria-invalid={!!fieldErrors.email}
              className={cn(fieldErrors.email && "border-destructive")}
            />
            {fieldErrors.email && (
              <p
                data-testid="create-user-email-error"
                className="text-xs text-red-500"
              >
                {fieldErrors.email}
              </p>
            )}
          </div>

          <div className="space-y-1">
            <label
              htmlFor="create-user-password"
              className="text-sm font-medium"
            >
              {t.account.users.createInitialPassword}
            </label>
            <Input
              id="create-user-password"
              data-testid="create-user-password"
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
                clearField("password");
              }}
              aria-invalid={!!fieldErrors.password}
              className={cn(fieldErrors.password && "border-destructive")}
            />
            {fieldErrors.password && (
              <p
                data-testid="create-user-password-error"
                className="text-xs text-red-500"
              >
                {fieldErrors.password}
              </p>
            )}
            <p className="text-muted-foreground text-xs">
              {t.account.users.createInitialPasswordHint}
            </p>
          </div>

          <div className="space-y-1">
            <label
              htmlFor="create-user-username"
              className="text-sm font-medium"
            >
              {t.account.users.createUsername}
            </label>
            <Input
              id="create-user-username"
              data-testid="create-user-username"
              type="text"
              autoComplete="off"
              spellCheck={false}
              placeholder={t.account.profile.usernamePlaceholder}
              value={username}
              onChange={(event) => {
                setUsername(event.target.value);
                clearField("username");
              }}
              aria-invalid={!!fieldErrors.username}
              className={cn(fieldErrors.username && "border-destructive")}
            />
            {fieldErrors.username && (
              <p
                data-testid="create-user-username-error"
                className="text-xs text-red-500"
              >
                {fieldErrors.username}
              </p>
            )}
            <p className="text-muted-foreground text-xs">
              {t.account.profile.usernameHint}
            </p>
          </div>

          <p className="text-muted-foreground text-xs">
            {t.account.users.createRoleNote}
          </p>

          {error && (
            <p
              role="alert"
              data-testid="create-user-error"
              className="text-sm text-red-500"
            >
              {error}
            </p>
          )}

          <div className="flex justify-end gap-2">
            <Button
              type="button"
              variant="outline"
              data-testid="create-user-cancel"
              disabled={submitting}
              onClick={onClose}
            >
              {t.common.cancel}
            </Button>
            <Button
              type="submit"
              data-testid="create-user-submit"
              disabled={submitting}
            >
              {submitting ? t.auth.creating : t.account.users.createSubmit}
            </Button>
          </div>
        </form>

        {/*
          Mounted only while confirming — never a permanently mounted AlertDialog toggled by `open`.
          Radix portals the overlay and the content into <body> as two separate nodes, so their order
          there is mount order. Re-opening while the previous content is still playing its exit
          animation keeps that old content node but appends a *new* overlay after it: the overlay
          then sits on top and swallows every click on the confirmation's own buttons (seen in a real
          browser; happy-dom has no animations). A fresh instance per confirmation can't get out of order.
        */}
        {confirming && (
          <AlertDialog
            open
            onOpenChange={(open) => {
              if (!open) setConfirming(false);
            }}
          >
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>
                  {t.account.users.confirmTitle}
                </AlertDialogTitle>
                <AlertDialogDescription>
                  {t.account.users.confirmWarning}
                </AlertDialogDescription>
              </AlertDialogHeader>
              <p
                data-testid="create-user-confirm-email"
                className="text-base font-semibold break-all"
              >
                {email.trim()}
              </p>
              <p className="text-muted-foreground text-xs">
                {t.account.users.confirmFinalNote}
              </p>
              <AlertDialogFooter>
                <AlertDialogCancel data-testid="create-user-confirm-back">
                  {t.account.users.confirmBack}
                </AlertDialogCancel>
                <AlertDialogAction
                  data-testid="create-user-confirm-submit"
                  onClick={() => void createAccount()}
                >
                  {t.account.users.confirmCreate}
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        )}
      </DialogContent>
    </Dialog>
  );
}

/**
 * The gateway's answer, in words. One case needs the shape rather than a code: an address its
 * validator rejects (a bit stricter than the form's own check) comes back as Pydantic's
 * list-shaped 422, which is the only way a 422 without a structured code can happen from this form.
 */
function describeCreateError(error: unknown, t: Translations): string {
  if (
    error instanceof AccountApiError &&
    error.status === 422 &&
    error.code === REQUEST_FAILED
  ) {
    return t.auth.emailInvalid;
  }
  return describeAccountError(error, t);
}
