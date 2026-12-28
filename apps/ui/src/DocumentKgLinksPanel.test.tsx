import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DocumentKgLinksPanel } from "./DocumentKgLinksPanel";
import type { DocumentKgLink, KgEntity } from "./api";
import { entityTypeMeta } from "./entityTypes";

const ALICE: KgEntity = {
  id: "p1",
  tenant_id: "t1",
  entity_type: "PERSON",
  normalized_value: "Lucian Hanga",
  metadata: {},
};

const BMW: KgEntity = {
  id: "v1",
  tenant_id: "t1",
  entity_type: "VEHICLE",
  normalized_value: "M DH 2008 E",
  display_name: "BMW i4",
  metadata: { plate: "M DH 2008 E" },
};

const LINK1: DocumentKgLink = {
  id: "l1",
  document_id: "d1",
  person_id: "p1",
  person_label: "Lucian Hanga",
  vehicle_id: "v1",
  vehicle_label: "BMW i4",
  plate: "M DH 2008 E",
  vin: null,
  predicate: "OWNS",
  predicate_label: "owns",
};

interface MockState {
  links: DocumentKgLink[];
  requests: { url: string; method: string; body?: Record<string, unknown> }[];
  failLoad?: boolean;
}

function stubKgApi(initialLinks: DocumentKgLink[], opts: { failLoad?: boolean } = {}) {
  const state: MockState = {
    links: [...initialLinks],
    requests: [],
    failLoad: opts.failLoad,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined;
      state.requests.push({ url, method, body });

      if (url.startsWith("/api/v1/entities/nodes")) {
        const params = new URLSearchParams(url.split("?")[1] ?? "");
        const type = params.get("type");
        const q = (params.get("q") ?? "").toLowerCase();
        if (type === "PERSON") {
          const rows = ALICE.normalized_value.toLowerCase().includes(q) ? [ALICE] : [];
          return new Response(JSON.stringify(rows), { status: 200 });
        }
        if (type === "VEHICLE") {
          const rows =
            BMW.normalized_value.toLowerCase().includes(q) ||
            (BMW.display_name ?? "").toLowerCase().includes(q)
              ? [BMW]
              : [];
          return new Response(JSON.stringify(rows), { status: 200 });
        }
      }

      if (url === "/api/v1/documents/d1/kg-links" && method === "GET") {
        if (state.failLoad) return new Response("boom", { status: 500 });
        return new Response(JSON.stringify(state.links), { status: 200 });
      }
      if (url === "/api/v1/documents/d1/kg-links" && method === "POST") {
        const b = body ?? {};
        const personId = (b.person_id as string | null | undefined) ?? "p-custom";
        const vehicleId = (b.vehicle_id as string | null | undefined) ?? "v-custom";
        const predicate = (b.predicate as string) || "OWNS";
        const created: DocumentKgLink = {
          id: `l-new-${state.requests.filter(r => r.method === "POST").length}`,
          document_id: "d1",
          person_id: personId,
          person_label:
            personId === ALICE.id
              ? ALICE.normalized_value
              : ((b.person_label as string) ?? "Custom person"),
          vehicle_id: vehicleId,
          vehicle_label:
            vehicleId === BMW.id
              ? (BMW.display_name ?? BMW.normalized_value)
              : ((b.vehicle_label as string) || (b.plate as string) || "Vehicle"),
          plate: (b.plate as string) || (vehicleId === BMW.id ? BMW.normalized_value : ""),
          vin: (b.vin as string | null) ?? null,
          predicate,
          predicate_label: predicate === "USES" ? "uses" : "owns",
        };
        state.links = [...state.links.filter(l => l.id !== created.id), created];
        return new Response(JSON.stringify(created), { status: 201 });
      }
      if (url.startsWith("/api/v1/documents/d1/kg-links/") && method === "DELETE") {
        const id = decodeURIComponent(url.slice(url.lastIndexOf("/") + 1));
        state.links = state.links.filter(l => l.id !== id);
        return new Response(null, { status: 204 });
      }
      return new Response("not found", { status: 404 });
    }),
  );
  return state;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("DocumentKgLinksPanel", () => {
  it("has defined VEHICLE entity type metadata", () => {
    const meta = entityTypeMeta("VEHICLE");
    expect(meta.label).toBe("Vehicle");
    expect(meta.badge).toBe("V");
    expect(meta.color).toBeTruthy();
  });

  it("loads and lists existing links with plate and vin", async () => {
    stubKgApi([{ ...LINK1, vin: "WBA12345678901234" }]);
    render(<DocumentKgLinksPanel documentId="d1" canWrite={true} />);

    expect(await screen.findByText("Lucian Hanga")).toBeInTheDocument();
    expect(screen.getByText("BMW i4")).toBeInTheDocument();
    expect(screen.getByText(/M DH 2008 E/)).toBeInTheDocument();
    expect(screen.getByText(/WBA12345678901234/)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Remove link Lucian Hanga to BMW i4" }),
    ).toBeInTheDocument();
  });

  it("shows an empty state when there are no links", async () => {
    stubKgApi([]);
    render(<DocumentKgLinksPanel documentId="d1" canWrite={true} />);
    expect(await screen.findByText(/No knowledge links yet/i)).toBeInTheDocument();
  });

  it("picks person and vehicle from autocomplete, posts ids, and Undo deletes the new link", async () => {
    const state = stubKgApi([]);
    render(<DocumentKgLinksPanel documentId="d1" canWrite={true} />);

    fireEvent.change(await screen.findByLabelText("Link person"), {
      target: { value: "Lucian" },
    });
    const personOption = await screen.findByRole(
      "button",
      { name: /Lucian Hanga/ },
      { timeout: 2000 },
    );
    fireEvent.click(personOption);
    expect(screen.getByText("Person: Lucian Hanga")).toBeInTheDocument();
    expect((screen.getByLabelText("Link person") as HTMLInputElement).value).toBe("");

    fireEvent.change(screen.getByLabelText("Vehicle plate"), {
      target: { value: "M DH" },
    });
    const vehicleOption = await screen.findByRole(
      "button",
      { name: /BMW i4/ },
      { timeout: 2000 },
    );
    fireEvent.click(vehicleOption);

    fireEvent.click(screen.getByRole("button", { name: "Link to graph" }));

    await waitFor(() => {
      const post = state.requests.find(r => r.method === "POST");
      expect(post).toBeDefined();
      expect(post!.body).toMatchObject({
        person_id: "p1",
        vehicle_id: "v1",
        predicate: "OWNS",
      });
    });
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Remove link Lucian Hanga to BMW i4" })).toBeInTheDocument();
    });
    const addedRow = screen.getByText("Lucian Hanga").closest("li");
    expect(addedRow).not.toBeNull();
    expect(state.requests.some(r => r.method === "DELETE")).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      expect(
        state.requests.some(r => r.method === "DELETE" && r.url.endsWith("/kg-links/l-new-1")),
      ).toBe(true);
    });
    await screen.findByText(/No knowledge links yet/i);
  });

  it("submits free-text person_label and plate with chosen predicate when nothing picked", async () => {
    const state = stubKgApi([]);
    render(<DocumentKgLinksPanel documentId="d1" canWrite={true} />);

    fireEvent.change(await screen.findByLabelText("Link person"), {
      target: { value: "Erika Mustermann" },
    });
    fireEvent.change(screen.getByLabelText("Vehicle plate"), {
      target: { value: "B-XX 1234" },
    });
    fireEvent.change(screen.getByLabelText("Vehicle label"), {
      target: { value: "Golf" },
    });
    fireEvent.change(screen.getByLabelText("Link relationship"), {
      target: { value: "USES" },
    });

    const addBtn = screen.getByRole("button", { name: "Link to graph" });
    expect(addBtn).toBeEnabled();
    fireEvent.click(addBtn);

    await waitFor(() => {
      const post = state.requests.find(r => r.method === "POST");
      expect(post).toBeDefined();
      expect(post!.body).toMatchObject({
        person_label: "Erika Mustermann",
        plate: "B-XX 1234",
        vehicle_label: "Golf",
        predicate: "USES",
      });
      expect(post!.body?.person_id).toBeUndefined();
      expect(post!.body?.vehicle_id).toBeUndefined();
    });
  });

  it("removes a link and Undo recreates it via POST", async () => {
    const state = stubKgApi([LINK1]);
    render(<DocumentKgLinksPanel documentId="d1" canWrite={true} />);

    const removeBtn = await screen.findByRole("button", {
      name: "Remove link Lucian Hanga to BMW i4",
    });
    fireEvent.click(removeBtn);

    await waitFor(() => {
      expect(
        state.requests.some(r => r.method === "DELETE" && r.url.endsWith("/kg-links/l1")),
      ).toBe(true);
    });
    await screen.findByText(/No knowledge links yet/i);

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      const recreate = state.requests.find(
        r => r.method === "POST" && r.url === "/api/v1/documents/d1/kg-links",
      );
      expect(recreate?.body).toMatchObject({
        person_id: "p1",
        vehicle_id: "v1",
        predicate: "OWNS",
      });
    });
    await screen.findByRole("button", { name: "Remove link Lucian Hanga to BMW i4" });
  });

  it("defaults optional vehicle label once from defaultVehicleLabel", async () => {
    stubKgApi([]);
    render(<DocumentKgLinksPanel documentId="d1" canWrite={true} defaultVehicleLabel="BMW i4" />);
    const labelInput = await screen.findByLabelText("Vehicle label");
    expect((labelInput as HTMLInputElement).value).toBe("BMW i4");
  });

  it("shows links without form or Remove buttons when canWrite is false", async () => {
    stubKgApi([LINK1]);
    render(<DocumentKgLinksPanel documentId="d1" canWrite={false} />);

    expect(await screen.findByText("Lucian Hanga")).toBeInTheDocument();
    expect(screen.queryByLabelText("Link person")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Vehicle plate")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Link to graph" })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Remove link / }),
    ).not.toBeInTheDocument();
  });

  it("shows a non-blocking alert when loading links fails", async () => {
    stubKgApi([], { failLoad: true });
    render(<DocumentKgLinksPanel documentId="d1" canWrite={false} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveClass("status-error");
  });
});

it("plate input caps at 20 chars with 2–20 hint and surfaces backend 400 detail (#1223)", async () => {
  stubKgApi([]);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      if (url === "/api/v1/documents/d1/kg-links" && method === "GET") {
        return new Response("[]", { status: 200 });
      }
      if (url === "/api/v1/documents/d1/kg-links" && method === "POST") {
        return new Response(JSON.stringify({ detail: "plate must be 2-20 characters" }), {
          status: 400,
        });
      }
      return new Response("[]", { status: 200 });
    }),
  );
  render(<DocumentKgLinksPanel documentId="d1" canWrite={true} />);

  const plate = (await screen.findByLabelText("Vehicle plate")) as HTMLInputElement;
  expect(plate.maxLength).toBe(20);
  expect(screen.getByText("2–20 characters")).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("Link person"), { target: { value: "Erika Mustermann" } });
  fireEvent.change(plate, { target: { value: "A" } });
  fireEvent.click(screen.getByRole("button", { name: "Link to graph" }));

  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("plate must be 2-20 characters");
});
