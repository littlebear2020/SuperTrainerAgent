"use client";

import { useState } from "react";

import {
  getAvatarInitial,
  getSafeAvatarUrl,
  type IdentityUser,
} from "@/core/account/profile";
import { cn } from "@/lib/utils";

/**
 * A user's avatar: the protected avatar image when there is a valid one, else the initial on
 * the gradient badge. Used by the sidebar, the profile page and the admin list so they can
 * never disagree on how a missing/broken avatar looks.
 *
 * The image is a plain same-origin `<img>`: the browser sends the session cookie itself and the
 * CSP `img-src 'self'` already covers it (the repo has no `next/image` precedent — Q19).
 * A URL that fails to load is remembered *by URL*, so a replacement avatar (new `?v=`) is tried again.
 */
export function UserAvatar({
  user,
  className,
}: {
  user: IdentityUser | null | undefined;
  /** Size/shape overrides; defaults to the 32px sidebar badge. */
  className?: string;
}) {
  const url = getSafeAvatarUrl(user);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const showImage = url !== null && failedUrl !== url;

  return (
    <span
      data-testid="user-avatar"
      data-avatar-state={showImage ? "image" : "initial"}
      className={cn(
        "flex h-8 w-8 shrink-0 items-center justify-center overflow-hidden rounded-full bg-gradient-to-br from-[#6366f1] to-[#ec4899] text-[11px] font-bold text-white",
        className,
      )}
    >
      {showImage ? (
        <img
          src={url}
          alt=""
          className="size-full object-cover"
          onError={() => setFailedUrl(url)}
        />
      ) : (
        getAvatarInitial(user)
      )}
    </span>
  );
}
