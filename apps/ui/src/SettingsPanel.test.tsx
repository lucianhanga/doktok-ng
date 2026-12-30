import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { SettingsPanel } from "./SettingsPanel";
import { clearSession } from "./session";

beforeEach(() => {
  localStorage.removeItem("doktok-ui-mode");
});
afterEach(() => {
  clearSession();
  vi.restoreAllMocks();
});

const CATALOG = {
  pipeline: [
    { provider: "ollama", model: "qwen3.6:27b", label: "Qwen3.6 27B", contexts: [8192, 16384, 32768], supports_reasoning: true },
  ],
  rag: [
    { provider: "ollama", model: "qwen3.6:27b", label: "Qwen3.6 27B", contexts: [32768], supports_reasoning: true },
  ],
  ner: [
    { provider: "gliner", model: "gliner-large-v2.1", label: "GLiNER Large v2.1", contexts: [512], supports_reasoning: false, requires_egress: false },
    { provider: "openai", model: "test-openai-model", label: "Test OpenAI model", contexts: [128000], supports_reasoning: false, requires_egress: true },
  ],
  quick: [
    { provider: "openai", model: "gpt-6-luna", label: "OpenAI gpt-6-luna", contexts: [128000], supports_reasoning: true, requires_egress: true },
  ],
  keg: [
    { provider: "gliner-relex", model: "relex-base-v1", label: "ReLEx Base v1", contexts: [512], supports_reasoning: false, requires_egress: false },
    { provider: "openai", model: "test-openai-model", label: "Test OpenAI model", contexts: [128000], supports_reasoning: false, requires_egress: true },
  ],
  rerank: [
    { provider: "qwen-reranker", model: "Qwen/Qwen3-Reranker-0.6B", label: "Qwen3-Reranker 0.6B", contexts: [32768], supports_reasoning: false, requires_egress: false },
    { provider: "qwen-reranker", model: "Qwen/Qwen3-Reranker-4B", label: "Qwen3-Reranker 4B", contexts: [32768], supports_reasoning: false, requires_egress: false },
  ],
  reasoning_levels: ["off", "low", "medium", "high"],
};
const AI = {
  pipeline: { provider: "ollama", model: "qwen3.6:27b", num_ctx: 8192, reasoning: "off" },
  rag: { provider: "ollama", model: "qwen3.6:27b", num_ctx: 32768, reasoning: "off" },
  ner: { provider: "gliner", model: "gliner-large-v2.1", num_ctx: 512, reasoning: "off" },
  keg: { provider: "gliner-relex", model: "relex-base-v1", num_ctx: 512, reasoning: "off" },
  rerank: { provider: "qwen-reranker", model: "Qwen/Qwen3-Reranker-0.6B", num_ctx: 32768, reasoning: "off" },
  embedding: { ollama_base_url: null },
  ollama_base_url_default: "http://localhost:11434",
  openai_api_key_set: false,
};
const DRP = {
  read_only: true,
  status: {
    files: { state: "ok", last_run_at: "2026-06-17T00:00:00Z", age_seconds: 60, detail: "restic" },
    pg: { state: "ok", last_run_at: "2026-06-17T00:00:00Z", age_seconds: 30, detail: "diff" },
    offsite: { state: "stale", last_run_at: "2026-06-16T00:00:00Z", age_seconds: 99999, detail: "" },
    drill: { state: "unknown", last_run_at: null, age_seconds: null, detail: "" },
    wal_lag_seconds: 40,
    status_source_available: true,
  },
  config: {
    rpo_files_seconds: 900,
    rpo_pg_seconds: 60,
    rpo_offsite_seconds: 3600,
    rto_seconds: 14400,
    repo_location: "/var/lib/doktok/backups",
    azure_container: "doktok-backups",
    immutability_enabled: true,
    encryption_keys_configured: true,
    azure_credentials_configured: false,
  },
};

const HISTORY = {
  source_available: true,
  integrity_ok: true,
  truncated: false,
  total_returned: 2,
  events: [
    {
      ts: "2026-06-17T00:05:00Z",
      leg: "files",
      event: "success",
      ok: true,
      size: "662 MiB",
      item_count: 287,
      backup_id: "a1b2c3d4e5f6a7b8",
      duration_ms: 4200,
      detail: "restic snapshot complete",
      seq: 2,
    },
    {
      ts: "2026-06-16T00:00:00Z",
      leg: "offsite",
      event: "failure",
      ok: false,
      size: "",
      item_count: null,
      backup_id: "",
      duration_ms: null,
      detail: "azure unreachable",
      seq: 1,
    },
  ],
};

