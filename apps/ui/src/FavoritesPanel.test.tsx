import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { FavoritesPanel } from "./FavoritesPanel";
import {
  bucketPrefsStorageKey,
  updateFavoriteBucketDocs,
  type FavoriteBucket,
} from "./chatBucketPrefs";

const SEED_FAVS: FavoriteBucket[] = [
  { key: "f1", title: "Driver licences", docIds: ["d1", "d2"], good: true, createdAt: Date.now() - 3600e3 },
  { key: "f2", title: "Passports", docIds: ["d3"], good: false, createdAt: Date.now() - 3 * 86400e3 },
];

function seedStore(favs = SEED_FAVS) {
  localStorage.setItem(
    bucketPrefsStorageKey(),
    JSON.stringify({ good: {}, favorites: favs }),
  );
  localStorage.setItem(`${bucketPrefsStorageKey()}.migrated`, "1");
}

function stubFetch() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/preferences")) {
        return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
      }
      if (url.includes("/api/v1/documents/favorites/ids")) {
        return new Response(JSON.stringify({ document_ids: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/documents/favorites")) {
        return new Response(JSON.stringify({ items: [], total: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/thumbnail")) {
        return new Response("none", { status: 404 });
      }
      if (url.endsWith("/api/v1/documents") || url.includes("/api/v1/documents?")) {
        return new Response(
          JSON.stringify({
            items: [
              { id: "d9", title: "Extra certificate", original_filename: "extra.pdf" },
            ],
            total: 1,
            next_cursor: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      const m = url.match(/\/api\/v1\/documents\/([^/?]+)$/);
      if (m) {
        const id = decodeURIComponent(m[1]);
        const names: Record<string, [string, string]> = {
          d1: ["Licence card A", "a.pdf"],
          d2: ["Licence card B", "b.pdf"],
          d3: ["Passport booklet", "c.pdf"],
        };
        const [title, fn] = names[id] ?? ["Doc " + id, id + ".pdf"];
        return new Response(JSON.stringify({ id, title, original_filename: fn }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 200 });
    }),
  );
}

async function renderPanel(mode: "simple" | "advanced", onOpen?: (id: string) => void) {
  const utils = render(<FavoritesPanel mode={mode} onOpenDocument={onOpen} />);
  await act(async () => {
    await new Promise((r) => setTimeout(r, 5));
  });
  return utils;
}

beforeEach(() => {
  localStorage.clear();
  stubFetch();
});
afterEach(() => {
  vi.unstubAllGlobals();
});

test("laptop B1 split: select, inline rename, per-doc remove Undo and favorite remove Undo", async () => {
  seedStore();
  const onOpen = vi.fn();
  const { container } = await renderPanel("advanced", onOpen);
  const desktop = container.querySelector(".fav-desktop-split") as HTMLElement;
  expect(desktop).not.toBeNull();
  const d = within(desktop);

  expect(await d.findByText("Driver licences", { selector: ".fav-d-title" })).toBeInTheDocument();
  // Select second master row
  fireEvent.click(d.getByRole("button", { name: /Passports/ }));
  expect(d.getByRole("heading", { name: "Passports" })).toBeInTheDocument();

  // Rename inline
  fireEvent.click(d.getByRole("button", { name: "Rename favorite" }));
  const input = d.getByRole("textbox", { name: "Favorite name" });
  fireEvent.change(input, { target: { value: "Passports & IDs" } });
  fireEvent.submit(input.closest("form")!);
  expect(d.getByRole("heading", { name: "Passports & IDs" })).toBeInTheDocument();

  // Remove single doc from bucket and Undo
  await d.findByText("c.pdf");
  fireEvent.click(d.getByRole("button", { name: "Remove c.pdf from bucket" }));
  expect(d.queryByRole("button", { name: "Remove c.pdf from bucket" })).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
  expect(await d.findByRole("button", { name: "Remove c.pdf from bucket" })).toBeInTheDocument();

  // Remove favorite and Undo
  fireEvent.click(d.getByRole("button", { name: "Remove favorite" }));
  expect(d.queryByRole("heading", { name: "Passports & IDs" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(d.getByRole("heading", { name: "Passports & IDs" })).toBeInTheDocument();
});

test("Advanced + Add docs picker adds selected document and Undo removes it", async () => {
  seedStore();
  const { container } = await renderPanel("advanced");
  const desktop = within(container.querySelector(".fav-desktop-split") as HTMLElement);
  fireEvent.click(desktop.getByRole("button", { name: "+ Add docs" }));
  const dialog = await screen.findByRole("dialog", { name: "Add documents to bucket" });
  const card = await within(dialog).findByRole("button", { name: /extra\.pdf/ });
  fireEvent.click(card);
  fireEvent.click(within(dialog).getByRole("button", { name: "Add selected (1)" }));
  expect(await screen.findByText(/Added 1 document/)).toBeInTheDocument();
  const stored = JSON.parse(localStorage.getItem(bucketPrefsStorageKey()) || "{}") as {
    favorites: FavoriteBucket[];
  };
  expect(stored.favorites.find((f) => f.key === "f1")?.docIds).toContain("d9");
});

test("Simple mode hides per-doc remove and Add docs controls but keeps unstar", async () => {
  seedStore();
  const { container } = await renderPanel("simple");
  const desktop = within(container.querySelector(".fav-desktop-split") as HTMLElement);
  expect(desktop.queryByRole("button", { name: "+ Add docs" })).toBeNull();
  expect(desktop.queryByRole("button", { name: /from bucket/ })).toBeNull();
  expect(desktop.getByRole("button", { name: "Remove favorite" })).toBeInTheDocument();
});

test("phone E5 feed: date groups, inline expand, Open full view with back, star remove Undo", async () => {
  seedStore();
  const { container } = await renderPanel("simple");
  let feed = container.querySelector(".fav-mobile-feed") as HTMLElement;
  expect(feed).not.toBeNull();
  const f0 = within(feed);
  expect(f0.getByText("Today")).toBeInTheDocument();
  expect(f0.getByText("This week")).toBeInTheDocument();

  // Initially collapsed (no Remove text in expanded area / Open full view)
  expect(f0.queryByRole("button", { name: "Open full view" })).toBeNull();
  fireEvent.click(f0.getByRole("button", { name: "Driver licences" }));
  const openLink = f0.getByRole("button", { name: "Open full view" });
  expect(openLink).toBeInTheDocument();

  // Open full view and go back
  fireEvent.click(openLink);
  const page = screen.getByRole("region", { name: "Favorites bucket" });
  expect(within(page).getByRole("heading", { name: "Driver licences" })).toBeInTheDocument();
  fireEvent.click(within(page).getByRole("button", { name: "‹ Favorites" }));
  expect(screen.queryByRole("region", { name: "Favorites bucket" })).toBeNull();

  // Re-query fresh DOM after full-page switch, then unstar via star icon and Undo
  feed = container.querySelector(".fav-mobile-feed") as HTMLElement;
  const f = within(feed);
  fireEvent.click(f.getByRole("button", { name: "Remove Driver licences from Favorites" }));
  expect(f.queryByText("Driver licences")).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
  expect(f.getByText("Driver licences")).toBeInTheDocument();
});


test("Favorites view shows clamped description, Show full answer toggle and Edit description (#1109)", async () => {
  const longAnswer = "Viviana became a German citizen on 14 March 2019 [1]. ".repeat(8).trim();
  seedStore([
    { key: "f1", title: "Citizenship", docIds: ["d1"], description: longAnswer, good: false, createdAt: Date.now() },
  ]);
  const { container } = await renderPanel("advanced");
  const desktop = within(container.querySelector(".fav-desktop-split") as HTMLElement);
  expect(desktop.getByRole("button", { name: "Show full answer" })).toBeInTheDocument();
  fireEvent.click(desktop.getByRole("button", { name: "Show full answer" }));
  expect(desktop.getByRole("button", { name: "Show less" })).toBeInTheDocument();

  fireEvent.click(desktop.getByRole("button", { name: "Edit description" }));
  const ta = desktop.getByRole("textbox", { name: "Favorite description" });
  fireEvent.change(ta, { target: { value: "Shortened description" } });
  fireEvent.submit(ta.closest("form")!);
  expect(desktop.getByText("Shortened description")).toBeInTheDocument();
  const raw = JSON.parse(localStorage.getItem(bucketPrefsStorageKey()) || "{}") as { favorites: FavoriteBucket[] };
  expect(raw.favorites[0].description).toBe("Shortened description");
});

test("summary promises shared across ids changes so titles resolve without duplicate fetches (#1227)", async () => {
  seedStore([
    { key: "f-race", title: "Race docs", docIds: ["ra1", "rb1"], good: true, createdAt: Date.now() },
  ]);
  const resolvers = new Map<string, (r: Response) => void>();
  const fetchCounts = new Map<string, number>();
  const meta: Record<string, [string, string]> = {
    ra1: ["Alpha title", "alpha.pdf"],
    rb1: ["Beta title", "beta.pdf"],
    rc1: ["Gamma title", "gamma.pdf"],
  };
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/preferences")) {
        return Promise.resolve(new Response("{}", { status: 200 }));
      }
      if (url.includes("/api/v1/documents/favorites")) {
        return Promise.resolve(new Response(JSON.stringify({ items: [], total: 0 }), { status: 200 }));
      }
      if (url.includes("/thumbnail")) {
        return Promise.resolve(new Response("none", { status: 404 }));
      }
      const m = url.match(/\/api\/v1\/documents\/([^/?]+)$/);
      if (m) {
        const id = decodeURIComponent(m[1]);
        if (id in meta) {
          fetchCounts.set(id, (fetchCounts.get(id) ?? 0) + 1);
          return new Promise<Response>((resolve) => {
            resolvers.set(id, resolve);
          });
        }
      }
      return Promise.resolve(new Response("{}", { status: 200 }));
    }),
  );

  render(<FavoritesPanel mode="advanced" />);
  await act(async () => {
    await new Promise((r) => setTimeout(r, 5));
  });
  expect(resolvers.has("ra1")).toBe(true);
  expect(resolvers.has("rb1")).toBe(true);

  // ids change from [ra1, rb1] to [rb1, rc1] before the first fetches resolve.
  act(() => {
    updateFavoriteBucketDocs("f-race", ["rb1", "rc1"]);
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 5));
  });
  expect(resolvers.has("rc1")).toBe(true);

  await act(async () => {
    for (const id of ["ra1", "rb1", "rc1"]) {
      const [title, fn] = meta[id];
      resolvers.get(id)!(new Response(
        JSON.stringify({ id, title, original_filename: fn, ingested_at: "2026-12-01T00:00:00Z", status: "active" }),
        { status: 200 },
      ));
    }
    await new Promise((r) => setTimeout(r, 10));
  });

  await screen.findByText("beta.pdf");
  expect(screen.getByText("gamma.pdf")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Open Beta title" })).toBeInTheDocument();
  expect(screen.queryByText(/^rb1$/)).toBeNull();
  expect(fetchCounts.get("rb1")).toBe(1);
  expect(fetchCounts.get("ra1")).toBe(1);
  expect(fetchCounts.get("rc1")).toBe(1);
});


test("Single-document favorites from server render directly and support unstar + Undo (#1371)", async () => {
  seedStore([]);
  let serverItems = [
    { id: "doc-fav-1", title: "Driver license", original_filename: "license.pdf", status: "active", ingested_at: "2026-12-20T10:00:00Z" },
    { id: "doc-fav-2", title: "Insurance policy", original_filename: "policy.pdf", status: "active", ingested_at: "2026-12-21T10:00:00Z" },
  ];
  const bulkBodies: { document_ids: string[]; favorite: boolean }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      const json = (v: unknown) => new Response(JSON.stringify(v), { status: 200, headers: { "Content-Type": "application/json" } });
      if (url.includes("/api/v1/preferences")) return json({});
      if (url.includes("/thumbnail")) return new Response("none", { status: 404 });
      if (url.includes("/api/v1/documents/favorites/ids")) return json({ document_ids: serverItems.map((d) => d.id) });
      if (url.includes("/api/v1/documents/favorites:bulk")) {
        const body = JSON.parse(String(init?.body)) as { document_ids: string[]; favorite: boolean };
        bulkBodies.push(body);
        serverItems = body.favorite
          ? [...serverItems, { id: body.document_ids[0], title: "Driver license", original_filename: "license.pdf", status: "active", ingested_at: "2026-12-20T10:00:00Z" }].filter((v, i, a) => a.findIndex((x) => x.id === v.id) === i)
          : serverItems.filter((d) => !body.document_ids.includes(d.id));
        return json({ updated: body.document_ids.length });
      }
      if (url.includes("/api/v1/documents/favorites")) return json({ items: serverItems, total: serverItems.length });
      if (url.includes("/api/v1/documents/")) return json({ id: "x", title: "x", original_filename: "x.pdf" });
      if (method === "GET" && url.endsWith("/api/v1/documents")) return json({ items: [], total: 0 });
      return json({});
    }),
  );

  const onOpen = vi.fn();
  render(<FavoritesPanel mode="simple" onOpenDocument={onOpen} />);
  const section = await screen.findByRole("region", { name: "Favorite documents" });
  const sw = within(section);
  expect(await sw.findByText("Driver license")).toBeInTheDocument();
  expect(sw.getByText("Insurance policy")).toBeInTheDocument();
  expect(screen.queryByText("No favorites to show")).toBeNull();

  fireEvent.click(sw.getByRole("button", { name: "Open Driver license" }));
  expect(onOpen).toHaveBeenCalledWith("doc-fav-1");

  const filter = screen.getByRole("textbox", { name: "Filter favorites" });
  fireEvent.change(filter, { target: { value: "policy" } });
  expect(sw.queryByText("Driver license")).toBeNull();
  expect(sw.getByText("Insurance policy")).toBeInTheDocument();
  fireEvent.change(filter, { target: { value: "" } });

  fireEvent.click(sw.getByRole("button", { name: "Remove Driver license from favorites" }));
  expect(bulkBodies[0]).toEqual({ document_ids: ["doc-fav-1"], favorite: false });
  await within(await screen.findByRole("region", { name: "Favorite documents" })).findByText("Insurance policy");
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  expect(screen.queryByRole("region", { name: "Favorite documents" }) && within(screen.getByRole("region", { name: "Favorite documents" })).queryByText("Driver license")).toBeNull();

  fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
  await within(await screen.findByRole("region", { name: "Favorite documents" })).findByText("Driver license");
  expect(bulkBodies.some((b) => b.favorite === true && b.document_ids.includes("doc-fav-1"))).toBe(true);
});

test("Single-document favorites render alongside chat buckets (#1371)", async () => {
  seedStore(SEED_FAVS);
  const baseStub = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/v1/documents/favorites") && !url.includes("bulk")) {
        return new Response(JSON.stringify({
          items: [{ id: "solo1", title: "Solo favourite doc", original_filename: "solo.pdf", status: "active" }],
          total: 1,
        }), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      return (baseStub as typeof fetch)(input, init);
    }),
  );
  const { container } = render(<FavoritesPanel mode="advanced" />);
  expect(await within(await screen.findByRole("region", { name: "Favorite documents" })).findByText("Solo favourite doc")).toBeInTheDocument();
  expect(container.querySelector(".fav-desktop-split")).not.toBeNull();
});
