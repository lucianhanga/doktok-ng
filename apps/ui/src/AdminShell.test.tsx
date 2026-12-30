import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { AdminShell } from "./AdminShell";
import { _resetBackLayersForTests } from "./backLayers";

const drpSpy = vi.hoisted(() => vi.fn());
const msSpy = vi.hoisted(() => vi.fn());

vi.mock("./AdminUsersPanel", () => ({
  AdminUsersPanel: () => <div data-testid="admin-users-panel">Users panel</div>,
}));
vi.mock("./DrpPanel", () => ({
  DrpPanel: (props: unknown) => {
    drpSpy(props);
    return <div data-testid="drp-child">DRP child</div>;
  },
}));
vi.mock("./ModelStackPanel", () => ({
  ModelStackPanel: (props: unknown) => {
    msSpy(props);
    return <div data-testid="model-stack-child">Model Stack child</div>;
  },
}));

beforeEach(() => {
  _resetBackLayersForTests();
  drpSpy.mockClear();
  msSpy.mockClear();
  window.history.replaceState(null, "", "#/admin/users");
});

afterEach(() => {
  cleanup();
  _resetBackLayersForTests();
  vi.restoreAllMocks();
});

test("renders three real pill links with icons and aria-current on the active section", () => {
  window.history.replaceState(null, "", "#/admin/model-stack");
  render(<AdminShell />);

  const nav = screen.getByRole("navigation", { name: "Admin sections" });
  const links = within(nav).getAllByRole("link");
  expect(links).toHaveLength(3);
  for (const [name, href] of [
    ["Users", "#/admin/users"],
    ["DRP", "#/admin/drp"],
    ["Model Stack", "#/admin/model-stack"],
  ] as const) {
    const link = within(nav).getByRole("link", { name });
    expect(link).toHaveAttribute("href", href);
    expect(link.querySelector("svg")).not.toBeNull();
  }
  expect(within(nav).getByRole("link", { name: "Model Stack" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(within(nav).getByRole("link", { name: "Users" })).not.toHaveAttribute("aria-current");
  expect(within(nav).queryByRole("link", { name: /token/i })).toBeNull();
  expect(screen.getByTestId("model-stack-child")).toBeInTheDocument();
});

test("#/admin normalizes to #/admin/users via replaceState and renders Users", () => {
  window.history.replaceState(null, "", "#/admin");
  const replaceSpy = vi.spyOn(window.history, "replaceState");
  render(<AdminShell />);

  expect(window.location.hash).toBe("#/admin/users");
  expect(replaceSpy).toHaveBeenCalledWith(
    null,
    "",
    expect.stringContaining("#/admin/users"),
  );
  expect(screen.getByRole("link", { name: "Users" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByTestId("admin-users-panel")).toBeInTheDocument();
});

test("unknown #/admin sub-section falls back to Users and normalizes", () => {
  window.history.replaceState(null, "", "#/admin/not-a-section");
  render(<AdminShell />);

  expect(window.location.hash).toBe("#/admin/users");
  expect(screen.getByTestId("admin-users-panel")).toBeInTheDocument();
});

test("deep links render DRP fixed to advanced without mode callback and Model Stack without props", () => {
  window.history.replaceState(null, "", "#/admin/drp");
  const { unmount } = render(<AdminShell />);

  expect(screen.getByTestId("drp-child")).toBeInTheDocument();
  expect(drpSpy).toHaveBeenLastCalledWith({ mode: "advanced" });
  const drpProps = drpSpy.mock.calls.at(-1)?.[0] as Record<string, unknown>;
  expect("onChangeUiMode" in drpProps).toBe(false);
  expect(document.querySelector(".adm-drp-host")).not.toBeNull();

  unmount();
  window.history.replaceState(null, "", "#/admin/model-stack");
  render(<AdminShell />);
  expect(screen.getByTestId("model-stack-child")).toBeInTheDocument();
  expect(msSpy).toHaveBeenLastCalledWith({});
});

test("non-admin hash changes are never rewritten by AdminShell before App routing handles them", () => {
  render(<AdminShell />);
  act(() => {
    window.history.replaceState(null, "", "#/overview");
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  expect(window.location.hash).toBe("#/overview");

  act(() => {
    window.history.replaceState(null, "", "#/settings");
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  expect(window.location.hash).toBe("#/settings");
});

test("hashchange and link clicks switch active sub-section and update aria-current", async () => {
  render(<AdminShell />);
  expect(screen.getByTestId("admin-users-panel")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("link", { name: "DRP" }));
  await waitFor(() => expect(screen.getByTestId("drp-child")).toBeInTheDocument());
  expect(window.location.hash).toBe("#/admin/drp");
  expect(screen.getByRole("link", { name: "DRP" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("link", { name: "Users" })).not.toHaveAttribute("aria-current");

  act(() => {
    window.location.hash = "#/admin/model-stack";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  expect(screen.getByTestId("model-stack-child")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Model Stack" })).toHaveAttribute("aria-current", "page");

  act(() => {
    window.history.replaceState(null, "", "#/admin");
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  expect(window.location.hash).toBe("#/admin/users");
  expect(screen.getByTestId("admin-users-panel")).toBeInTheDocument();
});