// Per-test overrides for the new DRP/backup endpoints; reset by each mockApi() call.
let historyResponse: unknown = HISTORY;
let callerInfoBody: Record<string, unknown> = {
  user_id: "u1", actor_id: "user:u1", role: "admin", no_egress: false, platform_admin: false, drp_operator: false, maintenance: false,
};
let drillResponder: () => Response = () =>
  new Response(
    JSON.stringify({ accepted: true, detail: "Drill requested.", last_drill_at: null }),
    { status: 200 },
  );

// Portable backup: per-test responders for start, status (polled), and the download POST.
const READY_INFO = {
  export_id: "exp-1",
  status: "ready",
  created_at: "2026-06-17T01:00:00Z",
  size_bytes: 694157312, // 662 MiB
  app_version: "1.2.3",
  pg_version: "16.2",
  member_count: 287,
  error: "",
};
let backupStartResponder: () => Response = () =>
  new Response(JSON.stringify({ ...READY_INFO, status: "building", size_bytes: null }), {
    status: 200,
  });
let backupStatusResponder: () => Response = () =>
  new Response(JSON.stringify(READY_INFO), { status: 200 });
let backupDownloadResponder: () => Response = () =>
  new Response("encrypted-bytes", {
    status: 200,
    headers: {
      "Content-Type": "application/octet-stream",
      "Content-Disposition": 'attachment; filename="doktok-backup-20260617.tgz.enc"',
    },
  });

// Portable restore (Phase 2b): per-test responders for preview (POST), apply (POST), and the polled
// status (GET). The status responder is a function so a test can advance it across polls (e.g.
// applying -> done). The default status is the neutral idle state.
const OK_PREVIEW = {
  staged_id: "stg-1",
  ok: true,
  compatible: true,
  app_version: "1.2.3",
  pg_version: "16.2",
  created_at: "2026-06-17T01:00:00Z",
  member_count: 287,
  total_bytes: 694157312, // 662 MiB
  secrets_key_match: true,
  warnings: [],
  errors: [],
};
let restorePreviewResponder: () => Response = () =>
  new Response(JSON.stringify(OK_PREVIEW), { status: 200 });
let restoreApplyResponder: () => Response = () =>
  new Response(
    JSON.stringify({ accepted: true, restore_id: "rst-1", detail: "Restore started." }),
    { status: 200 },
  );
let restoreStatusResponder: () => Response = () =>
  new Response(
    JSON.stringify({
      state: "idle",
      step: "",
      started_at: null,
      finished_at: null,
      detail: "",
      restore_id: "",
    }),
    { status: 200 },
  );

// Overridable AI catalog / settings / PUT responders (no-egress gate tests). Default to the
// egress-free fixtures above so the existing tests are unaffected.
let catalogResponse: unknown = CATALOG;
let aiResponse: unknown = AI;
let aiPutResponder: ((body: string | undefined) => Response) | null = null;
// Tenant override endpoints (epic #708): per-test responder; defaults to echoing aiResponse.
let overrideResponder: (method: string, body: string | undefined) => Response = () =>
  new Response(JSON.stringify(aiResponse), { status: 200 });

