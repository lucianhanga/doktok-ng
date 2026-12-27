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
vi.mock("react-force-graph-2d", () => ({
  default: () => <div data-testid="force-graph" />,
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

/** A permissive fetch stub that satisfies every panel that might mount. */
function mockFetch(categories: CategorySummary[] = CATS) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/categories"))
        return new Response(JSON.stringify(categories), { status: 200 });
      if (url.includes("/api/v1/chat/memories"))
        return new Response(JSON.stringify([]), { status: 200 });
      if (url.includes("/api/v1/visualizations/embeddings/status"))
        return new Response(
          JSON.stringify({ recompute_pending: false, dims: [] }),
          { status: 200 },
        );
      if (url.includes("/api/v1/visualizations/embeddings"))
        return new Response(
          JSON.stringify({
            dim: 2,
            computed: false,
            recompute_pending: false,
            points: [],
            legend: [],
            meta: null,
          }),
          { status: 200 },
        );
      if (url.includes("/api/v1/entities/stats"))
        return new Response(
          JSON.stringify({ entity_count: 0, edge_count: 0, by_type: [] }),
          { status: 200 },
        );
      if (url.includes("/api/v1/entities"))
        return new Response(JSON.stringify([]), { status: 200 });
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
}

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
  localStorage.clear();
});

test("renders the Knowledge Graph sub-tab by default (#998)", async () => {
  mockFetch();
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  const kgBtn = screen.getByRole("tab", { name: "Knowledge Graph" });
  expect(kgBtn).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tab", { name: "Memory" })).toHaveAttribute("aria-selected", "false");
  expect(screen.getByLabelText("Search entities by name")).toBeInTheDocument();
});

