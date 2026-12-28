import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { KgFamilyHintsPanel } from "./KgFamilyHintsPanel";
import { KnowledgeGraphPanel, pickLabeledNodeIds, tierFor } from "./KnowledgeGraphPanel";
import type {
  FamilyFocusPerson,
  KgEdge,
  KgEntity,
  KgMergeSuggestion,
  KgNeighborhood,
  KgStats,
  KgSurnameGroup,
} from "./api";

// ---- Stub react-force-graph-2d (canvas/WebGL does not work in jsdom) ----

vi.mock("react-force-graph-2d", () => ({
  default: ({
    graphData,
    onNodeClick,
  }: {
    graphData: { nodes: Array<{ id: string; label: string }>; links: unknown[] };
    onNodeClick?: (node: { id: string }) => void;
  }) => (
    <div data-testid="force-graph">
      <span data-testid="node-count">{graphData.nodes.length}</span>
      {graphData.nodes.map(n => (
        <button
          key={n.id}
          data-testid="graph-node"
          data-id={n.id}
          onClick={() => onNodeClick?.({ id: n.id })}
        >
          {n.label}
        </button>
      ))}
    </div>
  ),
}));

// ---- Fixtures ----

const ALICE: KgEntity = {
  id: "e1",
  tenant_id: "t1",
  entity_type: "PERSON",
  normalized_value: "Alice",
  metadata: {},
};

const ACME: KgEntity = {
  id: "e2",
  tenant_id: "t1",
  entity_type: "ORG",
  normalized_value: "Acme Corp",
  metadata: {},
};

const DEFAULT_STATS: KgStats = {
  entity_count: 2,
  edge_count: 1,
  by_type: [
    { entity_type: "PERSON", count: 1 },
    { entity_type: "ORG", count: 1 },
  ],
};

const DEFAULT_NODES: KgEntity[] = [ALICE, ACME];

// Possible-family (shared-surname) fixtures (#532)
const HANGA_A: KgEntity = {
  id: "p1",
  tenant_id: "t1",
  entity_type: "PERSON",
  normalized_value: "Daniel Dennis Hanga",
  metadata: { family_name: "Hanga" },
};
const HANGA_B: KgEntity = {
  id: "p2",
  tenant_id: "t1",
  entity_type: "PERSON",
  normalized_value: "Lucian Cosmin Hanga",
  metadata: { family_name: "Hanga" },
};
const HANGA_GROUP: KgSurnameGroup = {
  family_name: "Hanga",
  members: [HANGA_A, HANGA_B],
  hidden_pairs: [],
};
const CONFIRM_EDGE: KgEdge = {
  id: "fam1",
  tenant_id: "t1",
  src_entity_id: "p1",
  predicate: "RELATED_TO",
  dst_entity_id: "p2",
  evidence_count: 1,
  metadata: { source: "manual_family" },
};

const DEFAULT_NEIGHBORHOOD: KgNeighborhood = {
  focus: ALICE,
  nodes: [ACME],
  edges: [
    {
      id: "ed1",
      tenant_id: "t1",
      src_entity_id: "e1",
      predicate: "works_for",
      dst_entity_id: "e2",
      evidence_count: 3,
      metadata: {},
    },
  ],
};

// ---- Fetch stub helper ----

type FetchMock = ReturnType<typeof vi.fn>;

