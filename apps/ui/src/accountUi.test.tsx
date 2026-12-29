import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { AdminPanel } from "./AdminPanel";
import { ChangePasswordModal } from "./ChangePasswordModal";
import { SettingsPanel } from "./SettingsPanel";
import { clearSession, currentToken, setSession } from "./session";

const CTX = {
  tenant_id: "t-a",
  tenant_name: "Tenant A",
  user_id: "u-self",
  email: "self@a.test",
  role: "admin",
};

const MEMBERS = [
  {
    id: "u-alice",
    email: "alice@a.test",
    display_name: "Alice",
    role: "editor",
    status: "active",
    created_at: "2026-10-01T09:00:00Z",
    last_active: "2026-12-20T11:30:00Z",
  },
  {
    id: "u-bob",
    email: "bob@a.test",
    display_name: "Bob",
    role: "viewer",
    status: "active",
    created_at: "2026-11-01T09:00:00Z",
    last_active: null,
  },
];

beforeEach(() => {
  clearSession();
  setSession("initial-jwt", {
    id: "u-self",
    email: "self@a.test",
    role: "admin",
    tenant_id: "t-a",
  });
});

afterEach(() => {
  clearSession();
  vi.unstubAllGlobals();
});

function stubAdmin(onCall?: (url: string, method: string, body: unknown) => Response | undefined) {
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    const custom = onCall?.(url, method, body);
    if (custom) return custom;
    if (url.endsWith("/api/v1/admin/context")) return new Response(JSON.stringify(CTX), { status: 200 });
    if (url.endsWith("/api/v1/admin/users")) return new Response(JSON.stringify(MEMBERS), { status: 200 });
    if (url.endsWith("/api/v1/admin/tokens")) return new Response("[]", { status: 200 });
    return new Response(JSON.stringify({}), { status: 200 });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

test("AdminPanel shows last_active info and runs Revoke sessions confirm flow (default tokens untouched)", async () => {
  const revokeCalls: unknown[] = [];
  const fetchMock = stubAdmin((url, method, body) => {
    if (method === "POST" && url.includes("/revoke-sessions")) {
      revokeCalls.push({ url, body });
      return new Response(
        JSON.stringify({ user_id: "u-alice", token_version: 3, revoked_api_tokens: 0 }),
        { status: 200 },
      );
    }
    return undefined;
  });

  render(<AdminPanel />);
  const aliceRow = await screen.findByRole("row", { name: /alice@a\.test/ });
  expect(within(aliceRow).getByText(/Last active:/)).toBeInTheDocument();
  expect(within(aliceRow).queryByText(/Last active: never/)).toBeNull();
  const bobRow = screen.getByRole("row", { name: /bob@a\.test/ });
  expect(within(bobRow).getByText(/Last active: never/)).toBeInTheDocument();

  await userEvent.click(within(aliceRow).getByRole("button", { name: "Revoke sessions" }));
  const dialog = await screen.findByRole("dialog", { name: /Revoke sessions for alice@a\.test/ });
  expect(within(dialog).getByText(/logged out immediately/i)).toBeInTheDocument();
  const checkbox = within(dialog).getByLabelText("Also revoke user's API tokens");
  expect(checkbox).not.toBeChecked();

  await userEvent.click(within(dialog).getByRole("button", { name: "Revoke sessions" }));
  await waitFor(() => expect(revokeCalls).toHaveLength(1));
  expect(revokeCalls[0]).toEqual({
    url: "/api/v1/admin/users/u-alice/revoke-sessions",
    body: { revoke_api_tokens: false },
  });
  expect(await screen.findByText(/Sessions revoked for alice@a\.test/)).toBeInTheDocument();
  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(true);
});

test("AdminPanel Revoke sessions cancel sends nothing and checkbox opt-in revokes tokens", async () => {
  const bodies: unknown[] = [];
  stubAdmin((url, method, body) => {
    if (method === "POST" && url.includes("/revoke-sessions")) {
      bodies.push(body);
      return new Response(
        JSON.stringify({ user_id: "u-alice", token_version: 4, revoked_api_tokens: 2 }),
        { status: 200 },
      );
    }
    return undefined;
  });

  render(<AdminPanel />);
  const aliceRow = await screen.findByRole("row", { name: /alice@a\.test/ });
  await userEvent.click(within(aliceRow).getByRole("button", { name: "Revoke sessions" }));
  await screen.findByRole("dialog");
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(bodies).toEqual([]);

  await userEvent.click(within(aliceRow).getByRole("button", { name: "Revoke sessions" }));
  const dialog2 = await screen.findByRole("dialog");
  await userEvent.click(within(dialog2).getByLabelText("Also revoke user's API tokens"));
  await userEvent.click(within(dialog2).getByRole("button", { name: "Revoke sessions" }));
  await waitFor(() => expect(bodies).toEqual([{ revoke_api_tokens: true }]));
});

test("ChangePasswordModal validates length/match locally, shows inline wrong-password error, and stores fresh token on success", async () => {
  const requests: unknown[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    requests.push({ url, body });
    if (body?.current_password === "wrong-current") { // pragma: allowlist secret
      return new Response(JSON.stringify({ detail: "current password is incorrect" }), {
        status: 400,
      });
    }
    return new Response(
      JSON.stringify({
        access_token: "brand-new-fresh-jwt",
        token_type: "bearer",
        expires_in: 3600,
        user: { id: "u-self", tenant_id: "t-a", email: "self@a.test", display_name: "", role: "admin" },
      }),
      { status: 200 },
    );
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<ChangePasswordModal onClose={() => {}} />);
  const dialog = screen.getByRole("dialog", { name: "Change password" });

  await userEvent.type(within(dialog).getByLabelText("Current password"), "my-old-password");
  await userEvent.type(within(dialog).getByLabelText("New password"), "short");
  await userEvent.type(within(dialog).getByLabelText("Confirm new password"), "short");
  await userEvent.click(within(dialog).getByRole("button", { name: "Change password" }));
  expect(within(dialog).getByRole("alert")).toHaveTextContent(/at least 12|between 12/i);
  expect(requests).toHaveLength(0);

  await userEvent.clear(within(dialog).getByLabelText("New password"));
  await userEvent.clear(within(dialog).getByLabelText("Confirm new password"));
  await userEvent.type(within(dialog).getByLabelText("New password"), "valid-new-password-12");
  await userEvent.type(within(dialog).getByLabelText("Confirm new password"), "different-password-1");
  await userEvent.click(within(dialog).getByRole("button", { name: "Change password" }));
  expect(within(dialog).getByRole("alert")).toHaveTextContent(/do not match/i);
  expect(requests).toHaveLength(0);

  await userEvent.clear(within(dialog).getByLabelText("Current password"));
  await userEvent.type(within(dialog).getByLabelText("Current password"), "wrong-current");
  await userEvent.clear(within(dialog).getByLabelText("Confirm new password"));
  await userEvent.type(within(dialog).getByLabelText("Confirm new password"), "valid-new-password-12");
  await userEvent.click(within(dialog).getByRole("button", { name: "Change password" }));

  expect(await within(dialog).findByRole("alert")).toHaveTextContent("current password is incorrect");
  expect(currentToken()).toBe("initial-jwt");
  expect(within(dialog).getByLabelText("Current password")).toHaveValue("wrong-current");

  await userEvent.clear(within(dialog).getByLabelText("Current password"));
  await userEvent.type(within(dialog).getByLabelText("Current password"), "my-old-password");
  await userEvent.click(within(dialog).getByRole("button", { name: "Change password" }));

  await within(dialog).findByText(/Password changed/);
  expect(currentToken()).toBe("brand-new-fresh-jwt");
  expect(sessionStorage.getItem("doktok.session.token")).toBe("brand-new-fresh-jwt");
  expect(within(dialog).getByLabelText("Current password")).toHaveValue("");
  expect(within(dialog).getByLabelText("New password")).toHaveValue("");
  expect(within(dialog).getByLabelText("Confirm new password")).toHaveValue("");
});

test("Change password trigger is reachable from AdminPanel header and SettingsPanel for non-admin errors", async () => {
  stubAdmin();
  render(<AdminPanel />);
  await screen.findByRole("row", { name: /alice@a\.test/ });
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
  expect(await screen.findByRole("dialog", { name: "Change password" })).toBeInTheDocument();

  // SettingsPanel for a viewer: settings endpoints return 403, yet Change password is reachable.
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ detail: "administrator role required" }), { status: 403 })),
  );
  render(<SettingsPanel />);
  const triggers = screen.getAllByRole("button", { name: "Change password" });
  await userEvent.click(triggers[triggers.length - 1]);
  expect(await screen.findAllByRole("dialog", { name: "Change password" })).not.toHaveLength(0);
});
