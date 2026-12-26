import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { KgDuplicatesPanel, sortClusters } from "./KgDuplicatesPanel";
import type { KgResolutionCluster } from "./api";
import { UniteEntitiesModal } from "./UniteEntitiesModal";
import { uniteKgEntities } from "./api";
import type { KgResolutionReport } from "./api";

const BROWSE_NODES = [
  {
    id: "v-full",
    tenant_id: "t1",
    entity_type: "PERSON",
    normalized_value: "viviana cornelia cotirlea",
    display_name: "Viviana (Cornelia) Cotirlea",
    metadata: {},
  },
  {
    id: "v-6",
    tenant_id: "t1",
    entity_type: "PERSON",
    normalized_value: "vivianacotirlea",
    display_name: "Vivianacotirlea",
    metadata: {},
  },
  {
    id: "mag",
    tenant_id: "t1",
    entity_type: "PERSON",
    normalized_value: "magdalena cotirlea",
    display_name: "Magdalena Cotirlea",
    metadata: {},
  },
];

function makeReport(): KgResolutionReport {
  return {
    applied: false,
    adjudicated_count: 0,
    person_node_count: 5,
    merge_count: 2,
    clusters: [
      {
        canonical_id: "v-full",
        canonical_label: "Viviana (Cornelia) Cotirlea",
        canonical_value: "viviana cornelia cotirlea",
        alias_ids: ["v-6"],
        alias_labels: ["vivianacotirlea"],
        alias_values: ["vivianacotirlea"],
        canonical_docs: 1132,
        alias_docs: [32],
        methods: ["token_set"],
        tier: "tier_a",
      },
    ],
    review: [
      {
        tenant_id: "t1",
        entity_type: "PERSON",
        canonical_id: "v-full",
        canonical_value: "viviana-cornelia cotirlea",
        alias_id: "v-near",
        alias_value: "cotirlea viviana-vornolia",
        method: "ocr_near",
        score: 0.66,
      },
    ],
  };
}

