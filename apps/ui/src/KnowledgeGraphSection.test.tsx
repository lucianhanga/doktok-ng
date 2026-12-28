vi.mock("react-force-graph-2d", () => ({
  default: () => <div data-testid="force-graph" />,
}));

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { KnowledgeGraphSection } from "./KnowledgeGraphSection";
import type { KgEntity } from "./api";

const P1: KgEntity = { id: "p1", tenant_id: "t1", entity_type: "PERSON", normalized_value: "daniel hanga", display_name: "Daniel Hanga", metadata: {} };
const P2: KgEntity = { id: "p2", tenant_id: "t1", entity_type: "PERSON", normalized_value: "lucian hanga", display_name: "Lucian Hanga", metadata: {} };

const HANGA_GROUP = { family_name: "Hanga", members: [P1, P2], hidden_pairs: [] };

function mockSectionFetch() {
  const calls: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    const json = (v: unknown) => new Response(JSON.stringify(v), { status: 200, headers: { "content-type": "application/json" } });
    if (url.includes("/entities/stats")) return json({ entity_count: 2, edge_count: 1, by_type: [] });
    if (url.includes("/entities/resolution/preview")) return json({ clusters: [], review: [], person_node_count: 2 });
    if (url.includes("/family-suggestions/confirm")) {
      return json({ id: "f1", tenant_id: "t1", src_entity_id: "p1", predicate: "RELATED_TO", dst_entity_id: "p2", evidence_count: 1, metadata: {} });
    }
    if (url.includes("/family-suggestions")) return json([HANGA_GROUP]);
    if (/\/entities\/[^/?]+\/neighborhood/.test(url)) {
      const id = url.split("/entities/")[1].split("/")[0];
      const focus = id === "p1" ? P1 : P2;
      return json({ focus, nodes: [focus], edges: [] });
    }
    if (/\/entities\/[^/]+\/documents/.test(url)) return json({ items: [], total: 0 });
    if (url.includes("/entities/nodes")) return json([P1, P2]);
    return json([]);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

beforeEach(() => {
  localStorage.clear();
  window.location.hash = "";
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("KnowledgeGraphSection — Option E main-menu container (#1054)", () => {
  it("laptop shows single-row Option E header with inline underline tabs and switches inner views", async () => {
    mockSectionFetch();
    render(<KnowledgeGraphSection mode="advanced" />);

    const section = screen.getByRole("region", { name: "Knowledge Graph" });
    const heading = screen.getByRole("heading", { name: "Knowledge Graph", level: 2 });
    expect(section.querySelector(".kg-e-header")?.contains(heading)).toBe(true);

    const tablist = screen.getByRole("tablist", { name: "Knowledge graph sections" });
    expect(screen.getByRole("tab", { name: "Graph view" })).toHaveAttribute("aria-selected", "true");
    expect(tablist.querySelectorAll(".kg-e-tab")).toHaveLength(3);

    fireEvent.click(screen.getByRole("tab", { name: "Duplicates inbox" }));
    expect(window.location.hash).toBe("#/graph/duplicates");
    expect(await screen.findByRole("region", { name: "Duplicate entities and merging" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Family hints" }));
    expect(window.location.hash).toBe("#/graph/family");
    expect(await screen.findByRole("region", { name: "Possible family, shared surname" })).toBeInTheDocument();

    // Confirm a family pair then click View in graph -> switches back to Graph view and loads seed p1
    fireEvent.click(await screen.findByRole("button", { name: /Confirm .* are family/i }));
    fireEvent.click(await screen.findByRole("button", { name: /View in graph/i }));
    expect(window.location.hash).toBe("#/graph");
    expect(screen.getByRole("tab", { name: "Graph view" })).toHaveAttribute("aria-selected", "true");
    await waitFor(() => {
      const urls = (globalThis.fetch as ReturnType<typeof vi.fn>).mock.calls.map((c) => String(c[0]));
      expect(urls.some((u) => u.includes("/entities/p1/neighborhood"))).toBe(true);
    });
  });

  it("deep links #/graph/duplicates and #/graph/family open directly on those inner tabs", async () => {
    mockSectionFetch();
    window.location.hash = "#/graph/family";
    render(<KnowledgeGraphSection mode="advanced" />);
    expect(screen.getByRole("tab", { name: "Family hints" })).toHaveAttribute("aria-selected", "true");
    await screen.findByRole("region", { name: "Possible family, shared surname" });
  });

  it("forwards Simple vs Advanced mode to KnowledgeGraphPanel", async () => {
    mockSectionFetch();
    const { unmount } = render(<KnowledgeGraphSection mode="simple" />);
    await waitFor(() => expect(document.querySelector(".kg-panel")).not.toBeNull());
    expect(screen.queryByRole("button", { name: "Flow view" })).not.toBeInTheDocument();
    unmount();

    render(<KnowledgeGraphSection mode="advanced" />);
    expect(await screen.findByRole("button", { name: "Flow view" })).toBeInTheDocument();
  });

  it("phone hides the top inner tab strip (contextual bottom bar lives in App shell)", async () => {
    const origMm = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      matches: query === "(max-width: 640px)",
      media: query,
      onchange: null,
      addEventListener: () => {}, removeEventListener: () => {},
      addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
    })) as typeof window.matchMedia;
    try {
      mockSectionFetch();
      render(<KnowledgeGraphSection mode="simple" />);
      await waitFor(() => expect(document.querySelector(".kg-panel")).not.toBeNull());
      expect(screen.queryByRole("tablist", { name: "Knowledge graph sections" })).toBeNull();
      expect(document.querySelector(".kg-e-header")).toBeNull();
      expect(document.querySelector(".kg-phone-bar")).not.toBeNull();
    } finally {
      window.matchMedia = origMm;
    }
  });
it("Simple mode renders statistics-only panels for Family hints with switch callback (#1057)", async () => {
    mockSectionFetch();
    const onSwitch = vi.fn();
    window.location.hash = "#/graph/family";
    render(<KnowledgeGraphSection mode="simple" onSwitchToAdvanced={onSwitch} />);
    const reg = await screen.findByRole("region", { name: "Family hint statistics" });
    expect(reg.textContent).toContain("Undecided pairs");
    expect(screen.queryByRole("button", { name: /Confirm .* are family/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Switch to Advanced mode" }));
    expect(onSwitch).toHaveBeenCalledTimes(1);
  });
});