function stubFetch(opts: {
  stats?: KgStats;
  nodes?: KgEntity[];
  neighborhood?: KgNeighborhood;
  suggestions?: KgMergeSuggestion[];
  mergeResult?: KgEntity;
  family?: KgSurnameGroup[];
  confirmResult?: KgEdge;
  statsErr?: boolean;
  nodesErr?: boolean;
  nbErr?: boolean;
  suggErr?: boolean;
  mergeErr?: boolean;
  splitErr?: boolean;
  familyErr?: boolean;
  confirmErr?: boolean;
  getFamily?: () => KgSurnameGroup[];
  focus?: FamilyFocusPerson[];
  onFetch?: (url: string) => void;
} = {}): FetchMock {
  const {
    stats = DEFAULT_STATS,
    nodes = DEFAULT_NODES,
    neighborhood = DEFAULT_NEIGHBORHOOD,
    suggestions = [],
    mergeResult = ALICE,
    family = [],
    confirmResult = CONFIRM_EDGE,
    statsErr = false,
    nodesErr = false,
    nbErr = false,
    suggErr = false,
    mergeErr = false,
    splitErr = false,
    familyErr = false,
    confirmErr = false,
    getFamily,
    focus = [],
    onFetch,
  } = opts;
  const focusRows: FamilyFocusPerson[] = focus.map(f => ({ ...f }));

  const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input.toString();
    onFetch?.(url);

    if (url.includes("/entities/stats")) {
      if (statsErr) return new Response(null, { status: 500 });
      return new Response(JSON.stringify(stats), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (url.includes("/neighborhood")) {
      if (nbErr) return new Response(null, { status: 500 });
      return new Response(JSON.stringify(neighborhood), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (url.includes("/merge-suggestions")) {
      if (suggErr) return new Response(null, { status: 500 });
      return new Response(JSON.stringify(suggestions), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (url.endsWith("/entities/unite")) {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        canonical_id: string;
        display_name?: string | null;
      };
      const canon = nodes.find(n => n.id === body.canonical_id) ?? ALICE;
      return new Response(
        JSON.stringify({
          canonical: { ...canon, display_name: body.display_name ?? canon.display_name },
          merged_count: 1,
          skipped: 0,
          warnings: [],
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }

    if (/\/entities\/[^/]+\/merge/.test(url)) {
      if (mergeErr) return new Response(null, { status: 500 });
      return new Response(JSON.stringify(mergeResult), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (/\/entities\/[^/]+\/split/.test(url)) {
      if (splitErr) return new Response(null, { status: 500 });
      return new Response(JSON.stringify({ status: "split" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (/\/entities\/[^/]+\/rename/.test(url)) {
      return new Response(JSON.stringify(HANGA_A), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (url.includes("/family-focus/") && init?.method === "DELETE") {
      const fid = decodeURIComponent(url.split("/family-focus/")[1]);
      const idx = focusRows.findIndex(f => f.id === fid);
      if (idx >= 0) focusRows.splice(idx, 1);
      return new Response(null, { status: 204 });
    }
    if (url.endsWith("/entities/family-focus")) {
      if (init?.method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { label: string; entity_id?: string | null };
        const found = focusRows.find(f => f.label.toLowerCase() === body.label.toLowerCase());
        if (found) {
          return new Response(JSON.stringify(found), { status: 201, headers: { "content-type": "application/json" } });
        }
        const created: FamilyFocusPerson = {
          id: `f-${focusRows.length + 1}`,
          label: body.label,
          entity_id: body.entity_id ?? null,
        };
        focusRows.push(created);
        return new Response(JSON.stringify(created), { status: 201, headers: { "content-type": "application/json" } });
      }
      return new Response(JSON.stringify(focusRows), { status: 200, headers: { "content-type": "application/json" } });
    }
    if (url.includes("/family-suggestions/confirm")) {
      if (confirmErr) return new Response(null, { status: 400 });
      return new Response(JSON.stringify(confirmResult), {
        status: 201,
        headers: { "content-type": "application/json" },
      });
    }
    if (url.includes("/family-suggestions/dismiss")) {
      return new Response(null, { status: 204 });
    }
    if (url.includes("/family-suggestions")) {
      if (familyErr) return new Response(null, { status: 500 });
      return new Response(JSON.stringify(getFamily ? getFamily() : family), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (url.includes("/entities/nodes")) {
      if (nodesErr) return new Response(null, { status: 500 });
      return new Response(JSON.stringify(nodes), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    return new Response(null, { status: 404 });
  });

  vi.stubGlobal("fetch", mockFetch);
  return mockFetch;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// ---- Unit tests: pickLabeledNodeIds ----

describe("pickLabeledNodeIds", () => {
  function makeNode(
    id: string,
    label: string,
    focus = false,
  ): { id: string; label: string; focus: boolean; val: number; color: string; entityType: string; addedAt: number } {
    return { id, label, focus, val: focus ? 8 : 5, color: "#000", entityType: "PERSON", addedAt: 0 };
  }

  it("always includes the focus node even when maxExtra=0", () => {
    const nodes = [makeNode("f", "Focus", true), makeNode("a", "Alpha")];
    const ids = pickLabeledNodeIds(nodes, [], 0);
    expect(ids.has("f")).toBe(true);
    expect(ids.has("a")).toBe(false);
  });

  it("returns empty set when no nodes provided", () => {
    expect(pickLabeledNodeIds([], [], 5).size).toBe(0);
  });

  it("fills up to maxExtra by degree (highest first)", () => {
    const nodes = [
      makeNode("focus", "Focus", true),
      makeNode("high", "High"),
      makeNode("low", "Low"),
    ];
    // high has degree 2, low has degree 1
    const links = [
      { id: "e1", source: "focus", target: "high", predicate: "r" },
      { id: "e2", source: "high", target: "low", predicate: "r" },
    ];
    const ids = pickLabeledNodeIds(nodes, links, 1);
    expect(ids.has("high")).toBe(true);
    expect(ids.has("low")).toBe(false);
  });

  it("handles node-object source/target (post-simulation state)", () => {
    const nodes = [makeNode("a", "A", true), makeNode("b", "B")];
    const links = [
      // Simulate force engine replacing string ids with node objects
      { id: "e1", source: { id: "a", x: 0, y: 0 }, target: { id: "b", x: 1, y: 1 }, predicate: "r" },
    ];
    const ids = pickLabeledNodeIds(nodes, links as never, 5);
    // "b" has degree 1 and should be labeled
    expect(ids.has("b")).toBe(true);
  });

  it("restricts candidates to the visible predicate (viewport culling)", () => {
    const nodes = [
      makeNode("focus", "Focus", true),
      makeNode("inview", "InView"),
      makeNode("offscreen", "OffScreen"),
    ];
    const ids = pickLabeledNodeIds(nodes, [], 40, (n) => n.id !== "offscreen");
    expect(ids.has("focus")).toBe(true); // focus always labeled, even if the predicate excludes it
    expect(ids.has("inview")).toBe(true);
    expect(ids.has("offscreen")).toBe(false);
  });
});

// ---- Unit tests: LOD tier boundaries + hysteresis ----

describe("tierFor", () => {
  it("maps globalScale to the four tiers with no previous tier", () => {
    expect(tierFor(0.5)).toBe("overview");
    expect(tierFor(1)).toBe("orient");
    expect(tierFor(2)).toBe("read");
    expect(tierFor(4)).toBe("inspect");
  });

  // Tier transitions at the boundary probe points from the spec. Passing prev=null (no hysteresis)
  // exercises the raw threshold mapping; the < comparisons put the boundary value itself in the
  // upper tier's neighbor.
  it.each([
    [0.74, "overview"],
    [0.76, "orient"],
    [1.49, "orient"],
    [1.51, "read"],
    [2.99, "read"],
    [3.01, "inspect"],
  ] as const)("k=%s -> %s (fresh, no hysteresis)", (k, expected) => {
    expect(tierFor(k)).toBe(expected);
  });

  it("holds the previous tier inside the ±0.05 hysteresis dead zone", () => {
    // Currently "overview"; nudging just past 0.75 (within 0.05) should NOT flip to orient.
    expect(tierFor(0.76, "overview")).toBe("overview");
    // Currently "orient"; nudging just below 0.75 should NOT flip back to overview.
    expect(tierFor(0.74, "orient")).toBe("orient");
    // Same at the orient/read boundary.
    expect(tierFor(1.51, "orient")).toBe("orient");
    expect(tierFor(1.49, "read")).toBe("read");
    // And at the read/inspect boundary.
    expect(tierFor(3.01, "read")).toBe("read");
    expect(tierFor(2.99, "inspect")).toBe("inspect");
  });

  it("flips tiers once k moves decisively past the dead zone", () => {
    expect(tierFor(0.85, "overview")).toBe("orient"); // 0.85 is > 0.75 + 0.05
    expect(tierFor(0.65, "orient")).toBe("overview"); // 0.65 is < 0.75 - 0.05
    expect(tierFor(1.6, "orient")).toBe("read");
    expect(tierFor(3.2, "read")).toBe("inspect");
  });

  it("does not apply hysteresis when jumping across multiple tiers", () => {
    // A big jump (e.g. double-click zoom) from overview straight to inspect should land on inspect,
    // not be trapped by an adjacent-boundary dead zone.
    expect(tierFor(4, "overview")).toBe("inspect");
    expect(tierFor(0.4, "inspect")).toBe("overview");
  });
});

// ---- Component tests: KnowledgeGraphPanel ----

describe("KnowledgeGraphPanel", () => {
  it("shows loading state then stats from fetchKgStats", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);

    // Initial loading
    expect(screen.getByText("Loading stats...")).toBeInTheDocument();

    // Stats appear
    await waitFor(() => {
      const header = document.querySelector(".kg-stats-header");
      expect(header?.textContent).toContain("entities");
      expect(header?.textContent).toContain("relations");
    });
  });

  it("renders entity list from fetchKgNodes", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => {
      expect(screen.getByText("Alice")).toBeInTheDocument();
      expect(screen.getByText("Acme Corp")).toBeInTheDocument();
    });
  });

  it("shows empty state when fetchKgNodes returns empty array", async () => {
    stubFetch({ nodes: [] });
    render(<KnowledgeGraphPanel />);
    await waitFor(() => {
      expect(screen.getByText("No entities found.")).toBeInTheDocument();
    });
  });

  it("shows rail error when fetchKgNodes fails with server error", async () => {
    stubFetch({ nodesErr: true });
    render(<KnowledgeGraphPanel />);
    await waitFor(() => {
      const alert = screen.getAllByRole("alert");
      expect(alert.length).toBeGreaterThan(0);
    });
  });

  it("shows stats error when fetchKgStats fails", async () => {
    stubFetch({ statsErr: true });
    render(<KnowledgeGraphPanel />);
    await waitFor(() => {
      // The stats header should show an error
      const header = document.querySelector(".kg-stats-header");
      expect(header?.textContent).toContain("Could not load stats");
    });
  });

  it("shows empty canvas prompt before any entity is selected", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));
    expect(screen.getByText(/explore its connections/)).toBeInTheDocument();
  });

  it("clicking an entity fetches its neighborhood and renders the force graph", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));

    await waitFor(() => {
      expect(screen.getByTestId("force-graph")).toBeInTheDocument();
      // Two nodes: Alice + Acme Corp
      expect(screen.getByTestId("node-count").textContent).toBe("2");
    });
  });

  it("shows entity name and edge predicate in the detail rail after focus", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));

    await waitFor(() => {
      // Entity name appears in the detail head
      const detail = document.querySelector(".kg-detail-content");
      expect(detail?.textContent).toContain("Alice");
      // Edge predicate appears in the edge list
      expect(detail?.textContent).toContain("works_for");
    });
  });

  it("merges graph on second entity click (accumulates nodes)", async () => {
    const nb2: KgNeighborhood = {
      focus: ACME,
      nodes: [ALICE],
      edges: [
        {
          id: "ed1",
          tenant_id: "t1",
          src_entity_id: "e1",
          predicate: "works_for",
          dst_entity_id: "e2",
          evidence_count: 1,
          metadata: {},
        },
      ],
    };

    let callCount = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = input.toString();
        if (url.includes("/entities/stats")) {
          return new Response(JSON.stringify(DEFAULT_STATS), { status: 200 });
        }
        if (url.includes("/neighborhood")) {
          callCount++;
          const nb = callCount === 1 ? DEFAULT_NEIGHBORHOOD : nb2;
          return new Response(JSON.stringify(nb), { status: 200 });
        }
        if (url.includes("/entities/nodes")) {
          return new Response(JSON.stringify(DEFAULT_NODES), { status: 200 });
        }
        return new Response(null, { status: 404 });
      }),
    );

    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    // First click: Alice
    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => screen.getByTestId("force-graph"));

    // Second click: Acme Corp in the entity rail (getAllByText since the graph mock
    // also renders a button with the same label; rail span appears first in DOM order)
    fireEvent.click(screen.getAllByText("Acme Corp")[0]);
    await waitFor(() => {
      // Both nodes still in the graph (deduplicated)
      expect(screen.getByTestId("node-count").textContent).toBe("2");
    });
  });

  it("shows neighborhood fetch error in the canvas area", async () => {
    stubFetch({ nbErr: true });
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));

    await waitFor(() => {
      const alerts = screen.getAllByRole("alert");
      const hasNbErr = alerts.some(el =>
        el.textContent?.toLowerCase().includes("server") ||
        el.textContent?.toLowerCase().includes("could not"),
      );
      expect(hasNbErr).toBe(true);
    });
  });

  it("applies type filter when a type chip is clicked", async () => {
    const fetchedUrls: string[] = [];
    stubFetch({ onFetch: url => fetchedUrls.push(url) });
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    // Click the "P" (Person) chip
    fireEvent.click(screen.getByRole("button", { name: "Person" }));

    await waitFor(() => {
      const typeUrls = fetchedUrls.filter(u =>
        u.includes("/entities/nodes") && u.includes("type=PERSON"),
      );
      expect(typeUrls.length).toBeGreaterThan(0);
    });
  });

  it("resets the graph when Reset graph is clicked", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => screen.getByTestId("force-graph"));

    fireEvent.click(screen.getByText("Reset graph"));

    await waitFor(() => {
      expect(screen.queryByTestId("force-graph")).not.toBeInTheDocument();
      expect(screen.getByText(/explore its connections/)).toBeInTheDocument();
    });
  });

  it("canvas node click triggers neighborhood fetch and merges", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    // Open graph via rail
    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => screen.getByTestId("force-graph"));

    // Click a graph node (stubbed as a button by the mock)
    const graphNodes = screen.getAllByTestId("graph-node");
    const acmeNode = graphNodes.find(n => n.textContent === "Acme Corp");
    expect(acmeNode).toBeTruthy();
    fireEvent.click(acmeNode!);

    // Another neighborhood fetch should happen; detail updates to Acme Corp
    // (DEFAULT_NEIGHBORHOOD.focus = Alice, but Acme click triggers new fetch)
    // The stub always returns DEFAULT_NEIGHBORHOOD with focus=Alice; just verify no crash
    await waitFor(() => {
      expect(screen.getByTestId("force-graph")).toBeInTheDocument();
    });
  });
});

