import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { AdminUsersPanel } from "./AdminUsersPanel";
import { _resetBackLayersForTests } from "./backLayers";
import { clearSession } from "./session";

const CTX = {
  tenant_id: "3f9a2c1b-0000-4000-8000-000000000000",
  tenant_name: "Hanga Household",
  user_id: "self-x",
  email: "op@x.com",
  role: "admin",
};

const BASE_USERS = [
  {
    id: "u1",
    email: "alice@x.com",
    display_name: "Alice",
    role: "editor",
    status: "active",
    created_at: "2026-10-01T09:00:00Z",
    last_active: "2026-12-20T11:30:00Z",
  },
  {
    id: "u2",
    email: "bob@x.com",
    display_name: "Bob",
    role: "viewer",
    status: "deactivated",
    created_at: "2026-10-03T09:00:00Z",
    last_active: null,
  },
];

type TokenFixture = {
  id: string;
  user_id: string | null;
  name: string;
  token_prefix: string;
  role: string;
  active: boolean;
};

const BASE_TOKENS: TokenFixture[] = [
  {
    id: "t1",
    user_id: null,
    name: "",
    token_prefix: "dktok_prefix",
    role: "viewer",
    active: true,
  },
];

const HISTORY = {
  searches: [
    {
      id: "s1",
      query: "alice private search",
      filters: {},
      result_count: 2,
      created_at: "2026-12-20T10:00:00Z",
    },
  ],
  recent_documents: [],
  recent_threads: [],
};

type Call = { url: string; method: string; body?: Record<string, unknown> };

function stub(options?: {
  ctx?: Partial<typeof CTX>;
  users?: typeof BASE_USERS;
  tokens?: TokenFixture[];
  failContextOnce?: boolean;
  onCall?: (url: string, method: string, body: unknown) => unknown;
}) {
  const state = {
    users: structuredClone(options?.users ?? BASE_USERS),
    tokens: structuredClone(options?.tokens ?? BASE_TOKENS),
    failContext: options?.failContextOnce ?? false,
  };
  const calls: Call[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    calls.push({ url, method, body });

    if (state.failContext && method === "GET" && url.endsWith("/admin/context")) {
      state.failContext = false;
      throw new Error("context network down");
    }
    const custom = options?.onCall?.(url, method, body);
    if (custom !== undefined) {
      if (custom instanceof Response) return custom;
      return new Response(JSON.stringify(custom), { status: 200 });
    }
    if (method === "GET" && url.endsWith("/admin/context")) {
      return new Response(JSON.stringify({ ...CTX, ...options?.ctx }), { status: 200 });
    }
    if (method === "GET" && url.endsWith("/admin/users")) {
      return new Response(JSON.stringify(state.users), { status: 200 });
    }
    if (method === "GET" && url.endsWith("/admin/tokens")) {
      return new Response(JSON.stringify(state.tokens), { status: 200 });
    }
    if (method === "GET" && url.includes("/history")) {
      return new Response(JSON.stringify(HISTORY), { status: 200 });
    }
    return new Response(JSON.stringify({}), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock, state };
}

async function openMember(email = "alice@x.com") {
  await screen.findByRole("heading", { name: CTX.tenant_name });
  const tile = await screen.findByRole("button", { name: new RegExp(email.replace(".", "\\.")) });
  await userEvent.click(tile);
  return screen.findByRole("dialog", { name: new RegExp(email.replace(".", "\\.")) });
}

beforeEach(() => {
  _resetBackLayersForTests();
  window.history.replaceState(null, "", "#/admin");
});

afterEach(() => {
  cleanup();
  _resetBackLayersForTests();
  window.history.replaceState(null, "", "#/admin");
  clearSession();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test("renders tenant header, member count, copyable ID chip, tile grid, and only one invite button", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  const { calls } = stub();

  const { container } = render(<AdminUsersPanel />);
  expect(await screen.findByRole("heading", { name: "Hanga Household" })).toBeInTheDocument();
  expect(screen.getByText("2 members")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "+ Invite member" })).toBeInTheDocument();
  expect(screen.queryByText(/Simple|Advanced/)).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Copy tenant ID for Hanga Household" }));
  expect(writeText).toHaveBeenCalledWith(CTX.tenant_id);
  expect(screen.getByRole("button", { name: "Copy tenant ID for Hanga Household" })).toHaveTextContent("Copied");

  const alice = screen.getByRole("button", { name: /alice@x\.com/ });
  expect(alice).toHaveAttribute("data-status", "active");
  expect(within(alice).getByText("alice@x.com")).toBeInTheDocument();
  expect(within(alice).getByText("editor · active")).toBeInTheDocument();
  const bob = screen.getByRole("button", { name: /bob@x\.com/ });
  expect(bob).toHaveAttribute("data-status", "deactivated");
  expect(bob.closest(".au-grid")).toBe(container.querySelector(".au-grid"));

  const ctxCount = calls.filter((c) => c.url.endsWith("/admin/context")).length;
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => {
    expect(calls.filter((c) => c.url.endsWith("/admin/context")).length).toBe(ctxCount + 1);
  });
  expect(calls.filter((c) => c.url.endsWith("/admin/users")).length).toBe(2);
  expect(calls.filter((c) => c.url.endsWith("/admin/tokens")).length).toBe(2);
});

