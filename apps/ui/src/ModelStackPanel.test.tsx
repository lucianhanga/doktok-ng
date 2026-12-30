import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { _resetBackLayersForTests } from "./backLayers";
import { ModelStackPanel, _resetModelHealthCacheForTests } from "./ModelStackPanel";
import { clearSession } from "./session";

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
  embedding_model: "qwen3-embedding:0.6b",
  ollama_base_url_default: "http://localhost:11434",
  openai_api_key_set: false,
};

const OPENAI_OPTION = {
  provider: "openai",
  model: "gpt-5-nano",
  label: "GPT-5 nano",
  contexts: [128000],
  supports_reasoning: true,
  requires_egress: true,
};

const OPENAI_PIPELINE_SAVED = {
  provider: "openai",
  model: "gpt-5-nano",
  num_ctx: 128000,
  reasoning: "off",
};

let catalogResponse: unknown = CATALOG;
let aiResponse: unknown = AI;
let ocrFailOnce = false;
let overrideResponder: (method: string, body: string | undefined) => Response = () =>
  new Response(JSON.stringify(aiResponse), { status: 200 });

function mockApi() {
  catalogResponse = CATALOG;
  aiResponse = AI;
  ocrFailOnce = false;
  overrideResponder = () => new Response(JSON.stringify(aiResponse), { status: 200 });
  const calls: { url: string; method: string; body?: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body as string | undefined });
      if (url.endsWith("/catalog")) return new Response(JSON.stringify(catalogResponse), { status: 200 });
      if (url.endsWith("/test-ollama")) {
        return new Response(
          JSON.stringify({ ok: true, detail: "reachable - 2 model(s) installed", url: "x", model: "", model_present: null }),
          { status: 200 },
        );
      }
      if (url.endsWith("/warmup-ollama")) {
        return new Response(JSON.stringify({ ok: true, detail: "model loaded", url: "x", model: "qwen3.6:27b" }), { status: 200 });
      }
      if (url.endsWith("/test-openai")) {
        const key = JSON.parse((init?.body as string) || "{}").api_key as string | null;
        return new Response(
          JSON.stringify(
            key === "sk-bad"
              ? { ok: false, detail: "invalid API key (401)" }
              : { ok: true, detail: "valid - 50 models available" },
          ),
          { status: 200 },
        );
      }
      if (url.endsWith("/settings/ai/override") && (method === "PUT" || method === "DELETE")) {
        return overrideResponder(method, init?.body as string | undefined);
      }
      if (url.endsWith("/settings/ai") && method === "GET") {
        if (ocrFailOnce) {
          ocrFailOnce = false;
          return new Response(JSON.stringify({ detail: "model settings temporarily unavailable" }), { status: 503 });
        }
        return new Response(JSON.stringify(aiResponse), { status: 200 });
      }
      if (url.endsWith("/settings/ocr/recommendation")) {
        return new Response(JSON.stringify({ engine: "rapidocr", concurrency: 2, reason: "Intel CPU - OpenVINO." }), { status: 200 });
      }
      if (url.endsWith("/settings/ocr") && method === "GET") {
        return new Response(JSON.stringify({ engine: "rapidocr", ocr_concurrency: 4 }), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    }),
  );
  return calls;
}

const overridePuts = (calls: { url: string; method: string; body?: string }[]) =>
  calls.filter((c) => c.method === "PUT" && c.url.endsWith("/settings/ai/override"));

async function renderReady() {
  render(<ModelStackPanel />);
  await screen.findByTestId("msp-purpose-grid");
}

function purposeTile(key: string): HTMLElement {
  const tile = document.querySelector(`[data-purpose="${key}"]`);
  expect(tile).not.toBeNull();
  return tile as HTMLElement;
}

function systemTile(key: string): HTMLElement {
  const tile = document.querySelector(`[data-system="${key}"]`);
  expect(tile).not.toBeNull();
  return tile as HTMLElement;
}

