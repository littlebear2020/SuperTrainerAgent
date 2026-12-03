"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { ConsolePage } from "@/components/workspace/console/console-page";
import { useAuth } from "@/core/auth/AuthProvider";

function RedirectToUsage() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/workspace/usage");
  }, [router]);
  return null;
}

export function ConsoleRolePage() {
  const { isAuthenticated, isAdmin } = useAuth();
  if (!isAuthenticated) {
    return null;
  }
  return isAdmin ? <ConsolePage /> : <RedirectToUsage />;
}
