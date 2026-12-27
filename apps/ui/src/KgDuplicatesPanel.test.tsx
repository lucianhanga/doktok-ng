import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

      if ((url.includes("/api/v1/entities/resolution/preview") || url.includes("/resolution/auto-merge")) && method === "POST") {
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
      if (url.includes("/resolution/preview") || url.includes("/resolution/auto-merge")) return new Response(JSON.stringify(report), { status: 200 });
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
      if (url.includes("/resolution/preview") || url.includes("/resolution/auto-merge")) return new Response(JSON.stringify(twoGroupReport()), { status: 200 });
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

function stubCustomFetch(handler: (url: string, method: string, body?: Record<string, unknown>) => Response | null) {
  const calls: Array<{ url: string; method: string; body?: Record<string, unknown> }> = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : undefined;
    calls.push({ url, method, body });
    const custom = handler(url, method, body);
    if (custom) return custom;
    if (url.includes("/family-suggestions")) return new Response("[]", { status: 200 });
    if (url.includes("/entities/nodes")) return new Response("[]", { status: 200 });
    return new Response("[]", { status: 200 });
  }));
  return calls;
}

function mockPhoneMatch(phone: boolean) {
  vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
    matches: phone && query === "(max-width: 640px)",
    media: query,
    onchange: null, addEventListener: () => {}, removeEventListener: () => {},
    addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
  } as MediaQueryList));
}