// ---- Component tests: merge/split review UI ----

describe("KnowledgeGraphPanel - split action", () => {
  it("shows Split button in detail rail when an entity is selected", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Unmerge" })).toBeInTheDocument();
    });
  });

  it("clicking Split shows an inline confirm prompt", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => screen.getByRole("button", { name: "Unmerge" }));

    fireEvent.click(screen.getByRole("button", { name: "Unmerge" }));

    await waitFor(() => {
      expect(screen.getByText(/Undo the merge on this entity/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Yes, unmerge/i })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    });
  });

  it("Cancel hides the confirm prompt", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => screen.getByRole("button", { name: "Unmerge" }));

    fireEvent.click(screen.getByRole("button", { name: "Unmerge" }));
    await waitFor(() => screen.getByRole("button", { name: /Yes, unmerge/i }));

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    await waitFor(() => {
      expect(screen.queryByText(/Undo the merge on this entity/i)).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Unmerge" })).toBeInTheDocument();
    });
  });

  it("confirming Split calls the split endpoint with the entity id", async () => {
    const mockFetch = stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => screen.getByRole("button", { name: "Unmerge" }));

    fireEvent.click(screen.getByRole("button", { name: "Unmerge" }));
    await waitFor(() => screen.getByRole("button", { name: /Yes, unmerge/i }));

    fireEvent.click(screen.getByRole("button", { name: /Yes, unmerge/i }));

    await waitFor(() => {
      const splitCalls = (
        mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>
      ).filter(([url]) => /\/entities\/[^/]+\/split/.test(String(url)));
      expect(splitCalls.length).toBe(1);
      expect(String(splitCalls[0][0])).toContain(`/entities/${ALICE.id}/split`);
    });

    // Confirm prompt disappears on success
    await waitFor(() => {
      expect(screen.queryByText(/Undo the merge on this entity/i)).not.toBeInTheDocument();
    });
  });

  it("shows error alert when split fails", async () => {
    stubFetch({ splitErr: true });
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));

    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => screen.getByRole("button", { name: "Unmerge" }));

    fireEvent.click(screen.getByRole("button", { name: "Unmerge" }));
    await waitFor(() => screen.getByRole("button", { name: /Yes, unmerge/i }));

    fireEvent.click(screen.getByRole("button", { name: /Yes, unmerge/i }));

    await waitFor(() => {
      const alerts = screen.getAllByRole("alert");
      const hasSplitErr = alerts.some(el =>
        el.textContent?.toLowerCase().includes("split failed") ||
        el.textContent?.toLowerCase().includes("server"),
      );
      expect(hasSplitErr).toBe(true);
    });
  });
});

