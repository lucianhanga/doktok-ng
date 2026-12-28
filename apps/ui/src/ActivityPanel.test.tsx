import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { ActivityPanel } from "./ActivityPanel";
import type { AuditEvent } from "./api";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

function ev(over: Partial<AuditEvent> & Pick<AuditEvent, "id">): AuditEvent {
  return {
    event_type: "document.activated",
    actor: "worker",
    document_id: "abcdef0123",
    job_id: null,
    timestamp: "2026-06-10T00:00:00Z",
    metadata: {},
    ...over,
  };
}

function mockEvents(events: AuditEvent[]) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(events), { status: 200 })),
  );
}

test("shows empty state with no activity", async () => {
  mockEvents([]);
  render(<ActivityPanel />);
  await waitFor(() => expect(screen.getByText(/No activity yet/i)).toBeInTheDocument());
});

test("renders an activity event with its summary", async () => {
  mockEvents([
    {
      id: "e1",
      event_type: "document.activated",
      actor: "worker",
      document_id: "abcdef0123",
      job_id: "job1",
      timestamp: "2026-06-10T00:00:00Z",
      metadata: { summary: "OCR'd page images; searchable PDF created (1 page(s))" },
    },
  ]);
  render(<ActivityPanel />);
  await waitFor(() => expect(screen.getByText("document.activated")).toBeInTheDocument());
  expect(screen.getByText(/OCR'd page images/)).toBeInTheDocument();
});

test("filters by severity", async () => {
  mockEvents([
    ev({ id: "ok", event_type: "feature.completed", severity: "info", description: "ner done" }),
    ev({ id: "bad", event_type: "feature.failed", severity: "error", description: "ner boom" }),
  ]);
  render(<ActivityPanel />);
  await waitFor(() => expect(screen.getByText("ner done")).toBeInTheDocument());

  fireEvent.change(screen.getByLabelText("Severity"), { target: { value: "error" } });
  expect(screen.queryByText("ner done")).not.toBeInTheDocument();
  expect(screen.getByText("ner boom")).toBeInTheDocument();
});

test("expands a row to reveal detail and opens a document", async () => {
  const onOpen = vi.fn();
  mockEvents([
    ev({
      id: "e1",
      document_id: "doc-123456",
      doc_filename: "invoice.pdf",
      description: "Document activated",
      metadata: { summary: "all good" },
    }),
  ]);
  render(<ActivityPanel onOpenDocument={onOpen} />);
  await waitFor(() => expect(screen.getByText("invoice.pdf")).toBeInTheDocument());

  // Open-document link uses the snapshot filename as its label.
  fireEvent.click(screen.getByRole("button", { name: "invoice.pdf" }));
  expect(onOpen).toHaveBeenCalledWith("doc-123456");

  // Expander reveals the raw detail.
  fireEvent.click(screen.getByRole("button", { name: /expand details/i }));
  const detail = screen.getByText("Raw detail");
  expect(within(detail.closest("details") as HTMLElement).getByText(/all good/)).toBeInTheDocument();
});

test("deleted-document rows render from the snapshot without an open link", async () => {
  const onOpen = vi.fn();
  mockEvents([
    ev({
      id: "d1",
      event_type: "document.deleted",
      document_id: null,
      doc_filename: "gone.pdf",
      severity: "info",
      description: "Deleted by user",
    }),
  ]);
  render(<ActivityPanel onOpenDocument={onOpen} />);
  await waitFor(() => expect(screen.getByText("gone.pdf")).toBeInTheDocument());
  // No document_id -> the filename is plain text, not a clickable link.
  expect(screen.queryByRole("button", { name: "gone.pdf" })).not.toBeInTheDocument();
});

test("remembers filters across remount and Reset restores defaults", async () => {
  mockEvents([
    ev({ id: "ok", event_type: "feature.completed", severity: "info", description: "ner done" }),
    ev({ id: "bad", event_type: "feature.failed", severity: "error", description: "ner boom" }),
  ]);
  const first = render(<ActivityPanel />);
  await waitFor(() => expect(screen.getByText("ner done")).toBeInTheDocument());
  fireEvent.change(screen.getByLabelText("Severity"), { target: { value: "error" } });
  expect(screen.queryByText("ner done")).not.toBeInTheDocument();

  // Unmount (switch away) and remount (switch back): the severity filter is restored.
  first.unmount();
  render(<ActivityPanel />);
  await waitFor(() => expect(screen.getByText("ner boom")).toBeInTheDocument());
  expect(screen.getByLabelText("Severity")).toHaveValue("error");
  expect(screen.queryByText("ner done")).not.toBeInTheDocument();

  // Reset restores factory defaults (all severities shown again).
  fireEvent.click(screen.getByRole("button", { name: "Reset" }));
  await waitFor(() => expect(screen.getByText("ner done")).toBeInTheDocument());
  expect(screen.getByLabelText("Severity")).toHaveValue("all");
});

test("Load more past 500 keeps every request limit<=500 across poll cycles and keeps table populated (#1224)", async () => {
  vi.useFakeTimers();
  const flushMicrotasks = () =>
    act(async () => {
      for (let i = 0; i < 12; i++) await Promise.resolve();
    });
  try {
    // Keep only 1 row visible through DataTable so this test does not spend seconds rendering
    // thousands of DOM cells; loaded-window size is asserted via "of N loaded" in the footer.
    const dataset = Array.from({ length: 650 }, (_, i) =>
      ev({
        id: `ev-${i}`,
        event_type: "feature.completed",
        description: i === 0 ? "UniqueNeedle row" : `Other event ${i}`,
        severity: i === 0 ? "error" : "info",
        timestamp: `2026-06-10T00:00:${String(i % 60).padStart(2, "0")}Z`,
      }),
    );
    const requests: { limit: number; offset: number }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const u = new URL(String(input), "http://localhost");
        const limit = Number(u.searchParams.get("limit") ?? "100");
        const offset = Number(u.searchParams.get("offset") ?? "0");
        requests.push({ limit, offset });
        return new Response(JSON.stringify(dataset.slice(offset, offset + limit)), { status: 200 });
      }),
    );

    const { container } = render(<ActivityPanel />);
    await flushMicrotasks();
    fireEvent.change(screen.getByLabelText("Severity"), {
      target: { value: "error" },
    });
    expect(screen.getByText("Showing 1 of 100 loaded")).toBeInTheDocument();

    for (let loaded = 200; loaded <= 600; loaded += 100) {
      fireEvent.click(screen.getByRole("button", { name: "Load 100 more" }));
      await flushMicrotasks();
      expect(screen.getByText(`Showing 1 of ${loaded} loaded`)).toBeInTheDocument();
    }

    // 5s live poll tick (fake timers only, zero wall-clock wait): chunks window into <=500 rows.
    const beforePoll = requests.length;
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    await flushMicrotasks();

    const pollReqs = requests.slice(beforePoll);
    expect(pollReqs.map((r) => [r.limit, r.offset])).toEqual([
      [500, 0],
      [100, 500],
    ]);
    expect(requests.every((r) => r.limit <= 500 && r.limit >= 1)).toBe(true);
    expect(screen.queryByText(/Could not load activity/i)).not.toBeInTheDocument();
    expect(screen.getByText("Showing 1 of 600 loaded")).toBeInTheDocument();
    expect(container.querySelector("table")).not.toBeNull();
  } finally {
    vi.useRealTimers();
  }
});

