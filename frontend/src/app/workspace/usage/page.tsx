import { PersonalUsagePage } from "@/components/workspace/usage/personal-usage-page";

/**
 * Personal usage page at `/workspace/usage`, available to all authenticated
 * roles (regular users and admins alike) under the workspace layout.
 */
export default function WorkspaceUsagePage() {
  return <PersonalUsagePage />;
}