describe("KgFamilyHintsPanel - possible family (shared surname)", () => {
  it("renders shared-surname groups with the weak-hint caveat", async () => {
    stubFetch({ family: [HANGA_GROUP] });
    render(<KgFamilyHintsPanel />);

    await waitFor(() => screen.getByText("Possible family"));
    // The uncertainty disclosure is always-visible text, not a tooltip.
    expect(screen.getByText(/a shared surname is not a family/i)).toBeInTheDocument();
    expect(screen.getByText("Daniel Dennis Hanga")).toBeInTheDocument();
    expect(screen.getByText("Lucian Cosmin Hanga")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Confirm .* are family/i }),
    ).toBeInTheDocument();
  });

  it("shows the empty state when no surnames are shared", async () => {
    stubFetch({ family: [] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText(/no shared surnames/i));
  });

  it("confirming a pair posts to the confirm endpoint and shows a receipt", async () => {
    const mockFetch = stubFetch({ family: [HANGA_GROUP] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Possible family"));

    fireEvent.click(screen.getByRole("button", { name: /Confirm .* are family/i }));

    await waitFor(() => {
      const calls = (
        mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>
      ).filter(([url]) => String(url).includes("/family-suggestions/confirm"));
      expect(calls.length).toBe(1);
      expect(String(calls[0][1]?.body)).toContain("p1");
      expect(String(calls[0][1]?.body)).toContain("p2");
    });
    // Confirmed pair persists as a receipt with a graph link (idempotent backend).
    await waitFor(() => {
      expect(screen.getByText(/Related — confirmed/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /View in graph/i })).toBeInTheDocument();
    });
  });

  it("surfaces a per-pair error when confirm fails", async () => {
    stubFetch({ family: [HANGA_GROUP], confirmErr: true });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Possible family"));

    fireEvent.click(screen.getByRole("button", { name: /Confirm .* are family/i }));

    await waitFor(() => {
      const alerts = screen.getAllByRole("alert");
      expect(alerts.some(el => (el.textContent ?? "").length > 0)).toBe(true);
    });
    // The row stays actionable (no false receipt).
    expect(screen.queryByText(/Related — confirmed/i)).not.toBeInTheDocument();
  });

  it("'Not family' dismisses the pair, hides it, and posts the dismissal", async () => {
    const mockFetch = stubFetch({ family: [HANGA_GROUP] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Possible family"));

    fireEvent.click(screen.getByRole("button", { name: /Dismiss .* not family/i }));

    await waitFor(() => {
      const calls = (
        mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>
      ).filter(([url]) => String(url).includes("/family-suggestions/dismiss"));
      expect(calls.length).toBe(1);
    });
    // The only pair of the 2-person group is gone, so the group leaves the panel entirely.
    await waitFor(() => {
      expect(screen.getByText(/no shared surnames/i)).toBeInTheDocument();
    });
  });

  it("does not render pairs already resolved server-side (hidden_pairs)", async () => {
    // The only pair is already resolved (linked/dismissed), so the group must not appear.
    const resolved: KgSurnameGroup = {
      ...HANGA_GROUP,
      hidden_pairs: [["p1", "p2"]],
    };
    stubFetch({ family: [resolved] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Possible family"));
    expect(screen.getByText(/no shared surnames/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Confirm .* are family/i })).not.toBeInTheDocument();
  });

  it("offers exactly the three triage actions plus Rescan family hints", async () => {
    stubFetch({ family: [HANGA_GROUP] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Possible family"));

    const actions = screen.getAllByRole("button", {
      name: /are family|not family|as same person/i,
    });
    expect(actions.map(b => b.textContent)).toEqual([
      "Not family",
      "Family",
      "Same person",
    ]);
    expect(
      screen.getByRole("button", { name: /Rescan family hints/i }),
    ).toBeInTheDocument();
  });

  it("Rescan family hints refetches canonical groups and clears stale local state", async () => {
    let serverFamily = [HANGA_GROUP];
    const mockFetch = stubFetch({ getFamily: () => serverFamily });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Daniel Dennis Hanga"));

    fireEvent.click(screen.getByRole("button", { name: /Dismiss .* not family/i }));
    await waitFor(() => screen.getByText(/no shared surnames/i));

    // Simulate a merge done elsewhere: server now surfaces a different canonical group.
    serverFamily = [
      {
        family_name: "Aigner",
        members: [
          { ...HANGA_A, id: "a1", normalized_value: "K Aigner" },
          { ...HANGA_B, id: "a2", normalized_value: "Kirsten Aigner" },
        ],
        hidden_pairs: [],
      },
    ];
    fireEvent.click(screen.getByRole("button", { name: /Rescan family hints/i }));

    await waitFor(() => screen.getByText("Kirsten Aigner"));
    expect(screen.queryByText(/no shared surnames/i)).not.toBeInTheDocument();
    expect(screen.getByText(/Rescanned from current graph — 1 pair to review\./i)).toBeInTheDocument();
    const listCalls = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
      ([u]) => String(u).includes("/family-suggestions?"),
    );
    expect(listCalls.length).toBe(2);
  });

  it("Same person unites via the modal, rescans hints, and Undo splits + rescans again", async () => {
    const aignerGroup: KgSurnameGroup = {
      family_name: "Aigner",
      members: [
        { ...HANGA_A, normalized_value: "k aigner", display_name: "K Aigner" },
        { ...HANGA_B, normalized_value: "kirsten aigner", display_name: "Kirsten Aigner" },
      ],
      hidden_pairs: [],
    };
    const mockFetch = stubFetch({ family: [aignerGroup] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Kirsten Aigner"));

    fireEvent.click(
      screen.getByRole("button", { name: /Unite .* as same person/i }),
    );
    const dialog = screen.getByRole("dialog", { name: "Unite selected entities" });
    expect(dialog).toBeInTheDocument();
    // Fuller name preselected as survivor by default.
    const survivorRadio = screen.getByRole("radio", {
      name: "Unite survivor Kirsten Aigner",
    }) as HTMLInputElement;
    expect(survivorRadio.checked).toBe(true);

    fireEvent.click(screen.getByLabelText(/I checked that these records belong/i));
    fireEvent.click(screen.getByRole("button", { name: "Unite into one" }));

    await waitFor(() => {
      const uniteCalls = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
        ([u]) => String(u).endsWith("/entities/unite"),
      );
      expect(uniteCalls.length).toBe(1);
      expect(String(uniteCalls[0][1]?.body)).toContain('"canonical_id":"p2"');
      expect(String(uniteCalls[0][1]?.body)).toContain('"alias_ids":["p1"]');
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => screen.getByRole("button", { name: "Undo" }));
    const listAfterUnite = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
      ([u]) => String(u).includes("/family-suggestions?"),
    ).length;
    expect(listAfterUnite).toBeGreaterThanOrEqual(2);

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      const splitCalls = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
        ([u]) => String(u).includes("/entities/p1/split"),
      );
      expect(splitCalls.length).toBe(1);
    });
    await waitFor(() => {
      const renameCalls = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
        ([u]) => String(u).includes("/entities/p2/rename"),
      );
      expect(renameCalls.length).toBe(1);
    });
  });

  it("honors server focus_pairs so only focus-relevant pairs render", async () => {
    const three: KgSurnameGroup = {
      family_name: "Hanga",
      members: [
        HANGA_A,
        HANGA_B,
        { id: "p3", tenant_id: "t1", entity_type: "PERSON", normalized_value: "Ana Hanga", metadata: { family_name: "Hanga" } },
      ],
      hidden_pairs: [],
      focus_pairs: [["p1", "p2"]],
    };
    stubFetch({ family: [three] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Daniel Dennis Hanga"));
    expect(screen.getAllByRole("button", { name: /as same person/i })).toHaveLength(1);
    expect(screen.queryByText("Ana Hanga")).not.toBeInTheDocument();
  });

  it("adds a free-text focus person and refreshes hints from the server", async () => {
    const mockFetch = stubFetch({ family: [HANGA_GROUP] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Daniel Dennis Hanga"));

    fireEvent.change(screen.getByLabelText("Add focus person"), { target: { value: "Viviana" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));

    await waitFor(() => screen.getByText("Viviana"));
    const postCalls = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
      ([u, init]) => String(u).endsWith("/family-focus") && init?.method === "POST",
    );
    expect(postCalls).toHaveLength(1);
    expect(String(postCalls[0][1]?.body)).toContain('"label":"Viviana"');
    const listGets = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
      ([u]) => String(u).includes("/family-suggestions?"),
    );
    expect(listGets.length).toBe(2);
  });

  it("offers KG person suggestions while typing and links entity_id when picked", async () => {
    const kgPerson: KgEntity = {
      id: "kg-kirsten",
      tenant_id: "t1",
      entity_type: "PERSON",
      normalized_value: "Kirsten Aigner",
      metadata: { family_name: "Aigner" },
    };
    const mockFetch = stubFetch({ family: [HANGA_GROUP], nodes: [kgPerson] });
    render(<KgFamilyHintsPanel />);
    await waitFor(() => screen.getByText("Daniel Dennis Hanga"));

    fireEvent.change(screen.getByLabelText("Add focus person"), { target: { value: "Kirst" } });
    const pick = await screen.findByRole("button", { name: "Kirsten Aigner" }, { timeout: 2000 });
    fireEvent.click(pick);

    await waitFor(() => {
      const postCalls = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
        ([u, init]) => String(u).endsWith("/family-focus") && init?.method === "POST",
      );
      expect(postCalls).toHaveLength(1);
      expect(String(postCalls[0][1]?.body)).toContain('"entity_id":"kg-kirsten"');
    });
  });

  it("removes a focus chip and refetches family hints", async () => {
    const mockFetch = stubFetch({
      family: [HANGA_GROUP],
      focus: [{ id: "f-9", label: "Lucian Hanga", entity_id: null }],
    });
    render(<KgFamilyHintsPanel />);
    const removeBtn = await screen.findByRole("button", { name: "Remove Lucian Hanga from focus list" });
    fireEvent.click(removeBtn);

    await waitFor(() => {
      expect(screen.queryByText("Lucian Hanga")).not.toBeInTheDocument();
      const delCalls = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>).filter(
        ([u, init]) => String(u).includes("/family-focus/f-9") && init?.method === "DELETE",
      );
      expect(delCalls).toHaveLength(1);
    });
  });
});

describe("KnowledgeGraphPanel - select & unite from left entity rail", () => {
  it("multi-selects rail nodes, opens shared unite modal, sends custom name to /unite and refreshes", async () => {
    const nodes: KgEntity[] = [
      { id: "p-a", tenant_id: "t1", entity_type: "PERSON", normalized_value: "viviana cotirlea", display_name: "Viviana Cotirlea", metadata: {} },
      { id: "p-b", tenant_id: "t1", entity_type: "PERSON", normalized_value: "frau vivianacotirlea", display_name: "frau vivianacotirlea", metadata: {} },
    ];
    const mockFetch = stubFetch({ nodes });
    render(<KnowledgeGraphPanel />);

    await waitFor(() => screen.getByRole("checkbox", { name: "Select Viviana Cotirlea to merge" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Viviana Cotirlea to merge" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select frau vivianacotirlea to merge" }));

    const openBtn = screen.getByRole("button", { name: "Unite 2 into one" });
    fireEvent.click(openBtn);

    const dialog = await screen.findByRole("dialog", { name: "Unite selected entities" });
    const input = within(dialog).getByLabelText("New node name") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "Viviana (Cornelia) Cotirlea" } });
    fireEvent.click(
      within(dialog).getByRole("checkbox", {
        name: "I checked that these records belong to the same real-world entity",
      }),
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "Unite into one" }));

    await waitFor(() => {
      const uniteCalls = (mockFetch.mock.calls as Array<[RequestInfo | URL, RequestInit | undefined]>)
        .filter(([url]) => String(url).endsWith("/entities/unite"));
      expect(uniteCalls.length).toBe(1);
      const body = JSON.parse(String(uniteCalls[0][1]?.body)) as Record<string, unknown>;
      expect(body.display_name).toBe("Viviana (Cornelia) Cotirlea");
      expect(body.alias_ids).toEqual(["p-b"]);
    });
    expect(await screen.findByRole("status", { name: "Graph merge result" })).toBeInTheDocument();
  });
});

