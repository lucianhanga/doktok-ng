import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import App from "./App";
import { _resetBackLayersForTests } from "./backLayers";
import { _resetResolutionScheduleForTests } from "./resolutionSchedule";

function mockFetch() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/health")) {
        return new Response(
          JSON.stringify({ status: "ok", service: "doktok-ng-backend", version: "t", environment: "test" }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/me/history")) {
        return new Response(
          JSON.stringify({
            searches: [
              {
                id: "hs-1",
                query: "palette recent query",
                filters: { category: "invoice" },
                result_count: 2,
                created_at: new Date().toISOString(),
              },
            ],
            recent_documents: [],
            recent_threads: [
              {
                id: "th-w2",
                title: "Wave2 thread",
                updated_at: new Date().toISOString(),
                message_count: 3,
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/documents")) {
        return new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), { status: 200 });
      }
      if (url.includes("/resolution/status")) {
        return new Response(JSON.stringify({ running: false }), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );
}

function press(target: EventTarget, init: KeyboardEventInit): boolean {
  const event = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
  act(() => {
    target.dispatchEvent(event);
  });
  return event.defaultPrevented;
}

beforeEach(() => {
  _resetBackLayersForTests();
  window.history.replaceState(null, "", "#/overview");
});

afterEach(() => {
  cleanup();
  _resetBackLayersForTests();
  _resetResolutionScheduleForTests();
  sessionStorage.clear();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "#/overview");
});

test("App cold-start maps #/history?tab=chats to History Chats and #/search to Search", async () => {
  mockFetch();
  window.history.replaceState(null, "", "#/history?tab=chats");
  render(<App />);
  expect(await screen.findByRole("heading", { name: "History" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Chats" })).toHaveAttribute("aria-selected", "true");
  expect(await screen.findByText("Wave2 thread")).toBeInTheDocument();

  cleanup();
  window.history.replaceState(null, "", "#/search");
  render(<App />);
  expect(await screen.findByRole("heading", { name: "Search" })).toBeInTheDocument();
});

test("⌘K and Ctrl+K open and toggle closed palette with preventDefault, adding no chrome buttons", async () => {
  mockFetch();
  render(<App />);
  await screen.findByRole("heading", { name: "Overview" });
  const headerButtonsBefore = document.querySelectorAll(".app-header button").length;
  expect(document.querySelector(".app-shell")).toHaveAttribute("data-mode", "simple");
  expect(screen.queryByRole("dialog", { name: "Quick search" })).toBeNull();

  expect(press(document.body, { key: "k", metaKey: true })).toBe(true);
  await screen.findByRole("dialog", { name: "Quick search" });
  expect(press(document.activeElement ?? document.body, { key: "K", metaKey: true })).toBe(true);
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Quick search" })).toBeNull());

  expect(press(document.body, { key: "k", ctrlKey: true })).toBe(true);
  await screen.findByRole("dialog", { name: "Quick search" });
  expect(press(document.body, { key: "k", ctrlKey: true })).toBe(true);
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Quick search" })).toBeNull());

  expect(document.querySelectorAll(".app-header button")).toHaveLength(headerButtonsBefore);
});

test("/ opens from body, types normally inside palette input, and ignores inputs/textarea/contentEditable", async () => {
  mockFetch();
  render(<App />);
  await screen.findByRole("heading", { name: "Overview" });

  for (const el of [
    document.createElement("input"),
    document.createElement("textarea"),
    (() => {
      const d = document.createElement("div");
      d.contentEditable = "true";
      d.setAttribute("contenteditable", "true");
      return d;
    })(),
    document.createElement("select"),
  ]) {
    document.body.appendChild(el);
    expect(press(el, { key: "/" })).toBe(false);
    expect(screen.queryByRole("dialog", { name: "Quick search" })).toBeNull();
    el.remove();
  }

  expect(press(document.body, { key: "/" })).toBe(true);
  const input = await screen.findByRole("combobox");
  expect(press(input, { key: "/" })).toBe(false);
  expect(screen.getByRole("dialog", { name: "Quick search" })).toBeInTheDocument();

  fireEvent.keyDown(input, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

test("hardware Back closes palette instead of changing hash", async () => {
  mockFetch();
  render(<App />);
  await screen.findByRole("heading", { name: "Overview" });
  press(document.body, { key: "/" });
  await screen.findByRole("dialog", { name: "Quick search" });
  expect(window.location.hash).toBe("#/overview");

  act(() => {
    window.history.back();
  });
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Quick search" })).toBeNull());
  expect(window.location.hash).toBe("#/overview");
});

test("palette recent search reuses App rerun handler and closes palette", async () => {
  mockFetch();
  render(<App />);
  await screen.findByRole("heading", { name: "Overview" });

  press(document.body, { key: "k", metaKey: true });
  await screen.findByText("palette recent query");
  await userEvent.click(screen.getByRole("option", { name: /palette recent query/ }));

  await waitFor(() => expect(window.location.hash).toContain("#/documents?"));
  expect(new URLSearchParams(window.location.hash.split("?")[1]).get("q")).toBe(
    "palette recent query",
  );
  expect(new URLSearchParams(window.location.hash.split("?")[1]).get("category")).toBe("invoice");
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Quick search" })).toBeNull());
});
