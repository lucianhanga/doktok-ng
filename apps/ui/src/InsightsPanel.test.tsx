// Canvas/WebGL libraries that do not work in jsdom must be stubbed before any imports.
vi.mock("regl-scatterplot", () => ({
  default: () => ({
    set: vi.fn(),
    subscribe: vi.fn(),
    draw: vi.fn(() => Promise.resolve()),
    destroy: vi.fn(),
  }),
}));
vi.mock("@deck.gl/react", () => ({
  DeckGL: () => <div data-testid="deckgl" />,
}));
vi.mock("@deck.gl/core", () => ({
  OrbitView: class {},
  COORDINATE_SYSTEM: { CARTESIAN: 1 },
}));
vi.mock("@deck.gl/layers", () => ({
  PointCloudLayer: class {},
}));
vi.mock("@visx/wordcloud", () => ({
  Wordcloud: () => null,
}));
vi.mock("TagCloud", () => ({ default: vi.fn(() => ({ destroy: vi.fn() })) }));

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { InsightsPanel } from "./InsightsPanel";
import type { CategorySummary } from "./api";

const CATS: CategorySummary[] = [
  { name: "invoice", document_count: 40 },
  { name: "report", document_count: 25 },
];

function mockFetch(categories: CategorySummary[] = CATS) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/categories"))
        return new Response(JSON.stringify(categories), { status: 200 });
      if (url.includes("/api/v1/visualizations/embeddings/status"))
        return new Response(JSON.stringify({ recompute_pending: false, dims: [] }), { status: 200 });
      if (url.includes("/api/v1/visualizations/embeddings"))
        return new Response(
          JSON.stringify({ dim: 2, computed: false, recompute_pending: false, points: [], legend: [], meta: null }),
          { status: 200 },
        );
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.location.hash = "";
  localStorage.clear();
});

test("Insights no longer contains Knowledge Graph or Memory; defaults to Embedding Map (#1054)", async () => {
  mockFetch();
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  const tablist = screen.getByRole("tablist", { name: "Insights sections" });
  expect(tablist.tagName.toLowerCase()).toBe("nav");
  const tabs = within(tablist).getAllByRole("tab");
  expect(tabs.map((t) => t.textContent)).toEqual([
    "Embedding Map",
    "Word Cloud",
    "Categories",
  ]);
  expect(screen.queryByRole("tab", { name: "Knowledge Graph" })).not.toBeInTheDocument();
  expect(screen.queryByRole("tab", { name: "Memory" })).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Embedding Map" })).toHaveAttribute("aria-selected", "true");
  expect(document.querySelector(".settings-submenu")).toBeNull();
  await waitFor(() => expect(screen.getByText("Loading…")).toBeInTheDocument());
});

test("topInner tabs switch views, persist choice, and update hash", async () => {
  mockFetch();
  const user = userEvent.setup();
  const { unmount } = render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  await user.click(screen.getByRole("tab", { name: "Categories" }));
  expect(screen.getByRole("tab", { name: "Categories" })).toHaveAttribute("aria-selected", "true");
  expect(window.location.hash).toBe("#/insights/categories");
  await waitFor(() => expect(screen.getByText("invoice")).toBeInTheDocument());
  expect(screen.getByText("report")).toBeInTheDocument();
  expect(screen.getByText("40")).toBeInTheDocument();

  unmount();
  window.location.hash = "";
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);
  expect(screen.getByRole("tab", { name: "Categories" })).toHaveAttribute("aria-selected", "true");
});

test("legacy stored insights-sub 'graph' or 'memory' falls back to default Embedding Map", () => {
  mockFetch();
  localStorage.setItem("insights-sub", JSON.stringify("memory"));
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);
  expect(screen.getByRole("tab", { name: "Embedding Map" })).toHaveAttribute("aria-selected", "true");
});

test("#/insights/map deep link selects sub-tab; removed tags segment falls back to default", () => {
  mockFetch();
  window.location.hash = "#/insights/tags";
  const { unmount } = render(<InsightsPanel onFilterByCategory={vi.fn()} />);
  expect(screen.queryByRole("tab", { name: "Tags" })).toBeNull();
  expect(screen.getByRole("tab", { name: "Embedding Map" })).toHaveAttribute("aria-selected", "true");
  unmount();
  window.location.hash = "#/insights/map";
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);
  expect(screen.getByRole("tab", { name: "Embedding Map" })).toBeTruthy();
});
test("hashchange to #/insights/categories switches sub-tab and category click fires onFilterByCategory", async () => {
  mockFetch();
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);
  window.location.hash = "#/insights/categories";
  window.dispatchEvent(new HashChangeEvent("hashchange"));

  await waitFor(() => expect(screen.getByRole("tab", { name: "Categories" })).toHaveAttribute("aria-selected", "true"));
  const btn = await screen.findByRole("button", { name: /Show documents in invoice/ });
  fireEvent.click(btn);
  expect(screen.getByText("invoice")).toBeInTheDocument();
});

test("onFilterByCategory fires with category name when clicked", async () => {
  mockFetch();
  const onFilter = vi.fn();
  render(<InsightsPanel onFilterByCategory={onFilter} />);
  fireEvent.click(screen.getByRole("tab", { name: "Categories" }));

  const btn = await screen.findByRole("button", { name: /Show documents in invoice/ });
  await userEvent.click(btn);
  expect(onFilter).toHaveBeenCalledOnce();
  expect(onFilter).toHaveBeenCalledWith("invoice");
});