function installFetchMock() {
  const calls: Array<{ url: string; method: string; body?: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url, method, body });

      if (url.includes("/api/v1/entities/resolution/preview") && method === "POST") {
        return new Response(JSON.stringify(makeReport()), { status: 200 });
      }
      if (url.includes("/api/v1/entities/nodes")) {
        return new Response(JSON.stringify(BROWSE_NODES), { status: 200 });
      }
      if (url.endsWith("/api/v1/entities/unite") && method === "POST") {
        const b = body as { canonical_id: string; alias_ids: string[]; display_name: string | null };
        const base = BROWSE_NODES.find((n) => n.id === b.canonical_id) ?? BROWSE_NODES[0];
        return new Response(
          JSON.stringify({
            canonical: {
              ...base,
              id: b.canonical_id,
              display_name: b.display_name ?? base.display_name,
            },
            merged_count: b.alias_ids.length,
            skipped: 0,
            warnings: [],
          }),
          { status: 200 },
        );
      }
      if (/\/api\/v1\/entities\/[^/]+\/split$/.test(url) && method === "POST") {
        return new Response(JSON.stringify({ status: "split" }), { status: 200 });
      }
      if (/\/api\/v1\/entities\/[^/]+\/rename$/.test(url) && method === "POST") {
        const b = body as { display_name: string };
        return new Response(
          JSON.stringify({ ...BROWSE_NODES[0], display_name: b.display_name || null }),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/v1/entities/merge-suggestions/bulk") && method === "POST") {
        const b = body as { decisions: Array<{ action: string }> };
        return new Response(
          JSON.stringify({
            approved: b.decisions.filter((d) => d.action === "approve").length,
            rejected: b.decisions.filter((d) => d.action === "reject").length,
            skipped: 0,
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  return calls;
}

beforeEach(() => {
  installFetchMock();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test("renders Option D group card with survivor radios, doc counts and candidate pair chips", async () => {
  render(<KgDuplicatesPanel />);
  await waitFor(() =>
    expect(screen.getByText("Viviana (Cornelia) Cotirlea", { selector: "strong" })).toBeInTheDocument(),
  );
  expect(screen.getByText("Suggested survivor")).toBeInTheDocument();
  expect(screen.getByText("1132 docs")).toBeInTheDocument();
  expect(screen.getByText("32 docs")).toBeInTheDocument();
  expect(screen.getByRole("radio", { name: "Survivor vivianacotirlea" })).toBeInTheDocument();
  expect(screen.getByText("OCR near")).toBeInTheDocument();
});

test("basket lets user type a custom new node name and sends it to /unite", async () => {
  const user = userEvent.setup();
  const calls = installFetchMock();
  render(<KgDuplicatesPanel />);

  await screen.findAllByText("+ Merge");
  const addButtons = screen.getAllByRole("button", { name: /Add .* to Merge basket/ });
  await user.click(addButtons[0]);
  await user.click(addButtons[1]);

  const basket = screen.getByRole("complementary", { name: "Merge basket" });
  const nameInput = within(basket).getByLabelText("New node name") as HTMLInputElement;
  await user.clear(nameInput);
  await user.type(nameInput, "My Chosen Name For United Node");

  await user.click(within(basket).getByRole("button", { name: "Unite 2 into one" }));

  const dialog = screen.getByRole("dialog", { name: "Unite selected entities" });
  const modalName = within(dialog).getByLabelText("New node name") as HTMLInputElement;
  expect(modalName.value).toBe("My Chosen Name For United Node");

  await user.click(
    within(dialog).getByRole("checkbox", {
      name: "I checked that these records belong to the same real-world entity",
    }),
  );
  await user.click(within(dialog).getByRole("button", { name: "Unite into one" }));

  await waitFor(() => {
    const uniteCall = calls.find((c) => c.url.endsWith("/api/v1/entities/unite"));
    expect(uniteCall).toBeDefined();
    expect(uniteCall!.body).toMatchObject({
      canonical_id: "v-full",
      alias_ids: ["v-6"],
      display_name: "My Chosen Name For United Node",
    });
  });

  const toast = await screen.findByRole("status", { name: "Merge result" });
  expect(within(toast).getByRole("button", { name: "Undo" })).toBeInTheDocument();
});

test("modal survivor switch updates suggested name until user edits it manually", async () => {
  const user = userEvent.setup();
  render(<KgDuplicatesPanel />);
  await user.click(await screen.findByRole("button", { name: "Unite this group" }));

  const dialog = screen.getByRole("dialog", { name: "Unite selected entities" });
  const input = within(dialog).getByLabelText("New node name") as HTMLInputElement;
  expect(input.value).toBe("Viviana (Cornelia) Cotirlea");
  // No false conflict warning for noisy/inverted variants of the same person.
  expect(within(dialog).queryByText(/Possible different people/)).toBeNull();

  await user.click(within(dialog).getByRole("radio", { name: "Unite survivor vivianacotirlea" }));
  expect(input.value).toBe("vivianacotirlea");

  await user.clear(input);
  await user.type(input, "Custom Person Name");
  await user.click(within(dialog).getByRole("radio", { name: "Unite survivor Viviana (Cornelia) Cotirlea" }));
  expect((within(dialog).getByLabelText("New node name") as HTMLInputElement).value).toBe(
    "Custom Person Name",
  );
});

test("conflicting given names show soft warning without blocking manual unite", async () => {
  const user = userEvent.setup();
  render(<KgDuplicatesPanel />);
  await screen.findAllByText("+ Merge");
  // First node is Viviana (Cornelia) Cotirlea, third in BROWSE_NODES is Magdalena Cotirlea.
  await user.click(screen.getByRole("button", { name: /Add Viviana \(Cornelia\) Cotirlea to Merge basket/ }));
  await user.click(screen.getByRole("button", { name: /Add Magdalena Cotirlea to Merge basket/ }));

  const basket = screen.getByRole("complementary", { name: "Merge basket" });
  expect(within(basket).getByText(/Possible different people/)).toBeInTheDocument();
  expect(
    within(basket).getByRole("button", { name: "Unite 2 into one" }),
  ).toBeEnabled();
});

test("bulk approve and reject call bulk endpoint and Undo triggers splits", async () => {
  const user = userEvent.setup();
  const calls = installFetchMock();
  render(<KgDuplicatesPanel />);
  await screen.findByText("OCR near");

  await user.click(screen.getByRole("button", { name: "Approve selected (1)" }));
  await waitFor(() =>
    expect(calls.some((c) => c.url.endsWith("/api/v1/entities/merge-suggestions/bulk"))).toBe(true),
  );
  await screen.findByRole("status", { name: "Merge result" });

  await user.click(screen.getByRole("button", { name: "Undo" }));
  await waitFor(() =>
    expect(calls.some((c) => /\/entities\/[^/]+\/split$/.test(c.url))).toBe(true),
  );
  expect(await screen.findByText(/Undo complete — previous entities restored/)).toBeInTheDocument();
});

test("candidate pair Approve & name lets user override suggested name before merging", async () => {
  const user = userEvent.setup();
  const calls = installFetchMock();
  render(<KgDuplicatesPanel />);
  await screen.findByText("OCR near");

  await user.click(
    screen.getByRole("button", {
      name: "Approve and name merge of cotirlea viviana-vornolia",
    }),
  );
  const dialog = screen.getByRole("dialog", { name: "Unite selected entities" });
  const input = within(dialog).getByLabelText("New node name") as HTMLInputElement;
  await user.clear(input);
  await user.type(input, "Exact Person Name I Want");

  await user.click(
    within(dialog).getByRole("checkbox", {
      name: "I checked that these records belong to the same real-world entity",
    }),
  );
  await user.click(within(dialog).getByRole("button", { name: "Unite into one" }));

  await waitFor(() => {
    const uniteCall = calls.find((c) => c.url.endsWith("/api/v1/entities/unite"));
    expect(uniteCall).toBeDefined();
    expect(uniteCall!.body).toMatchObject({
      canonical_id: "v-full",
      alias_ids: ["v-near"],
      display_name: "Exact Person Name I Want",
    });
  });
});

test("name fields show explicit hint that suggested name can be changed", async () => {
  render(<KgDuplicatesPanel />);
  await userEvent.setup().click(
    await screen.findByRole("button", { name: "Unite this group" }),
  );
  const dialog = screen.getByRole("dialog", { name: "Unite selected entities" });
  expect(within(dialog).getByText(/Edit this if the suggested name/)).toBeInTheDocument();
});


test("mixed entity types in modal show clear warning and disable confirm", async () => {
  const user = userEvent.setup();
  render(
    <UniteEntitiesModal
      items={[
        { id: "g1", label: "80939 munchen", value: "80939 munchen", type: "GPE" },
        { id: "z1", label: "80939", value: "80939", type: "POSTAL_CODE" },
      ]}
      onClose={() => {}}
      onCompleted={() => {}}
    />,
  );
  expect(screen.getByText(/Different entity types selected/)).toBeInTheDocument();
  await user.click(
    screen.getByRole("checkbox", {
      name: "I checked that these records belong to the same real-world entity",
    }),
  );
  expect(screen.getByRole("button", { name: "Unite into one" })).toBeDisabled();
});

test("postEntityJson surfaces backend detail string instead of generic 400", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ detail: "custom backend reason" }), { status: 400 })),
  );
  await expect(
    uniteKgEntities({ canonical_id: "a", alias_ids: ["b"] }),
  ).rejects.toThrow("custom backend reason");
});