test("loadMore failure keeps table visible with inline Retry-more and recovers (#1224)", async () => {
  let failMore = true;
  const dataset = Array.from({ length: 300 }, (_, i) =>
    ev({ id: `row-${i}`, description: `Row ${i}` }),
  );
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const u = new URL(String(input), "http://localhost");
      const limit = Number(u.searchParams.get("limit") ?? "100");
      const offset = Number(u.searchParams.get("offset") ?? "0");
      if (failMore && offset >= 100) {
        return new Response(JSON.stringify({ detail: "bad page" }), { status: 422 });
      }
      return new Response(JSON.stringify(dataset.slice(offset, offset + limit)), { status: 200 });
    }),
  );

  render(<ActivityPanel />);
  expect(await screen.findByText("Showing 100")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Load 100 more" }));
  expect(await screen.findByText(/Could not load more:/)).toBeInTheDocument();
  expect(screen.getByText("Showing 100")).toBeInTheDocument();
  expect(screen.queryByText(/Could not load activity/i)).not.toBeInTheDocument();

  failMore = false;
  fireEvent.click(screen.getByRole("button", { name: "Retry more" }));
  expect(await screen.findByText("Showing 200")).toBeInTheDocument();
  expect(screen.queryByText(/Could not load more:/)).not.toBeInTheDocument();
});

test("poll refresh failure after rows loaded keeps table and shows stale note (#1224)", async () => {
  let failAll = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      if (failAll) throw new Error("network offline");
      return new Response(JSON.stringify([ev({ id: "a1", description: "Loaded row" })]), {
        status: 200,
      });
    }),
  );

  render(<ActivityPanel />);
  expect(await screen.findByText("Loaded row")).toBeInTheDocument();

  failAll = true;
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

  expect(await screen.findByText(/Refresh failed \(showing last loaded activity\)/)).toBeInTheDocument();
  expect(screen.getByText("Loaded row")).toBeInTheDocument();
  expect(screen.queryByText(/Could not load activity:/)).not.toBeInTheDocument();
});
