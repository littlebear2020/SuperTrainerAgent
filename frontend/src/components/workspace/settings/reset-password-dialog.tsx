"use client";

import { CheckIcon, CopyIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { resetUserPassword } from "@/core/account/api";
import { describeAccountError } from "@/core/account/messages";
import { type AdminUser } from "@/core/account/types";
import { useI18n } from "@/core/i18n/hooks";
import { copyToClipboard } from "@/lib/utils";

type Phase =
  /** Asking first. `error` is what the last attempt answered, if it failed. */
  | { step: "confirm"; error: string | null }
  | { step: "running" }
  | { step: "done"; password: string };

type CopyState = "idle" | "copied" | "failed";

/**
 * Reset a plain user's password (admin only): confirm first, then show the one-time temporary
 * password — here and nowhere else.
 *
 * The password exists only in this component's state. There is deliberately no callback that hands
 * it to the parent (`onClose` is the only way out), it never goes to a toast, a query cache or
 * storage, and closing — button, Escape or overlay — unmounts the dialog, which drops it. A request
 * still in flight is aborted on unmount and a late answer is ignored, so a closed dialog can never
 * come back to life holding a password. A reopened dialog always starts at the confirmation.
 *
 * While the request is in flight the dialog **cannot be dismissed** by the user: once it is sent the
 * gateway may already have reset the account (and signed the user out), and the answer is the only
 * place the new password ever appears — closing then would look like a cancel but throw it away,
 * leaving a locked-out user nobody can sign in for. Cancel is disabled, the × is not rendered and
 * Escape / a press outside do nothing until the answer or a failure arrives (a failure returns to the
 * confirmation, where leaving is possible again; the request itself is bounded by the proxy's read
 * timeout). The only unmount that still happens mid-flight is the parent's (the signed-in admin
 * changed), which must drop everything — that one aborts.
 */
export function ResetPasswordDialog({
  target,
  onClose,
}: {
  target: AdminUser;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const [phase, setPhase] = useState<Phase>({ step: "confirm", error: null });
  const [copy, setCopy] = useState<CopyState>("idle");
  const controllerRef = useRef<AbortController | null>(null);

  // Unmount cancels the call. While a request is in flight only the parent can unmount us (the
  // signed-in admin changed): the user cannot dismiss the dialog then — see `running` below.
  useEffect(() => () => controllerRef.current?.abort(), []);

  async function handleReset() {
    if (phase.step === "running") return;
    const controller = new AbortController();
    controllerRef.current = controller;
    setPhase({ step: "running" });
    try {
      const password = await resetUserPassword(target.id, controller.signal);
      if (controller.signal.aborted) return;
      setPhase({ step: "done", password });
    } catch (error) {
      if (controller.signal.aborted) return;
      setPhase({ step: "confirm", error: describeAccountError(error, t) });
    }
  }

  async function handleCopy(password: string) {
    try {
      await copyToClipboard(password);
      setCopy("copied");
    } catch {
      setCopy("failed");
    }
  }

  const done = phase.step === "done";
  const running = phase.step === "running";

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        // Escape, a press outside and the × all arrive here; none may discard an answer still on its way.
        if (!open && !running) onClose();
      }}
    >
      <DialogContent className="sm:max-w-lg" showCloseButton={!running}>
        <DialogHeader>
          <DialogTitle>
            {done ? t.account.users.resetResultTitle : t.account.users.reset}
          </DialogTitle>
          <DialogDescription>
            {done
              ? t.account.users.resetResultHint
              : t.account.users.resetConfirm(target.email)}
          </DialogDescription>
        </DialogHeader>

        {phase.step === "done" ? (
          <div className="space-y-4">
            <div className="bg-muted flex items-center justify-between gap-3 rounded-md border px-3 py-2">
              <code
                data-testid="reset-password-value"
                className="text-lg font-semibold tracking-wider select-all"
              >
                {phase.password}
              </code>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="gap-1"
                data-testid="reset-password-copy"
                onClick={() => void handleCopy(phase.password)}
              >
                {copy === "copied" ? (
                  <CheckIcon className="size-4 text-emerald-500" />
                ) : (
                  <CopyIcon className="size-4" />
                )}
                {t.clipboard.copyToClipboard}
              </Button>
            </div>
            {copy !== "idle" && (
              <p
                role="status"
                data-testid="reset-password-copy-status"
                className={
                  copy === "copied"
                    ? "text-sm text-green-500"
                    : "text-sm text-red-500"
                }
              >
                {copy === "copied"
                  ? t.clipboard.copiedToClipboard
                  : t.clipboard.failedToCopy}
              </p>
            )}
            <div className="flex justify-end">
              <Button
                type="button"
                data-testid="reset-password-done"
                onClick={onClose}
              >
                {t.common.close}
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            {phase.step === "confirm" && phase.error && (
              <p
                role="alert"
                data-testid="reset-password-error"
                className="text-sm text-red-500"
              >
                {phase.error}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                data-testid="reset-password-cancel"
                disabled={running}
                onClick={onClose}
              >
                {t.common.cancel}
              </Button>
              <Button
                type="button"
                variant="destructive"
                data-testid="reset-password-confirm"
                disabled={running}
                onClick={() => void handleReset()}
              >
                {running
                  ? t.auth.pleaseWait
                  : t.account.users.resetConfirmAction}
              </Button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