function cl(id: string, label: string, aliasCount: number, canonDocs: number, aliasDocsEach: number): KgResolutionCluster {
  const ids = Array.from({ length: aliasCount - 1 }, (_, i) => `${id}-a${i}`);
  return {
    canonical_id: id,
    canonical_label: label,
    canonical_value: label.toLowerCase(),
    alias_ids: ids,
    alias_labels: ids,
    alias_values: ids,
    canonical_docs: canonDocs,
    alias_docs: ids.map(() => aliasDocsEach),
    methods: ["token_set"],
    tier: "tier_a",
  };
}

test("sortClusters orders by variants, docs, name without mutating input", () => {
  const input = [
    cl("c", "Gamma", 4, 100, 10), // 4 variants, 130 total docs
    cl("a", "Alpha", 2, 500, 20), // 2 variants, 520 total docs
    cl("b", "Beta", 3, 300, 5),   // 3 variants, 310 total docs
  ];
  const beforeIds = input.map((x) => x.canonical_id);
  expect(sortClusters(input, "variants-desc").map((x) => x.canonical_id)).toEqual(["c", "b", "a"]);
  expect(sortClusters(input, "variants-asc").map((x) => x.canonical_id)).toEqual(["a", "b", "c"]);
  expect(sortClusters(input, "docs-group-desc").map((x) => x.canonical_id)).toEqual(["a", "b", "c"]);
  expect(sortClusters(input, "docs-survivor-desc").map((x) => x.canonical_id)).toEqual(["a", "b", "c"]);
  expect(sortClusters(input, "name-asc").map((x) => x.canonical_id)).toEqual(["a", "b", "c"]);
  expect(sortClusters(input, "name-desc").map((x) => x.canonical_id)).toEqual(["c", "b", "a"]);
  expect(sortClusters(input, "default").map((x) => x.canonical_id)).toEqual(beforeIds);
  expect(input.map((x) => x.canonical_id)).toEqual(beforeIds); // original not mutated
});

