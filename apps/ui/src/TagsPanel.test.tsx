import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { TagsPanel } from "./TagsPanel";

const TAG1 = {
  id: "t1",
  tenant_id: "t1",
  name: "Rome Trip",
  normalized: "rome trip",
  description: "the trip",
  color: "teal",
  status: "active",
  merged_into: null,
  scope: "tenant",
  owner_user_id: null,
  created_at: "2026-07-21T00:00:00Z",
  updated_at: null,
  document_count: 3,
};
const TAG2 = {
  ...TAG1,
  id: "t2",
  name: "Receipts",
  normalized: "receipts",
  description: "",
  color: "amber",
  document_count: 0,
};
const TAG3 = { ...TAG1, id: "t3", name: "Travel 2026", normalized: "travel 2026", document_count: 2 };

const DOC1 = {
  id: "d1",
  original_filename: "0000001.pdf",
  detected_mime: "application/pdf",
  title: "Rome Hotel",
  status: "active",
  created_at: "2026-07-21T00:00:00Z",
  document_date: "2026-07-01",
  metadata: {},
};
const DOC2 = { ...DOC1, id: "d2", original_filename: "0000002.pdf", title: "Flight Rome" };

function mockFetchTags(opts: {
  list?: unknown[];
  createResponders?: Array<() => Response>;
  deleteResponders?: Array<() => Response>;
}) {
  const calls: { url: string; method: string; body?: string }[] = [];
  const createResponders = [...(opts.createResponders ?? [])];
  const deleteResponders = [...(opts.deleteResponders ?? [])];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body as string | undefined });

      if (url.startsWith("/api/v1/tags") && method === "GET" && !url.includes("/documents")) {
        return new Response(JSON.stringify(opts.list ?? []), { status: 200 });
      }
      if (url === "/api/v1/tags" && method === "POST") {
        const respond = createResponders.shift();
        return respond
          ? respond()
          : new Response(
              JSON.stringify({ ...TAG1, id: "restored-1", name: JSON.parse(init!.body as string).name }),
              { status: 201 },
            );
      }
      if (url.includes("/merge") && method === "POST") return new Response(null, { status: 204 });
      if (url.startsWith("/api/v1/tags/") && method === "PATCH") {
        return new Response(JSON.stringify({ ...TAG1, ...JSON.parse(init!.body as string) }), { status: 200 });
      }
      if (url.startsWith("/api/v1/tags/") && method === "DELETE") {
        const respond = deleteResponders.shift();
        return respond ? respond() : new Response(null, { status: 204 });
      }
      if (url.includes("/documents/ids")) {
        return new Response(JSON.stringify({ ids: ["d1", "d2", "d3"], total: 3, truncated: false }), { status: 200 });
      }
      if (url.includes("/tags:bulk") && method === "POST") {
        return new Response(JSON.stringify({ updated: 2 }), { status: 200 });
      }
      if (url.match(/\/api\/v1\/documents\/[^/]+\/tags\/[^/]+$/) && method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      if (url.startsWith("/api/v1/documents")) {
        return new Response(JSON.stringify({ items: [DOC1, DOC2], total: 2, next_cursor: null, tags: { d1: [{ id: "t1", name: "Rome Trip", color: "teal" }], d2: [{ id: "t2", name: "Receipts", color: "amber" }] } }), { status: 200 });
      }
      return new Response("{}", { status: 404 });
    }),
  );
  return calls;
}

const conflict = (detail: unknown, status = 409) => new Response(JSON.stringify({ detail }), { status });

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
});