function mockApi() {
  catalogResponse = CATALOG;
  aiResponse = AI;
  aiPutResponder = null;
  overrideResponder = () => new Response(JSON.stringify(aiResponse), { status: 200 });
  historyResponse = HISTORY;
  callerInfoBody = { user_id: "u1", actor_id: "user:u1", role: "admin", no_egress: false, platform_admin: false, drp_operator: false, maintenance: false };
  drillResponder = () =>
    new Response(
      JSON.stringify({ accepted: true, detail: "Drill requested.", last_drill_at: null }),
      { status: 200 },
    );
  backupStartResponder = () =>
    new Response(JSON.stringify({ ...READY_INFO, status: "building", size_bytes: null }), {
      status: 200,
    });
  backupStatusResponder = () => new Response(JSON.stringify(READY_INFO), { status: 200 });
  backupDownloadResponder = () =>
    new Response("encrypted-bytes", {
      status: 200,
      headers: {
        "Content-Type": "application/octet-stream",
        "Content-Disposition": 'attachment; filename="doktok-backup-20260617.tgz.enc"',
      },
    });
  restorePreviewResponder = () => new Response(JSON.stringify(OK_PREVIEW), { status: 200 });
  restoreApplyResponder = () =>
    new Response(
      JSON.stringify({ accepted: true, restore_id: "rst-1", detail: "Restore started." }),
      { status: 200 },
    );
  restoreStatusResponder = () =>
    new Response(
      JSON.stringify({
        state: "idle",
        step: "",
        started_at: null,
        finished_at: null,
        detail: "",
        restore_id: "",
      }),
      { status: 200 },
    );
  const calls: { url: string; method: string; body?: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push({ url, method: init?.method ?? "GET", body: init?.body as string | undefined });
      const method = init?.method ?? "GET";
      if (url.includes("/settings/drp/history"))
        return new Response(JSON.stringify(historyResponse), { status: 200 });
      if (url.endsWith("/settings/drp/drill") && method === "POST") return drillResponder();
      // Portable backup endpoints (order matters: the download path is more specific than start).
      if (url.includes("/settings/backup/export/status")) return backupStatusResponder();
      if (/\/settings\/backup\/export\/[^/]+\/download$/.test(url) && method === "POST")
        return backupDownloadResponder();
      if (url.endsWith("/settings/backup/export") && method === "POST") return backupStartResponder();
      // Portable restore endpoints (status is GET; preview + apply are POST).
      if (url.includes("/settings/backup/restore/status")) return restoreStatusResponder();
      if (url.endsWith("/settings/backup/restore/preview") && method === "POST")
        return restorePreviewResponder();
      if (/\/settings\/backup\/restore\/[^/]+\/apply$/.test(url) && method === "POST")
        return restoreApplyResponder();
      if (url.endsWith("/catalog")) return new Response(JSON.stringify(catalogResponse), { status: 200 });
      if (url.endsWith("/test-ollama"))
        return new Response(
          JSON.stringify({
            ok: true,
            detail: "reachable - 2 model(s) installed",
            url: "x",
            model: "",
            model_present: null,
          }),
          { status: 200 },
        );
      if (url.endsWith("/warmup-ollama"))
        return new Response(
          JSON.stringify({ ok: true, detail: "model loaded", url: "x", model: "qwen3.6:27b" }),
          { status: 200 },
        );
      if (url.endsWith("/test-openai"))
        return new Response(
          JSON.stringify({ ok: true, detail: "valid - 50 models available" }),
          { status: 200 },
        );
      if (url.endsWith("/settings/ai/override") && (method === "PUT" || method === "DELETE"))
        return overrideResponder(method, init?.body as string | undefined);
      if (url.endsWith("/settings/ai") && method === "GET")
        return new Response(JSON.stringify(aiResponse), { status: 200 });
      if (url.endsWith("/settings/ocr/recommendation"))
        return new Response(
          JSON.stringify({ engine: "rapidocr", concurrency: 2, reason: "Intel CPU - OpenVINO." }),
          { status: 200 },
        );
      if (url.endsWith("/settings/ocr") && method === "GET")
        return new Response(JSON.stringify({ ocr_concurrency: 4 }), { status: 200 });
      if (url.includes("/api/v1/caller/info"))
        return new Response(JSON.stringify(callerInfoBody), { status: 200 });
      if (url.includes("/settings/drp/restore-points") && method === "GET")
        return new Response(JSON.stringify({
          source_available: true,
          updated_at: "2026-06-17T00:00:00Z",
          local: [],
          azure: [],
        }), { status: 200 });
      if (url.endsWith("/settings/drp") && method === "GET")
        return new Response(JSON.stringify(DRP), { status: 200 });
      if (url.endsWith("/settings/ocr") && method === "PUT")
        return new Response(init?.body as string, { status: 200 }); // echo
      // PUT /settings/ai: a test may install a responder (e.g. a 422 egress rejection); otherwise
      // echo back the body with the key masked.
      if (aiPutResponder) return aiPutResponder(init?.body as string | undefined);
      const sent = init?.body ? JSON.parse(init.body as string) : {};
      return new Response(
        JSON.stringify({ pipeline: sent.pipeline, rag: sent.rag, ner: sent.ner, keg: sent.keg, rerank: sent.rerank, embedding: sent.embedding, openai_api_key_set: false }),
        { status: 200 },
      );
    }),
  );
  return calls;
}

/** The AI model controls now live under the "Model stack" sub-menu; navigate there first. */
async function gotoModelStack() {
  fireEvent.click(await screen.findByRole("tab", { name: "Model stack" }));
}

test("renders AI model selectors from the catalog and current settings", async () => {
  mockApi();
  render(<SettingsPanel />);
  await gotoModelStack();
  await waitFor(() => expect(screen.getByLabelText("Data pipeline model")).toBeInTheDocument());
  expect(screen.getByLabelText("Document interrogation model")).toBeInTheDocument();
  // An unmodified override equals the effective value, so the pickers show "Use default".
  expect(screen.getByLabelText("Data pipeline reasoning")).toHaveValue("__default__");
  expect(screen.getByLabelText("Data pipeline model")).toHaveValue("__default__");
});

test("renders NER and KEG model selectors from the catalog and current settings", async () => {
  mockApi();
  render(<SettingsPanel />);
  await gotoModelStack();
  await waitFor(() =>
    expect(screen.getByLabelText("Entity recognition (NER) model")).toBeInTheDocument(),
  );
  expect(screen.getByLabelText("Knowledge graph (relations) model")).toBeInTheDocument();
});

