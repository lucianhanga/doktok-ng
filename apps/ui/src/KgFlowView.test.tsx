import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { KgFlowView } from "./KgFlowView";
import type { KgEdge, KgEntity, KgNeighborhood } from "./api";

const SEED: KgEntity = {
  id: "e1",
  tenant_id: "t1",
  entity_type: "PERSON",
  normalized_value: "Lucian Hanga",
  metadata: {},
};
const BMW: KgEntity = {
  id: "e2",
  tenant_id: "t1",
  entity_type: "ORG",
  normalized_value: "BMW Group",
  metadata: {},
};
const MUNICH: KgEntity = {
  id: "e3",
  tenant_id: "t1",
  entity_type: "GPE",
  normalized_value: "Muenchen",
  metadata: {},
};
const ALLIANZ: KgEntity = {
  id: "e4",
  tenant_id: "t1",
  entity_type: "ORG",
  normalized_value: "Allianz SE",
  metadata: {},
};

function edge(id: string, s: string, p: string, d: string): KgEdge {
  return {
    id,
    tenant_id: "t1",
    src_entity_id: s,
    predicate: p,
    dst_entity_id: d,
    evidence_count: 2,
    metadata: {},
  };
}

const E1: KgEdge = edge("ed1", "e1", "EMPLOYED_BY", "e2");
const E2: KgEdge = edge("ed2", "e1", "RESIDES_IN", "e3");
const E3: KgEdge = edge("ed3", "e2", "INSURED_BY", "e4");

const NB: KgNeighborhood = {
  focus: SEED,
  nodes: [SEED, BMW, MUNICH, ALLIANZ],
  edges: [E1, E2, E3],
};

function stubFetch(opts: { found?: boolean } = {}) {
  const found = opts.found ?? true;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.includes("/path-between")) {
        if (!found) {
          return new Response(
            JSON.stringify({
              found: false,
              src_id: "e1",
              dst_id: "e3",
              max_hops: 4,
              path_node_ids: [],
              edges: [],
              nodes: [],
            }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            found: true,
            src_id: "e1",
            dst_id: "e3",
            max_hops: 4,
            path_node_ids: ["e1", "e2", "e3"],
            edges: [E1, { ...edge("ed-x", "e2", "LOCATED_IN", "e3"), predicate: "LOCATED_IN" }],
            nodes: [SEED, BMW, MUNICH],
          }),
          { status: 200 },
        );
      }
      if (url.includes("/neighborhood")) {
        return new Response(JSON.stringify(NB), { status: 200 });
      }
      return new Response(null, { status: 404 });
    }),
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("KgFlowView", () => {
  it("renders seed, predicate lanes, target cards and second-hop column", async () => {
    stubFetch();
    render(<KgFlowView seedId="e1" onSelectEntity={() => {}} />);

    await waitFor(() => expect(screen.getByTestId("kg-flow-svg")).toBeInTheDocument());
    expect(screen.getByText("SEED ENTITY")).toBeInTheDocument();
    expect(screen.getByText("RELATION")).toBeInTheDocument();
    expect(screen.getByText("CONNECTED ENTITY")).toBeInTheDocument();
    expect(screen.getByText("SECOND HOP")).toBeInTheDocument();

    expect(screen.getAllByText("EMPLOYED_BY").length).toBeGreaterThan(0);
    expect(screen.getAllByText("RESIDES_IN").length).toBeGreaterThan(0);
    expect(screen.getByTestId("flow-card-e1")).toBeInTheDocument();
    expect(screen.getByTestId("flow-card-e2")).toBeInTheDocument();
    expect(screen.getByTestId("flow-card-e3")).toBeInTheDocument();
    expect(screen.getByTestId("flow-card-e4")).toBeInTheDocument();
  });

  it("traces a path between two entities, shows predicate chain and dims unrelated cards", async () => {
    stubFetch({ found: true });
    render(<KgFlowView seedId="e1" onSelectEntity={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("flow-card-e4")).toBeInTheDocument());

    const toSelect = screen.getByLabelText("Path end") as HTMLSelectElement;
    fireEvent.change(toSelect, { target: { value: "e3" } });
    fireEvent.click(screen.getByRole("button", { name: "Trace path" }));

    const strip = await screen.findByRole("region", { name: "Traced path" });
    expect(strip.textContent).toContain("2 hops");
    expect(strip.textContent).toContain("EMPLOYED_BY");
    expect(strip.textContent).toContain("LOCATED_IN");
    expect(strip.textContent).toContain("Muenchen");

    // e4 (Allianz) is not on the traced path -> dimmed
    expect(screen.getByTestId("flow-card-e4").getAttribute("opacity")).toBe("0.22");
    expect(screen.getByTestId("flow-card-e2").getAttribute("opacity")).toBe("1");

    fireEvent.click(screen.getByRole("button", { name: "Clear trace" }));
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Traced path" })).not.toBeInTheDocument(),
    );
  });

  it("shows a friendly notice when no path is found within the hop limit", async () => {
    stubFetch({ found: false });
    render(<KgFlowView seedId="e1" onSelectEntity={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("flow-card-e3")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Path end"), { target: { value: "e3" } });
    fireEvent.click(screen.getByRole("button", { name: "Trace path" }));

    await screen.findByText(/No path found between these entities within 4 hops/);
  });

  it("calls onSelectEntity when a card is clicked", async () => {
    stubFetch();
    const onSelect = vi.fn();
    render(<KgFlowView seedId="e1" onSelectEntity={onSelect} />);
    await waitFor(() => expect(screen.getByTestId("flow-card-e2")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("flow-card-e2"));
    expect(onSelect).toHaveBeenCalledWith("e2");
  });

  it("shows empty prompt when no seed is selected", () => {
    render(<KgFlowView seedId={null} onSelectEntity={() => {}} />);
    expect(screen.getByText(/explore its flow/)).toBeInTheDocument();
  });
});