test("header Change password opens ChangePasswordModal and Escape closes it", async () => {
  stub();
  render(<AdminUsersPanel />);
  await screen.findByRole("heading", { name: CTX.tenant_name });
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
  const dialog = await screen.findByRole("dialog", { name: "Change password" });
  expect(within(dialog).getByLabelText("Current password")).toBeInTheDocument();
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

test("tenant context load failure shows an error with Retry and recovers", async () => {
  stub({ failContextOnce: true });
  render(<AdminUsersPanel />);
  expect(await screen.findByRole("alert")).toHaveTextContent(/context network down/);
  expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(screen.queryByText(/context network down/)).not.toBeInTheDocument());
  expect(screen.getByRole("heading", { name: "Hanga Household" })).toBeInTheDocument();
});

test("Members and API tokens sub-switch switches views without duplicate invite buttons", async () => {
  stub();
  render(<AdminUsersPanel />);
  await screen.findByRole("button", { name: /alice@x\.com/ });
  const group = screen.getByRole("group", { name: "Users section" });
  await userEvent.click(within(group).getByRole("button", { name: "API tokens" }));
  expect(await screen.findByLabelText("Token name")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "+ Invite member" })).not.toBeInTheDocument();
  expect(screen.getByRole("list", { name: "API tokens" })).toBeInTheDocument();

  await userEvent.click(within(group).getByRole("button", { name: "Members" }));
  expect(screen.getAllByRole("button", { name: "+ Invite member" })).toHaveLength(1);
});