test("rail lists tags with counts and selecting one loads matching documents with List/Thumbnails toggle", async () => {
  mockFetchTags({ list: [TAG1, TAG2] });
  render(<TagsPanel mode="advanced" onOpenDocument={vi.fn()} />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rome Trip" }));
  await waitFor(() => expect(screen.getByText("the trip")).toBeInTheDocument());
  await waitFor(() => expect(screen.getByText("Rome Hotel")).toBeInTheDocument());
  expect(screen.getByRole("button", { name: "List" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Thumbnails" }));
  await waitFor(() => expect(screen.getAllByRole("button", { name: /Open Rome Hotel/ }).length).toBe(1));
  const badges = Array.from(document.querySelectorAll(".tsp-tile-img .thumb-tstack")).map((el) => el.textContent);
  expect(badges.some((b) => b?.includes("Rome Trip"))).toBe(true);
  expect(badges.some((b) => b?.includes("Receipts"))).toBe(true);
});

test("multi-select combines tags with Any (OR) and All (AND) queries", async () => {
  const calls = mockFetchTags({ list: [TAG1, TAG3] });
  render(<TagsPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rome Trip" }));
  fireEvent.click(screen.getByRole("button", { name: "Travel 2026" }));
  await waitFor(() => expect(calls.some((c) => c.url.includes("tag=t1") && c.url.includes("tag=t3"))).toBe(true));
  fireEvent.click(screen.getByRole("button", { name: "All (AND)" }));
  await waitFor(() => expect(calls.some((c) => c.url.includes("tag_match=all"))).toBe(true));
});

test("empty state offers New tag", async () => {
  mockFetchTags({ list: [] });
  render(<TagsPanel />);
  await waitFor(() => expect(screen.getByText(/No tags yet/)).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "New tag" }));
  expect(await screen.findByLabelText("Tag name")).toBeInTheDocument();
});

test("create flow with near-miss warning and create-anyway retry", async () => {
  const calls = mockFetchTags({
    list: [TAG1],
    createResponders: [
      () => conflict({ code: "similar", similar: [{ id: "t1", name: "Rome Trip" }] }),
    ],
  });
  render(<TagsPanel />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "New tag" }));
  fireEvent.change(screen.getByLabelText("Tag name"), { target: { value: "Trip Rome" } });
  fireEvent.click(screen.getByRole("radio", { name: "color teal" }));
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  await waitFor(() => expect(screen.getByText(/Similar tags exist: Rome Trip/)).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Create anyway" }));
  await waitFor(() => expect(screen.queryByLabelText("Tag name")).not.toBeInTheDocument());
  const posts = calls.filter((c) => c.method === "POST" && c.url === "/api/v1/tags");
  expect(JSON.parse(posts[0].body!).allow_similar).toBe(false);
  expect(JSON.parse(posts[1].body!).allow_similar).toBe(true);
});

test("exact duplicate warning blocks creation without retry", async () => {
  mockFetchTags({
    list: [TAG1],
    createResponders: [() => conflict({ code: "duplicate", existing: { id: "t1", name: "Rome Trip" } })],
  });
  render(<TagsPanel />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "New tag" }));
  fireEvent.change(screen.getByLabelText("Tag name"), { target: { value: "rome trip" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(screen.getByText(/already exists/)).toBeInTheDocument());
  expect(screen.queryByRole("button", { name: "Create anyway" })).not.toBeInTheDocument();
});

test("inline edit patches tag", async () => {
  const calls = mockFetchTags({ list: [TAG1] });
  render(<TagsPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rome Trip" }));
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  fireEvent.change(screen.getByLabelText("Tag name"), { target: { value: "Rome 2026" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(screen.queryByLabelText(/Edit tag/)).not.toBeInTheDocument());
  const patch = calls.find((c) => c.method === "PATCH");
  expect(patch!.url).toContain("/api/v1/tags/t1");
  expect(JSON.parse(patch!.body!)).toEqual({ name: "Rome 2026", description: "the trip", color: "teal" });
});

test("delete confirms in-use count and offers 5s Undo that recreates tag and re-links docs", async () => {
  const calls = mockFetchTags({
    list: [TAG1],
    deleteResponders: [
      () => conflict({ code: "in_use", document_count: 3 }),
      () => new Response(null, { status: 204 }),
    ],
  });
  render(<TagsPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rome Trip" }));
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(within(dialog).getByRole("button", { name: /^Delete$/ }));
  await waitFor(() => expect(screen.getByText(/Used on 3 documents/)).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Delete anyway" }));

  await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  const undoBtn = await screen.findByRole("button", { name: "Undo" });
  fireEvent.click(undoBtn);

  await waitFor(() => {
    const bulk = calls.find((c) => c.method === "POST" && c.url.includes("/tags:bulk"));
    expect(bulk).toBeTruthy();
    const body = JSON.parse(bulk!.body!);
    expect(body.add).toEqual(["restored-1"]);
    expect(body.document_ids).toEqual(["d1", "d2", "d3"]);
  });
});

test("merge flow marks near-duplicate survivor and posts merge", async () => {
  const loser = { ...TAG1, id: "t1", name: "Trip Rome", normalized: "trip rome" };
  const survivor = { ...TAG2, id: "t2", name: "Rome Trip", normalized: "rome trip" };
  const calls: { url: string; method: string; body?: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body as string | undefined });
      if (url === "/api/v1/tags" && method === "GET") return new Response(JSON.stringify([loser, survivor]), { status: 200 });
      if (url.startsWith("/api/v1/documents")) return new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), { status: 200 });
      if (url.endsWith("/merge") && method === "POST") return new Response(null, { status: 204 });
      return new Response("{}", { status: 404 });
    }),
  );
  render(<TagsPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Trip Rome" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Trip Rome" }));
  fireEvent.click(screen.getByRole("button", { name: "Merge" }));
  const dialog = await screen.findByRole("dialog", { name: /Merge tag Trip Rome/ });
  const select = within(dialog).getByLabelText("Surviving tag");
  expect(within(select).getByRole("option", { name: /Rome Trip \(similar\)/ })).toBeInTheDocument();
  fireEvent.change(select, { target: { value: "t2" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Merge" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  const merge = calls.find((c) => c.method === "POST" && c.url.endsWith("/merge"));
  expect(merge!.url).toContain("/api/v1/tags/t1/merge");
  expect(JSON.parse(merge!.body!)).toEqual({ survivor_id: "t2" });
});

test("assign documents directly from Tags view uses bulk endpoint", async () => {
  const calls = mockFetchTags({ list: [TAG1] });
  render(<TagsPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rome Trip" }));
  await waitFor(() => expect(screen.getByText("Rome Hotel")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "+ Assign docs" }));
  const dialog = await screen.findByRole("dialog", { name: "Assign documents" });
  await waitFor(() => expect(within(dialog).getAllByRole("checkbox").length).toBe(2));
  fireEvent.click(within(dialog).getAllByRole("checkbox")[0]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Assign" }));
  await waitFor(() => {
    const bulk = calls.find((c) => c.method === "POST" && c.url.includes("/tags:bulk"));
    expect(bulk).toBeTruthy();
    expect(JSON.parse(bulk!.body!).add).toEqual(["t1"]);
  });
});

test("Open in Documents passes tag preset to parent", async () => {
  mockFetchTags({ list: [TAG1] });
  const onOpen = vi.fn();
  render(<TagsPanel mode="advanced" onOpenDocumentsFilter={onOpen} />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rome Trip" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Open in Documents" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Open in Documents" }));
  expect(onOpen).toHaveBeenCalledWith({ tags: ["t1"], tagMatch: "any" });
});

test("phone Simple mode drills into tag documents and back", async () => {
  const orig = window.matchMedia;
  window.matchMedia = ((q: string) => ({
    matches: q === "(max-width: 640px)",
    media: q,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
  try {
    mockFetchTags({ list: [TAG1, TAG3] });
    render(<TagsPanel mode="simple" />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Rome Trip" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "‹ Tags" })).toBeInTheDocument());
    await waitFor(() => expect(screen.getByText("Rome Hotel")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "‹ Tags" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "‹ Tags" })).toBeNull());
  } finally {
    window.matchMedia = orig;
  }
});

test("thumbnails Option D: badges filter docs on click and Large size shows all stacked without +N", async () => {
  const calls = mockFetchTags({ list: [TAG1, TAG3] });
  render(<TagsPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByRole("button", { name: "Rome Trip" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rome Trip" }));
  await waitFor(() => expect(screen.getByText("Rome Hotel")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Thumbnails" }));
  await waitFor(() => expect(document.querySelector(".tsp-tile-img .thumb-tstack")).not.toBeNull());

  const stack = document.querySelector(".tsp-tile-img .thumb-tstack") as HTMLElement;
  const chip = within(stack).getAllByRole("button", { name: /Filter by tag/ })[0];
  const tagName = chip.textContent || "";
  expect(tagName).toContain("Rome Trip");
  fireEvent.click(chip);
  await waitFor(() =>
    expect(calls.some((c) => c.url.includes("/api/v1/documents?") && c.url.includes("tag=t1"))).toBe(true),
  );

  fireEvent.click(screen.getByRole("button", { name: "Large thumbnails" }));
  await waitFor(() =>
    expect(document.querySelectorAll(".tsp-tile-img .thumb-tstack-all").length).toBeGreaterThan(0),
  );
  for (const st of document.querySelectorAll(".tsp-tile-img .thumb-tstack-all")) {
    expect(st.querySelector(".tbs-more-btn")).toBeNull();
  }
});
