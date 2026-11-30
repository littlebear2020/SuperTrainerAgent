import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  settingsProps: null as Record<string, unknown> | null,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), refresh: vi.fn() }),
  usePathname: () => "/workspace",
}));

vi.mock("@/components/workspace/settings", () => ({
  SettingsDialog: (props: Record<string, unknown>) => {
    h.settingsProps = props;
    return <div data-testid="settings-dialog" />;
  },
}));

import { SidebarProvider } from "@/components/ui/sidebar";
import { WorkspaceNavMenu } from "@/components/workspace/workspace-nav-menu";
import { AuthProvider, useAuth } from "@/core/auth/AuthProvider";
import { type User } from "@/core/auth/types";
import { I18nProvider } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

describe("WorkspaceNavMenu real user footer", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 200 })),
    );
    document.cookie = "locale=en-US; path=/";
    h.settingsProps = null;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  });

  async function renderFooter(systemRole: "user" | "admin") {
    await act(async () => {
      root.render(
        <I18nProvider initialLocale="en-US">
          <AuthProvider
            initialUser={{
              id: "u-1",
              email: "alice@example.com",
              system_role: systemRole,
              needs_setup: false,
            }}
          >
            <SidebarProvider>
              <WorkspaceNavMenu />
            </SidebarProvider>
          </AuthProvider>
        </I18nProvider>,
      );
    });
  }

  it("shows the real email-derived identity and an independent settings gear", async () => {
    await renderFooter("user");

    expect(container.textContent).toContain("alice");
    expect(container.textContent).not.toContain("alice@example.com");
    expect(
      container.querySelector("[title='alice@example.com']"),
    ).not.toBeNull();
    expect(container.textContent).toContain("A");
    expect(container.textContent).toContain(enUS.sidebar.roleUser);
    expect(container.textContent).not.toContain("Pro Plan");
    expect(container.textContent).not.toContain("Settings and more");
    expect(container.querySelectorAll("button")).toHaveLength(1);
    expect(container.querySelector("button button")).toBeNull();

    await act(async () => container.querySelector("button")!.click());
    expect(h.settingsProps).toMatchObject({
      open: true,
      defaultSection: "appearance",
    });
  });

  it("shows a non-empty fallback and avatar initial for a null user", async () => {
    await act(async () => {
      root.render(
        <I18nProvider initialLocale="en-US">
          <AuthProvider initialUser={null}>
            <SidebarProvider>
              <WorkspaceNavMenu />
            </SidebarProvider>
          </AuthProvider>
        </I18nProvider>,
      );
    });

    expect(container.textContent).toContain("guest");
    expect(container.querySelector("[title='guest']")).not.toBeNull();
    expect(container.textContent).toContain("?");
  });

  it("shows the administrator role without changing the identity", async () => {
    await renderFooter("admin");

    expect(container.textContent).toContain("alice");
    expect(container.textContent).toContain(enUS.sidebar.roleAdmin);
    expect(container.textContent).not.toContain("Pro Plan");
  });
});

// ── 用户名 + 受保护头像（用户账号系统 Task 6） ─────────────────────────────

const AVATAR_ID = "123e4567-e89b-42d3-a456-426614174000";
const AVATAR_URL = `/api/v1/auth/users/${AVATAR_ID}/avatar?v=${"a".repeat(32)}`;
const NEWER_AVATAR_URL = `/api/v1/auth/users/${AVATAR_ID}/avatar?v=${"b".repeat(32)}`;

function profileUser(overrides: Partial<User> = {}): User {
  return {
    id: AVATAR_ID,
    email: "alice@example.com",
    system_role: "user",
    needs_setup: false,
    ...overrides,
  };
}