test("member tile opens a single-layer detail sheet with metadata and Escape closes it", async () => {
  stub({ ctx: { user_id: "u1" } });
  render(<AdminUsersPanel />);
  const dialog = await openMember();
  expect(within(dialog).getByText("alice@x.com")).toBeInTheDocument();
  expect(within(dialog).getByText("(you)")).toBeInTheDocument();
  expect(within(dialog).getByLabelText("Role for alice@x.com")).toHaveValue("editor");
  expect(within(dialog).getByText("Last active")).toBeInTheDocument();
  expect(within(dialog).getByText("Joined")).toBeInTheDocument();
  for (const label of [
    "Reset password",
    "Revoke sessions",
    "History",
    "Purge memories",
    "Deactivate",
  ]) {
    expect(within(dialog).getByRole("button", { name: label })).toBeInTheDocument();
  }
  const selfDeactivate = within(dialog).getByRole("button", { name: "Deactivate" });
  expect(selfDeactivate).toBeDisabled();
  expect(selfDeactivate).toHaveAttribute("title", "You cannot deactivate your own account");
  expect(document.querySelectorAll(".au-scrim")).toHaveLength(1);

  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

test("non-guard role change calls role API directly and updates member sheet", async () => {
  const { calls } = stub({
    onCall: (url, method, body) => {
      if (method === "POST" && url.endsWith("/u1/role")) {
        return { ...BASE_USERS[0], role: (body as { role: string }).role };
      }
      return undefined;
    },
  });
  render(<AdminUsersPanel />);
  const dialog = await openMember();
  await userEvent.selectOptions(within(dialog).getByLabelText("Role for alice@x.com"), "viewer");
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/v1/admin/users/u1/role"))).toBe(true),
  );
  expect(calls.find((c) => c.url.endsWith("/u1/role"))?.body).toEqual({ role: "viewer" });
  await waitFor(() =>
    expect(within(dialog).getByLabelText("Role for alice@x.com")).toHaveValue("viewer"),
  );
  expect(await screen.findByText("Role updated to viewer for alice@x.com")).toBeInTheDocument();
});

test("self-demotion opens exact confirm guard and applies only after confirmation", async () => {
  const adminUsers = [
    { ...BASE_USERS[0], role: "admin" },
    { ...BASE_USERS[1], role: "admin", status: "active" },
  ];
  const { calls } = stub({
    ctx: { user_id: "u1" },
    users: adminUsers,
    onCall: (url, method, body) =>
      method === "POST" && url.endsWith("/u1/role")
        ? { ...adminUsers[0], role: (body as { role: string }).role }
        : undefined,
  });
  render(<AdminUsersPanel />);
  let dialog = await openMember();
  await userEvent.selectOptions(within(dialog).getByLabelText("Role for alice@x.com"), "viewer");
  dialog = await screen.findByRole("dialog", { name: "Remove your own admin role?" });
  expect(dialog).toHaveTextContent("You are removing your own admin role; you may lose access to this page.");
  expect(calls.some((c) => c.url.endsWith("/u1/role"))).toBe(false);
  await userEvent.click(within(dialog).getByRole("button", { name: "Change my role" }));
  await waitFor(() => expect(calls.some((c) => c.url.endsWith("/u1/role"))).toBe(true));
});

test("last active admin demotion is blocked in confirm guard", async () => {
  const adminUsers = [{ ...BASE_USERS[0], role: "admin" }];
  const { calls } = stub({ users: adminUsers });
  render(<AdminUsersPanel />);
  const dialog = await openMember();
  await userEvent.selectOptions(within(dialog).getByLabelText("Role for alice@x.com"), "editor");
  const guard = await screen.findByRole("dialog", { name: "Change role — guard check" });
  expect(guard).toHaveTextContent(/last active admin.*blocked/i);
  expect(within(guard).getByRole("button", { name: "Confirm role change" })).toBeDisabled();
  expect(calls.some((c) => c.url.endsWith("/u1/role"))).toBe(false);
  await userEvent.click(within(guard).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

test("Deactivate confirmation warns on last admin, calls API, and Reactivate restores status", async () => {
  const adminUsers = [{ ...BASE_USERS[0], role: "admin", status: "active" }];
  const { calls, state } = stub({
    users: adminUsers,
    onCall: (url, method) => {
      if (method === "POST" && url.endsWith("/u1/deactivate")) {
        state.users[0].status = "deactivated";
        return state.users[0];
      }
      if (method === "POST" && url.endsWith("/u1/reactivate")) {
        state.users[0].status = "active";
        return state.users[0];
      }
      return undefined;
    },
  });
  render(<AdminUsersPanel />);
  const dialog = await openMember();
  await userEvent.click(within(dialog).getByRole("button", { name: "Deactivate" }));
  const confirm = await screen.findByRole("dialog", { name: "Deactivate alice@x.com?" });
  expect(confirm).toHaveTextContent(/This tenant will have no active admin left\./);
  expect(document.querySelectorAll(".au-scrim")).toHaveLength(1);
  await userEvent.click(within(confirm).getByRole("button", { name: "Deactivate" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/u1/deactivate"))).toBe(true);
  expect(await screen.findByText("Deactivated alice@x.com")).toBeInTheDocument();
  await waitFor(() =>
    expect(screen.getByRole("button", { name: /alice@x\.com/ })).toHaveAttribute("data-status", "deactivated"),
  );

  const afterReactivate = await openMember();
  await userEvent.click(within(afterReactivate).getByRole("button", { name: "Reactivate" }));
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/u1/reactivate"))).toBe(true),
  );
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(await screen.findByText("Reactivated alice@x.com")).toBeInTheDocument();
});

test("Reset password supports manual entry and generated password SecretReveal copy", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  const { calls } = stub({
    onCall: (url, method) =>
      method === "POST" && url.endsWith("/u1/password") ? {} : undefined,
  });
  render(<AdminUsersPanel />);
  let dialog = await openMember();
  await userEvent.click(within(dialog).getByRole("button", { name: "Reset password" }));
  dialog = await screen.findByRole("dialog", { name: "Reset password for alice@x.com" });
  expect(within(dialog).getByRole("button", { name: "Set password" })).toBeDisabled();
  await userEvent.click(within(dialog).getByRole("button", { name: "Generate" }));
  const pwInput = within(dialog).getByLabelText("New password") as HTMLInputElement;
  const generated = pwInput.value;
  expect(generated.length).toBeGreaterThan(10);
  expect(pwInput.type).toBe("text");
  await userEvent.click(within(dialog).getByRole("button", { name: "Hide" }));
  expect(pwInput.type).toBe("password");
  await userEvent.click(within(dialog).getByRole("button", { name: "Set password" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(calls.find((c) => c.url.endsWith("/u1/password"))?.body).toEqual({ password: generated });

  expect(await screen.findByText(generated)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Copy" }));
  expect(writeText).toHaveBeenCalledWith(generated);
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(screen.queryByText(generated)).not.toBeInTheDocument());
});

test("Revoke sessions reuses dialog with API token opt-in and shows notice", async () => {
  const { calls } = stub({
    onCall: (url, method) =>
      method === "POST" && url.endsWith("/revoke-sessions")
        ? { user_id: "u1", token_version: 2, revoked_api_tokens: 1 }
        : undefined,
  });
  render(<AdminUsersPanel />);
  const dialog = await openMember();
  await userEvent.click(within(dialog).getByRole("button", { name: "Revoke sessions" }));
  const revokeDialog = await screen.findByRole("dialog", { name: /Revoke sessions for alice@x\.com/ });
  expect(screen.queryByRole("dialog", { name: /Member alice@x\.com/ })).not.toBeInTheDocument();
  const checkbox = within(revokeDialog).getByLabelText("Also revoke user's API tokens");
  expect(checkbox).not.toBeChecked();
  await userEvent.click(checkbox);
  await userEvent.click(within(revokeDialog).getByRole("button", { name: "Revoke sessions" }));
  await waitFor(() =>
    expect(calls.find((c) => c.url.endsWith("/revoke-sessions"))?.body).toEqual({ revoke_api_tokens: true }),
  );
  expect(await screen.findByText(/Sessions revoked for alice@x\.com \(user API tokens also revoked\)\./)).toBeInTheDocument();
});

test("History opens real UserHistoryPanel in wide sheet and manages entries", async () => {
  const { calls } = stub();
  render(<AdminUsersPanel />);
  await screen.findByRole("button", { name: /alice@x\.com/ });
  expect(calls.some((c) => c.url.includes("/history"))).toBe(false);

  const dialog = await openMember();
  await userEvent.click(within(dialog).getByRole("button", { name: "History" }));
  const historyDialog = await screen.findByRole("dialog", { name: /History — Alice/ });
  expect(historyDialog.classList.contains("au-sheet-wide")).toBe(true);
  expect(await within(historyDialog).findByText("alice private search")).toBeInTheDocument();
  await userEvent.click(within(historyDialog).getByRole("button", { name: "Delete search alice private search" }));
  await waitFor(() =>
    expect(within(historyDialog).queryByText("alice private search")).not.toBeInTheDocument(),
  );
});

test("Purge memories cancel and confirm call exact API and render count notice", async () => {
  const { calls } = stub({
    onCall: (url, method) =>
      method === "DELETE" && url.endsWith("/admin/users/u1/memories") ? { deleted: 4 } : undefined,
  });
  render(<AdminUsersPanel />);
  let dialog = await openMember();
  await userEvent.click(within(dialog).getByRole("button", { name: "Purge memories" }));
  let confirm = await screen.findByRole("dialog", { name: "Purge memories for alice@x.com?" });
  expect(confirm).toHaveTextContent(/permanently deletes all long-term memories/);
  expect(confirm).toHaveTextContent(/without ever displaying them/);
  await userEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(calls.some((c) => c.method === "DELETE")).toBe(false);

  dialog = await openMember();
  await userEvent.click(within(dialog).getByRole("button", { name: "Purge memories" }));
  confirm = await screen.findByRole("dialog", { name: "Purge memories for alice@x.com?" });
  await userEvent.click(within(confirm).getByRole("button", { name: "Purge memories" }));
  await waitFor(() =>
    expect(calls.filter((c) => c.method === "DELETE" && c.url.endsWith("/u1/memories"))).toHaveLength(1),
  );
  expect(await screen.findByText("Deleted 4 memories for alice@x.com")).toBeInTheDocument();
});

test("invite link mode validates email, reveals one-time secret, copies, and Done refreshes members", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  const { calls } = stub({
    onCall: (url, method) =>
      method === "POST" && url.endsWith("/admin/invitations")
        ? {
            user_id: "u9",
            email: "new@x.com",
            role: "editor",
            token: "invite-tok-xyz",
            expires_at: "2027-01-01T00:00:00Z",
          }
        : undefined,
  });
  render(<AdminUsersPanel />);
  await screen.findByRole("button", { name: /alice@x\.com/ });
  await userEvent.click(screen.getByRole("button", { name: "+ Invite member" }));
  const dialog = await screen.findByRole("dialog", { name: "Invite member" });
  const submit = within(dialog).getByRole("button", { name: "Invite member" });
  expect(submit).toBeDisabled();
  await userEvent.type(within(dialog).getByLabelText("Invite email"), "invalid");
  expect(submit).toBeDisabled();
  await userEvent.clear(within(dialog).getByLabelText("Invite email"));
  await userEvent.type(within(dialog).getByLabelText("Invite email"), "new@x.com");
  await userEvent.selectOptions(within(dialog).getByLabelText("Invite role"), "editor");
  expect(submit).toBeEnabled();
  await userEvent.click(submit);

  expect(await within(dialog).findByText("invite-tok-xyz")).toBeInTheDocument();
  await userEvent.click(within(dialog).getByRole("button", { name: "Copy" }));
  expect(writeText).toHaveBeenCalledWith("invite-tok-xyz");
  const beforeUsers = calls.filter((c) => c.method === "GET" && c.url.endsWith("/admin/users")).length;
  await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  await waitFor(() => {
    expect(calls.filter((c) => c.method === "GET" && c.url.endsWith("/admin/users")).length).toBeGreaterThan(beforeUsers);
  });
  expect(await screen.findByRole("button", { name: /new@x\.com/ })).toHaveAttribute("data-status", "invited");
  expect(calls.find((c) => c.url.endsWith("/admin/invitations"))?.body).toEqual({ email: "new@x.com", role: "editor" });
});

test("invite direct mode validates password, generates and toggles visibility, and reveals credentials", async () => {
  const { calls } = stub({
    onCall: (url, method, body) => {
      if (method === "POST" && url.endsWith("/admin/users")) {
        return { id: "u10", email: (body as { email: string }).email, display_name: "", role: "viewer", status: "active" };
      }
      return undefined;
    },
  });
  render(<AdminUsersPanel />);
  await screen.findByRole("button", { name: /alice@x\.com/ });
  await userEvent.click(screen.getByRole("button", { name: "+ Invite member" }));
  const dialog = await screen.findByRole("dialog", { name: "Invite member" });
  await userEvent.click(within(dialog).getByLabelText("Create directly with a password now"));
  const submit = within(dialog).getByRole("button", { name: "Add member" });
  await userEvent.type(within(dialog).getByLabelText("Invite email"), "direct@x.com");
  expect(submit).toBeDisabled();
  await userEvent.click(within(dialog).getByRole("button", { name: "Generate" }));
  const pwInput = within(dialog).getByLabelText("New member password") as HTMLInputElement;
  expect(submit).toBeEnabled();
  expect(pwInput.type).toBe("text");
  const pw = pwInput.value;
  await userEvent.click(within(dialog).getByRole("button", { name: "Hide" }));
  expect(pwInput.type).toBe("password");
  await userEvent.click(submit);
  expect(await within(dialog).findByText(pw)).toBeInTheDocument();
  expect(calls.find((c) => c.method === "POST" && c.url.endsWith("/admin/users"))?.body).toEqual({
    email: "direct@x.com",
    role: "viewer",
    password: pw,
  });
  await userEvent.click(within(dialog).getByRole("button", { name: "Copy" }));
  await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(await screen.findByRole("button", { name: /direct@x\.com/ })).toBeInTheDocument();
});

test("invite Cancel sends no request and there is no target tenant picker", async () => {
  const { calls } = stub();
  render(<AdminUsersPanel />);
  await screen.findByRole("button", { name: /alice@x\.com/ });
  await userEvent.click(screen.getByRole("button", { name: "+ Invite member" }));
  const dialog = await screen.findByRole("dialog", { name: "Invite member" });
  expect(within(dialog).queryByLabelText("Target tenant")).not.toBeInTheDocument();
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(calls.some((c) => c.method === "POST")).toBe(false);
});

test("API token issue shows exact role warnings, reveals token, clears name, and refreshes list", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  let posted: unknown;
  const { state } = stub({
    tokens: [],
    onCall: (url, method, body) => {
      if (method === "POST" && url.endsWith("/admin/tokens")) {
        posted = body;
        const next = {
          id: "t-new",
          user_id: (body as { user_id: string | null }).user_id,
          name: (body as { name: string }).name,
          token_prefix: "newpref",
          role: (body as { role: string }).role,
          active: true,
        };
        state.tokens.push(next);
        return { ...next, token: "sekret-token-once" };
      }
      return undefined;
    },
  });
  render(<AdminUsersPanel />);
  await screen.findByRole("heading", { name: CTX.tenant_name });
  await userEvent.click(screen.getByRole("button", { name: "API tokens" }));
  expect(await screen.findByText(/No API tokens issued yet/)).toBeInTheDocument();
  expect(screen.getByLabelText("Token role")).toHaveValue("viewer");
  expect(screen.queryByText(/full-access machine credential/)).not.toBeInTheDocument();

  await userEvent.selectOptions(screen.getByLabelText("Token role"), "admin");
  expect(screen.getByText(/full-access machine credential/)).toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("Token scope"), "u1");
  expect(screen.getByText(/user-bound token acts with the user's own role/i)).toBeInTheDocument();
  expect(screen.queryByText(/full-access machine credential/)).not.toBeInTheDocument();

  await userEvent.type(screen.getByLabelText("Token name"), "Backup script");
  await userEvent.click(screen.getByRole("button", { name: "Issue token" }));
  expect(await screen.findByText("sekret-token-once")).toBeInTheDocument();
  expect(posted).toEqual({ name: "Backup script", user_id: "u1", role: "admin" });
  expect(screen.getByLabelText("Token name")).toHaveValue("");
  expect(await screen.findByText("Backup script")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Copy" }));
  expect(writeText).toHaveBeenCalledWith("sekret-token-once");
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByText("sekret-token-once")).not.toBeInTheDocument();
});

test("API tokens show scope/prefix/status and Revoke requires confirmation", async () => {
  const { calls } = stub({
    tokens: [
      {
        id: "t9",
        user_id: "u1",
        name: "",
        token_prefix: "abc12345",
        role: "admin",
        active: true,
      },
    ],
  });
  render(<AdminUsersPanel />);
  await screen.findByRole("button", { name: /alice@x\.com/ });
  await userEvent.click(screen.getByRole("button", { name: "API tokens" }));
  expect(await screen.findByText("(unnamed)")).toBeInTheDocument();
  expect(screen.getByText("abc12345…")).toBeInTheDocument();
  expect(screen.getByText("alice@x.com", { selector: ".au-token-kv span" })).toBeInTheDocument();
  expect(screen.getByText("active")).toBeInTheDocument();
  expect(screen.getByText("per user")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
  const confirm = await screen.findByRole("dialog", { name: "Revoke API token?" });
  expect(confirm).toHaveTextContent(/immediately stops it from authenticating/);
  await userEvent.click(within(confirm).getByRole("button", { name: "Revoke" }));
  await waitFor(() =>
    expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/admin/tokens/t9"))).toBe(true),
  );
  expect(await screen.findByText("revoked")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Revoke" })).not.toBeInTheDocument();
});

test("API tokens error state renders error text without endless loading message", async () => {
  stub({
    onCall: (url, method) => {
      if (method === "GET" && url.endsWith("/admin/tokens")) {
        throw new Error("tokens unavailable");
      }
      return undefined;
    },
  });
  render(<AdminUsersPanel />);
  await screen.findByRole("heading", { name: CTX.tenant_name });
  await userEvent.click(screen.getByRole("button", { name: "API tokens" }));
  expect(await screen.findByText("tokens unavailable")).toBeInTheDocument();
  expect(screen.queryByText("Loading tokens…")).not.toBeInTheDocument();
});

test("non-admin caller gets read-only banner and no management controls", async () => {
  stub({ ctx: { role: "viewer" } });
  render(<AdminUsersPanel />);
  expect(await screen.findByText(/Read-only member view/)).toHaveTextContent(/your role is viewer/);
  expect(screen.queryByRole("button", { name: "+ Invite member" })).not.toBeInTheDocument();

  const dialog = await openMember();
  expect(within(dialog).queryByLabelText("Role for alice@x.com")).not.toBeInTheDocument();
  for (const label of ["Reset password", "Revoke sessions", "Purge memories", "Deactivate"]) {
    expect(within(dialog).queryByRole("button", { name: label })).not.toBeInTheDocument();
  }
  expect(within(dialog).getByRole("button", { name: "History" })).toBeInTheDocument();
  await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));

  await userEvent.click(screen.getByRole("button", { name: "API tokens" }));
  expect(await screen.findByText(/Administrator role required to issue or revoke API tokens/)).toBeInTheDocument();
  expect(screen.queryByLabelText("Token name")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Issue token" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Revoke" })).not.toBeInTheDocument();
});

test("sub-dialogs swap cleanly in one scrim and hardware Back closes open layer", async () => {
  stub();
  render(<AdminUsersPanel />);
  await screen.findByRole("button", { name: /alice@x\.com/ });
  const dialog = await openMember();
  await userEvent.click(within(dialog).getByRole("button", { name: "Purge memories" }));
  const purge = await screen.findByRole("dialog", { name: "Purge memories for alice@x.com?" });
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
  expect(document.querySelectorAll(".au-scrim")).toHaveLength(1);
  expect(window.history.state?.doktokLayer).toBeTruthy();
  expect(purge).toBeInTheDocument();

  window.history.back();
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  await waitFor(() => expect(window.history.state?.doktokLayer).toBeFalsy());
});
