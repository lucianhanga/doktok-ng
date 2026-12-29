import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import App from "./App";
import type { SearchGroup } from "./searchAst";
import { _resetResolutionScheduleForTests } from "./resolutionSchedule";

vi.mock("./ChatPanel", () => ({ ChatPanel: () => <div data-testid="chat-panel-stub" /> }));
vi.mock("./DocumentsPanel", () => ({
  DocumentsPanel: () => <div data-testid="documents-panel-stub">Documents view</div>,
}));

vi.mock("./OverviewPanel", () => ({
  OverviewPanel: ({ onOpenSearch }: { onOpenSearch?: () => void }) => (
    <div>
      <h3>Overview</h3>
      <button type="button" onClick={onOpenSearch}>
        Search tile
      </button>
    </div>
  ),
}));

const savedAst: SearchGroup = {
  kind: "group",
  id: "root",
  combinator: "and",
  not: false,
  children: [
    { kind: "rule", id: "r1", field: "title", operator: "contains", value: "Lucian" },
    {
      kind: "group",
      id: "g1",
      combinator: "or",
      not: true,
      children: [
        { kind: "rule", id: "r2", field: "title", operator: "contains", value: "daniel" },
        { kind: "rule", id: "r3", field: "title", operator: "contains", value: "viviana" },
      ],
    },
  ],
};

function stubFetch() {
  const queryCalls: Array<{ ast: SearchGroup; record: boolean }> = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/health")) {
      return new Response(
        JSON.stringify({ status: "ok", service: "doktok-ng-backend", version: "t", environment: "test" }),
        { status: 200 },
      );
    }
    if (url.includes("/api/v1/search/query")) {
      const parsed = JSON.parse(String(init?.body || "{}")) as {
        ast: SearchGroup;
        record?: boolean;
      };
      queryCalls.push({ ast: parsed.ast, record: Boolean(parsed.record) });
      return new Response(JSON.stringify({ items: [], total: 0, elapsed_ms: 4 }), { status: 200 });
    }
    if (url.includes("/api/v1/me/history")) {
      return new Response(
        JSON.stringify({
          searches: [
            {
              id: "s-bool",
              query: 'title:"Lucian" AND NOT (title:"daniel" OR title:"viviana")',
              filters: { kind: "boolean_query", ast: savedAst },
              result_count: 2,
              created_at: new Date().toISOString(),
            },
          ],
          recent_documents: [],
          recent_threads: [],
        }),
        { status: 200 },
      );
    }
    if (url.includes("/resolution/status")) {
      return new Response(JSON.stringify({ running: false }), { status: 200 });
    }
    return new Response("[]", { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return { queryCalls, fetchMock };
}

afterEach(() => {
  _resetResolutionScheduleForTests();
  sessionStorage.clear();
  localStorage.clear();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

test("Overview Search tile navigates to #/search and renders ConversationalSearchPanel", async () => {
  stubFetch();
  window.location.hash = "#/overview";
  render(<App />);

  await userEvent.click(await screen.findByRole("button", { name: "Search tile" }));
  await waitFor(() => expect(window.location.hash).toBe("#/search"));
  expect(await screen.findByRole("heading", { name: "Search" })).toBeInTheDocument();
  expect(screen.getByText("Start with a phrase or a starter query")).toBeInTheDocument();
});

test("cold-start #/search renders Search panel on initial mount", async () => {
  stubFetch();
  window.location.hash = "#/search";
  render(<App />);
  expect(await screen.findByRole("heading", { name: "Search" })).toBeInTheDocument();
  expect(screen.getByTestId("cs-formula-bar")).toHaveTextContent("*");
});

test("cold-start #/history renders History and unknown hash falls back to Overview", async () => {
  stubFetch();
  window.location.hash = "#/history";
  render(<App />);
  expect(await screen.findByRole("heading", { name: "History" })).toBeInTheDocument();
});

test("unknown hash on cold start falls back safely to Overview", async () => {
  stubFetch();
  window.location.hash = "#/no-such-section";
  render(<App />);
  expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
});

test("History boolean_query re-run restores exact AST in Search with record:false", async () => {
  const { queryCalls } = stubFetch();
  window.location.hash = "#/history";
  render(<App />);

  const rerunBtn = await screen.findByTitle("Re-run this search");
  await userEvent.click(rerunBtn);

  await waitFor(() => expect(window.location.hash).toBe("#/search"));
  expect(await screen.findByRole("heading", { name: "Search" })).toBeInTheDocument();
  await waitFor(() => expect(queryCalls.length).toBeGreaterThanOrEqual(1));
  const call = queryCalls[queryCalls.length - 1];
  expect(call.record).toBe(false);
  expect(call.ast).toEqual(savedAst);
  expect(screen.getByTestId("cs-formula-bar")).toHaveTextContent(
    'title:"Lucian" AND NOT (title:"daniel" OR title:"viviana")',
  );
});

test("History legacy plain-string search still navigates to Documents (non-regression)", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/me/history")) {
        return new Response(
          JSON.stringify({
            searches: [
              {
                id: "s-plain",
                query: "quarterly invoice",
                filters: { category: "invoice" },
                result_count: 1,
                created_at: new Date().toISOString(),
              },
            ],
            recent_documents: [],
            recent_threads: [],
          }),
          { status: 200 },
        );
      }
      if (url.includes("/health")) return new Response(JSON.stringify({ status: "ok" }), { status: 200 });
      return new Response(JSON.stringify({ items: [], total: 0 }), { status: 200 });
    }),
  );
  window.location.hash = "#/history";
  render(<App />);
  await userEvent.click(await screen.findByTitle("Re-run this search"));
  await waitFor(() =>
    expect(window.location.hash.startsWith("#/documents?")).toBe(true),
  );
  expect(await screen.findByTestId("documents-panel-stub")).toBeInTheDocument();
});