test("Order by dropdown reorders group cards and persists selection", async () => {
  const user = userEvent.setup();
  const report = makeReport();
  report.clusters = [
    cl("c", "Gamma Group", 4, 10, 2),
    cl("a", "Alpha Group", 2, 200, 5),
    cl("b", "Beta Group", 3, 50, 10),
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/resolution/preview")) return new Response(JSON.stringify(report), { status: 200 });
      if (url.includes("/entities/nodes")) return new Response("[]", { status: 200 });
      return new Response("[]", { status: 200 });
    }),
  );
  const groupLabels = () =>
    Array.from(document.querySelectorAll(".kgd-group")).map(
      (el) => el.querySelector(".kgd-group-title strong")?.textContent,
    );

  const { unmount } = render(<KgDuplicatesPanel />);
  const select = await screen.findByRole("combobox", { name: "Order duplicate groups by" });
  expect(groupLabels()).toEqual(["Gamma Group", "Alpha Group", "Beta Group"]);

  await user.selectOptions(select, "name-asc");
  expect(groupLabels()).toEqual(["Alpha Group", "Beta Group", "Gamma Group"]);

  await user.selectOptions(select, "variants-desc");
  expect(groupLabels()).toEqual(["Gamma Group", "Beta Group", "Alpha Group"]);

  unmount();
  render(<KgDuplicatesPanel />);
  const select2 = await screen.findByRole("combobox", { name: "Order duplicate groups by" });
  await waitFor(() => expect((select2 as HTMLSelectElement).value).toBe("variants-desc"));
});

function twoGroupReport(): KgResolutionReport {
  const r = makeReport();
  r.clusters = [
    {
      ...cl("v-full", "Viviana (Cornelia) Cotirlea", 2, 1132, 32),
      alias_ids: ["v-6"],
      alias_labels: ["vivianacotirlea"],
      alias_values: ["vivianacotirlea"],
      alias_docs: [32],
    },
    {
      ...cl("mag-full", "Magdalena Cotirlea", 2, 66, 3),
      alias_ids: ["mag-1"],
      alias_labels: ["magdalenacotirlea"],
      alias_values: ["magdalenacotirlea"],
      alias_docs: [3],
    },
  ];
  r.merge_count = 2;
  return r;
}