async function openPurpose(key: string, title: string): Promise<HTMLElement> {
  fireEvent.click(purposeTile(key));
  return screen.findByRole("dialog", { name: title });
}

async function openSystem(key: string, title: string | RegExp): Promise<HTMLElement> {
  fireEvent.click(systemTile(key));
  return screen.findByRole("dialog", { name: title });
}

async function closeSheet(closeBy: "button" | "escape" | "done" = "button") {
  const dialog = screen.getByRole("dialog");
  if (closeBy === "button") {
    fireEvent.click(within(dialog).getByRole("button", { name: "Close dialog" }));
  } else if (closeBy === "done") {
    fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
  } else {
    fireEvent.keyDown(dialog, { key: "Escape" });
  }
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
}

beforeEach(() => {
  cleanup();
  _resetBackLayersForTests();
  _resetModelHealthCacheForTests();
  localStorage.removeItem("doktok-ui-mode");
  window.history.replaceState(null, "", "#/admin/model-stack");
});

afterEach(() => {
  cleanup();
  _resetBackLayersForTests();
  _resetModelHealthCacheForTests();
  clearSession();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test("Option B renders six purpose tiles with baseline defaults and opens editor sheets with Use default", async () => {
  mockApi();
  await renderReady();

  const tiles = document.querySelectorAll("[data-purpose]");
  expect(tiles).toHaveLength(6);
  expect(screen.getByText(/All 6 editable stages follow tenant defaults/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Reset to defaults" })).toBeDisabled();
  expect(screen.queryByLabelText("Data pipeline model")).toBeNull();

  await openPurpose("pipeline", "Data pipeline");
  expect(screen.getByLabelText("Data pipeline model")).toHaveValue("__default__");
  expect(screen.getByLabelText("Data pipeline reasoning")).toHaveValue("__default__");
  expect(screen.getByLabelText("Data pipeline context")).toHaveValue("8192");
  await closeSheet("done");
});

test("opens NER and KEG sheets and closes via close button and Escape with focus restore", async () => {
  mockApi();
  await renderReady();

  await openPurpose("ner", "Entity recognition (NER)");
  expect(screen.getByLabelText("Entity recognition (NER) model")).toHaveValue("__default__");
  await closeSheet("button");

  purposeTile("keg").focus();
  fireEvent.click(purposeTile("keg"));
  const kegDialog = await screen.findByRole("dialog", { name: "Knowledge graph (relations)" });
  expect(within(kegDialog).getByLabelText("Knowledge graph (relations) model")).toBeInTheDocument();
  fireEvent.keyDown(kegDialog, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(purposeTile("keg")));
});

test("baseline pairing uses tenant_defaults rather than env defaults on every tile and editor (#1300)", async () => {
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
  await renderReady();

  const expectedOrder = ["pipeline", "rag", "quick", "ner", "keg", "rerank"];
  const renderedOrder = Array.from(document.querySelectorAll("[data-purpose]")).map((el) =>
    el.getAttribute("data-purpose"),
  );
  expect(renderedOrder).toEqual(expectedOrder);
  for (const key of expectedOrder) {
    expect(purposeTile(key)).toHaveTextContent(
      `Default: ${(tenantDefs as unknown as Record<string, { model: string }>)[key].model}`,
    );
  }
  expect(purposeTile("pipeline")).toHaveTextContent("override");

  await openPurpose("pipeline", "Data pipeline");
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByText(/openai · gpt-6-luna/)).toBeInTheDocument();
  const model = screen.getByLabelText("Data pipeline model") as HTMLSelectElement;
  expect(model.value).toBe("ollama:qwen3.6:27b");
  expect((screen.getByLabelText("Data pipeline context") as HTMLSelectElement).value).toBe("8192");

  fireEvent.change(model, { target: { value: "openai:gpt-6-luna" } });
  const ctx = screen.getByLabelText("Data pipeline context") as HTMLSelectElement;
  expect(ctx.value).toBe("256000");
  expect(within(ctx).getByText("128,000 tokens")).toBeInTheDocument();
  expect(within(ctx).getByText("256,000 tokens")).toBeInTheDocument();
  fireEvent.change(ctx, { target: { value: "128000" } });
  expect((screen.getByLabelText("Data pipeline context") as HTMLSelectElement).value).toBe("128000");

  fireEvent.change(screen.getByLabelText("Data pipeline model"), { target: { value: "ollama:qwen3.6:27b" } });
  expect((screen.getByLabelText("Data pipeline context") as HTMLSelectElement).value).toBe("8192");
  fireEvent.change(screen.getByLabelText("Data pipeline model"), { target: { value: "openai:gpt-6-luna" } });
  expect((screen.getByLabelText("Data pipeline context") as HTMLSelectElement).value).toBe("256000");
});

test("Overrides only filter narrows tiles to draft overrides and updates count", async () => {
  mockApi();
  catalogResponse = {
    ...CATALOG,
    pipeline: [
      ...CATALOG.pipeline,
      { provider: "ollama", model: "qwen3.6:8b", label: "Qwen3.6 8B", contexts: [8192], supports_reasoning: true },
    ],
  };
  await renderReady();

  fireEvent.click(screen.getByRole("button", { name: "Overrides only (0)" }));
  expect(document.querySelectorAll("[data-purpose]")).toHaveLength(0);
  expect(screen.getByText(/No tenant overrides right now/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "All stages" }));
  await openPurpose("pipeline", "Data pipeline");
  fireEvent.change(screen.getByLabelText("Data pipeline model"), { target: { value: "ollama:qwen3.6:8b" } });
  await closeSheet("button");

  expect(screen.getByText("1 of 6")).toBeInTheDocument();
  expect(screen.getByText("Unsaved model changes")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Overrides only (1)" }));
  expect(document.querySelectorAll("[data-purpose]")).toHaveLength(1);
  expect(purposeTile("pipeline")).toHaveTextContent("qwen3.6:8b");
});

test("Embedding and OCR system tiles open read-only global sheets with recommendation and health", async () => {
  mockApi();
  await renderReady();

  await openSystem("ocr", "OCR");
  await waitFor(() => expect(screen.getByText(/Recommended for this device/i)).toBeInTheDocument());
  expect(screen.getByText(/rapidocr @ 2 parallel/i)).toBeInTheDocument();
  expect(screen.getByText("Parallel OCR processes")).toBeInTheDocument();
  expect(screen.queryByLabelText("OCR engine")).toBeNull();
  await closeSheet("done");

  await openSystem("embedding", "Embedding (index)");
  const embeddingInput = screen.getByLabelText("Embedding model");
  expect(embeddingInput).toBeDisabled();
  expect(embeddingInput).toHaveValue("qwen3-embedding:0.6b");
  await waitFor(() => expect(within(screen.getByRole("dialog")).getByLabelText("working")).toBeInTheDocument());
});

test("OpenAI options are blocked in place under no-egress while local options stay editable", async () => {
  mockApi();
  catalogResponse = { ...CATALOG, no_egress: true, pipeline: [...CATALOG.pipeline, OPENAI_OPTION] };
  aiResponse = { ...AI, no_egress: true };
  await renderReady();

  await openPurpose("pipeline", "Data pipeline");
  const pipeline = screen.getByLabelText("Data pipeline model") as HTMLSelectElement;
  expect(within(pipeline).getByRole("option", { name: /GPT-5 nano \(blocked by no-egress\)/i })).toBeDisabled();
  expect(within(pipeline).getByRole("option", { name: "Qwen3.6 27B" })).not.toBeDisabled();
  expect(pipeline).not.toBeDisabled();
});

test("purpose egress status distinguishes policy block from missing OpenAI key", async () => {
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
  const { unmount } = await renderAndGetCleanup();
  await screen.findByTestId("msp-purpose-grid");
  await openPurpose("pipeline", "Data pipeline");
  expect(screen.getByText("Blocked by no-egress")).toBeInTheDocument();
  expect(screen.queryByText(/Needs an OpenAI API key/i)).toBeNull();
  unmount();

  aiResponse = {
    ...AI,
    no_egress: false,
    purpose_status: {
      pipeline: { requires_egress: true, usable: false, blocked_reason: "openai_key_missing" },
    },
  };
  render(<ModelStackPanel />);
  await screen.findByTestId("msp-purpose-grid");
  await openPurpose("pipeline", "Data pipeline");
  await waitFor(() => expect(screen.getByText(/Needs an OpenAI API key/i)).toBeInTheDocument());
  expect(screen.queryByText("Blocked by no-egress")).toBeNull();
});

async function renderAndGetCleanup() {
  return render(<ModelStackPanel />);
}

test("No-egress sheet shows posture, edits draft posture, and honors host lock", async () => {
  mockApi();
  aiResponse = { ...AI, no_egress: true };
  const first = render(<ModelStackPanel />);
  await screen.findByTestId("msp-purpose-grid");
  await openSystem("noegress", "No-egress policy");
  expect(screen.getByText("Data stays on this host")).toBeInTheDocument();
  const toggle = screen.getByRole("switch", { name: /Keep data on this host/i });
  expect(toggle).toBeChecked();
  expect(toggle).not.toBeDisabled();
  fireEvent.click(toggle);
  expect(toggle).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Save" })).not.toBeDisabled();
  first.unmount();

  aiResponse = { ...AI, no_egress: false };
  const second = render(<ModelStackPanel />);
  await screen.findByTestId("msp-purpose-grid");
  await openSystem("noegress", "No-egress policy");
  expect(screen.getByText("Remote models permitted")).toBeInTheDocument();
  second.unmount();

  aiResponse = { ...AI, no_egress: true, no_egress_locked: true };
  render(<ModelStackPanel />);
  await screen.findByTestId("msp-purpose-grid");
  expect(systemTile("noegress")).toHaveTextContent("locked by host");
  await openSystem("noegress", "No-egress policy");
  expect(screen.getByRole("switch", { name: /Keep data on this host/i })).toBeDisabled();
  expect(screen.getByText(/Enforced by the host/i)).toBeInTheDocument();
});

test("Save writes exact diff against tenant defaults, marks clean, and disables Save again (#708)", async () => {
  const calls = mockApi();
  catalogResponse = {
    ...CATALOG,
    pipeline: [
      ...CATALOG.pipeline,
      { provider: "ollama", model: "qwen3.6:8b", label: "Qwen3.6 8B", contexts: [8192], supports_reasoning: true },
    ],
  };
  await renderReady();
  const save = screen.getByRole("button", { name: "Save" });
  expect(save).toBeDisabled();

  await openPurpose("pipeline", "Data pipeline");
  fireEvent.change(screen.getByLabelText("Data pipeline model"), { target: { value: "ollama:qwen3.6:8b" } });
  expect(save).not.toBeDisabled();
  await closeSheet();

  expect(screen.getByText("Unsaved model changes")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText(/Saved for your tenant/i);

  const put = overridePuts(calls)[0];
  expect(put).toBeDefined();
  const body = JSON.parse(put.body!);
  expect(body.pipeline).toEqual({ provider: "ollama", model: "qwen3.6:8b", num_ctx: 8192, reasoning: "off" });
  for (const key of ["rag", "quick", "ner", "keg", "rerank"]) expect(body[key]).toBeNull();
  expect(body.no_egress).toBe(false);
  await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeDisabled());
});

test("Reset to defaults DELETEs tenant override when one exists", async () => {
  const calls = mockApi();
  aiResponse = { ...AI, override: { pipeline: AI.pipeline } };
  await renderReady();
  fireEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));
  await screen.findByText(/Back to the deployment defaults/i);
  expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/settings/ai/override"))).toBe(true);
});

test("explicit saved override stays selected and is not wiped when saving another dirty change (#721)", async () => {
  const calls = mockApi();
  catalogResponse = { ...CATALOG, pipeline: [...CATALOG.pipeline, OPENAI_OPTION] };
  aiResponse = {
    ...AI,
    no_egress: false,
    pipeline: OPENAI_PIPELINE_SAVED,
    override: { pipeline: OPENAI_PIPELINE_SAVED },
    tenant_defaults: AI,
  };
  await renderReady();
  await openPurpose("pipeline", "Data pipeline");
  expect(screen.getByLabelText("Data pipeline model")).toHaveValue("openai:gpt-5-nano");
  await closeSheet();

  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  await openSystem("noegress", "No-egress policy");
  fireEvent.click(screen.getByRole("switch", { name: /Keep data on this host/i }));
  await closeSheet();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(overridePuts(calls)).toHaveLength(1));
  expect(JSON.parse(overridePuts(calls)[0].body!).pipeline).toEqual(OPENAI_PIPELINE_SAVED);
});