describe("KnowledgeGraphPanel - resizable left rail & full-label tooltip", () => {
  const longName = "Cotirlea, Viviana-Cornelia-Extended-Family-Name-That-Would-Truncate";
  const nodes: KgEntity[] = [
    { id: "p-long", tenant_id: "t1", entity_type: "PERSON", normalized_value: longName.toLowerCase(), display_name: longName, metadata: {} },
  ];

  it("shows full label on tooltip and resizes column via keyboard with persistence and reset", async () => {
    stubFetch({ nodes });
    const { unmount } = render(<KnowledgeGraphPanel />);

    await waitFor(() => screen.getByText(longName));
    const li = screen.getByText(longName).closest("li");
    expect(li).not.toBeNull();
    expect(li!.getAttribute("title")).toBe(longName);

    const sep = screen.getByRole("separator", { name: "Resize entity column width" });
    const rail = screen.getByRole("complementary", { name: "Entity browser" }) as HTMLElement;

    expect(rail.style.flexBasis).toBe("240px");
    fireEvent.keyDown(sep, { key: "ArrowRight" });
    expect(rail.style.flexBasis).toBe("260px");
    expect(rail.style.flexBasis).not.toBe("");

    // Persisted across remount
    unmount();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => expect(screen.getByRole("separator", { name: "Resize entity column width" })).toBeInTheDocument());
    const rail2 = screen.getByRole("complementary", { name: "Entity browser" }) as HTMLElement;
    expect(rail2.style.flexBasis).toBe("260px");

    // Double-click resets to default 240px
    fireEvent.doubleClick(screen.getByRole("separator", { name: "Resize entity column width" }));
    expect(rail2.style.flexBasis).toBe("240px");
  });
});