test("Tenant defaults card shows the tenant inheritance baseline and aligns 1:1 with right column (#1300)", async () => {
  mockApi();
  const lunaOpt = {
    provider: "openai",
    model: "gpt-6-luna",
    label: "OpenAI gpt-6-luna",
    contexts: [256000, 128000, 512000],
    supports_reasoning: true,
    requires_egress: true,
  };
  catalogResponse = { ...CATALOG, pipeline: [...CATALOG.pipeline, lunaOpt] };
  const tenantDefs = {
    ...AI,
    pipeline: { provider: "openai", model: "gpt-6-luna", num_ctx: 256000, reasoning: "low" },
    quick: { provider: "openai", model: "gpt-6-luna", num_ctx: 256000, reasoning: "low" },
  };
  aiResponse = {
    ...AI,
    quick: tenantDefs.quick,
    pipeline: { provider: "ollama", model: "qwen3.6:27b", num_ctx: 8192, reasoning: "off" },
    defaults: AI,
    tenant_defaults: tenantDefs,
  };
  render(<SettingsPanel />);
  await gotoModelStack();

  const leftHead = await screen.findByText("Tenant defaults (read-only)");
  const leftCard = leftHead.closest(".settings-card") as HTMLElement;
  const rightHead = screen.getByText("Your tenant override", { selector: "h4" });
  const rightCard = rightHead.closest(".settings-card") as HTMLElement;
  expect(leftCard).not.toBeNull();
  expect(rightCard).not.toBeNull();

  expect(leftCard.children).toHaveLength(10);
  expect(rightCard.children).toHaveLength(10);
  expect(leftCard.querySelectorAll(".settings-purpose")).toHaveLength(9);

  const titles = (card: HTMLElement) =>
    Array.from(card.querySelectorAll(":scope > .settings-purpose > h4")).map(
      (h) => (h.childNodes[0]?.textContent ?? "").trim(),
    );
  expect(titles(leftCard)).toEqual(titles(rightCard));

  const leftBlocks = leftCard.querySelectorAll(":scope > .settings-purpose");
  // Purpose block 0 = pipeline: tenantDefaults openai gpt-6-luna 256k, NOT env ollama or current right override.
  expect(leftBlocks[0]).toHaveTextContent("openai · gpt-6-luna");
  expect(leftBlocks[0]).toHaveTextContent("256,000 tokens");
  // Purpose block 3 = Question understanding (quick), aligned with right block 3.
  expect(leftBlocks[3]).toHaveTextContent("Question understanding (quick)");
  expect(leftBlocks[3]).toHaveTextContent("openai · gpt-6-luna");
  expect(within(leftBlocks[0] as HTMLElement).queryByText(/qwen3\.6:27b/)).toBeNull();

  // Right pipeline picker shows current model's contexts (legacy value preserved if off-list),
  // and after switching model to gpt-6-luna offers the larger luna contexts.
  const ctxSelect = screen.getByLabelText("Data pipeline context") as HTMLSelectElement;
  expect(ctxSelect.value).toBe("8192");
  expect(within(ctxSelect).getByText("8,192 tokens")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Data pipeline model"), { target: { value: "openai:gpt-6-luna" } });
  const lunaCtxSelect = screen.getByLabelText("Data pipeline context") as HTMLSelectElement;
  expect(within(lunaCtxSelect).getByText("128,000 tokens")).toBeInTheDocument();
  expect(within(lunaCtxSelect).getByText("256,000 tokens")).toBeInTheDocument();
  fireEvent.change(lunaCtxSelect, { target: { value: "256000" } });
  expect((screen.getByLabelText("Data pipeline context") as HTMLSelectElement).value).toBe("256000");

  // Switching to a local model snaps to a SMALL local context (8192, never 256k/900k);
  // switching back to luna defaults to its recommended 256,000 (contexts[0]), never 900,000.
  fireEvent.change(screen.getByLabelText("Data pipeline model"), { target: { value: "ollama:qwen3.6:27b" } });
  expect((screen.getByLabelText("Data pipeline context") as HTMLSelectElement).value).toBe("8192");
  fireEvent.change(screen.getByLabelText("Data pipeline model"), { target: { value: "openai:gpt-6-luna" } });
  expect((screen.getByLabelText("Data pipeline context") as HTMLSelectElement).value).toBe("256000");
});

test("shows the device-aware OCR recommendation hint", async () => {
  mockApi();
  render(<SettingsPanel />);
  await gotoModelStack();
  await waitFor(() =>
    expect(screen.getByText(/Recommended for this device/i)).toBeInTheDocument(),
  );
  expect(screen.getByText(/rapidocr @ 2 parallel/i)).toBeInTheDocument();
});

test("shows the DRP Option B status overview on its Settings sub-tab", async () => {
  mockApi();
  render(<SettingsPanel />);
  await waitFor(() => expect(screen.getByRole("tab", { name: "DRP" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("tab", { name: "DRP" }));
  await waitFor(() => expect(screen.getByText("Local (4h)")).toBeInTheDocument());
  expect(screen.getByText("Azure (24h)")).toBeInTheDocument();
  expect(screen.getByText("Backup overdue")).toBeInTheDocument(); // offsite fixture is stale
  expect(screen.getByText(/platform administrator required/i)).toBeInTheDocument(); // non-operator read-only
});

async function openDrpAdvanced() {
  await waitFor(() => expect(screen.getByRole("tab", { name: "DRP" })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("tab", { name: "DRP" }));
  const advLink = await screen.findByRole("button", { name: "Advanced" });
  fireEvent.click(advLink);
}

test("renders the backup history compact rows and expands event details", async () => {
  mockApi();
  render(<SettingsPanel />);
  await openDrpAdvanced();
  await waitFor(() => expect(screen.getByRole("heading", { name: "Backup history" })).toBeInTheDocument());
  expect(screen.getByText("662 MiB")).toBeInTheDocument();
  const rowBtn = screen.getByText("662 MiB").closest("button") as HTMLElement;
  fireEvent.click(rowBtn);
  expect(screen.getByText("restic snapshot complete")).toBeInTheDocument();
  expect(screen.getByText(/a1b2c3d4/)).toBeInTheDocument();
  const azRow = screen.getByText("Azure", { selector: ".drp2-log-mid span" }).closest("button") as HTMLElement;
  fireEvent.click(azRow);
  expect(screen.getByText("azure unreachable")).toBeInTheDocument();
});

test("shows the neutral empty state when no backup history exists", async () => {
  mockApi();
  historyResponse = {
    source_available: false,
    integrity_ok: true,
    truncated: false,
    total_returned: 0,
    events: [],
  };
  render(<SettingsPanel />);
  await openDrpAdvanced();
  await waitFor(() => expect(screen.getByText("No backup history yet.")).toBeInTheDocument());
});

test("shows a prominent integrity warning when the log fails its check", async () => {
  mockApi();
  historyResponse = { ...HISTORY, integrity_ok: false };
  render(<SettingsPanel />);
  await openDrpAdvanced();
  await waitFor(() => expect(screen.getByText(/integrity check failed/i)).toBeInTheDocument());
});

test("DRP non-operator callers get status + history only, with no restore/export/drill controls (#700)", async () => {
  mockApi();
  render(<SettingsPanel />);
  await openDrpAdvanced();
  await screen.findByRole("heading", { name: "Backup history" });
  expect(screen.queryByRole("button", { name: "Back up now" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Restore…" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Open Local backup details and actions" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Open Portable archive details and actions" }));
  const dialog = await screen.findByRole("dialog", { name: "Portable archive" });
  expect(within(dialog).queryByRole("button", { name: "Export & download" })).toBeNull();
  fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
});

// ---- No-egress gate (Settings -> AI models) ----

const OPENAI_OPTION = {
  provider: "openai",
  model: "gpt-5-nano",
  label: "GPT-5 nano",
  contexts: [128000],
  supports_reasoning: true,
  requires_egress: true,
};

test("under no-egress, an OpenAI option in the pipeline picker is disabled and labelled blocked", async () => {
  mockApi();
  catalogResponse = {
    ...CATALOG,
    no_egress: true,
    pipeline: [...CATALOG.pipeline, OPENAI_OPTION],
  };
  aiResponse = { ...AI, no_egress: true };
  render(<SettingsPanel />);
  await gotoModelStack();
  await waitFor(() => expect(screen.getByLabelText("Data pipeline model")).toBeInTheDocument());

  // The remote option is greyed out in place (not hidden) and the reason rides in its text.
  const pipeline = screen.getByLabelText("Data pipeline model") as HTMLSelectElement;
  const blocked = within(pipeline).getByRole("option", {
    name: /GPT-5 nano \(blocked by no-egress\)/i,
  });
  expect(blocked).toBeDisabled();
  // The picker itself stays editable (#708) - only the remote option is blocked.
  expect(within(pipeline).getByRole("option", { name: "Qwen3.6 27B" })).not.toBeDisabled();
});

test("a pipeline blocked_reason of openai_selected shows the red block, not the key-missing message", async () => {
  mockApi();
  aiResponse = {
    ...AI,
    no_egress: true,
    purpose_status: {
      pipeline: { requires_egress: true, usable: false, blocked_reason: "openai_selected" },
      rag: { requires_egress: false, usable: true, blocked_reason: null },
      embedding: { requires_egress: false, usable: true, blocked_reason: null },
    },
  };
  render(<SettingsPanel />);
  await gotoModelStack();
  // Use exact string to match only the <strong> element (not the option suffix " (blocked by no-egress)").
  await waitFor(() => expect(screen.getByText("Blocked by no-egress")).toBeInTheDocument());
  // The policy block must NEVER be conflated with the missing-key state.
  expect(screen.queryByText(/Needs an OpenAI API key/i)).not.toBeInTheDocument();
});

test("a blocked_reason of openai_key_missing shows the distinct key-needed message, not a policy block", async () => {
  mockApi();
  aiResponse = {
    ...AI,
    no_egress: false,
    purpose_status: {
      pipeline: { requires_egress: true, usable: false, blocked_reason: "openai_key_missing" },
      rag: { requires_egress: false, usable: true, blocked_reason: null },
      embedding: { requires_egress: false, usable: true, blocked_reason: null },
    },
  };
  render(<SettingsPanel />);
  await gotoModelStack();
  await waitFor(() => expect(screen.getByText(/Needs an OpenAI API key/i)).toBeInTheDocument());
  expect(screen.queryByText(/Blocked by no-egress/i)).not.toBeInTheDocument();
});

test("the posture badge reflects no_egress on and off", async () => {
  mockApi();
  aiResponse = { ...AI, no_egress: true };
  const { unmount } = render(<SettingsPanel />);
  await gotoModelStack();
  await waitFor(() => expect(screen.getByText("Data stays on this host")).toBeInTheDocument());
  unmount();

  aiResponse = { ...AI, no_egress: false };
  render(<SettingsPanel />);
  await gotoModelStack();
  await waitFor(() =>
    expect(screen.getByText("Remote models permitted")).toBeInTheDocument(),
  );
});

// ---- No-egress toggle (user-configurable posture) ----

test("the no-egress toggle edits the tenant posture; the host lock disables it (#708)", async () => {
  mockApi();
  aiResponse = { ...AI, no_egress: true };
  const { unmount } = render(<SettingsPanel />);
  await gotoModelStack();
  const toggle = await screen.findByRole("switch", { name: /Keep data on this host/i });
  expect(toggle).toBeChecked();
  expect(toggle).not.toBeDisabled();
  unmount();

  // When the host enforces no-egress the toggle is locked on and says so.
  aiResponse = { ...AI, no_egress: true, no_egress_locked: true };
  render(<SettingsPanel />);
  await gotoModelStack();
  const locked = await screen.findByRole("switch", { name: /Keep data on this host/i });
  expect(locked).toBeChecked();
  expect(locked).toBeDisabled();
  expect(screen.getByText(/Enforced by the host/i)).toBeInTheDocument();
});

// ---- Tenant model-stack override (epic #708) ----

test("the tenant override card is editable; embedding and OCR stay deployment-global (#708)", async () => {
  mockApi();
  render(<SettingsPanel />);
  await gotoModelStack();
  const pipeline = await screen.findByLabelText("Data pipeline model");
  expect(pipeline).not.toBeDisabled();
  expect(screen.getByRole("button", { name: /Save for this tenant/i })).toBeInTheDocument();
  expect(screen.getByLabelText("Embedding model")).toBeDisabled();
  // OCR is shown read-only (deployment-global) - no engine picker.
  expect(screen.queryByLabelText("OCR engine")).not.toBeInTheDocument();
});

test("Save writes only the purposes that differ from the effective stack (#708)", async () => {
  const calls = mockApi();
  catalogResponse = {
    ...CATALOG,
    pipeline: [
      ...CATALOG.pipeline,
      {
        provider: "ollama",
        model: "qwen3.6:8b",
        label: "Qwen3.6 8B",
        contexts: [8192],
        supports_reasoning: true,
      },
    ],
  };
  render(<SettingsPanel />);
  await gotoModelStack();
  const picker = await screen.findByLabelText("Data pipeline model");
  fireEvent.change(picker, { target: { value: "ollama:qwen3.6:8b" } });
  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));
  await waitFor(() => expect(screen.getByText(/Saved for your tenant/i)).toBeInTheDocument());

  const put = calls.find((c) => c.method === "PUT" && c.url.endsWith("/settings/ai/override"));
  expect(put).toBeDefined();
  const body = JSON.parse(put!.body!);
  expect(body.pipeline).toEqual({
    provider: "ollama",
    model: "qwen3.6:8b",
    num_ctx: 8192,
    reasoning: "off",
  });
  // Untouched purposes go as null (= inherit the layers below).
  expect(body.rag).toBeNull();
  expect(body.ner).toBeNull();
  expect(body.keg).toBeNull();
  expect(body.rerank).toBeNull();
});

test("Reset to defaults DELETEs the tenant override (#708)", async () => {
  const calls = mockApi();
  aiResponse = { ...AI, override: { pipeline: AI.pipeline } };
  render(<SettingsPanel />);
  await gotoModelStack();
  await screen.findByLabelText("Data pipeline model");
  fireEvent.click(screen.getByRole("button", { name: /Reset to defaults/i }));
  await waitFor(() =>
    expect(screen.getByText(/Back to the deployment defaults/i)).toBeInTheDocument(),
  );
  expect(
    calls.some((c) => c.method === "DELETE" && c.url.endsWith("/settings/ai/override")),
  ).toBe(true);
});

// ---- Tenant OpenAI API key (#719) ----

const overridePuts = (calls: { url: string; method: string; body?: string }[]) =>
  calls.filter((c) => c.method === "PUT" && c.url.endsWith("/settings/ai/override"));

test("Save sends a typed tenant OpenAI key; untouched it is omitted (#719)", async () => {
  const calls = mockApi();
  // A realistic save response: the server persists the OpenAI NER purpose, so the draft keeps
  // an OpenAI purpose (and the key field stays ungated) after the first save.
  const savedAi = {
    ...AI,
    ner: { provider: "openai", model: "test-openai-model", num_ctx: 128000, reasoning: "off" },
    override: {
      ner: { provider: "openai", model: "test-openai-model", num_ctx: 128000, reasoning: "off" },
    },
  };
  overrideResponder = () => new Response(JSON.stringify(savedAi), { status: 200 });
  render(<SettingsPanel />);
  await gotoModelStack();
  // The key field gates on an OpenAI draft purpose (#721): pick one (NER has an OpenAI option).
  fireEvent.change(await screen.findByLabelText("Entity recognition (NER) model"), {
    target: { value: "openai:test-openai-model" },
  });
  const keyField = await screen.findByLabelText("Tenant OpenAI API key");

  // Untouched: Save sends no key field at all (the stored key stays).
  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));
  await waitFor(() => expect(overridePuts(calls).length).toBe(1));
  expect("openai_api_key" in JSON.parse(overridePuts(calls)[0].body!)).toBe(false);

  // Typed: Save sends it.
  fireEvent.change(keyField, { target: { value: "sk-typed" } });
  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));
  await waitFor(() => expect(overridePuts(calls).length).toBe(2));
  expect(JSON.parse(overridePuts(calls)[1].body!).openai_api_key).toBe("sk-typed");
});

test("Remove tenant key sends an empty key on Save (#719)", async () => {
  const calls = mockApi();
  aiResponse = { ...AI, tenant_openai_api_key_set: true };
  render(<SettingsPanel />);
  await gotoModelStack();
  const field = (await screen.findByLabelText("Tenant OpenAI API key")) as HTMLInputElement;
  expect(field.placeholder).toMatch(/enter to replace/);
  fireEvent.click(screen.getByRole("button", { name: /Remove tenant key/i }));
  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));
  await waitFor(() => expect(overridePuts(calls).length).toBe(1));
  expect(JSON.parse(overridePuts(calls)[0].body!).openai_api_key).toBe("");
});

