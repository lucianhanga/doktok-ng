import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

if (typeof window.PointerEvent === "undefined") {
  window.PointerEvent = window.MouseEvent as unknown as typeof window.PointerEvent;
}

import { DocumentDetail } from "./DocumentDetail";
import { clearSession, setSession } from "./session";

type MetaBody = Record<string, unknown>;

function setupDocView({
  phone = false,
  docOverride = {},
  detailOverride = {},
  role,
}: {
  phone?: boolean;
  docOverride?: Record<string, unknown>;
  detailOverride?: Record<string, unknown>;
  role?: "editor" | "admin" | "viewer";
} = {}) {
  if (role) {
    setSession("tok", { id: "u1", email: "e@x.com", role, tenant_id: "t1" });
  }
  vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
    matches: phone && query === "(max-width: 640px)",
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }) as unknown as MediaQueryList);

  const calls: { url: string; method: string; body?: string }[] = [];
  const doc: Record<string, unknown> = {
    id: "d1",
    original_filename: "zulassung.pdf",
    detected_mime: "application/pdf",
    title: "Zulassungsbescheinigung",
    status: "active",
    created_at: "2026-12-01T10:00:00Z",
    ingested_at: "2026-12-01T10:01:00Z",
    summary: "Kfz-Zulassung für VW Golf auf Lucian Hanga.",
    document_date: "2024-05-18",
    location: "Augsburg",
    document_date_source: "auto",
    location_source: "auto",
    auto_location: "Augsburg",
    auto_document_date: "2024-05-18",
    metadata: { page_count: 3, size_bytes: 2516582 },
    ...docOverride,
  };
  const detail = {
    document: doc,
    features: [],
    categories: [{ id: "c1", name: "Vehicle" }, { id: "c2", name: "Registration" }],
    entities: {
      total: 14,
      by_type: [{ entity_type: "PERSON", count: 1 }],
      top: [{ entity_type: "PERSON", normalized_value: "Lucian Hanga", frequency: 6 }],
    },
    content: { length: 8412, excerpt: "ZULASSUNGSBESCHEINIGUNG TEIL II excerpt" },
    recent_activity: [],
    records: { total: 2, by_currency: [], low_confidence_count: 0 },
    tags: [],
    ...detailOverride,
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body as string | undefined });

      if (url.endsWith("/metadata") && method === "PATCH") {
        const sent = JSON.parse((init?.body as string) ?? "{}") as MetaBody;
        if (sent.reset_location === true) {
          doc.location_source = "auto";
          doc.location = (doc.auto_location as string | null) ?? doc.location ?? null;
        } else if ("location" in sent) {
          doc.location = ((sent.location as string | null) || "").trim() || null;
          doc.location_source = "manual";
        }
        if (sent.reset_document_date === true) {
          doc.document_date_source = "auto";
          doc.document_date = (doc.auto_document_date as string | null) ?? doc.document_date ?? null;
        } else if ("document_date" in sent) {
          doc.document_date = (sent.document_date as string | null) || null;
          doc.document_date_source = "manual";
        }
        return new Response(JSON.stringify(doc), { status: 200 });
      }
      if (url.includes("/metadata") && method === "PATCH") {
        return new Response("bad", { status: 422 });
      }
      if (url.endsWith("/title") && method === "PATCH") {
        const sent = JSON.parse((init?.body as string) ?? "{}") as { title: string };
        doc.title = sent.title;
        doc.title_source = "manual";
        return new Response(JSON.stringify(doc), { status: 200 });
      }
      if (url.endsWith("/layout")) {
        return new Response(
          JSON.stringify({
            document_id: "d1",
            pages: [1, 2, 3].map((n) => ({
              page_number: n,
              width_px: 1000,
              height_px: 1400,
              dpi: 150,
              lines: [{ text: `Region p${n}`, x0: 50, y0: 50, x1: 300, y1: 90 }],
            })),
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/similar")) {
        return new Response(
          JSON.stringify([
            { document_id: "d2", title: "Anmeldung VW Golf", original_filename: "a.pdf", score: 0.92 },
          ]),
          { status: 200 },
        );
      }
      if (url.endsWith("/relations")) return new Response('{"entities":[],"relations":[]}', { status: 200 });
      if (url.endsWith("/notes")) return new Response("[]", { status: 200 });
      if (url.includes("/records")) {
        return new Response(JSON.stringify({ items: [], total: 0, next_offset: null }), { status: 200 });
      }
      if (url.includes("/activity")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "act-1",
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
              },
            ],
            total: 1,
            counts: { all: 1, processing: 0, access: 1, edits: 0, chat: 0 },
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/detail")) return new Response(JSON.stringify(detail), { status: 200 });
      if (url.includes("/image")) return new Response(new Blob(["png"]), { status: 200 });
      return new Response("[]", { status: 200 });
    }),
  );

  return calls;
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  clearSession();
});