test('"Use default" clears just that purpose override (#721)', async () => {
  const calls = mockApi();
  catalogResponse = { ...CATALOG, pipeline: [...CATALOG.pipeline, OPENAI_OPTION] };
  aiResponse = {
    ...AI,
    no_egress: false,
    pipeline: OPENAI_PIPELINE_SAVED,
    override: { pipeline: OPENAI_PIPELINE_SAVED },
    tenant_defaults: AI,
  };
  await renderReady();
  await openPurpose("pipeline", "Data pipeline");
  fireEvent.change(screen.getByLabelText("Data pipeline model"), { target: { value: "__default__" } });
  await closeSheet();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(overridePuts(calls)).toHaveLength(1));
  expect(JSON.parse(overridePuts(calls)[0].body!).pipeline).toBeNull();
});

test("tenant OpenAI key input gates on OpenAI draft and sends key only when typed (#719/#721)", async () => {
  const calls = mockApi();
  const savedAi = {
    ...AI,
    ner: { provider: "openai", model: "test-openai-model", num_ctx: 128000, reasoning: "off" },
    override: { ner: { provider: "openai", model: "test-openai-model", num_ctx: 128000, reasoning: "off" } },
  };
  overrideResponder = () => new Response(JSON.stringify(savedAi), { status: 200 });
  await renderReady();

  await openSystem("key", "OpenAI API key (tenant)");
  expect(screen.getByLabelText("Tenant OpenAI API key")).toBeDisabled();
  expect(screen.getByText(/Only needed when a stage uses an OpenAI model/i)).toBeInTheDocument();
  await closeSheet();

  await openPurpose("ner", "Entity recognition (NER)");
  fireEvent.change(screen.getByLabelText("Entity recognition (NER) model"), { target: { value: "openai:test-openai-model" } });
  await closeSheet();

  await openSystem("key", "OpenAI API key (tenant)");
  expect(screen.getByLabelText("Tenant OpenAI API key")).not.toBeDisabled();
  expect(screen.queryByText(/Only needed when a stage uses an OpenAI model/i)).toBeNull();
  await closeSheet();

  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(overridePuts(calls)).toHaveLength(1));
  expect("openai_api_key" in JSON.parse(overridePuts(calls)[0].body!)).toBe(false);

  await openSystem("key", "OpenAI API key (tenant)");
  fireEvent.change(screen.getByLabelText("Tenant OpenAI API key"), { target: { value: "sk-typed" } }); // pragma: allowlist secret
  await closeSheet();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(overridePuts(calls)).toHaveLength(2));
  expect(JSON.parse(overridePuts(calls)[1].body!).openai_api_key).toBe("sk-typed");
});