test("the tenant key Test button probes the typed key (#719)", async () => {
  const calls = mockApi();
  render(<SettingsPanel />);
  await gotoModelStack();
  // Ungate the key field first (#721): pick an OpenAI purpose.
  fireEvent.change(await screen.findByLabelText("Entity recognition (NER) model"), {
    target: { value: "openai:test-openai-model" },
  });
  const keyField = await screen.findByLabelText("Tenant OpenAI API key");
  fireEvent.change(keyField, { target: { value: "sk-typed" } });
  // Scope to the key block: each model purpose has its own Test button.
  const keyBlock = keyField.closest(".settings-purpose") as HTMLElement;
  fireEvent.click(within(keyBlock).getByRole("button", { name: /^Test$/i }));
  await waitFor(() =>
    expect(calls.some((c) => c.url.endsWith("/settings/ai/test-openai"))).toBe(true),
  );
  const probe = calls.find((c) => c.url.endsWith("/settings/ai/test-openai"));
  expect(JSON.parse(probe!.body!).api_key).toBe("sk-typed");
  await waitFor(() =>
    expect(screen.getByText(/valid - 50 models available/)).toBeInTheDocument(),
  );
});

// ---- Tenant override picker default layer (#721) ----

const OPENAI_PIPELINE_SAVED = {
  provider: "openai",
  model: "gpt-5-nano",
  num_ctx: 128000,
  reasoning: "off",
};