describe("KnowledgeGraphPanel - rail mixed type guard", () => {
  it("disables rail Unite and warns when GPE and POSTAL_CODE are selected together", async () => {
    const nodes: KgEntity[] = [
      { id: "g-a", tenant_id: "t1", entity_type: "GPE", normalized_value: "80939 munchen", display_name: "80939 munchen", metadata: {} },
      { id: "z-a", tenant_id: "t1", entity_type: "POSTAL_CODE", normalized_value: "80939", display_name: "80939", metadata: {} },
    ];
    stubFetch({ nodes });
    render(<KnowledgeGraphPanel />);

    await waitFor(() => screen.getByRole("checkbox", { name: "Select 80939 munchen to merge" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select 80939 munchen to merge" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select 80939 to merge" }));

    expect(screen.getByText(/Mixed types only/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Unite 2 into one" })).toBeDisabled();
  });
});

describe("KnowledgeGraphPanel - Connections completeness, Simple mode & phone graph-first (#1036)", () => {
  const BOB: KgEntity = { id: "e-bob", tenant_id: "t1", entity_type: "PERSON", normalized_value: "bob", display_name: "Bob Neighbor", metadata: {} };
  const CAROL: KgEntity = { id: "e-carol", tenant_id: "t1", entity_type: "ORG", normalized_value: "carol org", display_name: "Carol Org", metadata: {} };
  const DAVE: KgEntity = { id: "e-dave", tenant_id: "t1", entity_type: "PERSON", normalized_value: "dave", display_name: "Dave CrossOnly", metadata: {} };

  function makeMultiNb(): KgNeighborhood {
    return {
      focus: ALICE,
      nodes: [ALICE, ACME, BOB, CAROL, DAVE],
      edges: [
        { id: "ed1", tenant_id: "t1", src_entity_id: "e1", predicate: "works_for", dst_entity_id: "e2", evidence_count: 3, metadata: {} },
        { id: "ed2", tenant_id: "t1", src_entity_id: "e-bob", predicate: "KNOWS", dst_entity_id: "e1", evidence_count: 2, metadata: {} },
        // Cross edge between Bob and Carol (neither endpoint is Alice) must NOT count as Alice's neighbor Dave
        { id: "ed3", tenant_id: "t1", src_entity_id: "e2", predicate: "PARTNER", dst_entity_id: "e-dave", evidence_count: 9, metadata: {} },
      ],
    };
  }

  it("lists distinct direct neighbors only, resolves their real labels, and focuses neighbor on click", async () => {
    const onFetch: string[] = [];
    stubFetch({ neighborhood: makeMultiNb(), onFetch: (u) => onFetch.push(u) });
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByText("Alice"));
    fireEvent.click(screen.getByText("Alice"));

    const panel = await screen.findByLabelText("Entity connections");
    expect(screen.getByRole("slider")).toBeInTheDocument(); // Advanced Spread slider present with nodes
    expect(within(panel).getByRole("heading", { name: "Connections (2)" })).toBeInTheDocument();
    // Both neighbor names appear as buttons (labels from nb.nodes), Dave is excluded (cross-edge only)
    const bobBtn = within(panel).getByRole("button", { name: "Bob Neighbor" });
    expect(within(panel).getByRole("button", { name: "Acme Corp" })).toBeInTheDocument();
    expect(within(panel).queryByText("Dave CrossOnly")).not.toBeInTheDocument();
    expect(panel.textContent).toContain("works_for");
    expect(panel.textContent).toContain("KNOWS");

    // Clicking neighbor focuses it (requests its neighborhood with edge_limit=1200)
    onFetch.length = 0;
    fireEvent.click(bobBtn);
    await waitFor(() => {
      expect(onFetch.some((u) => u.includes("/entities/e-bob/neighborhood") && u.includes("edge_limit=1200"))).toBe(true);
    });
  });

  it("Simple mode keeps core controls and Unmerge but hides Advanced extras", async () => {
    stubFetch({ family: [] });
    render(<KnowledgeGraphPanel mode="simple" />);
    await waitFor(() => screen.getByText("Alice"));
    fireEvent.click(screen.getByText("Alice"));
    await screen.findByLabelText("Entity connections");

    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Flow view" })).not.toBeInTheDocument();
    expect(screen.queryByText("Possible family")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Split into two..." })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Unmerge" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rename..." })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Full screen" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Fit view" })).toBeInTheDocument();
  });

  it("phone layout is graph-first with no inline rail and opens Entities & Details bottom sheets", async () => {
    const origMm = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      matches: query === "(max-width: 640px)",
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;
    try {
      stubFetch({ neighborhood: makeMultiNb() });
      render(<KnowledgeGraphPanel mode="simple" />);
      await waitFor(() => expect(document.querySelector(".kg-layout-phone")).not.toBeNull());

      // Graph-first: no inline left entity rail, graph is inside layout
      expect(document.querySelector(".kg-layout-phone .kg-entity-rail")).toBeNull();
      expect(document.querySelector(".kg-layout-phone [data-testid='force-graph']") || document.querySelector(".kg-empty")).toBeTruthy();

      // Open Entities bottom sheet -> entity list & checkboxes appear there, selecting closes sheet
      fireEvent.click(screen.getByRole("button", { name: "Entities" }));
      const sheet = await screen.findByRole("dialog", { name: "Entities and merge" });
      const aliceInList = await within(sheet).findByRole("button", { name: /Alice/ });
      fireEvent.click(aliceInList);
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "Entities and merge" })).not.toBeInTheDocument());

      await screen.findByLabelText("Entity connections", {}, { timeout: 3000 }).catch(() => undefined);
      // Details button opens bottom sheet listing connections (hidden while inline sheet is open -> open it)
      const detailsBtn = screen.getByRole("button", { name: /^Details/ });
      if (!screen.queryByLabelText("Entity connections")) fireEvent.click(detailsBtn);
      const detailSheet = await screen.findByRole("dialog", { name: "Entity connections and details" });
      expect(within(detailSheet).getByRole("button", { name: "Bob Neighbor" })).toBeInTheDocument();
      expect(within(detailSheet).queryByText("Dave CrossOnly")).not.toBeInTheDocument();
      fireEvent.click(within(detailSheet).getByRole("button", { name: "Close panel" }));
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "Entity connections and details" })).not.toBeInTheDocument());
    } finally {
      window.matchMedia = origMm;
    }
  });
});