async function rowReady(field: "location" | "document_date") {
  await waitFor(() =>
    expect(document.querySelector(`[data-field="${field}"]`)).not.toBeNull(),
  );
}

function rowOf(field: "location" | "document_date"): HTMLElement {
  const el = document.querySelector(`[data-field="${field}"]`);
  expect(el).not.toBeNull();
  return el as HTMLElement;
}

describe("Phone Option A (#1097)", () => {
  test("collapsible preview strip, underline tabs incl. Activity, bottom bar and spine Activity", async () => {
    setupDocView({ phone: true });
    render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);

    expect(await screen.findByText("ZULASSUNGSBESCHEINIGUNG TEIL II excerpt")).toBeInTheDocument();
    expect(document.querySelector(".dv-root")?.getAttribute("data-layout")).toBe("phone-a");
    expect(document.querySelector(".dv-c-laptop")).toBeNull();

    // Collapsed preview strip initially; expands on click to show page canvas + controls.
    const stripHead = screen.getByRole("button", { name: /Page preview/ });
    expect(stripHead).toHaveAttribute("aria-expanded", "false");
    expect(stripHead.textContent).toContain("Page 1 / 3");
    expect(screen.queryByAltText("Page 1")).not.toBeInTheDocument();
    fireEvent.click(stripHead);
    expect(stripHead).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByAltText("Page 1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(await screen.findByAltText("Page 2")).toBeInTheDocument();
    const regions = screen.getByRole("button", { name: "Text regions" });
    expect(regions).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(regions);
    expect(regions).toHaveAttribute("aria-pressed", "true");

    // Simple phone tabs per mockup A: Content, Entities, Notes, Activity (Activity present, no More).
    expect(screen.getByRole("tab", { name: "Content" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "Entities (14)" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Notes \(/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Activity" })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "More" })).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Records \(2\)/ })).toBeInTheDocument();

    // Bottom action bar with Preview / Open / ⋯ (and only one of each primary action).
    const bottom = screen.getByRole("region", { name: "Document actions" });
    expect(within(bottom).getByRole("button", { name: "Preview" })).toBeInTheDocument();
    expect(within(bottom).getByRole("link", { name: "Open ↗" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "More actions" })).toHaveLength(1);
    expect(within(bottom).queryByRole("link", { name: "Download" })).not.toBeInTheDocument();
    fireEvent.click(within(bottom).getByRole("button", { name: "More actions" }));
    const menu = screen.getByRole("group", { name: "More actions" });
    expect(within(menu).getByRole("link", { name: "Download" })).toBeInTheDocument();
    expect(within(menu).getByRole("button", { name: /Rotate right/ })).toBeInTheDocument();
    expect(within(menu).getByRole("button", { name: "Re-OCR" })).toBeInTheDocument();
    fireEvent.keyDown(menu, { key: "Escape" });
    expect(screen.queryByRole("group", { name: "More actions" })).not.toBeInTheDocument();

    // Activity tab opens spine timeline with filter chips.
    fireEvent.click(screen.getByRole("tab", { name: "Activity" }));
    expect(await screen.findByText("Viewed document")).toBeInTheDocument();
    expect(document.querySelector('.dv-activity[data-variant="spine"]')).not.toBeNull();
    expect(document.querySelector(".dv-spine-list")).not.toBeNull();
    expect(screen.getByRole("button", { name: /Chat · AI/ })).toBeInTheDocument();

    // Expand opens DocumentPreviewModal; Escape/back layer closes modal first.
    fireEvent.click(within(bottom).getByRole("button", { name: "Preview" }));
    expect(await screen.findByLabelText("Close preview")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Close preview"));
    await waitFor(() => expect(screen.queryByLabelText("Close preview")).not.toBeInTheDocument());
  });

  test("phone Advanced adds More tab with pipeline diagnostics and direct OCR tools", async () => {
    const calls = setupDocView({
      phone: true,
      detailOverride: {
        processing: {
          steps: [
            {
              feature: "entities",
              label: "Entities",
              status: "failed",
              attempts: 2,
              duration_ms: null,
              total_tokens: null,
              last_error: "NER timeout",
            },
          ],
        },
      },
    });
    render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
    await screen.findByText("ZULASSUNGSBESCHEINIGUNG TEIL II excerpt");

    fireEvent.click(screen.getByRole("tab", { name: "More" }));
    expect(await screen.findByText("Processing")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/entities/retry"))).toBe(true),
    );
    expect(screen.getByRole("button", { name: "Reprocess" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-OCR enhanced" })).toBeInTheDocument();
  });

  test("Content tab shows similar documents on phone", async () => {
    const onOpen = vi.fn();
    setupDocView({ phone: true });
    render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} onOpenDocument={onOpen} />);
    await screen.findByText("ZULASSUNGSBESCHEINIGUNG TEIL II excerpt");

    fireEvent.click(await screen.findByRole("button", { name: /Anmeldung VW Golf/ }));
    expect(onOpen).toHaveBeenCalledWith("d2");
  });
});

describe("Laptop Document View continuous scroll (#1304)", () => {
  test("no left Pages rail, all pages rendered in one scroll canvas, next/jump scroll, resizable persisted inspector", async () => {
    const onScrollSpy = vi.fn();
    Element.prototype.scrollIntoView = onScrollSpy;
    setupDocView();
    const { container } = render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} onOpenDocument={() => {}} />);
    await screen.findByText("Kfz-Zulassung für VW Golf auf Lucian Hanga.");

    expect(document.querySelector(".dv-root")?.getAttribute("data-layout")).toBe("laptop-c");
    expect(screen.queryByRole("navigation", { name: "Page thumbnails" })).toBeNull();
    expect(container.querySelector(".dv-c-rail")).toBeNull();

    const stage = screen.getByRole("region", { name: "Page canvas" });
    expect(screen.getByRole("complementary", { name: "Inspector" })).toBeInTheDocument();
    expect(screen.getByTestId("laptop-continuous-pages")).toBeInTheDocument();

    // Continuous scroll: BOTH Page 1 and Page 2 images are present at once in the canvas.
    expect(await within(stage).findByAltText("Page 1")).toBeInTheDocument();
    expect(await within(stage).findByAltText("Page 2")).toBeInTheDocument();
    expect(screen.getByText("1 / 3")).toBeInTheDocument();

    // Next page button scrolls to page 2 and updates label without unmounting other pages.
    fireEvent.click(within(stage).getByRole("button", { name: "Next page" }));
    expect(screen.getByText("2 / 3")).toBeInTheDocument();
    expect(within(stage).getByAltText("Page 1")).toBeInTheDocument();
    expect(within(stage).getByAltText("Page 2")).toBeInTheDocument();

    // Jump to page select works too.
    fireEvent.change(screen.getByRole("combobox", { name: "Jump to page" }), { target: { value: "3" } });
    expect(screen.getByText("3 / 3")).toBeInTheDocument();

    // OCR Text regions toggle still works.
    const regionsToggle = within(stage).getByRole("button", { name: "Text regions" });
    expect(regionsToggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(regionsToggle);
    expect(regionsToggle).toHaveAttribute("aria-pressed", "true");

    // Inspector resize via separator: keyboard ArrowLeft widens, ArrowRight narrows, double-click resets, persisted.
    const laptopWrap = container.querySelector(".dv-c-laptop") as HTMLElement;
    const sep = screen.getByRole("separator", { name: "Resize information panel" });
    expect(laptopWrap.style.getPropertyValue("--dv-insp-w")).toBe("380px");

    fireEvent.keyDown(sep, { key: "ArrowLeft" });
    expect(laptopWrap.style.getPropertyValue("--dv-insp-w")).toBe("404px");
    expect(localStorage.getItem("doktok.dv.inspectorWidth")).toBe("404");

    fireEvent.keyDown(sep, { key: "ArrowRight" });
    expect(laptopWrap.style.getPropertyValue("--dv-insp-w")).toBe("380px");

    // Pointer drag left widens inspector by 60px; pointer up stops drag; body cursor restored.
    fireEvent.pointerDown(sep, { clientX: 700 });
    fireEvent.pointerMove(window, { clientX: 640 });
    expect(laptopWrap.style.getPropertyValue("--dv-insp-w")).toBe("440px");
    fireEvent.pointerUp(window);
    fireEvent.pointerMove(window, { clientX: 100 });
    expect(laptopWrap.style.getPropertyValue("--dv-insp-w")).toBe("440px");
    expect(document.body.style.cursor).toBe("");

    fireEvent.doubleClick(sep);
    expect(laptopWrap.style.getPropertyValue("--dv-insp-w")).toBe("380px");

    // Inspector underline tabs & Info metadata unchanged.
    expect(screen.getByRole("tab", { name: "Info" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "Text" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Entities (14)" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Records \(2\)/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Activity" })).toBeInTheDocument();
    expect(screen.getByText("Source file")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Back to documents/ })).toBeInTheDocument();
  });

  test("Advanced shows direct Rotate/Re-OCR and pipeline Retry; Simple hides clutter", async () => {
    setupDocView({
      detailOverride: {
        processing: {
          steps: [
            {
              feature: "entities",
              label: "Entities",
              status: "failed",
              attempts: 1,
              duration_ms: null,
              total_tokens: null,
              last_error: "fail",
            },
          ],
        },
      },
    });
    const { unmount } = render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
    await rowReady("location");
    expect(screen.getByRole("button", { name: /Rotate right/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-OCR" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-OCR enhanced" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Pipeline stages/ }));
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    unmount();

    setupDocView();
    render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);
    await rowReady("location");
    expect(screen.queryByRole("button", { name: /Rotate right/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Re-OCR" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Pipeline stages/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Preview" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Download" })).toBeInTheDocument();
  });
});

describe("Location & Document Date editing (#1095)", () => {
  test("editing location sends ONLY { location } and updates value + manual badge in place", async () => {
    const calls = setupDocView({ phone: true });
    render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);
    await rowReady("location");

    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "Edit location" }));
    const input = within(rowOf("location")).getByLabelText("Location");
    fireEvent.change(input, { target: { value: "  München  " } });
    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(within(rowOf("location")).getByText("München")).toBeInTheDocument(),
    );
    const patch = calls.find((c) => c.method === "PATCH" && c.url.endsWith("/metadata"));
    expect(patch).toBeDefined();
    expect(JSON.parse(patch!.body!)).toEqual({ location: "München" });
    expect(within(rowOf("location")).getByText("manual")).toBeInTheDocument();
    expect(within(rowOf("location")).getByText("manual")).toHaveAttribute(
      "title",
      "Manually set — reprocessing keeps this value",
    );
    expect(within(rowOf("document_date")).queryByText("manual")).not.toBeInTheDocument();
  });

  test("editing document date via date input sends ONLY { document_date }", async () => {
    const calls = setupDocView();
    render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
    await rowReady("location");

    fireEvent.click(within(rowOf("document_date")).getByRole("button", { name: "Edit document date" }));
    const input = within(rowOf("document_date")).getByLabelText("Document date");
    expect(input).toHaveAttribute("type", "date");
    fireEvent.change(input, { target: { value: "2025-01-31" } });
    fireEvent.click(within(rowOf("document_date")).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(within(rowOf("document_date")).getByText("2025-01-31")).toBeInTheDocument(),
    );
    const patch = calls.find((c) => c.method === "PATCH" && c.url.endsWith("/metadata"));
    expect(JSON.parse(patch!.body!)).toEqual({ document_date: "2025-01-31" });
    expect(within(rowOf("document_date")).getByText("manual")).toBeInTheDocument();
  });

  test("Clear sends explicit null only for that field and shows Not set", async () => {
    const calls = setupDocView();
    render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
    await rowReady("location");

    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "Edit location" }));
    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(within(rowOf("location")).getByText("Not set")).toBeInTheDocument());
    const patch = calls.find((c) => c.method === "PATCH" && c.url.endsWith("/metadata"));
    expect(JSON.parse(patch!.body!)).toEqual({ location: null });
  });

  test("null values show Not set and allow setting from empty", async () => {
    const calls = setupDocView({ docOverride: { location: null, document_date: null } });
    render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
    await rowReady("location");
    expect(within(rowOf("location")).getByText("Not set")).toBeInTheDocument();
    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "Edit location" }));
    fireEvent.change(within(rowOf("location")).getByLabelText("Location"), { target: { value: "Berlin" } });
    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(within(rowOf("location")).getByText("Berlin")).toBeInTheDocument());
    const patch = calls.find((c) => c.method === "PATCH" && c.url.endsWith("/metadata"));
    expect(JSON.parse(patch!.body!)).toEqual({ location: "Berlin" });
  });

  test("reset to auto sends reset_location / reset_document_date flags and restores auto value", async () => {
    const calls = setupDocView({
      docOverride: {
        location: "München",
        location_source: "manual",
        auto_location: "Augsburg",
        document_date: "2025-01-31",
        document_date_source: "manual",
        auto_document_date: "2024-05-18",
      },
    });
    render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
    await waitFor(() => expect(within(rowOf("location")).getByText("manual")).toBeInTheDocument());

    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "reset to auto" }));
    await waitFor(() =>
      expect(within(rowOf("location")).queryByText("manual")).not.toBeInTheDocument(),
    );
    expect(within(rowOf("location")).getByText("Augsburg")).toBeInTheDocument();

    fireEvent.click(within(rowOf("document_date")).getByRole("button", { name: "reset to auto" }));
    await waitFor(() =>
      expect(within(rowOf("document_date")).queryByText("manual")).not.toBeInTheDocument(),
    );

    const patches = calls.filter((c) => c.method === "PATCH" && c.url.endsWith("/metadata"));
    expect(JSON.parse(patches[0].body!)).toEqual({ reset_location: true });
    expect(JSON.parse(patches[1].body!)).toEqual({ reset_document_date: true });
  });

  test("422 error shows inline role=alert and keeps draft input without closing editor", async () => {
    setupDocView();
    const baseFetch = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/metadata") && init?.method === "PATCH") {
        return new Response(JSON.stringify({ detail: "Invalid date" }), { status: 422 });
      }
      return baseFetch(input, init);
    }));
    render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
    await rowReady("location");

    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "Edit location" }));
    fireEvent.change(within(rowOf("location")).getByLabelText("Location"), { target: { value: "Keep me" } });
    fireEvent.click(within(rowOf("location")).getByRole("button", { name: "Save" }));

    const alert = await within(rowOf("location")).findByRole("alert");
    expect(alert.textContent).toContain("Invalid date");
    expect((within(rowOf("location")).getByLabelText("Location") as HTMLInputElement).value).toBe("Keep me");
  });

  test("viewer role hides edit, clear and reset controls for location and date", async () => {
    setupDocView({
      role: "viewer",
      docOverride: { location_source: "manual", document_date_source: "manual" },
    });
    render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
    await rowReady("location");
    expect(within(rowOf("location")).queryByRole("button")).not.toBeInTheDocument();
    expect(within(rowOf("document_date")).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getAllByText("manual")).toHaveLength(2);
  });

  test("scenario banners: failed keeps metadata + Re-ingest", async () => {
    setupDocView({ phone: true, docOverride: { status: "failed" } });
    render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);
    await rowReady("location");
    expect(document.querySelector(".doc-failed-banner")?.textContent).toContain("Ingestion failed");
    expect(document.querySelector(".doc-failed-banner")?.textContent).toContain("partial OCR / metadata preserved");
    expect(screen.getByRole("button", { name: "Re-ingest" })).toBeInTheDocument();
  });

  test("scenario banners: duplicate Open original calls onOpenDocument", async () => {
    const onOpen = vi.fn();
    setupDocView({ phone: true, docOverride: { status: "duplicate", duplicate_of: "orig-9" } });
    render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} onOpenDocument={onOpen} />);
    fireEvent.click(await screen.findByRole("button", { name: /Open original/ }));
    expect(onOpen).toHaveBeenCalledWith("orig-9");
  });

  test("scenario banners: unidentifiable shows Needs attention and Re-OCR enhanced / Reprocess", async () => {
    setupDocView({ phone: true, docOverride: { unidentifiable: true } });
    render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);
    await screen.findByText(/Needs attention/);
    expect(screen.getByRole("button", { name: "Re-OCR enhanced" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reprocess" })).toBeInTheDocument();
  });
});