test("after saving an override the picker shows the explicit choice, and a re-save keeps it (#721)", async () => {
  const calls = mockApi();
  catalogResponse = { ...CATALOG, pipeline: [...CATALOG.pipeline, OPENAI_OPTION] };
  aiResponse = {
    ...AI,
    no_egress: false,
    pipeline: OPENAI_PIPELINE_SAVED, // effective = the tenant's saved override
    override: { pipeline: OPENAI_PIPELINE_SAVED }, // the tenant's own layer
    tenant_defaults: AI, // the default layer (console/env) stays the fixture stack
  };
  render(<SettingsPanel />);
  await gotoModelStack();
  const picker = (await screen.findByLabelText("Data pipeline model")) as HTMLSelectElement;
  // The explicit saved override is shown - NOT collapsed into "Use default".
  expect(picker).toHaveValue("openai:gpt-5-nano");
  // A no-change re-save SENDS the purpose (the diff baseline is the default layer, not the
  // effective value) - the override is not wiped.
  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));
  await waitFor(() => expect(overridePuts(calls).length).toBe(1));
  expect(JSON.parse(overridePuts(calls)[0].body!).pipeline).toEqual(OPENAI_PIPELINE_SAVED);
});

test('"Use default" clears just that purpose\'s override (#721)', async () => {
  const calls = mockApi();
  catalogResponse = { ...CATALOG, pipeline: [...CATALOG.pipeline, OPENAI_OPTION] };
  aiResponse = {
    ...AI,
    no_egress: false,
    pipeline: OPENAI_PIPELINE_SAVED,
    override: { pipeline: OPENAI_PIPELINE_SAVED },
    tenant_defaults: AI,
  };
  render(<SettingsPanel />);
  await gotoModelStack();
  const picker = await screen.findByLabelText("Data pipeline model");
  fireEvent.change(picker, { target: { value: "__default__" } });
  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));
  await waitFor(() => expect(overridePuts(calls).length).toBe(1));
  expect(JSON.parse(overridePuts(calls)[0].body!).pipeline).toBeNull();
});

