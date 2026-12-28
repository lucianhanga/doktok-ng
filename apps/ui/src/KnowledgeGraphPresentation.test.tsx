import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { KnowledgeGraphPanel } from "./KnowledgeGraphPanel";
import { KgWindowStandalone } from "./KgWindowStandalone";
import type { KgEntity, KgNeighborhood, KgStats } from "./api";

vi.mock("react-force-graph-2d", () => ({
  default: ({
    graphData,
  }: {
    graphData: { nodes: Array<{ id: string; label: string }> };
  }) => (
    <div data-testid="force-graph">
      <span data-testid="node-count">{graphData.nodes.length}</span>
    </div>
  ),
}));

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
const STATS: KgStats = { entity_count: 2, edge_count: 1, by_type: [] };
const NB: KgNeighborhood = {
  focus: ALICE,
  nodes: [ALICE, ACME],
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

function stubFetch() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.includes("/entities/stats")) return new Response(JSON.stringify(STATS), { status: 200 });
      if (url.includes("/neighborhood")) return new Response(JSON.stringify(NB), { status: 200 });
      if (url.includes("/entities/nodes")) return new Response(JSON.stringify([ALICE, ACME]), { status: 200 });
      if (url.includes("/documents")) return new Response(JSON.stringify({ items: [], total: 0 }), { status: 200 });
      if (url.includes("/family-suggestions")) return new Response("[]", { status: 200 });
      return new Response("[]", { status: 200 });
    }),
  );
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  window.location.hash = "";
});

describe("KnowledgeGraphPanel presentation controls (#991)", () => {
  it("defaults to Canvas view with Full screen and New window buttons, toggles to Flow and persists mode", async () => {
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() => expect(screen.getByText("Alice")).toBeInTheDocument());

    const canvasBtn = screen.getByRole("button", { name: "Canvas view" });
    const flowBtn = screen.getByRole("button", { name: "Flow view" });
    expect(canvasBtn).toHaveAttribute("aria-pressed", "true");
    expect(flowBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("button", { name: "Full screen" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open graph in new window" })).toBeInTheDocument();

    fireEvent.click(flowBtn);
    expect(flowBtn).toHaveAttribute("aria-pressed", "true");
    expect(canvasBtn).toHaveAttribute("aria-pressed", "false");
    expect(localStorage.getItem("kg-presentation-mode")).toBe('"flow"');
    expect(screen.getByText(/explore its flow/)).toBeInTheDocument();

    // Selecting an entity from the left rail drives Flow view too.
    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => expect(screen.getByTestId("kg-flow-svg")).toBeInTheDocument());
    expect(screen.queryByTestId("force-graph")).not.toBeInTheDocument();

    fireEvent.click(canvasBtn);
    expect(localStorage.getItem("kg-presentation-mode")).toBe('"canvas"');
    await waitFor(() => expect(screen.getByTestId("force-graph")).toBeInTheDocument());
    expect(screen.getByText("Spread")).toBeInTheDocument();
  });

  it("loads initialMode from saved preference on mount", async () => {
    localStorage.setItem("kg-presentation-mode", JSON.stringify("flow"));
    stubFetch();
    render(<KnowledgeGraphPanel />);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Flow view" })).toHaveAttribute("aria-pressed", "true"),
    );
  });

  it("enters and exits native fullscreen on the canvas area container", async () => {
    stubFetch();
    let fullscreenEl: Element | null = null;
    Object.defineProperty(document, "fullscreenElement", {
      configurable: true,
      get: () => fullscreenEl,
    });
    const reqFs = vi.fn(() => {
      fullscreenEl = document.querySelector(".kg-canvas-area");
      document.dispatchEvent(new Event("fullscreenchange"));
      return Promise.resolve();
    });
    const exitFs = vi.fn(() => {
      fullscreenEl = null;
      document.dispatchEvent(new Event("fullscreenchange"));
      return Promise.resolve();
    });
    HTMLElement.prototype.requestFullscreen = reqFs;
    document.exitFullscreen = exitFs;

    render(<KnowledgeGraphPanel />);
    await waitFor(() => expect(screen.getByText("Alice")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "Full screen" }));
    expect(reqFs).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Exit full screen" })).toBeInTheDocument(),
    );

    fireEvent.click(screen.getByRole("button", { name: "Exit full screen" }));
    expect(exitFs).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Full screen" })).toBeInTheDocument(),
    );
  });

  it("opens a new window with hash route, mode, seed and copies session credentials", async () => {
    stubFetch();
    sessionStorage.setItem("doktok.session.token", "tok-secret");
    sessionStorage.setItem("doktok.session.user", '{"id":"u1","email":"a@b.c","role":"owner","tenant_id":"t1"}');

    const copied: Record<string, string> = {};
    const fakeWin = {
      sessionStorage: {
        setItem: (k: string, v: string) => {
          copied[k] = v;
        },
      },
      location: { href: "about:blank" },
      focus: vi.fn(),
    };
    const openMock = vi.fn(() => fakeWin as unknown as Window);
    vi.stubGlobal("open", openMock);
    window.open = openMock;

    render(<KnowledgeGraphPanel />);
    await waitFor(() => expect(screen.getByText("Alice")).toBeInTheDocument());
    fireEvent.click(screen.getByText("Alice"));
    await waitFor(() => expect(screen.getByTestId("force-graph")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "Open graph in new window" }));
    expect(openMock).toHaveBeenCalledWith("about:blank", "_blank");
    expect(String(fakeWin.location.href)).toContain("#/kg-window?mode=canvas");
    expect(String(fakeWin.location.href)).toContain("seed=e1");
    expect(copied["doktok.session.token"]).toBe("tok-secret");
    expect(fakeWin.focus).toHaveBeenCalled();
  });

  it("standalone shell hides stats header and New window button, honors initialMode and seed", async () => {
    stubFetch();
    window.location.hash = "#/kg-window?mode=flow&seed=e1";
    render(<KgWindowStandalone />);

    expect(screen.getByText("Knowledge Graph — Explorer")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open in app" })).toHaveAttribute("href", "#/graph");
    expect(screen.queryByRole("button", { name: "Open graph in new window" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Full screen" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Knowledge graph statistics")).not.toBeInTheDocument();

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Flow view" })).toHaveAttribute("aria-pressed", "true"),
    );
    await waitFor(() => expect(screen.getByTestId("kg-flow-svg")).toBeInTheDocument());
  });
});
