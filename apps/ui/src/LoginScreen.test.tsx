import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { LoginScreen } from "./LoginScreen";
import { clearSession, hasSession } from "./session";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  clearSession();
  localStorage.clear();
});

function stubLogin(status: number, body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(body), { status })),
  );
}

async function fillAndSubmit() {
  await userEvent.type(screen.getByLabelText("Tenant"), "dev");
  await userEvent.type(screen.getByLabelText("Email"), "dev-admin@doktok.local");
  await userEvent.type(screen.getByLabelText("Password"), "seed-password-123");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

test("successful login stores the session and calls onLoggedIn", async () => {
  stubLogin(200, {
    access_token: "jwt-xyz",
    token_type: "bearer",
    expires_in: 3600,
    user: { id: "u1", tenant_id: "dev", email: "dev-admin@doktok.local", display_name: "", role: "admin" },
  });
  const onLoggedIn = vi.fn();
  render(<LoginScreen onLoggedIn={onLoggedIn} />);
  await fillAndSubmit();
  await waitFor(() => expect(onLoggedIn).toHaveBeenCalled());
  expect(hasSession()).toBe(true);
});

test("a rejected login shows an error and stores no session", async () => {
  stubLogin(401, { detail: "invalid email or password" });
  render(<LoginScreen onLoggedIn={vi.fn()} />);
  await fillAndSubmit();
  await waitFor(() =>
    expect(screen.getByRole("alert")).toHaveTextContent(/invalid tenant, email, or password/i),
  );
  expect(hasSession()).toBe(false);
});

test("a throttled login shows the rate-limit message", async () => {
  stubLogin(429, { detail: "too many login attempts" });
  render(<LoginScreen onLoggedIn={vi.fn()} />);
  await fillAndSubmit();
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/too many login attempts/i));
});


const OK_USER = {
  access_token: "jwt-xyz",
  token_type: "bearer",
  expires_in: 3600,
  user: { id: "u1", tenant_id: "prod-t", email: "user@example.com", display_name: "", role: "admin" },
};

test("remembers tenant and email on successful login, prefills next mount and focuses password", async () => {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
    async () => new Response(JSON.stringify(OK_USER), { status: 200 }),
  );
  vi.stubGlobal("fetch", fetchMock);

  const onFirst = vi.fn();
  const first = render(<LoginScreen onLoggedIn={onFirst} />);
  await userEvent.type(screen.getByLabelText("Tenant"), "prod-t");
  await userEvent.type(screen.getByLabelText("Email"), "user@example.com");
  await userEvent.type(screen.getByLabelText("Password"), "first-secret-pw");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(onFirst).toHaveBeenCalled());
  await waitFor(() => expect(localStorage.getItem("doktok.login.lastTenant")).toBe("prod-t"));
  expect(localStorage.getItem("doktok.login.lastEmail")).toBe("user@example.com");

  // Password never stored in localStorage or sessionStorage.
  for (let i = 0; i < localStorage.length; i++) {
    const k = localStorage.key(i)!;
    expect(localStorage.getItem(k)).not.toContain("first-secret-pw");
  }
  for (let i = 0; i < sessionStorage.length; i++) {
    const k = sessionStorage.key(i)!;
    expect(sessionStorage.getItem(k)).not.toContain("first-secret-pw");
  }
  first.unmount();

  render(<LoginScreen onLoggedIn={vi.fn()} />);
  expect(screen.getByLabelText("Tenant")).toHaveValue("prod-t");
  expect(screen.getByLabelText("Email")).toHaveValue("user@example.com");
  const pw = screen.getByLabelText("Password");
  expect(pw).toHaveValue("");
  expect(document.activeElement).toBe(pw);

  // User only types password and submits -> request carries remembered identifiers + new password.
  await userEvent.type(pw, "second-secret-pw");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  const body = JSON.parse(String(fetchMock.mock.calls[1][1]?.body));
  expect(body).toEqual({ tenant_id: "prod-t", email: "user@example.com", password: "second-secret-pw" });
});


test("rejected login keeps last remembered tenant/email and never stores password", async () => {
  localStorage.setItem("doktok.login.lastTenant", "good-tenant");
  localStorage.setItem("doktok.login.lastEmail", "good@example.com");
  stubLogin(401, { detail: "invalid email or password" });

  render(<LoginScreen onLoggedIn={vi.fn()} />);
  expect(screen.getByLabelText("Tenant")).toHaveValue("good-tenant");
  expect(screen.getByLabelText("Email")).toHaveValue("good@example.com");

  await userEvent.clear(screen.getByLabelText("Tenant"));
  await userEvent.type(screen.getByLabelText("Tenant"), "bad-tenant");
  await userEvent.clear(screen.getByLabelText("Email"));
  await userEvent.type(screen.getByLabelText("Email"), "bad@example.com");
  await userEvent.type(screen.getByLabelText("Password"), "wrong-password-xyz");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

  await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
  expect(localStorage.getItem("doktok.login.lastTenant")).toBe("good-tenant");
  expect(localStorage.getItem("doktok.login.lastEmail")).toBe("good@example.com");
  for (let i = 0; i < localStorage.length; i++) {
    expect(localStorage.getItem(localStorage.key(i)!)).not.toContain("wrong-password-xyz");
  }
});

test("ignores oversized or non-string stored values safely", () => {
  localStorage.setItem("doktok.login.lastTenant", "x".repeat(500));
  localStorage.setItem("doktok.login.lastEmail", "y".repeat(250));
  render(<LoginScreen onLoggedIn={vi.fn()} />);
  expect(screen.getByLabelText("Tenant")).toHaveValue("");
  expect(screen.getByLabelText("Email")).toHaveValue("");
});