function installTwoGroupMock() {
  const calls: Array<{ url: string; method: string; body?: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url, method, body });
      if (url.includes("/resolution/preview")) return new Response(JSON.stringify(twoGroupReport()), { status: 200 });
      if (url.includes("/entities/nodes")) return new Response("[]", { status: 200 });
      if (url.endsWith("/api/v1/entities/unite") && method === "POST") {
        const b = body as { canonical_id: string; display_name: string | null };
        return new Response(
          JSON.stringify({
            canonical: { id: b.canonical_id, tenant_id: "t1", entity_type: "PERSON", normalized_value: b.canonical_id, display_name: b.display_name, metadata: {} },
            merged_count: 1,
            skipped: 0,
            warnings: [],
          }),
          { status: 200 },
        );
      }
      if (/\/entities\/[^/]+\/split$/.test(url)) return new Response('{"status":"split"}', { status: 200 });
      return new Response("{}", { status: 200 });
    }),
  );
  return calls;
}

test("tick multiple groups and Unite selected groups merges each into its own survivor with one batch Undo", async () => {
  const user = userEvent.setup();
  const calls = installTwoGroupMock();
  render(<KgDuplicatesPanel />);

  const selectAll = await screen.findByRole("checkbox", { name: "Select all duplicate groups" });
  await user.click(selectAll);

  await user.click(screen.getByRole("button", { name: "Unite selected groups (2)" }));
  const dialog = screen.getByRole("dialog", { name: "Unite selected groups" });
  expect(dialog.textContent).toContain("Groups do NOT merge with each other");
  await user.click(screen.getByRole("button", { name: "Unite 2 groups" }));

  await waitFor(() => {
    const uniteCalls = calls.filter((c) => c.url.endsWith("/api/v1/entities/unite"));
    expect(uniteCalls.length).toBe(2);
    expect(uniteCalls[0].body).toMatchObject({ canonical_id: "v-full", alias_ids: ["v-6"] });
    expect(uniteCalls[1].body).toMatchObject({ canonical_id: "mag-full", alias_ids: ["mag-1"] });
  });

  const toast = await screen.findByRole("status", { name: "Merge result" });
  await user.click(within(toast).getByRole("button", { name: "Undo" }));
  await waitFor(() => {
    const splitCalls = calls.filter((c) => /\/entities\/[^/]+\/split$/.test(c.url));
    expect(splitCalls.length).toBe(2); // v-6 and mag-1 both split back out
  });
});

test("per-group checkbox and custom survivor radio respected in batch unite", async () => {
  const user = userEvent.setup();
  const calls = installTwoGroupMock();
  render(<KgDuplicatesPanel />);

  await screen.findByRole("checkbox", { name: "Select group Magdalena Cotirlea" });
  // Tick ONLY Magdalena group and switch its survivor to magdalenacotirlea variant
  await user.click(screen.getByRole("checkbox", { name: "Select group Magdalena Cotirlea" }));
  await user.click(screen.getByRole("radio", { name: "Survivor magdalenacotirlea" }));

  await user.click(screen.getByRole("button", { name: "Unite selected groups (1)" }));
  await user.click(screen.getByRole("button", { name: "Unite 1 groups" }));

  await waitFor(() => {
    const uniteCalls = calls.filter((c) => c.url.endsWith("/api/v1/entities/unite"));
    expect(uniteCalls.length).toBe(1);
    expect(uniteCalls[0].body).toMatchObject({
      canonical_id: "mag-1",
      alias_ids: ["mag-full"], // old canonical folds into the newly chosen survivor
      display_name: "magdalenacotirlea",
    });
  });
});
