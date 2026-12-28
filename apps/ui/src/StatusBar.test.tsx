import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { StatusBar } from "./StatusBar";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function stubHealth(noEgress: boolean, healthy = true) {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push(url);
      if (url.includes("/health")) {
        if (!healthy) throw new Error("network down");
        return new Response(
          JSON.stringify({
            status: "ok",
            service: "doktok-ng-backend",
            version: "0.3.0",
            environment: "production",
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/caller/info")) {
        return new Response(
          JSON.stringify({
            user_id: null,
            actor_id: "tenant-a",
            role: "viewer",
            no_egress: noEgress,
          }),
          { status: 200 },
        );
      }
      // The admin-only settings endpoint rejects non-admin callers with 403.
      if (url.includes("/settings/ai")) {
        return new Response(JSON.stringify({ detail: "admin required" }), { status: 403 });
      }
      return new Response("{}", { status: 200 });
    }),
  );
  return calls;
}

test("compact StatusBar shows Connected and compact egress alert with full label", async () => {
  stubHealth(false, true);
  const { container } = render(<StatusBar compact />);
  expect(await screen.findByText("Connected")).toBeInTheDocument();
  expect(screen.queryByText(/doktok-ng-backend/)).not.toBeInTheDocument();
  expect(container.querySelector("footer.app-statusbar-compact")).not.toBeNull();

  const alert = await screen.findByRole("alert", {
    name: "No-egress is off — document data may be sent to external services",
  });
  expect(alert).toHaveTextContent("Egress off");
  expect(container.querySelector("footer.app-statusbar-compact")).toHaveAttribute(
    "aria-label",
    "Backend status",
  );
});

test("default non-compact StatusBar unchanged with full health string", async () => {
  stubHealth(true, true);
  const { container } = render(<StatusBar />);
  await screen.findByText(/doktok-ng-backend/);
  expect(container.querySelector("footer.app-statusbar-compact")).toBeNull();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("compact StatusBar keeps connection error and egress alerts without clipping role uniqueness", async () => {
  stubHealth(false, false);
  const { container } = render(<StatusBar compact />);
  const footer = container.querySelector("footer") as HTMLElement;
  expect(container.querySelector("footer.app-statusbar-compact")).not.toBeNull();
  const alerts = await within(footer).findAllByRole("alert");
  const texts = alerts.map((el) => el.getAttribute("aria-label") ?? el.textContent ?? "");
  expect(texts.some((t) => t.startsWith("Backend unreachable"))).toBe(true);
  expect(
    texts.some((t) =>
      t.includes("No-egress is off — document data may be sent to external services"),
    ),
  ).toBe(true);
});

test("no-egress warning comes from caller/info (works for viewer/non-admin roles) and never settings/ai", async () => {
  const calls = stubHealth(false, true);
  render(<StatusBar />);
  expect(await screen.findByText(/No-egress is off — document data may be sent to external services/)).toBeInTheDocument();
  expect(calls.some((u) => u.includes("/api/v1/caller/info"))).toBe(true);
  expect(calls.some((u) => u.includes("/settings/ai"))).toBe(false);
});

test("no-egress warning hidden when caller/info reports no_egress true", async () => {
  stubHealth(true, true);
  render(<StatusBar />);
  await screen.findByText(/doktok-ng-backend/);
  expect(screen.queryByText(/No-egress is off/)).not.toBeInTheDocument();
});