describe("WorkspaceNavMenu username and avatar", () => {
  let container: HTMLDivElement;
  let root: Root;
  let serverUser: Record<string, unknown>;

  beforeEach(() => {
    serverUser = { ...profileUser() };
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.href
              : input.url;
        return Promise.resolve(
          url === "/api/v1/auth/me"
            ? new Response(JSON.stringify(serverUser), {
                status: 200,
                headers: { "content-type": "application/json" },
              })
            : new Response("{}", { status: 200 }),
        );
      }),
    );
    document.cookie = "locale=en-US; path=/";
    h.settingsProps = null;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  });

  function RefreshButton() {
    const { refreshUser } = useAuth();
    return (
      <button
        type="button"
        data-testid="refresh-user"
        onClick={() => void refreshUser()}
      >
        refresh
      </button>
    );
  }

  async function renderFooter(user: User) {
    await act(async () => {
      root.render(
        <I18nProvider initialLocale="en-US">
          <AuthProvider initialUser={user}>
            <SidebarProvider>
              <WorkspaceNavMenu />
              <RefreshButton />
            </SidebarProvider>
          </AuthProvider>
        </I18nProvider>,
      );
    });
  }

  async function refresh() {
    await act(async () => {
      container
        .querySelector<HTMLButtonElement>("[data-testid='refresh-user']")!
        .click();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }

  const avatar = () =>
    container.querySelector<HTMLElement>("[data-testid='user-avatar']");

  it("shows the username instead of the email prefix and keeps the email in the tooltip", async () => {
    await renderFooter(profileUser({ username: "Alice_01" }));

    expect(container.textContent).toContain("Alice_01");
    expect(container.textContent).not.toContain("alice@example.com");
    expect(
      container.querySelector("[title='alice@example.com']"),
    ).not.toBeNull();
  });

  it("falls back to the email prefix and an initial when there is no username or avatar", async () => {
    await renderFooter(profileUser({ username: null, avatar_url: null }));

    expect(container.textContent).toContain("alice");
    expect(avatar()?.dataset.avatarState).toBe("initial");
    expect(avatar()?.textContent).toBe("A");
    expect(container.querySelector("img")).toBeNull();
  });

  it("renders the protected avatar as a plain same-origin <img>", async () => {
    await renderFooter(
      profileUser({ username: "Alice_01", avatar_url: AVATAR_URL }),
    );

    const img = container.querySelector("img");
    expect(img?.getAttribute("src")).toBe(AVATAR_URL);
    expect(avatar()?.dataset.avatarState).toBe("image");
    expect(avatar()?.textContent).toBe("");
  });

  it.each([
    ["an external URL", "https://evil.example/a.png"],
    ["a javascript: URL", "javascript:alert(1)"],
    ["a data: URL", "data:image/png;base64,AAAA"],
    ["an extra query parameter", `${AVATAR_URL}&x=1`],
  ])("refuses %s and shows the initial instead", async (_name, url) => {
    await renderFooter(profileUser({ avatar_url: url }));

    expect(container.querySelector("img")).toBeNull();
    expect(avatar()?.dataset.avatarState).toBe("initial");
  });

  it("falls back to the initial when the image fails to load", async () => {
    await renderFooter(
      profileUser({ username: "Zoe", avatar_url: AVATAR_URL }),
    );
    const img = container.querySelector("img")!;

    await act(async () => {
      img.dispatchEvent(new Event("error"));
    });

    expect(container.querySelector("img")).toBeNull();
    expect(avatar()?.dataset.avatarState).toBe("initial");
    expect(avatar()?.textContent).toBe("Z");
  });

  it("tries the new avatar again after a failed one is replaced", async () => {
    await renderFooter(profileUser({ avatar_url: AVATAR_URL }));
    await act(async () => {
      container.querySelector("img")!.dispatchEvent(new Event("error"));
    });
    expect(container.querySelector("img")).toBeNull();

    serverUser = { ...profileUser({ avatar_url: NEWER_AVATAR_URL }) };
    await refresh();

    expect(container.querySelector("img")?.getAttribute("src")).toBe(
      NEWER_AVATAR_URL,
    );
  });

  it("updates the sidebar immediately after refreshUser, and never renders blank", async () => {
    await renderFooter(profileUser());
    expect(container.textContent).toContain("alice");

    serverUser = {
      ...profileUser({ username: "Bob_99", avatar_url: AVATAR_URL }),
    };
    await refresh();
    expect(container.textContent).toContain("Bob_99");
    expect(container.querySelector("img")?.getAttribute("src")).toBe(
      AVATAR_URL,
    );

    serverUser = { ...profileUser({ username: null, avatar_url: null }) };
    await refresh();
    expect(container.textContent).toContain("alice");
    expect(container.querySelector("img")).toBeNull();
    expect(avatar()?.textContent).toBe("A");
  });

  it("keeps the previous identity when /me returns a malformed payload", async () => {
    await renderFooter(profileUser({ username: "Alice_01" }));

    serverUser = { oops: true };
    await refresh();

    expect(container.textContent).toContain("Alice_01");
  });
});