test("the tenant key input is gated on an OpenAI draft purpose (#721)", async () => {
  mockApi();
  render(<SettingsPanel />);
  await gotoModelStack();
  const keyField = await screen.findByLabelText("Tenant OpenAI API key");
  expect(keyField).toBeDisabled();
  expect(
    screen.getByText(/Only needed when a stage uses an OpenAI model/i),
  ).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Entity recognition (NER) model"), {
    target: { value: "openai:test-openai-model" },
  });
  expect(keyField).not.toBeDisabled();
  expect(
    screen.queryByText(/Only needed when a stage uses an OpenAI model/i),
  ).not.toBeInTheDocument();
});

test("an OpenAI purpose has a Test button probing the saved key chain (#721)", async () => {
  mockApi();
  aiResponse = {
    ...AI,
    no_egress: false,
    ner: { provider: "openai", model: "test-openai-model", num_ctx: 128000, reasoning: "off" },
  };
  render(<SettingsPanel />);
  await gotoModelStack();
  const nerModel = await screen.findByLabelText("Entity recognition (NER) model");
  const nerBlock = nerModel.closest(".settings-purpose") as HTMLElement;
  fireEvent.click(within(nerBlock).getByRole("button", { name: /^Test$/i }));
  await waitFor(() =>
    expect(
      within(nerBlock).getByText(/key valid — valid - 50 models available/),
    ).toBeInTheDocument(),
  );
});