describe("Duplicates auto-unite integration & #1057 Simple / phone B4 UX", () => {
  it("calls backend auto-merge with 5 / 0.7 rule, shows info banner and only remaining groups", async () => {
    const remaining = makeReport().clusters.slice(0, 1);
    const calls = stubCustomFetch((url, method) => {
      if (url.includes("/resolution/auto-merge") && method === "POST") {
        return new Response(JSON.stringify({
          ...makeReport(), clusters: remaining, auto_merged_groups: 2, auto_merged_aliases: 6,
        }), { status: 200 });
      }
      return null;
    });
    render(<KgDuplicatesPanel mode="advanced" />);
    expect(await screen.findByText(/Automatically united 2 high-confidence groups/)).toBeInTheDocument();
    const autoCalls = calls.filter((c) => c.url.includes("/resolution/auto-merge"));
    expect(autoCalls).toHaveLength(1);
    expect(autoCalls[0].body).toEqual({ min_docs_exclusive: 5, min_survivor_share_exclusive: 0.7 });
    expect(document.querySelectorAll(".kgd-group")).toHaveLength(1);
    expect(document.querySelectorAll(".kgd-group-check")).toHaveLength(1);
    // Frontend did not re-merge manually (backend already did it)
    expect(calls.filter((c) => c.url.endsWith("/entities/unite"))).toHaveLength(0);
  });

  it("falls back to dry-run preview when auto-merge endpoint is busy/unavailable", async () => {
    stubCustomFetch((url, method) => {
      if (url.includes("/resolution/auto-merge")) return new Response("busy", { status: 409 });
      if (url.includes("/resolution/preview") && method === "POST") {
        return new Response(JSON.stringify(makeReport()), { status: 200 });
      }
      return null;
    });
    render(<KgDuplicatesPanel mode="advanced" />);
    expect(await screen.findByRole("button", { name: "Unite this group" })).toBeInTheDocument();
    expect(screen.queryByText(/Automatically united/)).not.toBeInTheDocument();
  });

  it("Simple mode renders statistics only (no merge/review controls) and switch button calls callback", async () => {
    const onSwitch = vi.fn();
    stubCustomFetch((url) => {
      if (url.includes("/resolution/auto-merge")) {
        return new Response(JSON.stringify({ ...makeReport(), auto_merged_groups: 3, auto_merged_aliases: 8 }), { status: 200 });
      }
      if (url.includes("/family-suggestions")) {
        return new Response(JSON.stringify([
          { family_name: "Hanga", members: [
            { id: "p1", tenant_id: "t1", entity_type: "PERSON", normalized_value: "daniel hanga", metadata: {} },
            { id: "p2", tenant_id: "t1", entity_type: "PERSON", normalized_value: "lucian hanga", metadata: {} },
          ], hidden_pairs: [] },
        ]), { status: 200 });
      }
      return null;
    });
    render(<KgDuplicatesPanel mode="simple" onSwitchToAdvanced={onSwitch} />);
    const region = await screen.findByRole("region", { name: "Duplicate statistics" });
    expect(region.textContent).toContain("Remaining proposed duplicate groups");
    expect(region.textContent).toContain("Auto-united 3 groups");
    expect(region.textContent).toMatch(/\d+ groups? · \d+ pairs?/);
    // Zero processing controls in Simple
    expect(within(region).queryByRole("button", { name: "Unite this group" })).toBeNull();
    expect(within(region).queryByRole("button", { name: /Approve/ })).toBeNull();
    expect(within(region).queryByRole("button", { name: /Reject/ })).toBeNull();
    expect(within(region).queryByRole("checkbox")).toBeNull();
    expect(within(region).queryByRole("radio")).toBeNull();
    expect(screen.queryByLabelText(/LLM check/)).toBeNull();

    await userEvent.click(within(region).getByRole("button", { name: "Switch to Advanced mode" }));
    expect(onSwitch).toHaveBeenCalledTimes(1);
  });

  it("phone Simple mode also shows stats only (never phone controls)", async () => {
    mockPhoneMatch(true);
    stubCustomFetch((url) => {
      if (url.includes("/resolution/auto-merge")) return new Response(JSON.stringify(makeReport()), { status: 200 });
      return null;
    });
    render(<KgDuplicatesPanel mode="simple" onSwitchToAdvanced={() => {}} />);
    const region = await screen.findByRole("region", { name: "Duplicate statistics" });
    expect(within(region).getByRole("button", { name: "Switch to Advanced mode" })).toBeInTheDocument();
    expect(screen.queryByRole("tablist", { name: "Duplicate review sections" })).toBeNull();
  });

  it("phone Advanced renders B4 underline text tabs, survivor share %, rename, skip, unite & basket/pairs", async () => {
    mockPhoneMatch(true);
    const calls = stubCustomFetch((url, method) => {
      if (url.includes("/resolution/auto-merge") && method === "POST") {
        return new Response(JSON.stringify(twoGroupReport()), { status: 200 });
      }
      if (url.endsWith("/api/v1/entities/unite") && method === "POST") {
        return new Response(JSON.stringify({
          canonical: { id: "x", tenant_id: "t1", entity_type: "PERSON", normalized_value: "v", display_name: "X", metadata: {} },
          merged_count: 1, skipped: 0, warnings: [],
        }), { status: 200 });
      }
      return null;
    });
    render(<KgDuplicatesPanel mode="advanced" onSwitchToAdvanced={() => {}} />);
    const tablist = await screen.findByRole("tablist", { name: "Duplicate review sections" });
    expect(within(tablist).getAllByRole("tab")).toHaveLength(3);
    expect(within(tablist).getByRole("tab", { name: /Groups/ })).toHaveAttribute("aria-selected", "true");

    // B4 open layout: share % visible on rows, no boxed .kgd-group cards
    await waitFor(() => expect(document.querySelector(".kgd-b4-name")).not.toBeNull());
    expect(document.querySelectorAll(".kgd-group")).toHaveLength(0);
    const radios = screen.getAllByRole("radio");
    expect(radios.length).toBeGreaterThan(1);

    // Rename custom name -> Unite sends custom display_name to /entities/unite
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const nameInput = screen.getByLabelText("New node name");
    fireEvent.change(nameInput, { target: { value: "Custom Survivor Name" } });
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(document.querySelector(".kgd-b4-name")?.textContent).toBe("Custom Survivor Name");

    const firstGroupUnite = screen.getByRole("button", { name: /Unite \d+ into one/ });
    const uniteCountBefore = calls.filter((c) => c.url.endsWith("/entities/unite")).length;
    fireEvent.click(firstGroupUnite);
    await waitFor(() => {
      const uc = calls.filter((c) => c.url.endsWith("/entities/unite"));
      expect(uc.length).toBe(uniteCountBefore + 1);
      expect(uc[uc.length - 1].body?.display_name).toBe("Custom Survivor Name");
    });
    // Undo toast appears with real undo handler
    expect(await screen.findByRole("status", { name: "Merge result" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss merge result" }));

    // Pairs tab renders pair triage actions
    fireEvent.click(within(tablist).getByRole("tab", { name: /Pairs/ }));
    expect(await screen.findByRole("button", { name: "Reject" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rename & merge…" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Rename & merge…" }));
    expect(await screen.findByRole("dialog", { name: "Unite selected entities" })).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/Close unite dialog/));

    // Basket tab shows Empty / Unite controls (basket initially 0 on phone)
    fireEvent.click(within(tablist).getByRole("tab", { name: /Basket/ }));
    expect(await screen.findByText(/Basket is empty/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Empty" })).toBeDisabled();
  });
});

test("phone pair Approve passes best clean plain display_name and Swap flips survivor (#1061)", async () => {
  mockPhoneMatch(true);
  const pairReport = {
    ...makeReport(),
    clusters: [],
    review: [
      {
        entity_type: "PERSON",
        canonical_id: "blob-c",
        canonical_value: "dr.med.grigorecipriandeaconescu",
        alias_id: "clean-a",
        alias_value: "Grigore Ciprian Deaconescu",
        method: "token_subset",
        score: 0.85,
      },
    ],
  };
  const calls = stubCustomFetch((url, method) => {
    if (url.includes("/resolution/auto-merge") && method === "POST") {
      return new Response(JSON.stringify(pairReport), { status: 200 });
    }
    if (url.endsWith("/api/v1/entities/unite") && method === "POST") {
      return new Response(JSON.stringify({
        canonical: { id: "clean-a", tenant_id: "t1", entity_type: "PERSON", normalized_value: "grigore", display_name: "Grigore Ciprian Deaconescu", metadata: {} },
        merged_count: 1, skipped: 0, warnings: [],
      }), { status: 200 });
    }
    return null;
  });
  render(<KgDuplicatesPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("tab", { name: /Pairs/ }));
  await screen.findByText(/Pair 1 of 1/);

  // Backend sent blob as canonical (old data / review fallback): Approve still sends clean label.
  fireEvent.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() => {
    const uc = calls.filter((c) => c.url.endsWith("/entities/unite"));
    expect(uc.length).toBe(1);
    expect(uc[0].body?.display_name).toBe("Grigore Ciprian Deaconescu");
  });
});

test("phone pair Swap toggles survivor used by Approve (#1061)", async () => {
  mockPhoneMatch(true);
  const pairReport = {
    ...makeReport(),
    clusters: [],
    review: [
      {
        entity_type: "PERSON",
        canonical_id: "canon-x",
        canonical_value: "Canonical One",
        alias_id: "alias-y",
        alias_value: "Alias Two",
        method: "fuzzy_trgm",
        score: 0.7,
      },
    ],
  };
  const calls = stubCustomFetch((url, method) => {
    if (url.includes("/resolution/auto-merge") && method === "POST") {
      return new Response(JSON.stringify(pairReport), { status: 200 });
    }
    if (url.endsWith("/api/v1/entities/unite") && method === "POST") {
      return new Response(JSON.stringify({
        canonical: { id: "alias-y", tenant_id: "t1", entity_type: "PERSON", normalized_value: "alias two", display_name: "Alias Two", metadata: {} },
        merged_count: 1, skipped: 0, warnings: [],
      }), { status: 200 });
    }
    return null;
  });
  render(<KgDuplicatesPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("tab", { name: /Pairs/ }));
  await screen.findByText(/Pair 1 of 1/);
  fireEvent.click(screen.getByRole("button", { name: "Swap merge direction" }));
  fireEvent.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() => {
    const uc = calls.filter((c) => c.url.endsWith("/entities/unite"));
    expect(uc.length).toBe(1);
    expect(uc[0].body?.canonical_id).toBe("alias-y");
    expect(uc[0].body?.alias_ids).toEqual(["canon-x"]);
  });
});

function statusPayload(overrides: Record<string, unknown> = {}) {
  return {
    running: false,
    run_phase: null,
    run_progress: 0,
    run_started_at: null,
    next_run_at: new Date(Date.now() + 50_000).toISOString(),
    server_time: new Date().toISOString(),
    interval_seconds: 60,
    guard_active: false,
    last_duration_ms: 420,
    last_finished_at: null,
    last_scheduled_finished_at: null,
    last_merged_groups: 0,
    last_merged_aliases: 0,
    last_trigger: "schedule",
    last_error: null,
    enabled: true,
    ...overrides,
  };
}

test("Advanced groups hairline is a pure line with numbers only in tooltip (#1064)", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/resolution/status")) {
        return new Response(JSON.stringify(statusPayload({ guard_active: true })), { status: 200 });
      }
      if (url.includes("/resolution/auto-merge") || url.includes("/resolution/preview")) {
        return new Response(JSON.stringify(makeReport()), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  render(<KgDuplicatesPanel mode="advanced" />);
  const bar = await screen.findByTestId("kg-resolution-hairline");
  await waitFor(() =>
    expect(bar.getAttribute("aria-label")).toMatch(/waiting \(resolution guard active\)/),
  );
  expect(bar).toHaveTextContent("");
  const fill = screen.getByTestId("kg-resolution-hairline-fill");
  expect(fill.style.backgroundImage).toContain("repeating-linear-gradient");
});

test("Scheduled auto-merge completion refreshes groups via read-only preview, not auto-merge (#1064)", async () => {
  let statusCalls = 0;
  const calls: Array<{ url: string; method: string }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      calls.push({ url, method });
      if (url.includes("/resolution/status")) {
        statusCalls += 1;
        const finished = statusCalls >= 2 ? "2026-12-27T11:00:00Z" : null;
        return new Response(
          JSON.stringify(
            statusPayload({
              last_scheduled_finished_at: finished,
              last_finished_at: finished,
              last_merged_groups: 1,
              last_merged_aliases: 2,
            }),
          ),
          { status: 200 },
        );
      }
      if (url.includes("/resolution/auto-merge") || url.includes("/resolution/preview")) {
        return new Response(JSON.stringify(makeReport()), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  render(<KgDuplicatesPanel mode="advanced" />);
  await screen.findByText("Viviana (Cornelia) Cotirlea", { selector: "strong" });
  await waitFor(
    () => {
      const previewPosts = calls.filter(
        (c) => c.method === "POST" && c.url.includes("/resolution/preview"),
      );
      expect(previewPosts.length).toBeGreaterThanOrEqual(1);
    },
    { timeout: 5000 },
  );
  const autoPosts = calls.filter(
    (c) => c.method === "POST" && c.url.includes("/resolution/auto-merge"),
  );
  expect(autoPosts.length).toBe(1);
}, 7000);

test("Simple mode does not render the auto-merge hairline (#1064)", () => {
  installFetchMock();
  render(<KgDuplicatesPanel mode="simple" />);
  expect(screen.queryByTestId("kg-resolution-hairline")).toBeNull();
});
