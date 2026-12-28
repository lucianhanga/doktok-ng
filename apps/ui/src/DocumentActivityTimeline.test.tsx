import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";

import type { DocumentActivityItem, DocumentActivityPage } from "./api";
import { DocumentActivityTimeline } from "./DocumentActivityTimeline";

function item(partial: Partial<DocumentActivityItem> = {}): DocumentActivityItem {
  return {
    id: "i1",
    category: "access",
    event_type: "document.viewed",
    severity: "info",
    actor: "lucian",
    actor_kind: "user",
    timestamp: new Date().toISOString(),
    summary: "Viewed document",
    phase: "view",
    details: {},
    thread_id: null,
    thread_title: null,
    agent_mode: null,
    page_start: null,
    ...partial,
  };
}

function pageFor(items: DocumentActivityItem[], total = items.length, counts?: Partial<DocumentActivityPage["counts"]>): DocumentActivityPage {
  return {
    items,
    total,
    counts: {
      all: 6,
      processing: 2,
      access: 2,
      edits: 1,
      chat: 1,
      ...counts,
    },
    limit: 50,
    offset: 0,
  };
}

function mockActivity(handler: (url: URL) => DocumentActivityPage | { status: number }) {
  const urls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const raw = typeof input === "string" ? input : input.toString();
      urls.push(raw);
      const url = new URL(raw, "http://localhost");
      const out = handler(url);
      if ("status" in out) {
        return new Response(JSON.stringify({ detail: "boom" }), { status: out.status });
      }
      return new Response(JSON.stringify(out), { status: 200 });
    }),
  );
  return urls;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("DocumentActivityTimeline (#1096)", () => {
  test("filter chip switches category param and resets items with offset 0", async () => {
    const viewItem = item({ id: "v1", summary: "Viewed document" });
    const ocrItem = item({
      id: "p1",
      category: "processing",
      event_type: "feature.completed",
      summary: "OCR completed",
      actor: "worker",
    });
    const urls = mockActivity((url) => {
      const cat = url.searchParams.get("category");
      if (cat === "processing") return pageFor([ocrItem], 2);
      return pageFor([viewItem, ocrItem], 6);
    });

    render(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" />);

    expect(await screen.findByText("Viewed document")).toBeInTheDocument();
    const first = new URL(urls[0], "http://localhost");
    expect(first.pathname).toBe("/api/v1/documents/d1/activity");
    expect(first.searchParams.get("category")).toBe("all");
    expect(first.searchParams.get("offset")).toBe("0");

    fireEvent.click(screen.getByRole("button", { name: /Processing \(2\)/ }));

    await waitFor(() =>
      expect(screen.queryByText("Viewed document")).not.toBeInTheDocument(),
    );
    expect(await screen.findByText("OCR completed")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Processing \(2\)/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    const catUrls = urls.map((u) => new URL(u, "http://localhost")).filter((u) => u.searchParams.get("category") === "processing");
    expect(catUrls.length).toBe(1);
    expect(catUrls[0].searchParams.get("offset")).toBe("0");
  });

  test("metadata update shows field change text and expands to details", async () => {
    mockActivity(() =>
      pageFor([
        item({
          id: "m1",
          category: "edits",
          event_type: "document.metadata_updated",
          summary: "Metadata updated: location",
          details: {
            fields: ["location"],
            changes: { location: { old: "Augsburg", new: "München" } },
          },
        }),
      ]),
    );
    render(<DocumentActivityTimeline documentId="d1" mode="simple" variant="spine" />);
    const row = await screen.findByRole("button", { name: /Metadata updated/ });
    expect(row.textContent).toContain("location: Augsburg → München");
    fireEvent.click(row);
    expect(row).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Changes")).toBeInTheDocument();
  });

  test("chat citation shows mode/thread and expands to snippet, page and Open chat link", async () => {
    mockActivity(() =>
      pageFor([
        item({
          id: "c1",
          category: "chat",
          event_type: "chat.citation",
          summary: "",
          actor: "lucian",
          details: { snippet: "Kennzeichen B-XY 1234", score_label: "high" },
          thread_id: "thr-42",
          thread_title: "Finding Lucian's registration",
          agent_mode: "Deep",
          page_start: 2,
        }),
      ]),
    );
    render(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" />);
    const row = await screen.findByRole("button", { name: /Used in chat · Deep/ });
    expect(row.textContent).toContain("Finding Lucian's registration");
    fireEvent.click(row);
    expect(await screen.findByText("Kennzeichen B-XY 1234")).toBeInTheDocument();
    expect(screen.getByText("p. 2")).toBeInTheDocument();
    expect(screen.getAllByText("Finding Lucian's registration").length).toBeGreaterThan(0);
    expect(screen.getByRole("link", { name: "Open chat ↗" })).toHaveAttribute(
      "href",
      "#/chat?thread=thr-42",
    );
  });

  test("Load more fetches next offset in Simple (limit 20) and appends without duplicates", async () => {
    const firstBatch = Array.from({ length: 20 }, (_, i) =>
      item({ id: `ev-${i + 1}`, summary: `Event ${i + 1}`, event_type: `custom.event${i + 1}` }),
    );
    const secondBatch = [
      ...firstBatch.slice(18),
      ...Array.from({ length: 5 }, (_, i) =>
        item({ id: `ev-${i + 21}`, summary: `Event ${i + 21}`, event_type: `custom.event${i + 21}` }),
      ),
    ];
    const urls = mockActivity((url) => {
      const offset = Number(url.searchParams.get("offset"));
      return offset === 0 ? pageFor(firstBatch, 25) : pageFor(secondBatch, 25);
    });

    const { container } = render(
      <DocumentActivityTimeline documentId="d1" mode="simple" variant="spine" />,
    );
    await screen.findByText(/Event 1\b/);
    expect(container.querySelectorAll(".dv-act-item")).toHaveLength(20);

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() =>
      expect(container.querySelectorAll(".dv-act-item")).toHaveLength(25),
    );
    expect(screen.getByText(/Event 25\b/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();

    const parsed = urls.map((u) => new URL(u, "http://localhost"));
    expect(parsed[0].searchParams.get("limit")).toBe("20");
    expect(parsed[1].searchParams.get("offset")).toBe("20");
    expect(parsed[1].searchParams.get("limit")).toBe("20");
  });

  test("empty state renders cleanly", async () => {
    mockActivity(() => pageFor([], 0, { all: 0 }));
    render(<DocumentActivityTimeline documentId="d1" mode="simple" variant="spine" />);
    expect(await screen.findByText("No activity for this filter")).toBeInTheDocument();
  });

  test("error state shows alert and Retry button refetches successfully", async () => {
    let fail = true;
    mockActivity(() => (fail ? { status: 500 } : pageFor([item({ summary: "Recovered event" })])));
    render(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" />);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText(/Recovered event/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("dayGroups variant opens Today by default and Yesterday on click", async () => {
    const yest = new Date();
    yest.setDate(yest.getDate() - 1);
    yest.setHours(12, 0, 0, 0);
    mockActivity(() =>
      pageFor([
        item({ id: "today-ev", summary: "Today event" }),
        item({ id: "yest-ev", summary: "Yesterday event", timestamp: yest.toISOString() }),
      ]),
    );
    render(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="dayGroups" />);
    expect(await screen.findByText(/Today event/)).toBeInTheDocument();
    expect(screen.queryByText(/Yesterday event/)).not.toBeInTheDocument();

    const yHead = screen.getByRole("button", { name: /Yesterday \(1\)/ });
    expect(yHead).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(yHead);
    expect(yHead).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Yesterday event/)).toBeInTheDocument();
  });

  test("text filter input narrows loaded items live", async () => {
    mockActivity(() =>
      pageFor([
        item({ id: "1", summary: "Rotated 90 degrees", event_type: "document.rotated" }),
        item({ id: "2", summary: "Downloaded PDF", event_type: "document.downloaded" }),
      ]),
    );
    render(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" />);
    await screen.findByText(/Rotated 90 degrees/);
    fireEvent.change(screen.getByLabelText("Filter activity text"), { target: { value: "downloaded" } });
    expect(screen.queryByText(/Rotated 90 degrees/)).not.toBeInTheDocument();
    expect(screen.getByText(/Downloaded PDF/)).toBeInTheDocument();
  });
});

describe("DocumentActivityTimeline refetch & race guards (#1224)", () => {
  test("active false→true transition refetches first page once without refetching on deactivation", async () => {
    let version = 1;
    const urls = mockActivity(() => pageFor([item({ id: `v${version}`, summary: `Version ${version}` })], 1));

    const { rerender } = render(
      <DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" active={false} />,
    );
    expect(await screen.findByText(/Version 1/)).toBeInTheDocument();
    expect(urls.length).toBe(1);

    version = 2;
    rerender(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" active={false} />);
    expect(urls.length).toBe(1);

    rerender(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" active={true} />);
    expect(await screen.findByText(/Version 2/)).toBeInTheDocument();
    expect(urls.length).toBe(2);

    rerender(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" active={false} />);
    expect(urls.length).toBe(2);
  });

  test("refreshNonce change reloads current filter with offset 0", async () => {
    let extra = false;
    const urls = mockActivity((url) => {
      const cat = url.searchParams.get("category");
      const rows = [
        item({
          id: extra ? `e-${cat}-new` : `e-${cat}-old`,
          category: cat === "edits" ? "edits" : "access",
          summary: extra ? `Fresh ${cat}` : `Stale ${cat}`,
        }),
      ];
      return pageFor(rows, 1);
    });

    const { rerender } = render(
      <DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" refreshNonce={0} />,
    );
    expect(await screen.findByText(/Stale all/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Edits/ }));
    expect(await screen.findByText(/Stale edits/)).toBeInTheDocument();
    const countBefore = urls.length;

    extra = true;
    rerender(
      <DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" refreshNonce={1} />,
    );
    expect(await screen.findByText(/Fresh edits/)).toBeInTheDocument();
    expect(urls.length).toBe(countBefore + 1);
    const last = new URL(urls[urls.length - 1], "http://localhost");
    expect(last.searchParams.get("category")).toBe("edits");
    expect(last.searchParams.get("offset")).toBe("0");
  });

  test("late loadMore resolving after category switch is ignored (items, total, counts, no error)", async () => {
    const allFirst = Array.from({ length: 50 }, (_, i) =>
      item({ id: `all-${i}`, summary: `All summary ${i}`, category: "access" }),
    );
    let resolveLate: ((value: DocumentActivityPage) => void) | undefined;
    const latePage = pageFor(
      [item({ id: "stale-more", summary: "Stale loadMore row", category: "access" })],
      500,
      { all: 500, edits: 99 },
    );

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = new URL(String(input), "http://localhost");
        const cat = url.searchParams.get("category");
        const offset = Number(url.searchParams.get("offset") ?? "0");
        if (cat === "all" && offset > 0) {
          return new Promise<Response>((resolve) => {
            resolveLate = (value) => resolve(new Response(JSON.stringify(value), { status: 200 }));
          });
        }
        if (cat === "edits") {
          return Promise.resolve(
            new Response(
              JSON.stringify(
                pageFor(
                  [item({ id: "edit-1", summary: "Edits only row", category: "edits" })],
                  1,
                  { all: 500, edits: 1 },
                ),
              ),
              { status: 200 },
            ),
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify(pageFor(allFirst, 500, { all: 500 })), { status: 200 }),
        );
      }),
    );

    render(<DocumentActivityTimeline documentId="d1" mode="advanced" variant="spine" />);
    expect(await screen.findByText(/All summary 0\b/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    fireEvent.click(screen.getByRole("button", { name: /Edits \(1\)/ }));
    expect(await screen.findByText(/Edits only row/)).toBeInTheDocument();

    // Late All loadMore page resolves after Edits is already displayed (possibly rejecting on abort).
    await act(async () => {
      resolveLate?.(latePage);
    });

    expect(screen.getByText(/Edits only row/)).toBeInTheDocument();
    expect(screen.queryByText(/Stale loadMore row/)).not.toBeInTheDocument();
    expect(screen.queryByText(/All summary/)).not.toBeInTheDocument();
    // total stayed 1 (items.length 1 >= total 1 -> Load more hidden); stale total 500 would show it.
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Edits \(1\)/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
