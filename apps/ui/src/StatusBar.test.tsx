import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { StatusBar } from "./StatusBar";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function stubHealth(noEgress: boolean, healthy = true) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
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
      return new Response(JSON.stringify({ no_egress: noEgress }), { status: 200 });
    }),
  );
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