test("save override 422 with structured violations shows inline purpose errors and message (#1223)", async () => {
  mockApi();
  overrideResponder = () =>
    new Response(
      JSON.stringify({
        detail: {
          code: "egress_not_permitted",
          message: "No-egress is on for your tenant; these selections would send content off-host.",
          violations: [
            { purpose: "pipeline", reason: "openai_selected", value: "openai" },
            { purpose: "rag", reason: "remote_ollama_url", value: "http://remote-ollama:11434" },
          ],
        },
      }),
      { status: 422 },
    );
  render(<SettingsPanel />);
  await gotoModelStack();
  await screen.findByLabelText("Data pipeline model");

  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));

  expect(await screen.findByText(/OpenAI is not permitted while no-egress is on\./)).toBeInTheDocument();
  expect(
    screen.getByText(/That Ollama server is off this host and not permitted while no-egress is on\./),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/No-egress is on for your tenant; these selections would send content off-host\./),
  ).toBeInTheDocument();
});

test("save override plain string 422 and 403 show backend message without session-expired text (#1223)", async () => {
  mockApi();
  overrideResponder = () =>
    new Response(JSON.stringify({ detail: "Posture change rejected by policy" }), { status: 422 });
  render(<SettingsPanel />);
  await gotoModelStack();
  await screen.findByLabelText("Data pipeline model");

  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));
  expect(await screen.findByText("Posture change rejected by policy")).toBeInTheDocument();
  expect(screen.queryByText(/OpenAI is not permitted/)).not.toBeInTheDocument();

  overrideResponder = () =>
    new Response(JSON.stringify({ detail: "administrator role required" }), { status: 403 });
  fireEvent.click(screen.getByRole("button", { name: /Save for this tenant/i }));
  expect(await screen.findByText("administrator role required")).toBeInTheDocument();
  expect(screen.queryByText(/session expired/i)).not.toBeInTheDocument();
});