test("the sub-menu switches views: clicking Categories shows the categories bar chart", async () => {
  mockFetch();
  const user = userEvent.setup();
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  // Navigate to the Categories sub-tab.
  await user.click(screen.getByRole("tab", { name: "Categories" }));

  expect(screen.getByRole("tab", { name: "Categories" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  expect(screen.getByRole("tab", { name: "Memory" })).toHaveAttribute(
    "aria-selected",
    "false",
  );

  // The CategoriesPanel renders the bar chart rows.
  await waitFor(() => expect(screen.getByText("invoice")).toBeInTheDocument());
  expect(screen.getByText("report")).toBeInTheDocument();
  expect(screen.getByText("40")).toBeInTheDocument();
});

test("the Categories sub-tab renders the bar chart with all category rows", async () => {
  mockFetch();
  const user = userEvent.setup();
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  await user.click(screen.getByRole("tab", { name: "Categories" }));

  await waitFor(() => expect(screen.getByText("invoice")).toBeInTheDocument());

  // Both category bars appear with their counts.
  const rows = screen.getAllByRole("listitem");
  expect(rows[0]).toHaveTextContent("invoice");
  expect(rows[1]).toHaveTextContent("report");
  expect(screen.getByText("40")).toBeInTheDocument();
  expect(screen.getByText("25")).toBeInTheDocument();
});

test("onFilterByCategory fires with the category name when a bar is clicked", async () => {
  mockFetch();
  const onFilter = vi.fn();
  const user = userEvent.setup();
  render(<InsightsPanel onFilterByCategory={onFilter} />);

  // Navigate to Categories sub-tab.
  await user.click(screen.getByRole("tab", { name: "Categories" }));

  const btn = await screen.findByRole("button", {
    name: /Show documents in invoice/,
  });
  await user.click(btn);

  expect(onFilter).toHaveBeenCalledOnce();
  expect(onFilter).toHaveBeenCalledWith("invoice");
});

test("#/insights/map opens the Embedding Map sub-tab on mount", async () => {
  mockFetch();
  window.location.hash = "#/insights/map";
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  // The Embedding Map tab should be selected immediately (from hash, before any fetch resolves).
  expect(screen.getByRole("tab", { name: "Embedding Map" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  expect(screen.getByRole("tab", { name: "Memory" })).toHaveAttribute(
    "aria-selected",
    "false",
  );

  // The EmbeddingMapPanel starts loading.
  await waitFor(() => expect(screen.getByText("Loading…")).toBeInTheDocument());
});

test("an unknown sub in the hash falls back to Knowledge Graph", async () => {
  mockFetch();
  window.location.hash = "#/insights/unknown-sub";
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  expect(screen.getByRole("tab", { name: "Knowledge Graph" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

test("topInner navigation renders a single horizontal tablist without left collapse rail (#1036)", async () => {
  mockFetch();
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  const tablist = screen.getByRole("tablist", { name: "Insights sections" });
  expect(tablist.tagName.toLowerCase()).toBe("nav");
  expect(tablist.classList.contains("insights-top-nav")).toBe(true);
  const tabs = within(tablist).getAllByRole("tab");
  expect(tabs.map((t) => t.textContent)).toEqual([
    "Memory",
    "Knowledge Graph",
    "Embedding Map",
    "Word Cloud",
    "Categories",
    "Tags",
  ]);
  expect(
    screen.queryByRole("button", { name: /Collapse Insights sections|Expand Insights sections/ }),
  ).not.toBeInTheDocument();
  expect(document.querySelector(".settings-submenu")).toBeNull();
});

test("InsightsPanel forwards Simple vs Advanced mode to Knowledge Graph and Memory (#1036)", async () => {
  mockFetch();
  const { unmount } = render(<InsightsPanel onFilterByCategory={vi.fn()} mode="simple" />);
  // Simple KG hides Spread slider and Flow mode toggle, keeps Reset graph.
  await waitFor(() => expect(document.querySelector(".kg-panel")).not.toBeNull());
  expect(screen.queryByRole("slider")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Flow view" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Full screen" })).toBeInTheDocument();

  // Switch to Memory in Simple mode: no confidence chip, no History button, Forget present.
  fireEvent.click(screen.getByRole("tab", { name: "Memory" }));
  await screen.findByLabelText("Reference saved memories");
  expect(screen.queryByRole("button", { name: /History for memory:/ })).not.toBeInTheDocument();
  unmount();

  window.location.hash = "#/insights/graph";
  render(<InsightsPanel onFilterByCategory={vi.fn()} mode="advanced" />);
  await screen.findByRole("button", { name: "Flow view" });
});


test("sub-tab choice is persisted to localStorage and restored on next render", async () => {
  mockFetch();
  const user = userEvent.setup();
  const { unmount } = render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  // Switch to Knowledge Graph.
  await user.click(screen.getByRole("tab", { name: "Knowledge Graph" }));
  expect(screen.getByRole("tab", { name: "Knowledge Graph" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  unmount();

  // Re-render: should restore the persisted tab (no hash).
  window.location.hash = "";
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);
  expect(screen.getByRole("tab", { name: "Knowledge Graph" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

test("there is one merge home: no separate sidebar Duplicates tab, but #/insights/duplicates deep-links inside KG", async () => {
  mockFetch();
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  // Left sub-menu does NOT contain a separate Duplicates tab.
  expect(screen.queryByRole("tab", { name: "Duplicates" })).not.toBeInTheDocument();

  // Direct legacy link opens Duplicates inbox inside Knowledge Graph.
  window.location.hash = "#/insights/duplicates";
  window.dispatchEvent(new HashChangeEvent("hashchange"));

  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "Duplicates inbox" })).toHaveAttribute(
      "aria-selected",
      "true",
    ),
  );
  expect(
    await screen.findByRole("region", { name: "Duplicate entities and merging" }),
  ).toBeInTheDocument();
});

test("Knowledge Graph tab contains inner tabs to open Duplicates inbox where users look for it", async () => {
  mockFetch();
  const user = userEvent.setup();
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  await user.click(screen.getByRole("tab", { name: "Knowledge Graph" }));
  const inner = screen.getByRole("tab", { name: "Duplicates inbox" });
  expect(inner).toBeInTheDocument();
  await user.click(inner);
  expect(inner).toHaveAttribute("aria-selected", "true");
  expect(
    await screen.findByRole("region", { name: "Duplicate entities and merging" }),
  ).toBeInTheDocument();

  // Switch back to Graph view -> KnowledgeGraphPanel mounts again, without legacy join UI.
  await user.click(screen.getByRole("tab", { name: "Graph view" }));
  expect(screen.getByRole("tab", { name: "Graph view" })).toHaveAttribute("aria-selected", "true");
  await waitFor(() => expect(document.querySelector(".kg-panel")).not.toBeNull());
  expect(screen.queryByRole("button", { name: "Merge into..." })).toBeNull();
  expect(document.querySelector('[aria-label="Suggested entity merges"]')).toBeNull();
});

test("Knowledge Graph inner tabs include Family hints alongside Graph view and Duplicates inbox (#1036)", async () => {
  mockFetch();
  window.location.hash = "#/insights/family";
  render(<InsightsPanel onFilterByCategory={vi.fn()} />);

  expect(screen.getByRole("tab", { name: "Family hints" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("region", { name: "Possible family, shared surname" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Knowledge Graph" })).toHaveAttribute("aria-selected", "true");

  fireEvent.click(screen.getByRole("tab", { name: "Graph view" }));
  expect(screen.getByRole("tab", { name: "Graph view" })).toHaveAttribute("aria-selected", "true");
  await waitFor(() => expect(document.querySelector(".kg-panel")).not.toBeNull());
});