test("Remove / Undo remove toggles keyClear and Remove sends empty key on Save (#719)", async () => {
  const calls = mockApi();
  aiResponse = { ...AI, tenant_openai_api_key_set: true };
  await renderReady();

  await openSystem("key", "OpenAI API key (tenant)");
  expect((screen.getByLabelText("Tenant OpenAI API key") as HTMLInputElement).placeholder).toMatch(/enter to replace/);
  fireEvent.click(screen.getByRole("button", { name: "Remove tenant key" }));
  expect(screen.getByText(/Will be removed on Save/i)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Undo remove" }));
  expect(screen.getByRole("button", { name: "Remove tenant key" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

  fireEvent.click(screen.getByRole("button", { name: "Remove tenant key" }));
  await closeSheet();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(overridePuts(calls)).toHaveLength(1));
  expect(JSON.parse(overridePuts(calls)[0].body!).openai_api_key).toBe("");
});

test("tenant key Test probes typed candidate and shows success and failure results (#719)", async () => {
  const calls = mockApi();
  await renderReady();

  await openPurpose("ner", "Entity recognition (NER)");
  fireEvent.change(screen.getByLabelText("Entity recognition (NER) model"), { target: { value: "openai:test-openai-model" } });
  await closeSheet();
  await openSystem("key", "OpenAI API key (tenant)");

  fireEvent.change(screen.getByLabelText("Tenant OpenAI API key"), { target: { value: "sk-typed" } }); // pragma: allowlist secret
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Test" }));
  await within(dialog).findByText(/valid - 50 models available/);
  const probes = calls.filter((c) => c.url.endsWith("/settings/ai/test-openai") && c.body?.includes("sk-typed"));
  expect(probes).toHaveLength(1);

  fireEvent.change(screen.getByLabelText("Tenant OpenAI API key"), { target: { value: "sk-bad" } }); // pragma: allowlist secret
  fireEvent.click(within(dialog).getByRole("button", { name: "Test" }));
  await within(dialog).findByText(/invalid API key/);
});

test("an OpenAI purpose has Test button probing effective saved key chain (#721)", async () => {
  mockApi();
  aiResponse = {
    ...AI,
    no_egress: false,
    ner: { provider: "openai", model: "test-openai-model", num_ctx: 128000, reasoning: "off" },
  };
  await renderReady();
  const dialog = await openPurpose("ner", "Entity recognition (NER)");
  const editor = dialog.querySelector(".msp-purpose-editor") as HTMLElement;
  fireEvent.click(within(editor).getByRole("button", { name: "Test" }));
  await waitFor(() => expect(within(editor).getByText(/key valid — valid - 50 models available/)).toBeInTheDocument());
});

test("Ollama URL override supports pre-save test, warmup, and reset to default URL", async () => {
  const calls = mockApi();
  await renderReady();
  await openPurpose("pipeline", "Data pipeline");

  const urlInput = screen.getByLabelText("Data pipeline Ollama URL") as HTMLInputElement;
  const resetUrlBtn = screen.getByRole("button", { name: "Reset to default" });
  expect(resetUrlBtn).toBeDisabled();
  fireEvent.change(urlInput, { target: { value: "http://ollama-lan:11434" } });
  expect(resetUrlBtn).not.toBeDisabled();

  const urlField = urlInput.closest(".msp-url-field") as HTMLElement;
  fireEvent.click(within(urlField).getByRole("button", { name: "Test" }));
  await within(urlField).findByText(/OK — reachable - 2 model\(s\) installed/);

  fireEvent.click(within(urlField).getByRole("button", { name: "Warm up" }));
  await within(urlField).findByText(/OK — model loaded/);

  const testCalls = calls.filter((c) => c.url.endsWith("/settings/ai/test-ollama") && c.body?.includes("ollama-lan"));
  expect(JSON.parse(testCalls.at(-1)!.body!).url).toBe("http://ollama-lan:11434");
  const warmCall = calls.find((c) => c.url.endsWith("/settings/ai/warmup-ollama"))!;
  expect(JSON.parse(warmCall.body!).model).toBe("qwen3.6:27b");

  fireEvent.click(resetUrlBtn);
  expect(urlInput.value).toBe("");
  expect(resetUrlBtn).toBeDisabled();
});

test("health probes run once and reuse module cache across Model Stack remounts", async () => {
  const calls = mockApi();
  const first = render(<ModelStackPanel />);
  await screen.findByText(/Checked /);
  const probeCount = calls.filter((c) => c.url.endsWith("/test-ollama")).length;
  expect(probeCount).toBeGreaterThan(0);
  first.unmount();

  render(<ModelStackPanel />);
  await screen.findByTestId("msp-purpose-grid");
  expect(screen.getAllByLabelText("working").length).toBeGreaterThan(0);
  expect(calls.filter((c) => c.url.endsWith("/test-ollama"))).toHaveLength(probeCount);
});

test("load failure shows alert and Retry reloads settings", async () => {
  mockApi();
  ocrFailOnce = true;
  render(<ModelStackPanel />);
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(/server had a problem|temporarily unavailable/i);
  fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
  await screen.findByTestId("msp-purpose-grid");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("save 422 structured violations show inline errors and clear per edited purpose (#1223)", async () => {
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
  await renderReady();

  await openSystem("noegress", "No-egress policy");
  fireEvent.click(screen.getByRole("switch", { name: /Keep data on this host/i }));
  await closeSheet();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  await screen.findByText("No-egress is on for your tenant; these selections would send content off-host.");
  expect(screen.getByText(/OpenAI is not permitted while no-egress is on\./)).toBeInTheDocument();
  expect(screen.getByText(/That Ollama server is off this host and not permitted while no-egress is on\./)).toBeInTheDocument();

  await openPurpose("pipeline", "Data pipeline");
  expect(screen.getAllByText(/OpenAI is not permitted while no-egress is on\./)).toHaveLength(1);
  fireEvent.change(screen.getByLabelText("Data pipeline context"), { target: { value: "16384" } });
  await waitFor(() => expect(screen.queryByText(/OpenAI is not permitted while no-egress is on\./)).toBeNull());
  expect(screen.getByText(/That Ollama server is off this host/)).toBeInTheDocument();
});

test("save plain string 422 and 403 show backend message without session-expired text (#1223)", async () => {
  mockApi();
  overrideResponder = () => new Response(JSON.stringify({ detail: "Posture change rejected by policy" }), { status: 422 });
  await renderReady();

  await openSystem("noegress", "No-egress policy");
  fireEvent.click(screen.getByRole("switch", { name: /Keep data on this host/i }));
  await closeSheet();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Posture change rejected by policy")).toBeInTheDocument();
  expect(screen.queryByText(/OpenAI is not permitted/)).toBeNull();

  overrideResponder = () => new Response(JSON.stringify({ detail: "administrator role required" }), { status: 403 });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("administrator role required")).toBeInTheDocument();
  expect(screen.queryByText(/session expired/i)).toBeNull();
});

test("global uiMode changes outside do not add a Simple/Advanced split to Model Stack", async () => {
  mockApi();
  const { rerender } = render(
    <div className="app-shell" data-mode="simple">
      <ModelStackPanel />
    </div>,
  );
  await screen.findByTestId("msp-purpose-grid");
  expect(document.querySelector('[data-purpose="pipeline"]')).not.toBeNull();

  rerender(
    <div className="app-shell" data-mode="advanced">
      <ModelStackPanel />
    </div>,
  );
  const root = screen.getByRole("region", { name: "Model Stack" });
  expect(within(root).queryByRole("button", { name: "Simple" })).toBeNull();
  expect(within(root).queryByRole("button", { name: "Advanced" })).toBeNull();
  expect(document.querySelectorAll("[data-purpose]")).toHaveLength(6);
});
