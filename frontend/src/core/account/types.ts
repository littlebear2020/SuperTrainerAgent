import { z } from "zod";

import { userSchema } from "@/core/auth/types";

/**
 * A user as the admin console sees them: the public profile plus bookkeeping.
 *
 * `email` is a plain string here (the self-service `userSchema` validates it as an
 * address): one legacy row with an unusual address must not make the whole list fail to parse.
 * `status` is a reserved field that is always "normal" in this release — shown, never branched on.
 */
export const adminUserSchema = userSchema.extend({
  email: z.string(),
  created_at: z.string(),
  status: z.string(),
});

export type AdminUser = z.infer<typeof adminUserSchema>;

export const adminUserListSchema = z.object({
  items: z.array(adminUserSchema),
  total: z.number().int(),
  page: z.number().int(),
  page_size: z.number().int(),
  total_pages: z.number().int(),
});

export type AdminUserList = z.infer<typeof adminUserListSchema>;