describe("KnowledgeGraphPanel - pinned Unite bar & phone sheet stacking (#1036)", () => {
  it("keeps the merge bar pinned outside the scrollable list and opens Unite modal", async () => {
    const nodes: KgEntity[] = [
      { id: "p-a", tenant_id: "t1", entity_type: "PERSON", normalized_value: "viviana cotirlea", display_name: "Viviana Cotirlea", metadata: {} },
      { id: "p-b", tenant_id: "t1", entity_type: "PERSON", normalized_value: "frau vivianacotirlea", display_name: "frau vivianacotirlea", metadata: {} },
    ];
    stubFetch({ nodes });
    render(<KnowledgeGraphPanel />);
    await waitFor(() => screen.getByRole("checkbox", { name: "Select Viviana Cotirlea to merge" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Viviana Cotirlea to merge" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select frau vivianacotirlea to merge" }));

    const bar = screen.getByRole("region", { name: "Selected entities to merge" });
    // Merge bar is a DIRECT child of the rail (pinned footer), never inside the scrolling .kg-rail-scroll
    expect(bar.parentElement?.classList.contains("kg-entity-rail")).toBe(true);
    expect(bar.closest(".kg-rail-scroll")).toBeNull();
    expect(screen.getByRole("region", { name: "Selected entities to merge" })).toHaveTextContent("2 selected");

    fireEvent.click(screen.getByRole("button", { name: "Unite 2 into one" }));
    const dialog = await screen.findByRole("dialog", { name: "Unite selected entities" });
    expect(within(dialog).getByLabelText("New node name")).toBeInTheDocument();
  });

  it("selection survives typing in search box (selection map, not only visible page)", async () => {
    vi.useFakeTimers();
    try {
      const allNodes: KgEntity[] = [
        { id: "p-a", tenant_id: "t1", entity_type: "PERSON", normalized_value: "viviana cotirlea", display_name: "Viviana Cotirlea", metadata: {} },
        { id: "p-b", tenant_id: "t1", entity_type: "PERSON", normalized_value: "frau vivianacotirlea", display_name: "frau vivianacotirlea", metadata: {} },
      ];
      vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
        const u = String(input);
        const json = (v: unknown) => new Response(JSON.stringify(v), { status: 200, headers: { "content-type": "application/json" } });
        if (u.includes("/entities/stats")) return json(DEFAULT_STATS);
        if (u.includes("/family-suggestions")) return json([]);
        if (u.includes("/entities/nodes")) {
          const q = (new URL(u, "http://x").searchParams.get("q") || "").toLowerCase();
          return json(allNodes.filter(n => (n.display_name || "").toLowerCase().includes(q)));
        }
        return json([]);
      }));
      render(<KnowledgeGraphPanel />);
      await vi.waitFor(() => expect(screen.getByRole("checkbox", { name: "Select Viviana Cotirlea to merge" })).toBeInTheDocument(), { interval: 10 });
      fireEvent.click(screen.getByRole("checkbox", { name: "Select Viviana Cotirlea to merge" }));
      fireEvent.change(screen.getByLabelText("Search entities by name"), { target: { value: "zzz" } });
      await vi.waitFor(() => expect(screen.getByText("No entities found.")).toBeInTheDocument(), { interval: 10 });
      expect(screen.getByRole("region", { name: "Selected entities to merge" })).toHaveTextContent("1 selected");
    } finally {
      vi.useRealTimers();
    }
  });

  it("phone Entities sheet shows pinned Unite bar and closes sheet before opening Unite modal", async () => {
    const origMm = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      matches: query === "(max-width: 640px)",
      media: query,
      onchange: null, addEventListener: () => {}, removeEventListener: () => {},
      addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
    })) as typeof window.matchMedia;
    try {
      const nodes: KgEntity[] = [
        { id: "p-a", tenant_id: "t1", entity_type: "PERSON", normalized_value: "viviana cotirlea", display_name: "Viviana Cotirlea", metadata: {} },
        { id: "p-b", tenant_id: "t1", entity_type: "PERSON", normalized_value: "frau vivianacotirlea", display_name: "frau vivianacotirlea", metadata: {} },
      ];
      stubFetch({ nodes });
      render(<KnowledgeGraphPanel />);
      await screen.findByRole("group", { name: "Graph panels" });
      fireEvent.click(screen.getByRole("button", { name: "Entities" }));
      const sheet = await screen.findByRole("dialog", { name: "Entities and merge" });
      await within(sheet).findByRole("checkbox", { name: "Select Viviana Cotirlea to merge" });
      fireEvent.click(within(sheet).getByRole("checkbox", { name: "Select Viviana Cotirlea to merge" }));
      fireEvent.click(within(sheet).getByRole("checkbox", { name: "Select frau vivianacotirlea to merge" }));
      const bar = within(sheet).getByRole("region", { name: "Selected entities to merge" });
      expect(bar.closest(".kg-rail-scroll")).toBeNull();
      fireEvent.click(within(sheet).getByRole("button", { name: "Unite 2 into one" }));
      // Sheet closed, Unite modal visible on top
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "Entities and merge" })).not.toBeInTheDocument());
      expect(await screen.findByRole("dialog", { name: "Unite selected entities" })).toBeInTheDocument();
    } finally {
      window.matchMedia = origMm;
    }
  });
});

describe("KnowledgeGraphPanel Step A item 4 (#1128)", () => {
  it("loads connected_only=true by default and toggles to include isolated nodes", async () => {
    localStorage.removeItem("doktok.kg.showIsolated");
    const seenUrls: string[] = [];
    stubFetch({ onFetch: url => seenUrls.push(url) });
    render(<KnowledgeGraphPanel />);
    await screen.findByText("Alice");

    expect(seenUrls.some(u => u.includes("/entities/nodes") && u.includes("connected_only=true"))).toBe(true);
    const chk = screen.getByRole("checkbox", { name: "Show isolated entities" }) as HTMLInputElement;
    expect(chk.checked).toBe(false);

    const before = seenUrls.length;
    fireEvent.click(chk);
    await waitFor(() => {
      const newUrls = seenUrls.slice(before);
      expect(newUrls.some(u => u.includes("/entities/nodes") && !u.includes("connected_only=true"))).toBe(true);
    });
    fireEvent.click(screen.getByRole("checkbox", { name: "Show isolated entities" }));
    localStorage.removeItem("doktok.kg.showIsolated");
  });

  it("defaults relation filter to meaningful predicates and toggles individual predicates", async () => {
    localStorage.removeItem("doktok.kg.showIsolated");
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await screen.findByText("Alice");
    fireEvent.click(screen.getByRole("button", { name: /Alice/ }));
    await screen.findByTestId("force-graph");

    const filterBtn = screen.getByRole("button", { name: "Filter relationship types" });
    expect(filterBtn).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(filterBtn);

    const group = screen.getByRole("group", { name: "Relationship types" });
    const empChk = within(group).getByRole("checkbox", { name: "EMPLOYED_BY" }) as HTMLInputElement;
    const postalChk = within(group).getByRole("checkbox", { name: "HAS_POSTAL_CODE" }) as HTMLInputElement;
    expect(empChk.checked).toBe(true);
    expect(postalChk.checked).toBe(false);

    fireEvent.click(empChk);
    expect((within(group).getByRole("checkbox", { name: "EMPLOYED_BY" }) as HTMLInputElement).checked).toBe(false);
    expect(screen.getByRole("button", { name: "Reset predicates to default" })).toBeInTheDocument();
  });
});

test("KG entity documents show server total and Load more appends next 50 (#1226)", async () => {
  const base = stubFetch();
  const allDocs = Array.from({ length: 120 }, (_, i) => ({
    id: `doc-${i}`,
    original_filename: `entity-doc-${i}.pdf`,
    detected_mime: "application/pdf",
    title: null,
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
  }));
  const urls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (/\/entities\/[^/]+\/documents/.test(url)) {
        urls.push(url);
        const u = new URL(url, "http://localhost");
        const limit = Number(u.searchParams.get("limit") ?? "50");
        const offset = Number(u.searchParams.get("offset") ?? "0");
        return new Response(JSON.stringify({ items: allDocs.slice(offset, offset + limit), total: 120 }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return base(input, init);
    }),
  );

  const { container } = render(<KnowledgeGraphPanel />);
  await waitFor(() => screen.getByText("Alice"));
  fireEvent.click(screen.getByText("Alice"));

  await waitFor(() => expect(screen.getByText("Documents (120)")).toBeInTheDocument());
  await waitFor(() => expect(container.querySelectorAll(".kg-doc-list .kg-doc-item")).toHaveLength(50));

  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  await waitFor(() => expect(container.querySelectorAll(".kg-doc-list .kg-doc-item")).toHaveLength(100));
  expect(screen.getByText("Documents (120)")).toBeInTheDocument();
  expect(urls.some((u) => u.includes("limit=50") && u.includes("offset=50"))).toBe(true);
});
