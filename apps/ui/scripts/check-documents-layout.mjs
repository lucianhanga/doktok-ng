import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { deflateSync } from "node:zlib";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const uiRoot = fileURLToPath(new URL("../", import.meta.url));
const chromeCandidates = [
  process.env.CHROME_BIN,
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
].filter(Boolean);
const chromePath = chromeCandidates.find((candidate) => existsSync(candidate));
if (!chromePath) throw new Error("Chrome not found; set CHROME_BIN to a Chrome/Chromium executable");
if (typeof WebSocket !== "function") throw new Error("Node 22+ is required for the built-in WebSocket client");

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) {
    c ^= b;
    for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (0xedb88320 & -(c & 1));
  }
  return (c ^ 0xffffffff) >>> 0;
}
function pngChunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
}
function makeMockPagePng() {
  const w = 300, h = 400;
  const raw = Buffer.alloc((w * 3 + 1) * h, 255);
  const bars = [[28, 60, 180, 6], [28, 78, 240, 3], [28, 88, 220, 3], [28, 98, 235, 3], [28, 130, 150, 4], [28, 180, 244, 3], [28, 190, 210, 3], [28, 230, 120, 4]];
  for (let y = 0; y < h; y++) {
    const rowStart = y * (w * 3 + 1);
    raw[rowStart] = 0;
    for (let x = 0; x < w; x++) {
      let v = 255;
      for (const [bx, by, bw, bh] of bars) {
        if (x >= bx && x < bx + bw && y >= by && y < by + bh) { v = by === 60 ? 70 : 195; break; }
      }
      const o = rowStart + 1 + x * 3;
      raw[o] = v; raw[o + 1] = v; raw[o + 2] = v;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4);
  ihdr[8] = 8; ihdr[9] = 2;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", deflateSync(raw)),
    pngChunk("IEND", Buffer.alloc(0)),
  ]).toString("base64");
}
const mockPagePngBase64 = makeMockPagePng();

async function freePort() {
  const server = createServer();
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  server.close();
  await once(server, "close");
  return port;
}

async function waitForHttp(url, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  let lastError;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url);
      if (response.ok) return response;
      lastError = new Error(`${response.status} ${response.statusText}`);
    } catch (error) {
      lastError = error;
    }
    await delay(100);
  }
  throw new Error(`Timed out waiting for ${url}: ${lastError}`);
}

const featureNames = [
  "chunk_embed",
  "doc_classify",
  "doc_metadata",
  "entities",
  "extract",
  "ner",
  "structured_records",
  "thumbnail",
];
const makeFeatures = (docs) => docs.flatMap((doc) =>
  featureNames.map((feature) => ({
    document_id: doc.id,
    feature,
    status: "done",
    feature_version: 1,
    attempts: 1,
    max_attempts: 3,
  })),
);
const makeProcessing = (docs) => Object.fromEntries(docs.map((doc) => [
  doc.id,
  {
    extraction_method: "text",
    ocr_outcome: "not_needed",
    page_count: doc.metadata.page_count,
    normalized_from_mime: "application/pdf",
    status: doc.status,
    features_done: 4,
    features_failed: doc.id === "active" ? 1 : 0,
  },
]));
const makeStats = (docs) => Object.fromEntries(docs.map((doc) => [
  doc.id,
  { entity_count: 2, chunk_count: 3, category: doc.mockCategory ?? "Invoices" },
]));
const makeTags = (docs) => Object.fromEntries(docs.map((doc) => [
  doc.id,
  [
    { id: "t1", name: "Rome Trip", color: "teal" },
    { id: "t2", name: "Receipts", color: "amber" },
  ],
]));

let documents = [
  {
    id: "failed",
    original_filename: "failed-document-with-a-long-name-that-must-stay-inside-the-viewport.pdf",
    title: "Failed document with a long title that must stay inside the viewport",
    status: "failed",
  },
  {
    id: "processing",
    original_filename: "processing-document-with-a-long-name-that-must-stay-inside-the-viewport.pdf",
    title: "Processing document with a long title that must stay inside the viewport",
    status: "processing",
  },
  {
    id: "active",
    original_filename: "active-document-with-a-long-name-that-must-stay-inside-the-viewport.pdf",
    title: "Active document with a long title that must stay inside the viewport",
    status: "active",
  },
].map((doc) => ({
  ...doc,
  detected_mime: "application/pdf",
  created_at: "2026-06-10T00:00:00Z",
  document_date: "2026-01-15",
  summary: "A summary used to exercise Advanced thumbnail metadata at narrow widths.",
  metadata: doc.id === "failed"
    ? { page_count: 3, size_bytes: 2048, error_code: "source_missing", error_message: "staged source file is gone" }
    : { page_count: 1 },
}));
let features = makeFeatures(documents);
let processing = makeProcessing(documents);
let stats = makeStats(documents);
let tags = makeTags(documents);
let tagCatalog = [];
const bulkTagCalls = [];
let serveRealThumbnails = false;
const handledPausedIds = new Set();
const listRequests = [];

function installDocuments(next) {
  documents = next;
  features = makeFeatures(documents);
  processing = makeProcessing(documents);
  stats = makeStats(documents);
  tags = makeTags(documents);
}

function documentPage(params) {
  const query = (params.get("q") ?? "").toLocaleLowerCase();
  const statuses = params.getAll("status");
  const categories = params.getAll("category");
  const selectedTags = params.getAll("tag");
  const filtered = documents.filter((doc) => {
    const title = `${doc.title ?? ""} ${doc.original_filename}`.toLocaleLowerCase();
    if (query && !title.includes(query)) return false;
    if (statuses.length > 0 && !statuses.includes(doc.status)) return false;
    if (categories.length > 0 && !categories.includes(stats[doc.id].category)) return false;
    if (selectedTags.length > 0) {
      const docTags = tags[doc.id].map((tag) => tag.id);
      const matches = params.get("tag_match") === "any"
        ? selectedTags.some((tag) => docTags.includes(tag))
        : selectedTags.every((tag) => docTags.includes(tag));
      if (!matches) return false;
    }
    if (params.get("needs_attention") === "true" && processing[doc.id].features_failed === 0) return false;
    if (params.get("unidentifiable") === "true" && !doc.unidentifiable) return false;
    return true;
  });
  const sort = params.get("sort") ?? "acquired";
  const dir = params.get("dir") === "asc" ? 1 : -1;
  filtered.sort((a, b) => {
    const values = (doc) => {
      if (sort === "title") return doc.title ?? doc.original_filename;
      if (sort === "created") return doc.document_date ?? "";
      if (sort === "category") return stats[doc.id].category;
      return doc.created_at;
    };
    return values(a).localeCompare(values(b)) * dir;
  });
  const start = Number(params.get("cursor") ?? "0");
  const limit = Number(params.get("limit") ?? "50");
  const items = filtered.slice(start, start + limit);
  const next = start + limit < filtered.length ? String(start + limit) : null;
  const ids = new Set(items.map((doc) => doc.id));
  return {
    items,
    total: filtered.length,
    next_cursor: next,
    features: features.filter((feature) => ids.has(feature.document_id)),
    processing: Object.fromEntries(Object.entries(processing).filter(([id]) => ids.has(id))),
    stats: Object.fromEntries(Object.entries(stats).filter(([id]) => ids.has(id))),
    tags: Object.fromEntries(Object.entries(tags).filter(([id]) => ids.has(id))),
  };
}

function apiResponse(request) {
  const url = new URL(request.url);
  const { pathname, searchParams: params } = url;
  if (pathname.endsWith("/thumbnail")) {
    if (serveRealThumbnails) {
      return { status: 200, rawBase64: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", contentType: "image/png" };
    }
    return { status: 404, body: "" };
  }
  if (pathname === "/health") return { status: 200, body: { status: "ok" } };
  if (pathname === "/api/v1/auth/config") return { status: 200, body: { login_enabled: false } };
  if (pathname === "/api/v1/preferences") return { status: 200, body: {} };
  if (pathname === "/api/v1/settings/ai") return { status: 200, body: { no_egress: true } };
  if (pathname === "/api/v1/audit") return { status: 200, body: [] };
  if (pathname === "/api/v1/ingestion/jobs") return { status: 200, body: [] };
  if (pathname === "/api/v1/features/inflight") {
    const mk = (docId, filename, start, extractStatus, chunkStatus) => ({
      document_id: docId,
      filename,
      title: null,
      created_at: "2026-12-24T20:00:00Z",
      processing_started_at: start,
      features: [
        { feature: "extract", status: extractStatus },
        { feature: "thumbnail", status: extractStatus === "done" ? "done" : "pending" },
        { feature: "chunk_embed", status: chunkStatus },
        { feature: "entities", status: "pending" },
        { feature: "ner", status: "pending" },
        { feature: "entity_graph", status: "pending" },
        { feature: "relations", status: "pending" },
        { feature: "doc_metadata", status: "pending" },
        { feature: "doc_classify", status: "pending" },
        { feature: "structured_records", status: "pending" },
      ],
    });
    return {
      status: 200,
      body: [
        mk("inflight-a", "Invoice_batch_001.pdf", "2026-12-24T23:40:00Z", "done", "running"),
        mk("inflight-b", "Contract_scan_042.pdf", "2026-12-24T23:41:20Z", "done", "done"),
      ],
    };
  }
  if (pathname === "/api/v1/stats") {
    return {
      status: 200,
      body: {
        documents: 2407,
        jobs: { active: 2398 },
        entities: 512,
        pending_ingest: 120,
        documents_pending_features: 3,
        documents_processing_features: 73,
        documents_failed: 4,
        documents_duplicate: 850,
        stage_queues: [
          { feature: "extract", queued: 400, running: 10, failed: 5, blocked: 300 },
          { feature: "thumbnail", queued: 12, running: 1, failed: 0, blocked: 60 },
          { feature: "chunk_embed", queued: 5, running: 2, failed: 0, blocked: 60 },
          { feature: "entities", queued: 3, running: 0, failed: 1, blocked: 60 },
          { feature: "ner", queued: 0, running: 0, failed: 0, blocked: 60 },
          { feature: "entity_graph", queued: 10, running: 0, failed: 0, blocked: 60 },
          { feature: "relations", queued: 3, running: 0, failed: 0, blocked: 70 },
          { feature: "doc_metadata", queued: 0, running: 0, failed: 0, blocked: 60 },
          { feature: "doc_classify", queued: 13, running: 0, failed: 0, blocked: 60 },
          { feature: "structured_records", queued: 13, running: 0, failed: 0, blocked: 60 },
        ],
      },
    };
  }
  if (pathname === "/api/v1/documents/ids") {
    const allParams = new URLSearchParams(params);
    allParams.set("limit", "10000");
    const matching = documentPage(allParams);
    return { status: 200, body: { ids: matching.items.map((doc) => doc.id), total: matching.total, truncated: false } };
  }
  if (pathname === "/api/v1/documents") {
    listRequests.push({ sort: params.get("sort"), dir: params.get("dir"), query: params.get("q") });
    return { status: 200, body: documentPage(params) };
  }
  if (pathname === "/api/v1/documents/tags:bulk" && request.method === "POST") {
    const body = JSON.parse(request.postData ?? "{}");
    bulkTagCalls.push(body);
    return { status: 200, body: { updated: body.document_ids.length } };
  }
  const layoutRoute = pathname.match(/^\/api\/v1\/documents\/([^/]+)\/layout$/);
  if (layoutRoute) {
    const mkLines = (pg) => [
      { text: `ACME GmbH invoice header page ${pg}`, x0: 112, y0: 300, x1: 830, y1: 350 },
      { text: `Consulting services line ${pg} - net EUR 4,400.00`, x0: 112, y0: 480, x1: 980, y1: 520 },
      { text: `VAT and gross total row ${pg}`, x0: 112, y0: 600, x1: 820, y1: 640 },
    ];
    const docForLayout = documents.find((item) => item.id === decodeURIComponent(layoutRoute[1]));
    const mockLayoutCount = Math.max(1, Math.min(3, Number(docForLayout?.metadata?.page_count) || 1));
    return {
      status: 200,
      body: {
        document_id: decodeURIComponent(layoutRoute[1]),
        pages: Array.from({ length: mockLayoutCount }, (_, i) => i + 1).map((n) => ({ page_number: n, width_px: 1200, height_px: 1600, dpi: 144, lines: mkLines(n) })),
      },
    };
  }
  if (/^\/api\/v1\/documents\/[^/]+\/page\/\d+\/image$/.test(pathname)) {
    return { status: 200, rawBase64: mockPagePngBase64, contentType: "image/png" };
  }
  const detail = pathname.match(/^\/api\/v1\/documents\/([^/]+)\/detail$/);
  if (detail) {
    const doc = documents.find((item) => item.id === decodeURIComponent(detail[1]));
    return {
      status: 200,
      body: {
        document: doc,
        features: features.filter((feature) => feature.document_id === doc.id),
        categories: [],
        entities: { total: 0, by_type: [], top: [] },
        content: { length: 0, excerpt: "" },
        recent_activity: [],
        processing: {
          ...processing[doc.id],
          received_at: null,
          activated_at: null,
          ocr_confidence: null,
          language: "en",
          steps: [],
          total_duration_ms: 0,
          total_tokens: 0,
        },
        chunk_count: 3,
        extraction: { method: "text", ocr_confidence: null },
        tags: tags[doc.id],
      },
    };
  }
  if (pathname === "/api/v1/chat/stream" && request.method === "POST") {
    const chatDoc = documents.find((d) => d.id === "active") ?? documents[0];
    const sseEvents = [
      { type: "meta", rewritten_query: "invoice total" },
      { type: "step_start", step_id: "s1", trace_step: { id: "s1", kind: "understand", label: "Understanding your question", status: "running" } },
      { type: "reasoning", delta: "Checking invoice totals in the corpus." },
      { type: "step", trace_step: { id: "s1", kind: "understand", label: "Understanding your question", status: "done", duration_ms: 420, input_tokens: 30, output_tokens: 12 } },
      { type: "step_start", step_id: "s2", trace_step: { id: "s2", kind: "retrieve", label: "Searching and ranking your documents", status: "running" } },
      { type: "step_progress", step_id: "s3", delta: "Drafting grounded answer…" },
      { type: "step", trace_step: { id: "s2", kind: "retrieve", label: "Searching and ranking your documents", status: "done", duration_ms: 310, hit_count: 4 } },
      { type: "token", delta: "The total is 42 EUR [1]." },
      { type: "sources", citations: [{ index: 1, document_id: chatDoc.id, chunk_id: "chat-c1", original_filename: chatDoc.original_filename, snippet: "total 42 EUR", relevance: 0.95, page_start: 1 }] },
      { type: "metrics", metrics: { prompt_tokens: 120, answer_tokens: 30, reasoning_tokens: 20, overhead_tokens: 0, reasoning_ms: 400, answer_ms: 800, total_ms: 1300, reused_previous_results: false, estimated: false } },
      { type: "done", grounded: true },
    ];
    return {
      status: 200,
      contentType: "text/event-stream",
      body: sseEvents.map((ev) => `data: ${JSON.stringify(ev)}\n\n`).join(""),
    };
  }
  if (pathname === "/api/v1/entities/stats") return { status: 200, body: { entity_count: 0, edge_count: 0, by_type: [] } };
  if (pathname === "/api/v1/entities/nodes") return { status: 200, body: [] };
  if (pathname === "/api/v1/entities/family-suggestions") return { status: 200, body: [] };
  if (pathname === "/api/v1/chat/threads") return { status: 200, body: [] };
  if (pathname === "/api/v1/chat/memories") return { status: 200, body: [] };
  if (pathname === "/api/v1/features") return { status: 200, body: features };
  if (pathname === "/api/v1/categories") {
    const counts = new Map();
    for (const value of Object.values(stats)) counts.set(value.category, (counts.get(value.category) ?? 0) + 1);
    return { status: 200, body: [...[...counts].map(([name, count]) => ({ name, document_count: count })), { name: "C".repeat(60), document_count: 0 }] };
  }
  if (pathname === "/api/v1/tags") return { status: 200, body: tagCatalog };
  if (pathname === "/api/v1/features/catalog") {
    return { status: 200, body: [{ name: "entities", version: 1, label: "Entities", description: "Extracted entities and keywords" }] };
  }
  if (pathname === "/api/v1/features/groups") return { status: 200, body: [] };
  if (pathname.endsWith("/similar") || pathname.endsWith("/notes")) return { status: 200, body: [] };
  return { status: 200, body: {} };
}

let preview;
let chrome;
let socket;
let profile;

try {
  const previewPort = await freePort();
  const debugPort = await freePort();
  profile = await mkdtemp(join(tmpdir(), "doktok-documents-layout-"));
  preview = spawn(
    process.execPath,
    [
      join(uiRoot, "node_modules", "vite", "bin", "vite.js"),
      "preview",
      "--host",
      "127.0.0.1",
      "--port",
      String(previewPort),
      "--strictPort",
    ],
    { cwd: uiRoot, stdio: "ignore" },
  );
  chrome = spawn(
    chromePath,
    [
      "--headless=new",
      "--disable-gpu",
      `--remote-debugging-port=${debugPort}`,
      "--remote-allow-origins=*",
      `--user-data-dir=${profile}`,
      "about:blank",
    ],
    { stdio: "ignore" },
  );

  await Promise.all([
    waitForHttp(`http://127.0.0.1:${previewPort}/`),
    waitForHttp(`http://127.0.0.1:${debugPort}/json/list`),
  ]);
  const targets = await fetch(`http://127.0.0.1:${debugPort}/json/list`).then((response) => response.json());
  const target = targets.find((item) => item.type === "page");
  assert(target, "Chrome page target is available");
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener("open", resolve, { once: true });
    socket.addEventListener("error", reject, { once: true });
  });

  let nextId = 0;
  const pending = new Map();
  const send = (method, params = {}) => {
    const id = ++nextId;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error(`CDP timeout: ${method}`));
      }, 10000);
      pending.set(id, {
        resolve: (value) => {
          clearTimeout(timer);
          resolve(value);
        },
        reject: (error) => {
          clearTimeout(timer);
          reject(error);
        },
      });
      socket.send(JSON.stringify({ id, method, params }));
    });
  };

  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const request = pending.get(message.id);
      if (!request) return;
      pending.delete(message.id);
      if (message.error) request.reject(new Error(JSON.stringify(message.error)));
      else request.resolve(message.result);
      return;
    }
    if (message.method === "Fetch.requestPaused") {
      const { requestId, request } = message.params;
      const pathname = new URL(request.url).pathname;
      if (pathname.startsWith("/api/") || pathname === "/health") {
        if (handledPausedIds.has(requestId)) {
          return;
        }
        handledPausedIds.add(requestId);
        const response = apiResponse(request);
        const isRawB64 = typeof response.rawBase64 === "string";
        const body = isRawB64 ? response.rawBase64 : typeof response.body === "string" ? response.body : JSON.stringify(response.body);
        void send("Fetch.fulfillRequest", {
          requestId,
          responseCode: response.status,
          responseHeaders: [{ name: "Content-Type", value: response.contentType ?? "application/json" }],
          body: isRawB64 ? body : Buffer.from(body).toString("base64"),
        }).catch((error) => {
          const expected = String(error).includes("Invalid InterceptionId") || String(error).includes("CDP timeout: Fetch.fulfillRequest");
          if (!expected) throw error;
        });
      } else {
        void send("Fetch.continueRequest", { requestId }).catch((error) => {
          const expected = String(error).includes("Invalid InterceptionId") || String(error).includes("CDP timeout: Fetch.continueRequest");
          if (!expected) throw error;
        });
      }
    }
  });

  const evaluate = async (expression) => {
    const response = await send("Runtime.evaluate", {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (response.exceptionDetails) throw new Error(JSON.stringify(response.exceptionDetails));
    return response.result.value;
  };
  const waitFor = async (expression, description) => {
    const deadline = Date.now() + 10000;
    while (Date.now() < deadline) {
      if (await evaluate(`Boolean(${expression})`)) return;
      await delay(100);
    }
    const pageText = await evaluate("document.body.innerText.slice(-3000)");
    throw new Error(`Timed out waiting for ${description}: ${pageText}`);
  };
  const clickButton = async (label) => {
    const clicked = await evaluate(`(() => {
      const button = [...document.querySelectorAll('button')].find((item) => item.getAttribute('aria-label') === ${JSON.stringify(label)} || item.textContent.trim() === ${JSON.stringify(label)} || item.textContent.trim().endsWith(${JSON.stringify(label)}));
      if (!button) return false;
      button.click();
      return true;
    })()`);
    assert(clicked, `${label} button is available`);
  };
  const setControlValue = async (selector, value, eventType = "input") => {
    const changed = await evaluate(`(() => {
      const control = document.querySelector(${JSON.stringify(selector)});
      if (!control) return false;
      const prototype = control instanceof HTMLSelectElement ? HTMLSelectElement.prototype : control instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(prototype, 'value').set.call(control, ${JSON.stringify(value)});
      control.dispatchEvent(new Event(${JSON.stringify(eventType)}, { bubbles: true }));
      return true;
    })()`);
    assert(changed, `${selector} is available`);
  };
  const pressKey = async (key, code, virtualKey) => {
    const nativeVirtualKeyCode = key === "Enter" ? 36 : undefined;
    const text = key === "Enter" ? "\r" : undefined;
    await send("Input.dispatchKeyEvent", { type: "keyDown", key, code, windowsVirtualKeyCode: virtualKey, nativeVirtualKeyCode, text });
    await send("Input.dispatchKeyEvent", { type: "keyUp", key, code, windowsVirtualKeyCode: virtualKey, nativeVirtualKeyCode });
  };
  const capture = async (name) => {
    const directory = process.env.DOKTOK_LAYOUT_SCREENSHOT_DIR;
    if (!directory) return;
    await mkdir(directory, { recursive: true });
    const screenshot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
    await writeFile(join(directory, `${name}.png`), Buffer.from(screenshot.data, "base64"));
  };

  await send("Page.enable");
  await send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  await send("Emulation.setDeviceMetricsOverride", {
    width: 390,
    height: 844,
    deviceScaleFactor: 1,
    mobile: true,
  });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await send("Page.navigate", { url: `http://127.0.0.1:${previewPort}/#/documents` });
  await waitFor("document.querySelector('.panel[data-mode=\"simple\"]')", "Simple Documents panel");

  const results = [];
  for (const mode of ["simple", "advanced"]) {
    if (mode === "advanced") {
      await clickButton("Advanced");
      await waitFor("document.querySelector('.panel[data-mode=\"advanced\"]')", "Advanced Documents panel");
    }
    await clickButton("List");
    await waitFor("document.querySelector('.datatable-scroll')", `${mode} List layout`);
    const listMetrics = await evaluate(`(() => {
      const main = document.querySelector('.app-main');
      const table = document.querySelector('.datatable-scroll');
      const bounds = table.getBoundingClientRect();
      return {
        innerWidth: window.innerWidth,
        documentScrollWidth: document.documentElement.scrollWidth,
        appMainClientWidth: main.clientWidth,
        appMainScrollWidth: main.scrollWidth,
        tableClientWidth: table.clientWidth,
        tableScrollWidth: table.scrollWidth,
        tableBounds: { left: bounds.left, right: bounds.right, width: bounds.width },
        tableLabel: table.getAttribute('aria-label'),
        tableTabIndex: table.getAttribute('tabindex'),
      };
    })()`);
    assert.equal(listMetrics.innerWidth, 390, `${mode}/list: viewport width`);
    assert.ok(listMetrics.documentScrollWidth <= 390, `${mode}/list: document overflow ${JSON.stringify(listMetrics)}`);
    assert.ok(listMetrics.appMainClientWidth > 0, `${mode}/list: positive app-main client width`);
    assert.ok(listMetrics.appMainScrollWidth <= listMetrics.appMainClientWidth, `${mode}/list: app-main overflow ${JSON.stringify(listMetrics)}`);
    assert.ok(listMetrics.tableClientWidth > 0 && listMetrics.tableScrollWidth > 0, `${mode}/list: positive table client widths`);
    assert.ok(listMetrics.tableBounds.width > 0 && listMetrics.tableBounds.left >= 0 && listMetrics.tableBounds.right <= 390, `${mode}/list: table bounds ${JSON.stringify(listMetrics.tableBounds)}`);
    assert.ok(listMetrics.tableScrollWidth > listMetrics.tableClientWidth, `${mode}/list: horizontal table overflow ${JSON.stringify(listMetrics)}`);
    assert.equal(listMetrics.tableLabel, "Documents table", `${mode}/list: accessible scroll-region name`);
    assert.equal(listMetrics.tableTabIndex, "0", `${mode}/list: keyboard-focusable scroll region`);
    await evaluate(`(() => {
      const table = document.querySelector('.datatable-scroll');
      table.scrollLeft = 0;
      table.focus();
    })()`);
    await pressKey("ArrowRight", "ArrowRight", 39);
    await waitFor("document.querySelector('.datatable-scroll').scrollLeft > 0", `${mode}/list: ArrowRight scrolls horizontal overflow`);
    await evaluate("document.querySelector('.datatable-scroll').scrollLeft = 0");
    results.push({ mode, view: "list", horizontalKeyboardScroll: true, ...listMetrics });

    if (mode === "advanced") {
      await evaluate(`document.querySelector('.datatable tbody input[aria-label^="Select "]').click()`);
      await waitFor("document.querySelector('[aria-label=\"Actions for selected documents\"]')", "Advanced mobile bulk actions");
      const bulkOverflow = await evaluate("document.documentElement.scrollWidth");
      assert.ok(bulkOverflow <= 390, `advanced/list/bulk: document overflow ${bulkOverflow}`);
      await clickButton("Clear");
    }

    await clickButton("Thumbnails");
    await waitFor("document.querySelectorAll('.docs-grid article').length === 3", `three ${mode} cards`);
    for (const [size, label] of [["s", "Small"], ["m", "Medium"], ["l", "Large"]]) {
      await evaluate(`document.querySelector('[aria-label="${label} thumbnails"]').click()`);
      await waitFor(`document.querySelector('.docs-grid')?.dataset.size === '${size}'`, `${label} cards`);
      await delay(100);
      const metrics = await evaluate(`(() => {
        const main = document.querySelector('.app-main');
        const grid = document.querySelector('.docs-grid');
        const cards = [...document.querySelectorAll('.doc-card-grid')];
        return {
          innerWidth: window.innerWidth,
          documentClientWidth: document.documentElement.clientWidth,
          documentScrollWidth: document.documentElement.scrollWidth,
          appMainClientWidth: main.clientWidth,
          appMainScrollWidth: main.scrollWidth,
          gridClientWidth: grid.clientWidth,
          gridScrollWidth: grid.scrollWidth,
          cardCount: cards.length,
          cardBounds: cards.map((card) => {
            const rect = card.getBoundingClientRect();
            return { left: rect.left, right: rect.right, width: rect.width };
          }),
          featureChips: grid.querySelectorAll('.feature-chips').length,
          meters: grid.querySelectorAll('.doc-card-meter').length,
          eyeOverlays: grid.querySelectorAll('.doc-card-open').length,
          badgeOverPreview: [...grid.querySelectorAll('.doc-card-badges')].filter((b) => {
            const thumb = b.closest('article').querySelector('.doc-card-thumb-wrap');
            return thumb && b.getBoundingClientRect().top < thumb.getBoundingClientRect().bottom - 1;
          }).length,
          fieldsControl: document.querySelector('.tile-fields-control') !== null,
          coarsePointer: matchMedia('(pointer: coarse)').matches,
          selectionAreas: [...grid.querySelectorAll('.doc-card-check')].map((area) => ({
            tag: area.tagName,
            width: area.getBoundingClientRect().width,
            height: area.getBoundingClientRect().height,
          })),
        };
      })()`);
      const context = `${mode}/${size}`;
      assert.equal(metrics.innerWidth, 390, `${context}: viewport width`);
      assert.ok(metrics.documentScrollWidth <= 390, `${context}: document overflow ${JSON.stringify(metrics)}`);
      assert.ok(metrics.appMainClientWidth > 0, `${context}: positive app-main client width`);
      assert.ok(metrics.appMainScrollWidth <= metrics.appMainClientWidth, `${context}: app-main overflow ${JSON.stringify(metrics)}`);
      assert.ok(metrics.appMainScrollWidth <= 390, `${context}: app-main exceeds 390px`);
      assert.ok(metrics.gridClientWidth > 0 && metrics.gridScrollWidth > 0, `${context}: positive grid client widths`);
      assert.ok(metrics.gridScrollWidth <= metrics.gridClientWidth, `${context}: grid overflow`);
      assert.equal(metrics.cardCount, 3, `${context}: all cards render`);
      for (const bounds of metrics.cardBounds) {
        assert.ok(bounds.width > 0 && bounds.left >= 0 && bounds.right <= 390, `${context}: card bounds ${JSON.stringify(bounds)}`);
      }
      if (mode === "simple") {
        assert.equal(metrics.featureChips, 0, `${context}: no Simple feature chips`);
        assert.equal(metrics.fieldsControl, false, `${context}: no Simple Fields control`);
        assert.equal(metrics.selectionAreas.length, 0, `${context}: no Simple selection controls`);
      } else {
        if (size === "s") {
          assert.ok(metrics.meters >= 3, `${context}: S uses stage meters ${JSON.stringify(metrics)}`);
          assert.equal(new Set(metrics.cardBounds.map((b) => Math.round(b.left))).size, 2, `${context}: S uses 2 columns at phone width ${JSON.stringify(metrics.cardBounds)}`);
        } else {
          assert.ok(metrics.featureChips >= 3, `${context}: Advanced feature badges remain`);
        }
        assert.equal(metrics.badgeOverPreview, 0, `${context}: chips never overlay scan preview`);
        assert.equal(metrics.eyeOverlays, 0, `${context}: no floating eye overlay`);
        assert.equal(metrics.fieldsControl, true, `${context}: Advanced Fields control remains`);
        assert.equal(metrics.selectionAreas.length, 3, `${context}: Advanced selection areas remain`);
        assert.equal(metrics.coarsePointer, true, `${context}: coarse-pointer emulation`);
        for (const area of metrics.selectionAreas) {
          assert.equal(area.tag, "LABEL", `${context}: selection hit area is a label`);
          assert.ok(area.width >= 44 && area.height >= 44, `${context}: 44px selection target ${JSON.stringify(area)}`);
        }
      }
      results.push({ mode, size, ...metrics });
    }
  }

  const point = await evaluate(`(() => {
    const area = document.querySelector('.doc-card-check');
    const rect = area.getBoundingClientRect();
    return { x: rect.right - 2, y: rect.top + rect.height / 2 };
  })()`);
  await send("Input.dispatchMouseEvent", { type: "mousePressed", ...point, button: "left", clickCount: 1 });
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", ...point, button: "left", clickCount: 1 });
  await waitFor("document.querySelector('.doc-card-check input')?.checked", "selection from padded label area");

  await evaluate(`(() => {
    const trigger = document.querySelector('.tile-fields-btn');
    trigger.focus();
    trigger.click();
  })()`);
  await waitFor("document.querySelector('.tile-fields-popover')", "Tile fields overlay");
  await evaluate("document.querySelector('.tile-fields-popover input').focus()");
  await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await waitFor("!document.querySelector('.tile-fields-popover')", "Tile fields Escape close");
  assert.equal(
    await evaluate("document.activeElement === document.querySelector('.tile-fields-btn')"),
    true,
    "Tile fields Escape restores trigger focus",
  );

  await evaluate(`(() => {
    const trigger = document.querySelector('.docs-filter-disclosure > button');
    trigger.focus();
    trigger.click();
  })()`);
  await waitFor("document.querySelector('.docs-filter-dialog[open]')", "mobile Filters dialog");
  const dialogOverflow = await evaluate("document.documentElement.scrollWidth");
  assert.ok(dialogOverflow <= 390, `mobile Filters dialog overflow ${dialogOverflow}`);
  await evaluate("document.querySelector('.docs-filter-dialog-actions button').click()");
  await waitFor("!document.querySelector('.docs-filter-dialog[open]')", "mobile Filters close");
  assert.equal(
    await evaluate("document.activeElement === document.querySelector('.docs-filter-disclosure > button')"),
    true,
    "native Filters dialog restores trigger focus",
  );

  const e2eChecks = [];
  const healthLabels = await evaluate(`[...document.querySelectorAll('.doc-card-status')].map((item) => item.textContent)`);
  for (const expected of ["Failed", "Processing", "Needs attention"]) {
    assert.ok(healthLabels.includes(expected), `thumbnail health includes ${expected}: ${healthLabels}`);
  }
  e2eChecks.push("visible thumbnail health");

  installDocuments(Array.from({ length: 60 }, (_, index) => ({
    id: `d${index}`,
    original_filename: `report-${String(index).padStart(3, "0")}.pdf`,
    title: `Report ${String(index).padStart(3, "0")}`,
    detected_mime: "application/pdf",
    status: index === 0 ? "failed" : "active",
    created_at: new Date(Date.UTC(2026, 0, index + 1)).toISOString(),
    document_date: new Date(Date.UTC(2025, 0, index + 1)).toISOString().slice(0, 10),
    summary: `Summary for report ${index}`,
    metadata: { page_count: index === 0 ? 42 : 1 },
    mockCategory: index === 0 || index % 2 === 0 ? "Receipts" : "Invoices",
  })));
  tagCatalog = [{
    id: "t1",
    tenant_id: "tenant-1",
    name: "Rome Trip",
    normalized: "rome trip",
    description: "",
    color: "teal",
    status: "active",
    merged_into: null,
    scope: "tenant",
    owner_user_id: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: null,
    document_count: 60,
  }];
  await send("Emulation.setDeviceMetricsOverride", {
    width: 1280,
    height: 900,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await evaluate("localStorage.clear(); location.hash = '#/documents?view=list&order=newest'");
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelector('.panel[data-mode=\"simple\"] .result-count')?.textContent.includes('Showing 50 of 60 documents')", "desktop Simple 60-document list");
  e2eChecks.push("Simple desktop List with 1-page and 42-page documents");

  await setControlValue('.docs-filter-controls input[aria-label="Search documents"]', "report");
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 50 of 60 documents (search)')", "unified desktop search");
  await clickButton("Filters (1)");
  await waitFor("document.querySelector('.docs-filter-popover[data-open=\"true\"]')", "desktop Filters popover");
  for (const label of ["Failed", "Receipts"]) {
    const clicked = await evaluate(`(() => {
      const field = [...document.querySelectorAll('.docs-filter-popover label')].find((item) => item.textContent.trim().startsWith(${JSON.stringify(label)}));
      if (!field) return false;
      field.querySelector('input').click();
      return true;
    })()`);
    assert(clicked, `${label} desktop filter is available`);
  }
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 1 of 1 document (search + filtered)')", "immediate desktop multi-filter");
  assert.equal(await evaluate("document.querySelectorAll('.docs-applied-chip').length"), 3, "query/status/category chips");
  assert.ok(await evaluate("location.hash.includes('status=failed') && location.hash.includes('category=Receipts')"), "multi-filter URL");
  await clickButton("Done");
  e2eChecks.push("desktop immediate unified search and multi-filter chips");

  await setControlValue('.docs-filter-controls input[aria-label="Search documents"]', "no-such-document");
  await waitFor("document.querySelector('.docs-empty-recovery')", "zero-result recovery");
  await clickButton("Clear filters");
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 50 of 60 documents')", "Clear filters recovery");
  e2eChecks.push("zero results and recovery");

  const orders = {
    newest: ["acquired", "desc"],
    oldest: ["acquired", "asc"],
    "title-asc": ["title", "asc"],
    "title-desc": ["title", "desc"],
    "document-date-desc": ["created", "desc"],
    "document-date-asc": ["created", "asc"],
    "category-asc": ["category", "asc"],
    "category-desc": ["category", "desc"],
  };
  await setControlValue('select[aria-label="Sort by"]', "oldest", "change");
  await waitFor("location.hash.includes('order=oldest')", "oldest before named sort sweep");
  const initialSortDeadline = Date.now() + 10000;
  while (!listRequests.some((request) => request.sort === "acquired" && request.dir === "asc")) {
    if (Date.now() > initialSortDeadline) throw new Error("Timed out waiting for initial oldest request");
    await delay(100);
  }
  for (const [order, [sort, dir]] of Object.entries(orders)) {
    const before = listRequests.length;
    await setControlValue('select[aria-label="Sort by"]', order, "change");
    await waitFor(`location.hash.includes('order=${order}')`, `${order} shared URL`);
    await waitFor(`document.querySelector('select[aria-label="Sort by"]').value === '${order}'`, `${order} selection`);
    const deadline = Date.now() + 10000;
    while (!listRequests.slice(before).some((request) => request.sort === sort && request.dir === dir)) {
      if (Date.now() > deadline) throw new Error(`Timed out waiting for ${order} request`);
      await delay(100);
    }
  }
  e2eChecks.push("all eight named sorts and request mappings");

  await setControlValue('select[aria-label="Sort by"]', "oldest", "change");
  await waitFor("location.hash.includes('order=oldest')", "oldest before Load more");
  await clickButton("Load more");
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 60 of 60 documents')", "Load more second page");
  e2eChecks.push("Load more preserves the loaded window");

  await evaluate("document.querySelector('.datatable tbody .link-button').click()");
  await waitFor("document.querySelector('section[aria-label=\"Document detail\"]')", "42-page DocumentDetail");
  await waitFor(`[...document.querySelectorAll('dt')].find((item) => item.textContent === 'Pages')?.nextElementSibling.textContent === '42'`, "DocumentDetail shows 42 pages");
  await clickButton("← Back to documents");
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 60 of 60 documents')", "DocumentDetail return preserves both pages");
  await evaluate("document.querySelectorAll('.datatable tbody .link-button')[1].click()");
  await waitFor("document.querySelector('section[aria-label=\"Document detail\"]')", "1-page DocumentDetail");
  await waitFor(`[...document.querySelectorAll('dt')].find((item) => item.textContent === 'Pages')?.nextElementSibling.textContent === '1'`, "DocumentDetail shows 1 page");
  await clickButton("← Back to documents");
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 60 of 60 documents')", "small DocumentDetail return");
  e2eChecks.push("42-page and 1-page DocumentDetail return without losing loaded pages");

  // #900: Option A split-desk detail + Option A full preview modal at 1280px.
  await evaluate("document.querySelector('.datatable tbody .link-button').click()");
  await waitFor("document.querySelector('section[aria-label=\"Document detail\"] .doc-detail-body')", "#900 split-desk body");
  await waitFor("document.querySelector('.doc-detail-preview-pane img')", "#900 inline page image loaded");
  await delay(200);
  const desktopSplit = await evaluate(`(() => {
    const body = document.querySelector('.doc-detail-body');
    const pane = document.querySelector('.doc-detail-preview-pane');
    const main = document.querySelector('.doc-detail-main');
    const bodyRect = body.getBoundingClientRect();
    const pr = pane.getBoundingClientRect();
    const mr = main.getBoundingClientRect();
    const inlineRegions = pane.querySelector('button[aria-pressed]');
    return {
      cols: getComputedStyle(body).gridTemplateColumns.split(' ').filter(Boolean).length,
      sideBySide: pr.left >= bodyRect.left - 1 && pr.right <= mr.left + 1,
      inlineOcrDefaultOff: inlineRegions?.getAttribute('aria-pressed') === 'false',
      tabsAreReal: document.querySelectorAll('.doc-detail-tabs [role="tab"][aria-selected="true"]').length === 1,
      docOverflow: document.querySelector('.app-main').scrollWidth <= window.innerWidth + 1,
    };
  })()`);
  assert.deepEqual(desktopSplit, { cols: 2, sideBySide: true, inlineOcrDefaultOff: true, tabsAreReal: true, docOverflow: true }, `#900 desktop split-desk layout ${JSON.stringify(desktopSplit)}`);
  // Scrolling keeps sticky preview pane below the sticky header (pager/Expand never covered).
  await evaluate("document.querySelector('.app-main').scrollTop = 300");
  await delay(120);
  const stickyClear = await evaluate(`(() => {
    const head = document.querySelector('.doc-detail-head').getBoundingClientRect();
    const bar = document.querySelector('.doc-detail-preview-bar').getBoundingClientRect();
    return { top: Math.round(bar.top), headBottom: Math.round(head.bottom), clear: bar.top >= head.bottom - 1 && bar.bottom > bar.top };
  })()`);
  assert.equal(stickyClear.clear, true, `#900 sticky preview bar stays clear of header ${JSON.stringify(stickyClear)}`);
  await evaluate("document.querySelector('.app-main').scrollTop = 0");
  await delay(100);
  await capture("detail-option-a-1280");

  await evaluate("(() => { const b = document.querySelector('.doc-detail-actions .primary-btn'); b.focus(); b.click(); })()");
  await waitFor("document.querySelector('dialog.preview-modal[open] .preview-foot')", "#900 preview modal open");
  await waitFor("document.querySelector('dialog.preview-modal .preview-canvas img')", "#900 modal page image loaded");
  await waitFor("[...document.querySelectorAll('dialog.preview-modal .preview-mode-seg button')].some((b) => b.textContent === 'Text regions')", "#900 Text regions toggle ready");
  const modalDocState = await evaluate(`(() => {
    const dlg = document.querySelector('dialog.preview-modal');
    const r = dlg.getBoundingClientRect();
    const h = dlg.querySelector('.preview-head').getBoundingClientRect();
    const f = dlg.querySelector('.preview-foot').getBoundingClientRect();
    const docBtn = [...dlg.querySelectorAll('.preview-mode-seg button')].find((b) => b.textContent === 'Document');
    const regBtn = [...dlg.querySelectorAll('.preview-mode-seg button')].find((b) => b.textContent === 'Text regions');
    return {
      docPressed: docBtn?.getAttribute('aria-pressed'),
      regPressed: regBtn?.getAttribute('aria-pressed'),
      noRail: !dlg.querySelector('.preview-ocr-rail'),
      fits: r.left >= -1 && r.top >= -1 && r.right <= window.innerWidth + 1 && r.bottom <= window.innerHeight + 1 && r.width > 900,
      headFootInside: h.top >= r.top - 1 && h.bottom <= f.top + 1 && f.bottom <= r.bottom + 1,
      width: Math.round(r.width),
    };
  })()`);
  assert.equal(modalDocState.docPressed, "true", "#900 modal opens on Document");
  assert.equal(modalDocState.regPressed, "false", "#900 Text regions starts off");
  assert.equal(modalDocState.noRail, true, "#900 rail hidden on Document view");
  assert.equal(modalDocState.fits, true, `#900 modal fits viewport ${JSON.stringify(modalDocState)}`);
  assert.equal(modalDocState.headFootInside, true, "#900 header and footer visible inside modal");
  await delay(220);
  await capture("modal-document-1280");

  await evaluate(`(() => {
    const dlg = document.querySelector('dialog.preview-modal');
    dlg.querySelector('button[aria-label="Next page"]').click();
    dlg.querySelector('button[aria-label="Zoom in"]').click();
  })()`);
  await evaluate(`[...document.querySelectorAll('dialog.preview-modal .preview-mode-seg button')].find((b) => b.textContent === 'Text regions').click()`);
  await waitFor("document.querySelector('dialog.preview-modal .preview-ocr-rail')", "#900 OCR rail shown");
  const railState = await evaluate(`(() => {
    const dlg = document.querySelector('dialog.preview-modal');
    const rail = dlg.querySelector('.preview-ocr-rail');
    const canvas = dlg.querySelector('.preview-canvas');
    const rr = rail.getBoundingClientRect(), cr = canvas.getBoundingClientRect();
    return { rightOfCanvas: rr.left >= cr.right - 2, heading: rail.querySelector('h3')?.textContent, footer: dlg.querySelector('.preview-foot')?.textContent };
  })()`);
  assert.equal(railState.rightOfCanvas, true, "1280 OCR rail is right of canvas");
  assert.ok(railState.heading.includes("Page 2 text regions"), `rail tracks page 2: ${railState.heading}`);
  assert.ok(railState.footer.includes("Page 2 /") && railState.footer.includes("115%"), `page+zoom preserved: ${railState.footer}`);

  await evaluate("document.querySelectorAll('dialog.preview-modal .preview-ocr-item')[1].click()");
  const selectedText = await evaluate("document.querySelector('dialog.preview-modal .ocr-selected').textContent");
  assert.ok(selectedText.includes("Consulting services line 2"), `rail click updates Selected region: ${selectedText}`);
  await capture("modal-regions-1280");

  await evaluate(`[...document.querySelectorAll('dialog.preview-modal .preview-mode-seg button')].find((b) => b.textContent === 'Document').click()`);
  await waitFor("!document.querySelector('dialog.preview-modal .preview-ocr-rail')", "rail hidden after Document toggle");
  assert.ok(await evaluate("document.querySelector('dialog.preview-modal .preview-foot').textContent.includes('115%') && document.querySelector('dialog.preview-modal .preview-foot').textContent.includes('Page 2 /')"), "Document toggle keeps page and zoom");

  await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await waitFor("!document.querySelector('dialog.preview-modal')", "#900 Escape closes modal");
  await waitFor("document.querySelector('section[aria-label=\"Document detail\"]')", "#900 detail still open after modal close");
  assert.equal(await evaluate("document.activeElement === document.querySelector('.doc-detail-actions .primary-btn')"), true, "modal Escape close returns focus to Preview invoker");
  await clickButton("← Back to documents");
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 60 of 60 documents')", "#900 return preserves list");
  e2eChecks.push("#900 1280 split desk + Option A modal page/zoom/OCR rail/Escape");

  // #900 Advanced mode at 1280: Details & pipeline tab, Activity tab and inline write actions.
  await clickButton("Advanced");
  await waitFor("document.querySelector('.app-shell')?.dataset.mode === 'advanced'", "Advanced UI mode active");
  await evaluate("[...document.querySelectorAll('.datatable tbody .link-button')].find((b) => /^Report \\d+/.test(b.textContent.trim()))?.click()");
  await delay(200);
  await evaluate(`(() => { const b = [...document.querySelectorAll('button')].find((x) => x.textContent.trim() === 'Open details'); if (b) b.click(); })()`);
  await waitFor("document.querySelector('section[aria-label=\"Document detail\"] .doc-detail-body')", "Advanced detail open");
  const advState = await evaluate(`(() => ({
    detailsTab: Boolean([...document.querySelectorAll('.doc-detail-tabs [role="tab"]')].find((t) => t.textContent === 'Details & pipeline')),
    activityTab: Boolean([...document.querySelectorAll('.doc-detail-tabs [role="tab"]')].find((t) => t.textContent === 'Activity')),
    inlineRotate: Boolean([...document.querySelectorAll('.doc-detail-actions > button')].find((b) => b.textContent.includes('Rotate right'))),
    noOverflowMenu: !document.querySelector('.doc-detail-actions button[aria-label="More actions"]'),
  }))()`);
  assert.deepEqual(advState, { detailsTab: true, activityTab: true, inlineRotate: true, noOverflowMenu: true }, `#900 advanced detail controls ${JSON.stringify(advState)}`);
  await clickButton("Details & pipeline");
  await waitFor("document.querySelector('#doc-panel-details:not([hidden]) h3')?.textContent === 'Processing'", "#900 Processing renders inside Details & pipeline");
  await capture("detail-advanced-1280");
  await clickButton("← Back to documents");
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 60 of 60')", "back after Advanced detail");
  await clickButton("Simple");
  await waitFor("document.querySelector('.app-shell')?.dataset.mode === 'simple'", "Simple UI mode restored");
  e2eChecks.push("#900 Advanced detail exposes pipeline tab and inline write actions");

  // #900 at 360px coarse pointer: stacked detail, full-screen modal, rail below canvas, 44px targets.
  await send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 2, mobile: true });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await evaluate("location.hash = '#/documents?view=list&order=newest'");
  await waitFor("location.hash.includes('view=list')", "360 list hash");
  await delay(200);
  await evaluate(`(() => {
    const link = [...document.querySelectorAll('.datatable tbody .link-button')].find((b) => /^Report \\d+/.test(b.textContent.trim()) && b.getBoundingClientRect().width > 0) || document.querySelector('.doc-card-preview');
    link.click();
  })()`);
  await waitFor("document.querySelector('section[aria-label=\"Document detail\"] .doc-detail-body')", "360 detail open");
  await waitFor("document.querySelector('.doc-detail-preview-pane img, .doc-detail-preview-pane .doc-thumb')", "360 preview pane rendered");
  await delay(150);
  const phoneDetail = await evaluate(`(() => {
    const body = document.querySelector('.doc-detail-body');
    const pagesDt = [...document.querySelectorAll('dt')].find((d) => d.textContent === 'Pages');
    return {
      cols: getComputedStyle(body).gridTemplateColumns.split(' ').filter(Boolean).length,
      appOverflow: document.querySelector('.app-main').scrollWidth <= 360,
      pagesVisible: Boolean(pagesDt && pagesDt.getBoundingClientRect().height > 0),
    };
  })()`);
  assert.deepEqual(phoneDetail, { cols: 1, appOverflow: true, pagesVisible: true }, `#900 phone detail ${JSON.stringify(phoneDetail)}`);
  await capture("detail-option-a-360");

  await evaluate("document.querySelector('.doc-detail-actions .primary-btn').click()");
  await waitFor("document.querySelector('dialog.preview-modal[open] .preview-foot')", "360 modal open");
  await waitFor("[...document.querySelectorAll('dialog.preview-modal .preview-mode-seg button')].some((b) => b.textContent === 'Text regions')", "360 Text regions toggle ready");
  await evaluate(`[...document.querySelectorAll('dialog.preview-modal .preview-mode-seg button')].find((b) => b.textContent === 'Text regions')?.click()`);
  await waitFor("document.querySelector('dialog.preview-modal .preview-ocr-rail')", "360 modal OCR rail");
  await delay(100);
  const phoneModal = await evaluate(`(() => {
    const dlg = document.querySelector('dialog.preview-modal');
    const r = dlg.getBoundingClientRect();
    const rail = dlg.querySelector('.preview-ocr-rail').getBoundingClientRect();
    const canvas = dlg.querySelector('.preview-canvas').getBoundingClientRect();
    const f = dlg.querySelector('.preview-foot').getBoundingClientRect();
    const closeH = dlg.querySelector('button[aria-label="Close preview"]').getBoundingClientRect().height;
    const zoomH = dlg.querySelector('button[aria-label="Zoom in"]').getBoundingClientRect().height;
    const segHeights = [...dlg.querySelectorAll('.preview-mode-seg button')].map((b) => b.getBoundingClientRect().height);
    const linkHeights = [...dlg.querySelectorAll('.preview-actions a')].map((a) => a.getBoundingClientRect().height);
    const docPressed = [...dlg.querySelectorAll('.preview-mode-seg button')].find((b) => b.textContent === 'Document')?.getAttribute('aria-pressed');
    return {
      fullWidth: r.width <= 361 && r.width >= 359,
      fits: r.top >= -1 && r.bottom <= window.innerHeight + 1,
      footInside: f.bottom <= r.bottom + 1,
      railBelow: rail.top >= canvas.bottom - 2,
      railFullWidth: Math.abs(rail.width - canvas.width) < 2,
      touchOk: closeH >= 44 && zoomH >= 44 && segHeights.every((h) => h >= 44) && linkHeights.every((h) => h >= 44),
      startedDocMode: docPressed === 'false',
    };
  })()`);
  assert.deepEqual(phoneModal, { fullWidth: true, fits: true, footInside: true, railBelow: true, railFullWidth: true, touchOk: true, startedDocMode: true }, `#900 phone modal ${JSON.stringify(phoneModal)}`);
  await capture("modal-regions-360");

  await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await waitFor("!document.querySelector('dialog.preview-modal')", "360 Escape closes modal");
  await clickButton("← Back to documents");
  await waitFor("document.querySelector('.docs-grid, .datatable')", "360 back returns to documents");

  await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await evaluate("location.hash = '#/documents?view=list&order=newest'");
  await waitFor("document.querySelector('.result-count')", "restore 1280 list after #900 checks");
  e2eChecks.push("#900 360 stacked detail + full-screen modal rail below + 44px targets");

  await evaluate("location.hash = '#/documents?q=report&status=failed&category=Receipts&view=thumbnails&order=title-desc'");
  await waitFor("document.querySelectorAll('.docs-grid article').length === 1 && document.querySelector('select[aria-label=\"Sort by\"]').value === 'title-desc'", "shared thumbnail URL");
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelectorAll('.docs-grid article').length === 1 && document.querySelector('select[aria-label=\"Sort by\"]').value === 'title-desc'", "shared thumbnail URL after reload");
  assert.equal(await evaluate("document.querySelectorAll('.docs-applied-chip').length"), 3, "shared URL restores chips");
  e2eChecks.push("shared URLs survive reload in Thumbnails");

  await evaluate("location.hash = '#/documents?view=list&order=category-desc'");
  await waitFor("document.querySelector('select[aria-label=\"Sort by\"]')?.value === 'category-desc'", "history starting order");
  await evaluate("document.querySelector('a[href=\"#/chat\"]').click()");
  await waitFor("location.hash === '#/chat'", "Chat history entry");
  await evaluate("location.hash = '#/documents?order=oldest'");
  await waitFor("document.querySelector('select[aria-label=\"Sort by\"]')?.value === 'oldest'", "oldest history entry");
  await evaluate("history.back()");
  await waitFor("location.hash === '#/chat'", "Back to Chat");
  await evaluate("history.back()");
  await waitFor("location.hash.includes('order=category-desc') && document.querySelector('select[aria-label=\"Sort by\"]')?.value === 'category-desc'", "Back to category-desc");
  await evaluate("history.forward()");
  await waitFor("location.hash === '#/chat'", "Forward to Chat");
  await evaluate("history.forward()");
  await waitFor("location.hash.includes('order=oldest') && document.querySelector('select[aria-label=\"Sort by\"]')?.value === 'oldest'", "Forward to oldest");
  e2eChecks.push("Back and Forward restore Documents ordering");

  await clickButton("Advanced");
  await waitFor("document.querySelector('.panel[data-mode=\"advanced\"]')", "desktop Advanced mode");
  await evaluate("location.hash = '#/documents?view=list&order=newest'");
  await waitFor("document.querySelector('.result-count')?.textContent.includes('Showing 50 of 60 documents')", "unfiltered Advanced List");
  const visibleColumns = await evaluate("document.querySelectorAll('.datatable thead th').length");
  await clickButton("Columns");
  await evaluate(`(() => {
    const option = [...document.querySelectorAll('.datatable-cols-menu label')].find((item) => item.textContent.trim() === 'File');
    option.querySelector('input').click();
  })()`);
  await waitFor(`document.querySelectorAll('.datatable thead th').length === ${visibleColumns + 1}`, "DataTable column visibility");
  await clickButton("Columns");
  assert.ok(await evaluate("document.querySelector('.chip-legend')?.textContent.includes('semantic index') && document.querySelector('.chip-legend')?.textContent.includes('entities/keywords')"), "full Processing explanations");
  e2eChecks.push("Advanced DataTable customization and Processing explanations");

  await waitFor("document.querySelector('.datatable thead input[aria-label=\"Select all\"]')", "visible Selection column");
  await evaluate("document.querySelector('.datatable thead input[aria-label=\"Select all\"]').click()");
  await clickButton("Select all 60 matching");
  await waitFor("document.querySelector('.select-all-banner')?.textContent.includes('All 60 matching are selected.')", "Advanced select-all-matching");
  await clickButton("Tags…");
  await waitFor("document.querySelector('.bulk-tag-dialog')", "bulk tag dialog");
  await waitFor("document.querySelector('.bulk-tag-list input')", "bulk tag options");
  await evaluate("document.querySelector('.bulk-tag-list input').click()");
  await clickButton("Apply");
  const bulkDeadline = Date.now() + 10000;
  while (bulkTagCalls.length === 0) {
    if (Date.now() > bulkDeadline) throw new Error("Timed out waiting for safe bulk tag update");
    await delay(100);
  }
  assert.equal(bulkTagCalls[0].document_ids.length, 60, "bulk tags target every matching id");
  assert.deepEqual(bulkTagCalls[0].add, ["t1"], "bulk tags add only the chosen tag");
  assert.deepEqual(bulkTagCalls[0].remove, [], "bulk tags do not remove tags");
  e2eChecks.push("select-all-matching and non-destructive bulk tag update");

  await clickButton("Thumbnails");
  await waitFor("document.querySelector('.panel[data-mode=\"advanced\"] .docs-grid') && document.querySelector('.tile-fields-control')", "desktop Advanced Thumbnails");
  for (const [size, label] of [["s", "Small"], ["m", "Medium"], ["l", "Large"]]) {
    await evaluate(`document.querySelector('[aria-label="${label} thumbnails"]').click()`);
    await waitFor(`document.querySelector('.docs-grid')?.dataset.size === '${size}'`, `desktop ${size} thumbnails`);
    await delay(120);
    const info = await evaluate(`(() => {
      const cards = [...document.querySelectorAll('.doc-card-grid')];
      return {
        eye: document.querySelectorAll('.doc-card-open').length,
        overlaps: cards.filter((c) => {
          const b = c.querySelector('.doc-card-badges');
          const t = c.querySelector('.doc-card-thumb-wrap');
          return b && b.getBoundingClientRect().top < t.getBoundingClientRect().bottom - 1;
        }).length,
        chipFont: (() => { const ch = document.querySelector('.doc-card-badges .chip'); return ch ? parseFloat(getComputedStyle(ch).fontSize) : 10; })(),
        meters: document.querySelectorAll('.doc-card-meter').length,
        docOverflow: document.documentElement.scrollWidth,
      };
    })()`);
    assert.equal(info.eye, 0, `desktop ${size}: no floating eye button`);
    assert.equal(info.overlaps, 0, `desktop ${size}: feature chips below preview, never overlaying scan`);
    assert.ok(info.docOverflow <= 1280, `desktop ${size}: no page overflow`);
    if (size === "s") assert.ok(info.meters >= 1, `desktop S: stage meters rendered`);
    else assert.ok(info.chipFont >= 10, `desktop ${size}: legible chip font ${info.chipFont}px`);
    await capture(`documents-thumbnails-${size}-dark`);
  }
  await evaluate("document.documentElement.dataset.theme = 'light'");
  await evaluate("document.querySelector('[aria-label=\"Medium thumbnails\"]').click()");
  await waitFor("document.querySelector('.docs-grid')?.dataset.size === 'm'", "desktop M light thumbnails");
  await delay(120);
  await capture("documents-thumbnails-m-light");
  await evaluate("document.documentElement.dataset.theme = 'dark'");
  // #897 native +N overflow popover in real Chrome (top layer, Escape focus return, light-dismiss).
  await evaluate("document.querySelector('.chip-overflow-btn').focus()");
  await evaluate("document.querySelector('.chip-overflow-btn').click()");
  await waitFor("document.querySelector('.tile-overflow-popover')?.dataset.open === 'true' && document.querySelector('.tile-overflow-popover').matches(':popover-open')", "native overflow popover open");
  const popInfo = await evaluate(`(() => {
    const pop = document.querySelector('.tile-overflow-popover');
    const items = pop.querySelectorAll('.tile-overflow-item').length;
    const r = pop.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(20, r.height / 2));
    return { items, inViewport: r.left >= 0 && r.right <= window.innerWidth && r.top >= 0 && r.bottom <= window.innerHeight, topLayerHit: Boolean(hit && pop.contains(hit)), expanded: pop.getAttribute('aria-label') !== null };
  })()`);
  assert.ok(popInfo.items >= 1 && popInfo.inViewport && popInfo.topLayerHit, `overflow popover visible in top layer ${JSON.stringify(popInfo)}`);
  await capture("documents-thumbnails-overflow-popover");
  await pressKey("Escape", "Escape", 27);
  await waitFor("document.querySelector('.tile-overflow-popover').dataset.open === 'false' && !document.querySelector('.tile-overflow-popover').matches(':popover-open')", "native Escape closes overflow popover");
  assert.equal(await evaluate("document.activeElement?.classList.contains('chip-overflow-btn')"), true, "Escape returns focus to +N trigger");
  await evaluate("document.querySelector('.chip-overflow-btn').click()");
  await waitFor("document.querySelector('.tile-overflow-popover').dataset.open === 'true'", "overflow popover reopened");
  await send("Input.dispatchMouseEvent", { type: "mousePressed", x: 12, y: 12, button: "left", clickCount: 1 });
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: 12, y: 12, button: "left", clickCount: 1 });
  await waitFor("document.querySelector('.tile-overflow-popover').dataset.open === 'false'", "outside click light-dismisses overflow popover");
  // Toggle-close on trigger via real CDP mouse events must close (not reopen after native light-dismiss).
  await pressKey("Escape", "Escape", 27);
  await waitFor("!document.querySelector('.tile-overflow-popover').matches(':popover-open')", "popover closed before trigger toggle test");
  const trigRect = await evaluate(`(() => { const r = document.querySelector('.chip-overflow-btn').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()`);
  for (const phase of ["open", "close"]) {
    await send("Input.dispatchMouseEvent", { type: "mousePressed", x: trigRect.x, y: trigRect.y, button: "left", clickCount: 1 });
    await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: trigRect.x, y: trigRect.y, button: "left", clickCount: 1 });
    await waitFor(`document.querySelector('.tile-overflow-popover').matches(':popover-open') === ${phase === "open"} && document.querySelector('.tile-overflow-popover').dataset.open === '${phase === "open"}'`, `real mouse click ${phase}s overflow popover`);
  }
  e2eChecks.push("native +N popover top-layer, Escape focus return, outside light-dismiss");

  // #898 desktop keyboard-only navigation on Thumbnails grid, radio group, and Fields popover.
  await evaluate("document.querySelector('[aria-label=\"Medium thumbnails\"]').click()");
  await waitFor("document.querySelector('.docs-grid')?.dataset.size === 'm'", "M size for keyboard grid test");
  await delay(100);
  await evaluate("document.querySelector('.docs-grid [role=\"gridcell\"]').focus()");
  assert.equal(await evaluate("document.activeElement.getAttribute('role')"), "gridcell", "gridcell focusable for keyboard navigation");
  assert.equal(await evaluate("document.querySelectorAll('.docs-grid [role=\"gridcell\"][tabindex=\"0\"]').length"), 1, "exactly one roving gridcell in Tab order");
  const ariaRows = await evaluate(`(() => {
    const grid = document.querySelector('.docs-grid');
    const rows = [...grid.querySelectorAll('[role="row"]')].map((r) => {
      const rects = [...r.querySelectorAll('[role="gridcell"]')].map((c) => c.getBoundingClientRect());
      const top0 = rects[0]?.top ?? 0;
      return { count: rects.length, sameLine: rects.every((rc) => Math.abs(rc.top - top0) < 4), distinctCols: new Set(rects.map((rc) => Math.round(rc.left))).size };
    });
    return { colCountAttr: Number(grid.getAttribute('aria-colcount')), rows };
  })()`);
  const firstRowCols = ariaRows.rows[0]?.count ?? 0;
  assert.ok(firstRowCols >= 2, `desktop M has multiple visual columns ${JSON.stringify(ariaRows)}`);
  assert.equal(ariaRows.colCountAttr, firstRowCols, "aria-colcount matches measured visual columns");
  assert.ok(ariaRows.rows.every((r, idx) => r.sameLine && r.count === r.distinctCols && (idx === ariaRows.rows.length - 1 || r.count === firstRowCols)), `each ARIA row matches one visual row ${JSON.stringify(ariaRows)}`);

  await pressKey("ArrowRight", "ArrowRight", 39);
  assert.equal(await evaluate("document.activeElement.getAttribute('role') === 'gridcell' && document.activeElement.tabIndex === 0 && document.activeElement.dataset.cellIndex !== '0'"), true, "ArrowRight moves to adjacent visual card");
  assert.equal(await evaluate("document.querySelectorAll('.docs-grid [role=\"gridcell\"][tabindex=\"0\"]').length"), 1, "single roving tabindex after ArrowRight");
  await pressKey("ArrowDown", "ArrowDown", 40);
  assert.equal(await evaluate("document.activeElement.getAttribute('role') === 'gridcell'"), true, "ArrowDown stays on grid cells");

  await send("Input.dispatchKeyEvent", { type: "keyDown", key: "End", code: "End", windowsVirtualKeyCode: 35, modifiers: 2 });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: "End", code: "End", windowsVirtualKeyCode: 35, modifiers: 2 });
  assert.equal(await evaluate("Number(document.activeElement.dataset.cellIndex)"), await evaluate("document.querySelectorAll('.docs-grid [role=\"gridcell\"]').length - 1"), "Ctrl+End reaches last card");

  await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Home", code: "Home", windowsVirtualKeyCode: 36, modifiers: 2 });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Home", code: "Home", windowsVirtualKeyCode: 36, modifiers: 2 });
  assert.equal(await evaluate("document.activeElement.dataset.cellIndex"), "0", "Ctrl+Home returns to first card");

  await pressKey("Enter", "Enter", 13);
  await waitFor("document.querySelector('section[aria-label=\"Document detail\"]')", "Enter on focused gridcell opens DocumentDetail");
  await clickButton("← Back to documents");
  await waitFor("document.querySelector('.docs-grid')", "back from detail returns to thumbnails");

  assert.equal(await evaluate("document.querySelectorAll('.doc-card-preview:not([tabindex=\"-1\"])').length"), 0, "preview buttons skipped in Tab order (no duplicate open Tab stop)");
  await evaluate("document.querySelector('.docs-grid [role=\"gridcell\"]').focus()");
  await pressKey("Tab", "Tab", 9);
  assert.equal(await evaluate("(() => { const cell = document.querySelector('.docs-grid [role=\"gridcell\"]'); return cell.contains(document.activeElement) && document.activeElement !== cell; })()"), true, "Tab from gridcell enters that card's inner controls without trapping");
  await pressKey("Escape", "Escape", 27);
  assert.equal(await evaluate("document.activeElement.getAttribute('role')"), "gridcell", "Escape from inner control returns focus to gridcell");

  await evaluate("document.querySelector('.thumb-size [role=\"radio\"][aria-checked=\"true\"]').focus()");
  await pressKey("ArrowRight", "ArrowRight", 39);
  await waitFor("document.querySelector('.docs-grid')?.dataset.size === 'l' && document.activeElement.getAttribute('role') === 'radio'", "ArrowRight in size radiogroup selects and focuses Large");
  assert.equal(await evaluate("document.activeElement.getAttribute('aria-checked') === 'true' && document.activeElement.tabIndex === 0"), true, "radio selection and roving tabindex agree");

  await clickButton("Medium thumbnails");
  await waitFor("document.querySelector('.docs-grid')?.dataset.size === 'm'", "restore M size after radio test");
  await evaluate("document.querySelector('.tile-fields-btn').focus()");
  await pressKey("Enter", "Enter", 13);
  await waitFor("document.querySelector('.tile-fields-popover')", "Fields popover opened by keyboard");
  await evaluate("document.querySelector('select[aria-label=\"Sort by\"]').focus()");
  await waitFor("!document.querySelector('.tile-fields-popover')", "Fields popover closes on focus outside");
  assert.equal(await evaluate("document.activeElement === document.querySelector('select[aria-label=\"Sort by\"]')"), true, "Fields focus-out does not steal focus");
  await evaluate("document.querySelector('.tile-fields-btn').focus()");
  await pressKey("Enter", "Enter", 13);
  await waitFor("document.querySelector('.tile-fields-popover')", "Fields popover reopened");
  await pressKey("Escape", "Escape", 27);
  await waitFor("!document.querySelector('.tile-fields-popover')", "Escape from Fields trigger closes popover");
  assert.equal(await evaluate("document.activeElement?.classList.contains('tile-fields-btn')"), true, "Escape returns focus to Fields button");
  e2eChecks.push("Thumbnails keyboard grid arrows/Home/End/Enter, radio arrow keys, Fields focus-out and Escape");

  // #899 lazy thumbnail network loading: below-fold cards deferred, cache reused on refresh and scroll.
  serveRealThumbnails = true;
  const fetchWrapScript = await send("Page.addScriptToEvaluateOnNewDocument", { source: `
    (() => {
      const orig = window.fetch;
      window.fetch = function(input, init) {
        const u = typeof input === 'string' ? input : input && input.url;
        if (u && u.includes('/thumbnail')) {
          (window.__jsThumbFetches = window.__jsThumbFetches || []).push(u);
        }
        return orig.apply(this, arguments);
      };
    })();
  ` });
  const jsThumbFetches = async () => evaluate("window.__jsThumbFetches || []");
  await evaluate(`localStorage.removeItem('documents-table-v2'); location.hash = '#/documents?view=thumbnails&order=newest'`);
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelectorAll('.docs-grid article').length === 50", "50 thumbnail cards mounted after reload");
  await delay(600);
  const initialCalls = await jsThumbFetches();
  const initialUniqueThumbs = new Set(initialCalls).size;
  assert.ok(initialUniqueThumbs < 50, `offscreen thumbnails deferred initially ${initialUniqueThumbs}/50`);

  const callsBeforeRefresh = (await jsThumbFetches()).length;
  await clickButton("Refresh");
  await delay(700);
  const callsAfterRefresh = await jsThumbFetches();
  assert.equal(new Set(callsAfterRefresh).size, initialUniqueThumbs, "refresh/poll did not re-download already requested thumbnails");
  assert.equal(callsAfterRefresh.length, callsBeforeRefresh, "no duplicate JS fetch calls after refresh");

  await evaluate(`(async () => {
    const main = document.querySelector('.app-main');
    for (let step = 1; step <= 14; step++) {
      main.scrollTop = (main.scrollHeight - main.clientHeight) * (step / 14);
      await new Promise((r) => setTimeout(r, 60));
    }
  })()`);
  for (let i = 0; i < 30 && (await jsThumbFetches()).length < 50; i++) await delay(100);
  const allCalls = await jsThumbFetches();
  assert.equal(new Set(allCalls).size, 50, `scrolling loads all 50 distinct thumbnails ${new Set(allCalls).size}`);
  assert.equal(allCalls.length, 50, `application issues exactly one fetch per thumbnail (got ${allCalls.length})`);
  await waitFor("document.querySelectorAll('.docs-grid .doc-card-thumb[src^=\"blob:\"]').length === 50", "all 50 thumbnails rendered from blob cache");

  await evaluate("document.querySelector('.app-main').scrollTop = 0");
  await delay(250);
  await capture("documents-thumbnails-lazy-loaded");
  assert.equal((await jsThumbFetches()).length, 50, "scrolling back up reused cached blob URLs without new fetches");
  serveRealThumbnails = false;
  await send("Page.removeScriptToEvaluateOnNewDocument", { identifier: fetchWrapScript.identifier });
  e2eChecks.push("lazy thumbnails defer offscreen fetches, cache across refresh and scroll");

  // #905 failed documents show size and failure reason in List and Thumbnails without overflow
  for (const doc of documents) {
    if (doc.status === "failed") doc.metadata = { ...(doc.metadata || {}), size_bytes: 2048, error_code: "source_missing", error_message: "staged source file is gone", page_count: 3 };
  }
  await evaluate(`location.hash = '#/documents?view=list&status=failed&order=newest'`);
  await waitFor("document.querySelector('.failed-doc-info')", "failed row info block visible in List");
  const failedTexts = await evaluate("[...document.querySelectorAll('.failed-doc-info')].map((el) => el.textContent)");
  assert.ok(failedTexts.some((t) => t.includes('2 KB') && t.includes('Source file missing')), `List failed row shows size and failure label: ${JSON.stringify(failedTexts)}`);
  assert.equal(await evaluate("document.documentElement.scrollWidth <= window.innerWidth"), true, "failed row block causes no page overflow");
  await capture("documents-failed-list-info");

  await evaluate(`location.hash = '#/documents?view=thumbnails&status=failed&order=newest'`);
  await waitFor("document.querySelector('.failed-card-block')", "failed card block visible in Thumbnails");
  const failedThumbOk = await evaluate(`[...document.querySelectorAll('.failed-card-block')].some((el) => {
    const card = el.closest('article');
    const thumb = card.querySelector('.doc-card-thumb-wrap').getBoundingClientRect();
    return el.textContent.includes('2 KB') && el.textContent.includes('Source file missing') && el.getBoundingClientRect().top >= thumb.bottom - 1;
  })`);
  assert.equal(failedThumbOk, true, "Thumbnail failed card shows size and reason below preview");
  await capture("documents-failed-thumb-info");

  await evaluate(`location.hash = '#/documents?view=thumbnails&order=newest'`);
  await waitFor("document.querySelectorAll('.docs-grid article').length > 3", "restored unfiltered thumbnails after failed checks");
  await clickButton("Simple");
  await waitFor("document.querySelector('.panel[data-mode=\"simple\"] .docs-grid')", "desktop Simple Thumbnails");
  assert.equal(await evaluate("document.querySelector('.tile-fields-control') !== null || document.querySelector('.docs-grid .feature-chips') !== null || document.querySelector('.doc-card-check') !== null"), false, "Simple thumbnails hide Advanced operations");
  await clickButton("List");
  await waitFor("document.querySelector('.panel[data-mode=\"simple\"] .datatable')", "desktop Simple List");
  assert.equal(await evaluate("document.querySelector('[aria-label=\"Actions for selected documents\"]') !== null || document.querySelector('[aria-label=\"Reprocess all documents\"]') !== null || document.querySelector('.datatable input[aria-label^=\"Select\"]') !== null"), false, "Simple List hides selection and bulk operations");
  assert.equal(bulkTagCalls.length, 1, "Simple executes no additional bulk operation");
  e2eChecks.push("Simple and Advanced in both desktop layouts without hidden Simple operations");

  await send("Emulation.setDeviceMetricsOverride", {
    width: 390,
    height: 844,
    deviceScaleFactor: 1,
    mobile: true,
  });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await waitFor("!document.querySelector('.docs-filter-controls > .docs-query-combobox')", "mobile filter controls after resize");
  await clickButton("Filters");
  await waitFor("document.querySelector('.docs-filter-dialog[open]')", "mobile draft Filters");
  await setControlValue('.docs-filter-dialog input[aria-label="Search documents"]', "report");
  await waitFor("[...document.querySelectorAll('.docs-filter-dialog-actions button')].some((item) => item.textContent === 'Show 60 documents')", "mobile debounced draft count");
  assert.equal(await evaluate("location.hash.includes('q=report')"), false, "mobile draft does not commit before Apply");
  await clickButton("Show 60 documents");
  await waitFor("location.hash.includes('q=report') && !document.querySelector('.docs-filter-dialog[open]')", "mobile Apply commits once");
  await waitFor("document.querySelector('[role=\"log\"][aria-live=\"polite\"]')?.textContent.includes('Showing 50 of 60 documents (search)')", "polite result announcement");
  assert.ok(await evaluate("document.documentElement.scrollWidth <= 390"), "390px mobile Apply has no document overflow");
  e2eChecks.push("mobile draft/Apply, polite results, and 390px overflow check");

  await send("Emulation.setDeviceMetricsOverride", {
    width: 1280,
    height: 900,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await waitFor("document.querySelector('.docs-filter-controls > .docs-query-combobox')", "desktop filters after resize");
  await evaluate("document.querySelector('.docs-filter-controls .docs-query-control input').focus()");
  await pressKey("Tab", "Tab", 9);
  assert.equal(await evaluate("document.activeElement === document.querySelector('.docs-filter-disclosure > button')"), true, "Tab reaches Filters");
  await pressKey("Enter", "Enter", 13);
  await waitFor("document.querySelector('.docs-filter-popover[data-open=\"true\"]')", "keyboard Enter opens Filters");
  await pressKey("Escape", "Escape", 27);
  await waitFor("document.querySelector('.docs-filter-popover').dataset.open === 'false'", "Escape synchronizes desktop state");
  assert.equal(await evaluate("document.querySelector('.docs-filter-popover').matches(':popover-open')"), false, "keyboard Escape closes Filters");
  assert.equal(await evaluate("document.activeElement === document.querySelector('.docs-filter-disclosure > button')"), true, "native popover returns keyboard focus");
  assert.equal(await evaluate("document.querySelector('.docs-filter-popover').dataset.open"), "false", "Escape closes desktop state");
  assert.equal(await evaluate("document.querySelector('.docs-filter-disclosure > button').getAttribute('aria-expanded')"), "false", "Escape updates aria-expanded");
  assert.equal(await evaluate("document.querySelector('.docs-filter-panel-header') === null"), true, "Escape unmounts panel content");
  await evaluate("document.querySelector('.docs-filter-disclosure > button').click()");
  await waitFor("document.querySelector('.docs-filter-popover').dataset.open === 'true'", "one click reopens after Escape");
  await send("Input.dispatchMouseEvent", { type: "mousePressed", x: 20, y: 20, button: "left", clickCount: 1 });
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: 20, y: 20, button: "left", clickCount: 1 });
  await waitFor("document.querySelector('.docs-filter-popover').dataset.open === 'false'", "outside click closes desktop state");
  assert.equal(await evaluate("document.querySelector('.docs-filter-disclosure > button').getAttribute('aria-expanded')"), "false", "outside click updates aria-expanded");
  await evaluate("document.querySelector('.docs-filter-disclosure > button').click()");
  await waitFor("document.querySelector('.docs-filter-popover').dataset.open === 'true'", "one click reopens after outside dismissal");
  await clickButton("Done");
  e2eChecks.push("native dismissal state and one-click reopen");

  await evaluate(`localStorage.removeItem('documents-table-v2'); location.hash = '#/documents?view=list&order=newest&token=Acme&token=Very%20long%20entity%20value'`);
  await send("Page.reload", { ignoreCache: true });
  await waitFor("[...document.querySelectorAll('button')].some((item) => item.textContent === 'Advanced')", "loaded mode switch");
  await clickButton("Advanced");
  await waitFor("document.querySelector('.panel[data-mode=\"advanced\"]')", "Advanced selected-design panel");
  await waitFor("document.querySelectorAll('.docs-query-control .docs-applied-chip').length === 2", "inline selected value chips");
  const selectedDesign = await evaluate(`(() => {
    const query = document.querySelector('.docs-query-control').getBoundingClientRect();
    const filters = document.querySelector('.docs-filter-disclosure > button').getBoundingClientRect();
    const sort = document.querySelector('select[aria-label="Sort by"]').getBoundingClientRect();
    const reprocess = document.querySelector('.docs-reprocess-control').getBoundingClientRect();
    const rowElement = document.querySelector('.datatable tbody tr');
    const row = rowElement.getBoundingClientRect();
    const tableWidth = document.querySelector('.datatable-table').getBoundingClientRect().width;
    const scrollerWidth = document.querySelector('.datatable-scroll').clientWidth;
    const cell = rowElement.querySelector('td');
    const cellStyle = getComputedStyle(cell);
    return {
      density: document.querySelector('.datatable').dataset.density,
      tableWidth,
      scrollerWidth,
      hintWidth: document.querySelector('.docs-query-hint').getBoundingClientRect().width,
      hintHeight: document.querySelector('.docs-query-hint').getBoundingClientRect().height,
      cellHeight: cellStyle.height,
      cellPaddingTop: cellStyle.paddingTop,
      cellPaddingBottom: cellStyle.paddingBottom,
      cellLineHeight: cellStyle.lineHeight,
      cellBounds: [...rowElement.cells].map((item) => ({ height: item.getBoundingClientRect().height, text: item.textContent.slice(0, 40) })),
      rowTag: rowElement.outerHTML.slice(0, 300),
      tallContent: [...rowElement.querySelectorAll('*')].map((item) => ({ tag: item.tagName, className: item.className, height: item.getBoundingClientRect().height })).filter((item) => item.height > 38),
      rowDisplay: getComputedStyle(rowElement).display,
      rowComputedHeight: getComputedStyle(rowElement).height,
      expanderHeight: getComputedStyle(rowElement.querySelector('.datatable-expander')).height,
      queryBottom: query.bottom,
      queryHeight: query.height,
      filtersBottom: filters.bottom,
      filtersHeight: filters.height,
      sortBottom: sort.bottom,
      sortHeight: sort.height,
      reprocessBottom: reprocess.bottom,
      reprocessHeight: reprocess.height,
      rowHeight: row.height,
      headers: [...document.querySelectorAll('.datatable thead th')].map((item) => item.textContent.trim()),
      documentWidth: document.documentElement.scrollWidth,
      reprocessStrip: Boolean(document.querySelector('.bulk-bar[aria-label="Reprocess all documents"]')),
    };
  })()`);
  assert.ok(selectedDesign.hintWidth <= 1 && selectedDesign.hintHeight <= 1, "Compact utility helper is visually hidden");
  assert.ok(Math.abs(selectedDesign.queryBottom - selectedDesign.filtersBottom) <= 1, `search/Filters bottom alignment ${JSON.stringify(selectedDesign)}`);
  assert.ok(Math.abs(selectedDesign.filtersBottom - selectedDesign.sortBottom) <= 1, `Filters/Sort bottom alignment ${JSON.stringify(selectedDesign)}`);
  assert.ok(Math.abs(selectedDesign.sortBottom - selectedDesign.reprocessBottom) <= 1, `Sort/Reprocess bottom alignment ${JSON.stringify(selectedDesign)}`);
  for (const key of ["queryHeight", "filtersHeight", "sortHeight", "reprocessHeight"]) {
    assert.ok(Math.abs(selectedDesign[key] - 36) <= 1, `36px shared control height: ${key}`);
  }
  assert.ok(Math.abs(selectedDesign.tableWidth - selectedDesign.scrollerWidth) <= 1, `desktop table fills available width ${JSON.stringify(selectedDesign)}`);
  assert.ok(Math.abs(selectedDesign.rowHeight - 38) <= 1, `compact row height ${JSON.stringify(selectedDesign)}`);
  assert.deepEqual(selectedDesign.headers, ["", "", "Document", "Category", "Entities", "Imported ↓", "Status"], "Everyday compact columns with Selection");
  const desktopSelection = await evaluate(`(() => {
    const headerLabel = document.querySelector('thead .datatable-select-label').getBoundingClientRect();
    const headerBox = document.querySelector('thead .datatable-select-col').getBoundingClientRect();
    const rowLabel = document.querySelector('tbody .datatable-select-label').getBoundingClientRect();
    const rowBox = document.querySelector('tbody .datatable-select-col').getBoundingClientRect();
    return { headerLabelHeight: headerLabel.height, rowLabelHeight: rowLabel.height, headerContained: headerLabel.left >= headerBox.left && headerLabel.right <= headerBox.right && headerLabel.top >= headerBox.top && headerLabel.bottom <= headerBox.bottom, rowContained: rowLabel.left >= rowBox.left && rowLabel.right <= rowBox.right };
  })()`);
  assert.ok(desktopSelection.headerContained && desktopSelection.rowContained, "Selection targets contained in cells");
  assert.ok(desktopSelection.headerLabelHeight >= 24 && desktopSelection.rowLabelHeight >= 24, "24px desktop Selection targets");
  assert.ok(selectedDesign.documentWidth <= 1280, "desktop has no page overflow");
  assert.equal(selectedDesign.reprocessStrip, false, "empty Reprocess strip removed");
  e2eChecks.push("compact toolbar, inline chips, 38px rows, and Everyday columns");

  const veryLongToken = "X".repeat(145);
  await evaluate(`location.hash = '#/documents?view=list&order=newest&token=${veryLongToken}'`);
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelectorAll('.docs-query-control .docs-applied-chip').length === 1", "very long desktop token");
  const longChipMetrics = await evaluate(`(() => {
    const control = document.querySelector('.docs-query-control');
    const chip = control.querySelector('.docs-applied-chip').getBoundingClientRect();
    return { controlHeight: control.getBoundingClientRect().height, innerHeight: control.clientHeight, controlWidth: control.clientWidth, scrollHeight: control.scrollHeight, scrollWidth: control.scrollWidth, chipHeight: chip.height };
  })()`);
  assert.equal(longChipMetrics.controlHeight, 36, "36px control with very long token");
  assert.ok(longChipMetrics.scrollHeight <= longChipMetrics.innerHeight + 1, `no vertical chip overflow ${JSON.stringify(longChipMetrics)}`);
  assert.ok(longChipMetrics.scrollWidth > longChipMetrics.controlWidth, "long token scrolls horizontally");
  assert.ok(longChipMetrics.chipHeight < 32, `chip stays on one line ${JSON.stringify(longChipMetrics)}`);
  e2eChecks.push("very long token uses horizontal-only desktop overflow");

  await evaluate(`location.hash = '#/documents?view=list&order=newest&token=Acme&token=Very%20long%20entity%20value'`);
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelector('.panel[data-mode=\"advanced\"]') && document.querySelectorAll('.docs-query-control .docs-applied-chip').length === 2", "selected tokens restored");

  await clickButton("Filters (2)");
  await waitFor("document.querySelector('.docs-filter-panel-header')", "grouped Filters panel");
  const panelStructure = await evaluate(`(() => {
    const panel = document.querySelector('.docs-filter-popover');
    const panelRect = panel.getBoundingClientRect();
    const triggerRect = document.querySelector('.docs-filter-disclosure > button').getBoundingClientRect();
    const bodyRect = panel.querySelector('.docs-filter-panel-body').getBoundingClientRect();
    return {
      panelTop: panelRect.top,
      panelLeft: panelRect.left,
      panelRight: panelRect.right,
      triggerBottom: triggerRect.bottom,
      healthBottom: [...panel.querySelectorAll('.docs-filter-group')].at(-1).getBoundingClientRect().bottom,
      bodyBottom: bodyRect.bottom,
      title: panel.querySelector('.docs-filter-panel-header h2')?.textContent,
      subtitle: panel.querySelector('.docs-filter-panel-header p')?.textContent,
      close: panel.querySelector('[aria-label="Close filters"]') !== null,
      groups: [...panel.querySelectorAll('.docs-filter-group legend')].map((item) => item.textContent),
      footer: panel.querySelector('.docs-filter-panel-footer')?.textContent,
      display: getComputedStyle(panel).display,
      legendFontSize: getComputedStyle(panel.querySelector('.docs-filter-group legend')).fontSize,
      clearAll: (() => {
        const button = panel.querySelector('.docs-filter-panel-footer .link-button');
        const probe = document.createElement('span');
        probe.style.color = 'var(--accent)';
        panel.appendChild(probe);
        const accentColor = getComputedStyle(probe).color;
        probe.remove();
        return { height: button.getBoundingClientRect().height, color: getComputedStyle(button).color, accentColor };
      })(),
      counts: [...panel.querySelectorAll('.docs-filter-count')].map((count) => {
        const label = count.closest('label');
        const labelRect = label.getBoundingClientRect();
        const countRect = count.getBoundingClientRect();
        return { inset: labelRect.right - countRect.right, color: getComputedStyle(count).color, labelColor: getComputedStyle(label).color };
      }),
    };
  })()`);
  assert.equal(panelStructure.display, "flex", "open native popover keeps flex column layout");
  assert.equal(panelStructure.legendFontSize, "12px", "group legends use mockup 12px size");
  assert.equal(panelStructure.clearAll.color, panelStructure.clearAll.accentColor, "Clear all uses accent color");
  assert.ok(panelStructure.clearAll.height >= 24, "Clear all target is at least 24px tall");
  assert.ok(panelStructure.counts.length > 0, "category count badges exist");
  for (const count of panelStructure.counts) {
    assert.ok(count.inset >= 3 && count.inset <= 12, `count right-aligned inside label ${JSON.stringify(count)}`);
    assert.notEqual(count.color, count.labelColor, "count uses muted color distinct from label text");
  }
  assert.equal(panelStructure.title, "Filters");
  assert.equal(panelStructure.subtitle, "Refine the current document set");
  assert.equal(panelStructure.close, true);
  assert.deepEqual(panelStructure.groups, ["Status", "Category", "Tags", "Document health"]);
  assert.ok(panelStructure.footer.includes("Clear all") && panelStructure.footer.includes("Done"), "grouped panel footer actions");
  assert.ok(panelStructure.panelTop >= panelStructure.triggerBottom - 2 && panelStructure.panelLeft >= 0 && panelStructure.panelRight <= 1280, `popover stays anchored to Filters ${JSON.stringify(panelStructure)}`);
  assert.ok(panelStructure.healthBottom <= panelStructure.bodyBottom + 1, `Document health is not obscured by footer ${JSON.stringify(panelStructure)}`);
  await capture("documents-filters-desktop");
  await clickButton("Done");
  assert.equal(await evaluate("document.activeElement === document.querySelector('.docs-filter-disclosure > button')"), true, "Done restores Filters focus");
  assert.equal(await evaluate("document.querySelector('.docs-filter-popover').dataset.open"), "false", "Done closes grouped panel");
  e2eChecks.push("grouped Filters panel and focus restoration");

  await evaluate(`(() => {
    localStorage.setItem('documents-table-v2', JSON.stringify({
      columnVisibility: { select: false, file: false, type: false, authored: false, tags: false, processing: false },
      columnSizing: { select: 40 },
      columnOrder: ['name', 'category', 'entities', 'ingested', 'status', 'select', 'file', 'type', 'authored', 'tags', 'processing'],
    }));
    location.hash = '#/documents?view=list&order=newest&token=Acme&token=Very%20long%20entity%20value';
  })()`);
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelector('input[aria-label=\"Select all\"]') && document.querySelectorAll('tbody tr').length > 1", "Selection visible after pre-#889 persisted layout");
  const migratedSelect = await evaluate(`(() => {
    const selectHeader = document.querySelector('input[aria-label="Select all"]').closest('th').getBoundingClientRect();
    const nameHeader = [...document.querySelectorAll('.datatable thead th')].find((th) => th.textContent.includes('Document')).getBoundingClientRect();
    const scroller = document.querySelector('.datatable-scroll').getBoundingClientRect();
    const saved = JSON.parse(localStorage.getItem('documents-table-v2') || '{}');
    return { selectLeft: selectHeader.left, selectRight: selectHeader.right, nameLeft: nameHeader.left, scrollerLeft: scroller.left, layoutVersion: saved.layoutVersion, selectVisible: saved.columnVisibility?.select, firstInOrder: saved.columnOrder?.[0] };
  })()`);
  assert.ok(migratedSelect.selectLeft >= migratedSelect.scrollerLeft - 1 && migratedSelect.selectRight <= migratedSelect.nameLeft + 1, `Selection column restored on the left without scrolling ${JSON.stringify(migratedSelect)}`);
  assert.equal(migratedSelect.layoutVersion, 2, "persisted layout version upgraded to 2");
  assert.equal(migratedSelect.selectVisible, true, "persisted select visibility migrated to true");
  assert.equal(migratedSelect.firstInOrder, "select", "persisted order migrated with select first");
  e2eChecks.push("pre-#889 persisted table layout upgrades to visible leading Selection");

  await evaluate(`localStorage.removeItem('documents-table-v2'); location.hash = '#/documents?view=list&order=newest&token=Acme&token=Very%20long%20entity%20value'`);
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelectorAll('.docs-query-control .docs-applied-chip').length === 2 && document.querySelector('input[aria-label=\"Select all\"]')", "fresh layout restored after migration check");

  await evaluate("document.querySelector('.datatable tbody input[aria-label^=\"Select \"]').click()");
  await waitFor("document.querySelector('[role=\"toolbar\"][aria-label=\"Actions for selected documents\"]')", "inline selected-actions toolbar");
  const bulkStructure = await evaluate(`(() => {
    const toolbar = document.querySelector('[role="toolbar"][aria-label="Actions for selected documents"]');
    return {
      count: toolbar.querySelector('span')?.textContent,
      buttons: [...toolbar.querySelectorAll('button')].map((item) => item.textContent),
      selectPresent: toolbar.querySelector('select[aria-label="Group or feature to reprocess"]') !== null,
    };
  })()`);
  assert.equal(bulkStructure.count, "1 selected");
  assert.deepEqual(bulkStructure.buttons, ["Tags…", "Reingest selected", "Reprocess", "Delete selected", "Clear"], "inline bulk action order");
  assert.equal(bulkStructure.selectPresent, true, "stage-specific reprocess is available");
  await setControlValue('select[aria-label="Group or feature to reprocess"]', "entities", "change");
  assert.equal(await evaluate("document.querySelector('[role=\"toolbar\"] button:not(:disabled)') !== null"), true, "bulk action controls remain usable");
  await capture("documents-bulk-actions");
  await evaluate("window.confirm = () => false");
  await clickButton("Delete selected");
  assert.equal(await evaluate("document.querySelector('[role=\"toolbar\"][aria-label=\"Actions for selected documents\"]') !== null"), true, "cancelled delete preserves selection");
  await evaluate("window.confirm = () => true");
  await clickButton("Delete selected");
  await waitFor("document.querySelector('[role=\"toolbar\"][aria-label=\"Actions for selected documents\"]') === null", "completed delete clears selection");
  e2eChecks.push("inline bulk actions, delete confirmation, and after-action clearing");

  await clickButton("Columns");
  await clickButton("Move Category right");
  assert.equal(await evaluate("document.querySelector('.datatable [role=\"status\"]').textContent"), "Category moved to position 4 of 6");
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.datatable thead th')].map((item) => item.textContent.trim())`), ["", "", "Document", "Entities", "Category", "Imported ↓", "Status"], "keyboard column reorder");
   await waitFor("JSON.parse(localStorage.getItem('documents-table-v2') ?? '{}').columnOrder?.join(',') === 'select,name,entities,category,ingested,status,file,type,authored,tags,processing'", "reordered columns persisted");
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelector('.panel[data-mode=\"advanced\"]')", "reordered columns after reload");
  assert.deepEqual(await evaluate(`[...document.querySelectorAll('.datatable thead th')].map((item) => item.textContent.trim())`), ["", "", "Document", "Entities", "Category", "Imported ↓", "Status"], "column order survives reload");
  await clickButton("Columns");
  await clickButton("Move Category left");
  await clickButton("Columns");
  e2eChecks.push("keyboard column reorder with live announcement");

  const expansionId = await evaluate("document.querySelector('.datatable tbody .link-button').getAttribute('aria-controls')");
  await evaluate("document.querySelector('.datatable tbody .link-button').click()");
  await waitFor(`document.getElementById(${JSON.stringify(expansionId)})`, "Rich inspection title expansion");
  const richInspection = await evaluate(`(() => {
    const detail = document.getElementById(${JSON.stringify(expansionId)});
    return {
      summary: detail.querySelector('.doc-inline-summary')?.textContent,
      filename: detail.querySelector('.doc-inline-metadata')?.textContent,
      processing: detail.querySelector('.doc-inline-processing')?.textContent,
      expanded: document.querySelector('.datatable tbody .link-button').getAttribute('aria-expanded'),
      detailId: detail.id,
    };
  })()`);
  assert.ok(richInspection.summary.includes("Brief summary"), "Rich inspection summary");
  assert.ok(richInspection.filename.includes("Filename") && richInspection.filename.includes("Document date"), "Rich inspection metadata");
  assert.ok(richInspection.processing.includes("Processing") && richInspection.processing.includes("Open details"), "Rich inspection processing and action");
  assert.equal(richInspection.expanded, "true", "title aria-expanded");
  await evaluate("document.querySelector('.datatable-expander').click()");
  await waitFor(`!document.getElementById(${JSON.stringify(expansionId)})`, "chevron collapses Rich inspection");
  await evaluate("document.querySelector('.datatable tbody .link-button').click()");
  await waitFor(`document.getElementById(${JSON.stringify(expansionId)})`, "title reopens Rich inspection");
  assert.equal(await evaluate("document.querySelectorAll('.datatable-detail-row').length"), 1, "one Rich inspection row open");
  await evaluate("document.querySelector('th[data-column=\"category\"] .datatable-sort-button').focus()");
  await evaluate("document.querySelector('th[data-column=\"category\"] .datatable-sort-button').click()");
  await waitFor("location.hash.includes('order=category-asc')", "sort while Rich inspection is open");
  assert.equal(await evaluate("document.activeElement === document.querySelector('th[data-column=\"category\"] .datatable-sort-button')"), true, "sort control retains focus");
  assert.equal(await evaluate(`document.getElementById(${JSON.stringify(expansionId)}) !== null`), true, "expansion survives sorting");
  assert.equal(await evaluate("document.querySelector('section[aria-label=\"Document detail\"]') === null"), true, "sort does not open full detail");
  await evaluate("[...document.querySelectorAll('.result-head button')].find((item) => item.textContent === 'Refresh').focus()");
  await clickButton("Refresh");
  await waitFor("document.querySelector('.docs-filter-controls').getAttribute('aria-busy') === 'false'", "refresh while Rich inspection is open");
  assert.equal(await evaluate(`document.getElementById(${JSON.stringify(expansionId)}) !== null`), true, "expansion survives refresh");
  assert.equal(await evaluate("document.activeElement.textContent === 'Refresh'"), true, "Refresh retains invoked focus");
  await setControlValue('select[aria-label="Sort by"]', "newest", "change");
  await waitFor("location.hash.includes('order=newest')", "restore newest order for selected-design captures");
  await waitFor(`document.getElementById(${JSON.stringify(expansionId)})?.getBoundingClientRect().top < 700`, "Rich inspection visible in capture");
  e2eChecks.push("expansion and focus survive sorting and refresh");

  await capture("documents-desktop-dark");
  await evaluate("document.documentElement.dataset.theme = 'light'");
  await capture("documents-desktop-light");
  assert.equal(await evaluate("getComputedStyle(document.querySelector('.doc-inline-details .tag-chip')).color"), "rgb(43, 47, 54)", "light-theme tag text uses the readable theme foreground");
  await clickButton("Filters (2)");
  await waitFor("document.querySelector('.docs-filter-popover').dataset.open === 'true'", "light theme Filters open");
  await capture("documents-filters-light");
  await clickButton("Done");
  await evaluate("document.documentElement.dataset.theme = 'dark'");

  tagCatalog.push({ id: "long-tag", tenant_id: "tenant-1", name: "T".repeat(60), normalized: "long-tag", description: "", color: "teal", status: "active", merged_into: null, scope: "tenant", owner_user_id: null, created_at: "2026-01-01T00:00:00Z", updated_at: null, document_count: 1 });
  await send("Emulation.setDeviceMetricsOverride", { width: 320, height: 1100, deviceScaleFactor: 1, mobile: true });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await evaluate(`location.hash = '#/documents?view=list&order=newest'`);
  await send("Page.reload", { ignoreCache: true });
  await waitFor("document.querySelector('.panel[data-mode=\"advanced\"]')", "long mobile category fixture");
  await delay(250);
  const narrowMetrics = await evaluate(`(() => {
    const main = document.querySelector('.app-main');
    return {
      documentWidth: document.documentElement.scrollWidth,
      mainClientWidth: main.clientWidth,
      mainScrollWidth: main.scrollWidth,
      offenders: [...document.querySelectorAll('body *')].map((item) => ({ tag: item.tagName, className: item.className, text: item.textContent.trim().slice(0, 40), parent: item.parentElement?.className, left: item.getBoundingClientRect().left, right: item.getBoundingClientRect().right, width: item.getBoundingClientRect().width })).filter((item) => item.right > 321 || item.left < -1).slice(0, 12),
    };
  })()`);
  assert.ok(narrowMetrics.documentWidth <= 320, `320px document overflow ${JSON.stringify(narrowMetrics)}`);
  assert.ok(narrowMetrics.mainScrollWidth <= narrowMetrics.mainClientWidth, `320px app-main overflow ${JSON.stringify(narrowMetrics)}`);
  await evaluate("document.querySelector('.datatable-expander').click()");
  await waitFor("document.querySelector('.doc-inline-details') && document.querySelector('.doc-inline-processing > button')", "mobile expanded row details");
  await evaluate("document.querySelector('.datatable tbody input[aria-label^=\"Select \"]').click()");
  await waitFor("document.querySelector('[role=\"toolbar\"][aria-label=\"Actions for selected documents\"]')", "mobile inline bulk toolbar");
  const mobileUsability = await evaluate(`(() => {
    const detail = document.querySelector('.doc-inline-details').getBoundingClientRect();
    const scroller = document.querySelector('.datatable-scroll').getBoundingClientRect();
    const selectors = ['.datatable-expander', '.datatable-sort-button', '.datatable-drag-handle', '.doc-inline-processing > button', '.datatable-cols-toggle', '.bulk-bar[role="toolbar"] button'];
    return {
      detailLeft: detail.left,
      detailRight: detail.right,
      scrollerLeft: scroller.left,
      scrollerRight: scroller.right,
      controls: selectors.map((selector) => {
        const rect = document.querySelector(selector).getBoundingClientRect();
        return { selector, width: rect.width, height: rect.height };
      }),
    };
  })()`);
  assert.ok(mobileUsability.detailLeft >= mobileUsability.scrollerLeft && mobileUsability.detailRight <= mobileUsability.scrollerRight + 1, `mobile Rich inspection stays in the scrollport ${JSON.stringify(mobileUsability)}`);
  for (const control of mobileUsability.controls) {
    assert.ok(control.width >= 44 && control.height >= 44, `44px touch target ${JSON.stringify(control)}`);
  }
  const mobileSelection = await evaluate(`(() => {
    return [...document.querySelectorAll('.datatable-select-label')].slice(0, 2).map((label) => {
      const rect = label.getBoundingClientRect();
      const box = label.closest('th,td').getBoundingClientRect();
      const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      return { contained: rect.left >= box.left && rect.right <= box.right && rect.top >= box.top && rect.bottom <= box.bottom, hitTag: hit?.tagName, width: rect.width, height: rect.height };
    });
  })()`);
  for (const target of mobileSelection) {
    assert.ok(target.contained && (target.hitTag === "INPUT" || target.hitTag === "LABEL") && target.width >= 44 && target.height >= 44, `mobile Selection hit target ${JSON.stringify(target)}`);
  }
  await capture("documents-mobile-320");
  await evaluate("document.querySelector('.docs-filter-disclosure > button').click()");
  await waitFor("document.querySelector('.docs-filter-dialog[open]')", "320px filter dialog with long chips");
  await waitFor("[...document.querySelectorAll('.docs-filter-dialog-actions button')].some((item) => /^Show \\d+ documents$/.test(item.textContent.trim()))", "resolved mobile draft count");
  const chipBounds = await evaluate(`(() => {
    const control = document.querySelector('.docs-filter-dialog .docs-query-control').getBoundingClientRect();
    return {
      controlLeft: control.left,
      controlRight: control.right,
      bodyClientWidth: document.querySelector('.docs-filter-dialog-body').clientWidth,
      bodyScrollWidth: document.querySelector('.docs-filter-dialog-body').scrollWidth,
      labelOverflows: [...document.querySelectorAll('.docs-filter-fields label')].filter((label) => label.scrollWidth > label.clientWidth + 1).map((label) => ({ text: label.textContent, scrollWidth: label.scrollWidth, clientWidth: label.clientWidth })),
      matchHeights: [...document.querySelectorAll('.docs-tag-match label')].map((label) => label.getBoundingClientRect().height),
      closeWidth: document.querySelector('.docs-filter-dialog-head > button').getBoundingClientRect().width,
      closeHeight: document.querySelector('.docs-filter-dialog-head > button').getBoundingClientRect().height,
      chips: [...document.querySelectorAll('.docs-filter-dialog .docs-applied-chip')].map((chip) => {
        const rect = chip.getBoundingClientRect();
        return { text: chip.textContent, left: rect.left, right: rect.right, width: rect.width, height: rect.height };
      }),
    };
  })()`);
  assert.ok(chipBounds.bodyScrollWidth <= chipBounds.bodyClientWidth + 1, `mobile dialog has no horizontal overflow ${JSON.stringify(chipBounds)}`);
  assert.deepEqual(chipBounds.labelOverflows, [], "mobile labels fit inside fieldsets");
  for (const height of chipBounds.matchHeights) assert.ok(height >= 44, "44px tag match target");
  assert.ok(chipBounds.closeWidth >= 44 && chipBounds.closeHeight >= 44, "44px mobile close target");
  for (const chip of chipBounds.chips) {
    assert.ok(chip.left >= chipBounds.controlLeft && chip.right <= chipBounds.controlRight + 1, `long chip stays inside mobile search ${JSON.stringify(chipBounds)}`);
    assert.ok(chip.height >= 44, `mobile chip removal target ${JSON.stringify(chip)}`);
  }
  await capture("documents-mobile-filters-320");
  await clickButton("Cancel");
  e2eChecks.push("320px Rich inspection, touch targets, and long-chip dialog");

  for (const [width, height] of [[320, 800], [360, 800], [834, 1112]]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: true });
    await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
    await waitFor("document.querySelector('[role=\"toolbar\"][aria-label=\"Actions for selected documents\"]')", `${width}px bulk toolbar still rendered`);
    await delay(150);
    const fit = await evaluate(`(() => {
      const bar = document.querySelector('.bulk-bar[role="toolbar"]').getBoundingClientRect();
      const main = document.querySelector('.app-main');
      return {
        barLeft: bar.left, barRight: bar.right,
        items: [...document.querySelectorAll('.bulk-bar[role="toolbar"] button, .bulk-bar[role="toolbar"] select')].map((item) => {
          const r = item.getBoundingClientRect();
          return { text: item.textContent || item.getAttribute('aria-label'), left: r.left, right: r.right };
        }),
        chipHeights: [...document.querySelectorAll('.feature-chips .chip-button')].map((el) => el.getBoundingClientRect().height),
        documentWidth: document.documentElement.scrollWidth,
        mainClientWidth: main.clientWidth,
        mainScrollWidth: main.scrollWidth,
      };
    })()`);
    assert.ok(fit.documentWidth <= width && fit.mainScrollWidth <= fit.mainClientWidth + 1, `${width}px no horizontal overflow ${JSON.stringify(fit)}`);
    for (const item of fit.items) {
      assert.ok(item.left >= fit.barLeft - 1 && item.right <= fit.barRight + 1, `${width}px bulk control inside card: ${JSON.stringify({ item, barLeft: fit.barLeft, barRight: fit.barRight })}`);
    }
    for (const chipHeight of fit.chipHeights) assert.ok(chipHeight >= 44, `${width}px feature chip touch target ${chipHeight}`);
  }
  await evaluate("document.querySelector('.docs-filter-disclosure > button').click()");
  await waitFor("document.querySelector('.docs-filter-dialog[open]')", "834px coarse filter dialog open");
  await waitFor("[...document.querySelectorAll('.docs-filter-dialog-actions button')].some((item) => /^Show \\d+ documents$/.test(item.textContent.trim()))", "834px resolved draft count");
  const coarseDialog = await evaluate(`(() => {
    const dialog = document.querySelector('.docs-filter-dialog');
    const rect = dialog.getBoundingClientRect();
    const actions = [...dialog.querySelectorAll('.docs-filter-dialog-actions button')].map((b) => b.getBoundingClientRect().height);
    const close = dialog.querySelector('.docs-filter-dialog-head > button').getBoundingClientRect();
    return { left: rect.left, right: rect.right, actions, closeWidth: close.width, closeHeight: close.height };
  })()`);
  assert.ok(coarseDialog.left >= 0 && coarseDialog.right <= 834, "834px filter dialog fits viewport");
  assert.ok(coarseDialog.actions.every((h) => h >= 44), `coarse dialog action targets >=44px ${JSON.stringify(coarseDialog)}`);
  assert.ok(coarseDialog.closeWidth >= 44 && coarseDialog.closeHeight >= 44, "coarse dialog close target >=44px");
  await clickButton("Cancel");
  await waitFor("!document.querySelector('.docs-filter-dialog[open]')", "Cancel closes coarse filter dialog");
  assert.equal(await evaluate("document.activeElement === document.querySelector('.docs-filter-disclosure > button')"), true, "Cancel restores focus to Filters trigger");
  e2eChecks.push("320/360/834px bulk containment, no overflow, 44px coarse targets, modal Cancel focus restore");

  for (const [width, height] of [[360, 800], [834, 1112]]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: true });
    await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
    await evaluate(`location.hash = '#/documents?view=thumbnails&order=newest'`);
    await waitFor("document.querySelector('.docs-grid[data-mode]') || document.querySelector('.docs-grid')", `${width}px thumbnails grid`);
    await evaluate("document.querySelector('[aria-label=\"Medium thumbnails\"]').click()");
    await waitFor("document.querySelector('.docs-grid')?.dataset.size === 'm'", `${width}px M thumbnails`);
    await delay(150);
    const coarseCards = await evaluate(`(() => {
      const checks = [...document.querySelectorAll('.doc-card-check')].map((label) => ({
        opacity: getComputedStyle(label).opacity,
        state: label.getAttribute('data-selection-state'),
        width: label.getBoundingClientRect().width,
        height: label.getBoundingClientRect().height,
      }));
      const ov = document.querySelector('.chip-overflow-btn');
      const ovH = ov ? ov.getBoundingClientRect().height : 44;
      return { count: checks.length, checks, ovH, docW: document.documentElement.scrollWidth };
    })()`);
    assert.ok(coarseCards.count >= 1, `${width}px selection checkboxes present on thumbnails`);
    for (const c of coarseCards.checks) {
      assert.ok(c.opacity === "1" && c.width >= 44 && c.height >= 44, `${width}px touch checkbox persistently visible and >=44px without hover ${JSON.stringify(c)}`);
    }
    assert.ok(coarseCards.ovH >= 44, `${width}px +N overflow button >=44px`);
    assert.ok(coarseCards.docW <= width, `${width}px thumbnails no page overflow`);
  }
  e2eChecks.push("360/834px coarse thumbnails persistent selection opacity=1 and >=44px targets");

  // #910 responsive app shell checks (desktop / tablet / phone, More sheet, coarse targets, chat fit).
  await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await evaluate("location.hash = '#/documents'");
  await waitFor("window.innerWidth === 1280 && document.querySelector('.app-header nav.tabs') && !document.querySelector('.app-bottom-nav')", "1280px desktop top nav");
  await delay(150);
  const desktopShell = await evaluate(`(() => {
    const header = document.querySelector('.app-header').getBoundingClientRect();
    const meta = document.querySelector('meta[name="viewport"]')?.content || '';
    return { headerHeight: header.height, meta, scrollW: document.documentElement.scrollWidth };
  })()`);
  assert.ok(desktopShell.headerHeight < 80, `1280px header < 80px (${desktopShell.headerHeight})`);
  assert.ok(desktopShell.meta.includes("viewport-fit=cover"), "viewport meta has viewport-fit=cover");
  assert.ok(desktopShell.scrollW <= 1280, `1280px scrollWidth ${desktopShell.scrollW} <= 1280`);
  await capture("shell-desktop-1280");

  await send("Emulation.setDeviceMetricsOverride", { width: 834, height: 1112, deviceScaleFactor: 1, mobile: true });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await evaluate("location.hash = '#/overview'");
  await waitFor("window.innerWidth === 834 && document.querySelector('.app-header nav.tabs') && !document.querySelector('.app-bottom-nav')", "834px tablet top nav");
  await delay(150);
  const tabletShell = await evaluate(`(() => {
    const header = document.querySelector('.app-header').getBoundingClientRect();
    const bar = document.querySelector('.app-header-bar').getBoundingClientRect();
    const childrenRight = [...document.querySelector('.app-header-bar').children].map((el) => el.getBoundingClientRect().right);
    const tabHeights = [...document.querySelectorAll('.app-header .tabs a')].map((el) => el.getBoundingClientRect().height);
    const sbOverflow = getComputedStyle(document.querySelector('.app-statusbar-inner')).overflowX;
    return { headerHeight: header.height, barHeight: bar.height, childrenRight, scrollW: document.documentElement.scrollWidth, tabHeights, sbOverflow };
  })()`);
  assert.ok(tabletShell.headerHeight <= 62, `834px header <= 62px (${tabletShell.headerHeight})`);
  assert.ok(tabletShell.childrenRight.every((r) => r <= 835), `834px header children fit ${JSON.stringify(tabletShell.childrenRight)}`);
  assert.ok(tabletShell.scrollW <= 834, `834px scrollWidth ${tabletShell.scrollW} <= 834`);
  assert.ok(tabletShell.tabHeights.length === 7 && tabletShell.tabHeights.every((h) => h >= 44), `834px coarse tabs >=44px ${JSON.stringify(tabletShell.tabHeights)}`);
  assert.equal(tabletShell.sbOverflow, "visible", "834px StatusBar inner does not clip InfoHint popover");
  await capture("shell-tablet-834");

  await send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: true });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await evaluate("location.hash = '#/overview'");
  await waitFor("window.innerWidth === 360 && document.querySelector('.app-bottom-nav') && !document.querySelector('.app-header nav.tabs')", "360px phone bottom nav");
  await delay(200);
  const phoneShell = await evaluate(`(() => {
    const header = document.querySelector('.app-header').getBoundingClientRect();
    const nav = document.querySelector('.app-bottom-nav').getBoundingClientRect();
    const sb = document.querySelector('.app-statusbar-compact').getBoundingClientRect();
    const targets = [...document.querySelectorAll('.app-bottom-nav a, .app-bottom-nav button')].map((el) => {
      const r = el.getBoundingClientRect();
      return { w: r.width, h: r.height };
    });
    const modeBtns = [...document.querySelectorAll('.app-header .mode-toggle-btn')].map((el) => el.getBoundingClientRect().height);
    const theme = document.querySelector('.app-header .theme-toggle').getBoundingClientRect();
    return { headerH: header.height, navTop: nav.top, navBottom: nav.bottom, navLeft: nav.left, navRight: nav.right, sbH: sb.height, sbBottom: sb.bottom, innerH: window.innerHeight, scrollW: document.documentElement.scrollWidth, targets, modeBtns, themeW: theme.width, themeH: theme.height };
  })()`);
  assert.ok(phoneShell.headerH <= 90, `360px header <= 90px (${phoneShell.headerH})`);
  assert.ok(phoneShell.navBottom <= phoneShell.innerH + 1 && phoneShell.navLeft >= -1 && phoneShell.navRight <= 361, `360px bottom nav inside viewport ${JSON.stringify(phoneShell)}`);
  assert.ok(phoneShell.sbH <= 32 && phoneShell.sbBottom <= phoneShell.navTop + 1, `360px compact StatusBar <=32px above nav ${JSON.stringify({ sbH: phoneShell.sbH, sbBottom: phoneShell.sbBottom, navTop: phoneShell.navTop })}`);
  assert.ok(phoneShell.scrollW <= 360, `360px scrollWidth ${phoneShell.scrollW} <= 360`);
  assert.ok(phoneShell.targets.length === 5 && phoneShell.targets.every((t) => t.w >= 44 && t.h >= 44), `360px bottom nav targets >=44px ${JSON.stringify(phoneShell.targets)}`);
  assert.ok(phoneShell.modeBtns.every((h) => h >= 44) && phoneShell.themeH >= 44 && phoneShell.themeW >= 44, `360px coarse header targets >=44px ${JSON.stringify(phoneShell)}`);
  await capture("shell-phone-360");

  await evaluate(`(() => {
    const btn = document.querySelector('button[aria-label="More sections"]');
    btn.focus();
    btn.click();
  })()`);
  await waitFor("document.querySelector('.mobile-more-sheet[open]')", "360px More sheet open");
  await delay(100);
  await capture("shell-phone-more-sheet-360");
  await evaluate(`document.querySelector('.mobile-more-sheet a[href="#/insights"]').click()`);
  await waitFor("location.hash.includes('insights') && !document.querySelector('.mobile-more-sheet')", "More sheet Insights click closes sheet and navigates");
  await evaluate("location.hash = '#/overview'");
  await waitFor(`document.querySelector('.app-bottom-nav a[href="#/overview"]')?.getAttribute('aria-current') === 'page'`, "Overview aria-current after returning from More sheet");

  await send("Emulation.setDeviceMetricsOverride", { width: 320, height: 740, deviceScaleFactor: 1, mobile: true });
  await waitFor("window.innerWidth === 320 && document.querySelector('.app-bottom-nav')", "320px phone bottom nav");
  await delay(150);
  const narrowShell = await evaluate(`({
    scrollW: document.documentElement.scrollWidth,
    headerH: document.querySelector('.app-header').getBoundingClientRect().height,
  })`);
  assert.ok(narrowShell.scrollW <= 320, `320px scrollWidth ${narrowShell.scrollW} <= 320`);
  assert.ok(narrowShell.headerH <= 90, `320px header <= 90px (${narrowShell.headerH})`);
  await capture("shell-phone-320");

  await send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: true });
  await evaluate("location.hash = '#/chat'");
  await waitFor("document.querySelector('.chat-ask-input') && document.querySelector('.app-bottom-nav')", "360px chat composer and bottom nav");
  await delay(200);
  const phoneChat = await evaluate(`(() => {
    const input = document.querySelector('.chat-ask-input').getBoundingClientRect();
    const nav = document.querySelector('.app-bottom-nav').getBoundingClientRect();
    const header = document.querySelector('.app-header').getBoundingClientRect();
    return { top: input.top, bottom: input.bottom, navTop: nav.top, headerBottom: header.bottom };
  })()`);
  assert.ok(phoneChat.bottom <= phoneChat.navTop + 1, `360px chat composer above bottom nav ${JSON.stringify(phoneChat)}`);
  assert.ok(phoneChat.top >= phoneChat.headerBottom - 1, `360px chat composer below header ${JSON.stringify(phoneChat)}`);
  await capture("shell-phone-chat-360");

  await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await evaluate("location.hash = '#/documents'");
  await waitFor("document.querySelector('.datatable, .docs-grid')", "restore desktop documents view");
  e2eChecks.push("Responsive shell desktop/tablet/phone nav, More sheet, compact StatusBar, coarse >=44px targets, chat composer fit");

  // #920 Overview bars & Pipeline: stage hues, two-group Pipeline, <=32 bounded ticks with huge queues.
  const overviewContainmentExpr = `(() => {
    const root = document.querySelector('section[aria-label="Overview"]');
    const bars = [...root.querySelectorAll('.queue-bar, .stage-bar')];
    let outOfBounds = 0;
    for (const bar of bars) {
      const bb = bar.getBoundingClientRect();
      for (const child of bar.children) {
        const cb = child.getBoundingClientRect();
        if (cb.left < bb.left - 0.5 || cb.right > bb.right + 0.5 || cb.top < bb.top - 0.5 || cb.bottom > bb.bottom + 0.5) outOfBounds++;
      }
    }
    const queueTickCounts = [...root.querySelectorAll('.queue-bar')].map((b) => b.children.length);
    const rowVal = (label) => {
      const el = [...root.querySelectorAll('.pipeline-total-name')].find((n) => n.textContent === label);
      return el ? el.closest('.pipeline-total-row').querySelector('strong').textContent : null;
    };
    const legend = root.querySelector('.status-legend');
    const cardsOutsideBox = [...root.querySelectorAll('.inflight > li')].filter((li) => {
      const box = li.closest('.panel-box').getBoundingClientRect();
      const r = li.getBoundingClientRect();
      return r.right > box.right + 1 || r.left < box.left - 1;
    }).length;
    const minQueueBarW = Math.min(...[...root.querySelectorAll('.queue-bar')].map((b) => b.getBoundingClientRect().width));
    const minNameW = Math.min(...[...root.querySelectorAll('.inflight-name')].map((n) => n.getBoundingClientRect().width));
    return {
      minNameW,
      cardsOutsideBox,
      minQueueBarW,
      bars: bars.length,
      outOfBounds,
      maxTicks: Math.max(...queueTickCounts),
      stageBars10: [...root.querySelectorAll('.stage-bar')].every((b) => b.children.length === 10),
      proc: rowVal('Processing'),
      failedDocs: rowVal('Failed (docs)'),
      dupDocs: rowVal('Duplicates (docs)'),
      hasBothSubheads: root.querySelectorAll('.pipeline-subhead').length === 2,
      legendLeft: legend ? legend.getBoundingClientRect().left : null,
      legendRight: legend ? legend.getBoundingClientRect().right : null,
      innerW: window.innerWidth,
      scrollW: document.documentElement.scrollWidth,
      alerts: root.querySelectorAll('[role="alert"]').length,
    };
  })()`;

  for (const [width, height, mobile] of [[1280, 900, false], [360, 800, true]]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile });
    await send("Emulation.setTouchEmulationEnabled", { enabled: mobile, maxTouchPoints: 1 });
    await evaluate("location.hash = '#/overview'");
    await clickButton("Advanced");
    await waitFor("document.querySelectorAll('section[aria-label=\"Overview\"] .pipeline-total-row').length === 19", `${width}px Overview renders 19 rows`);
    await delay(200);
    await evaluate(`document.querySelector('.status-legend-toggle').click()`);
    await waitFor("document.querySelectorAll('.status-legend-stage-chip').length === 10", "legend opens with 10 stage chips");
    const ov = await evaluate(overviewContainmentExpr);
    assert.equal(ov.outOfBounds, 0, `${width}px no bar segment leaves its track bounds ${JSON.stringify(ov)}`);
    assert.equal(ov.cardsOutsideBox, 0, `${width}px In-flight cards stay inside their panel box ${JSON.stringify(ov)}`);
    assert.ok(ov.minNameW >= 40, `${width}px In-flight filenames not crushed by stage labels (min=${ov.minNameW})`);
    assert.ok(ov.minQueueBarW >= 140, `${width}px queue bars keep usable width for ticks (min=${ov.minQueueBarW})`);
    assert.ok(ov.maxTicks <= 32, `${width}px every queue-bar <=32 ticks ${JSON.stringify(ov.queueTickCounts || ov.maxTicks)}`);
    assert.ok(ov.stageBars10, `${width}px every feature bar has 10 stage slots`);
    assert.equal(ov.proc, "73", `${width}px Pipeline Processing uses documents_processing_features`);
    assert.equal(ov.failedDocs, "4", `${width}px Failed (docs) uses documents_failed`);
    assert.equal(ov.dupDocs, "850", `${width}px Duplicates (docs) uses documents_duplicate`);
    assert.ok(ov.hasBothSubheads, `${width}px both Pipeline group subheads present`);
    assert.equal(ov.alerts, 0, `${width}px Overview loads cleanly without error alert`);
    assert.ok(ov.scrollW <= width, `${width}px Overview no page horizontal overflow (${ov.scrollW})`);
    assert.ok(ov.legendLeft !== null && ov.legendLeft >= -1 && ov.legendRight !== null && ov.legendRight <= width + 1, `${width}px legend popover fits viewport ${JSON.stringify({ left: ov.legendLeft, right: ov.legendRight, width })}`);
    await capture(`overview-legend-open-${width}`);
    await evaluate(`document.querySelector('.status-legend-toggle').click()`);
    await waitFor("!document.querySelector('.status-legend')", "legend closes");
    await delay(100);
    await capture(`overview-bars-advanced-${width}`);
  }
  e2eChecks.push("Overview stage-hue 10-slot bars, <=32 adaptive ticks inside bounds, two-group Pipeline real counts, legend chips");

  await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await evaluate("location.hash = '#/documents'");
  await waitFor("document.querySelector('.datatable, .docs-grid')", "restore desktop documents after overview checks");

  // #916 upload byte-progress UI and Cancel in real Chrome on a phone viewport.
  await send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: true });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await evaluate("location.hash = '#/overview'");
  await clickButton("Simple");
  await waitFor("document.querySelector('.upload-dropzone.hero')", "360px Simple hero dropzone");
  await evaluate("document.querySelector('.app-main').scrollTop = 0");
  await evaluate(`(() => {
    window.__realXHR = window.XMLHttpRequest;
    window.__xhrs = [];
    class MockXHR {
      constructor() { this.upload = {}; this.aborted = false; window.__xhrs.push(this); }
      open(m, u) { this.method = m; this.url = u; }
      send(body) { this.body = body; }
      abort() { this.aborted = true; if (this.onabort) this.onabort(); }
      emitProgress(loaded, total) { if (this.upload.onprogress) this.upload.onprogress({ lengthComputable: true, loaded, total }); }
    }
    window.XMLHttpRequest = MockXHR;
    const dt = new DataTransfer();
    for (let i = 0; i < 4; i++) dt.items.add(new File([new Uint8Array(1024)], 'u' + i + '.pdf'));
    document.querySelector('.upload-dropzone').dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
  })()`);
  await waitFor("window.__xhrs.length === 1 && document.querySelector('.upload-progress')", "upload chunk started with progress bar");
  await evaluate("window.__xhrs[0].emitProgress(1024, 4096)");
  await waitFor("document.querySelector('.upload-progress')?.getAttribute('aria-valuenow') === '25'", "progress bar reflects 25% byte upload");
  const uploadUi = await evaluate(`(() => {
    const bar = document.querySelector('.upload-progress').getBoundingClientRect();
    const drop = document.querySelector('.upload-dropzone').getBoundingClientRect();
    const cancel = document.querySelector('.upload-cancel-btn').getBoundingClientRect();
    const sbTop = document.querySelector('.app-statusbar').getBoundingClientRect().top;
    return { barW: bar.width, dropW: drop.width, cancelW: cancel.width, cancelH: cancel.height, cancelBottom: cancel.bottom, sbTop, scrollW: document.documentElement.scrollWidth };
  })()`);
  assert.ok(uploadUi.barW > 0 && uploadUi.barW <= uploadUi.dropW + 1, `progress bar fits dropzone ${JSON.stringify(uploadUi)}`);
  assert.ok(uploadUi.cancelW >= 44 && uploadUi.cancelH >= 44, `Cancel coarse target >=44px ${JSON.stringify(uploadUi)}`);
  assert.ok(uploadUi.cancelBottom <= uploadUi.sbTop + 1, `progress bar and Cancel scrolled into visible area above StatusBar ${JSON.stringify(uploadUi)}`);
  assert.ok(uploadUi.scrollW <= 360, `upload progress no 360px page overflow (${uploadUi.scrollW})`);
  await capture("upload-progress-phone-360");
  await evaluate(`document.querySelector('.upload-cancel-btn').click()`);
  await waitFor("window.__xhrs[0].aborted === true && !document.querySelector('.upload-progress')", "Cancel aborts active XHR and clears progress UI");
  await evaluate("window.XMLHttpRequest = window.__realXHR");
  await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await evaluate("location.hash = '#/documents'");
  await waitFor("document.querySelector('.datatable, .docs-grid')", "final restore desktop documents view");
  e2eChecks.push("Upload byte progress bar and 44px Cancel abort on 360px coarse viewport");

  // #922 Chat Option B + L2 live narration + S1 sources + + composer menu in real Chrome.
  await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await clickButton("Advanced");
  await evaluate("location.hash = '#/chat'");
  await waitFor("document.querySelector('.chat-page[data-mode=\"advanced\"] .chat-ask-input')", "Advanced chat composer");
  await waitFor("!document.querySelector('#chat-right-pane')", "Option B L2 default chat has no persistent right rail");
  await setControlValue(".chat-ask-input", "What is the invoice total?");
  await clickButton("Ask");
  await waitFor("document.querySelector('[data-testid=\"l2-summary\"]')?.getAttribute('aria-expanded') === 'false' && document.querySelector('.chat-s1-toggle')", "L2 auto-collapsed summary and S1 toggle after done");
  await capture("chat-l2-s1-collapsed-1280");
  await evaluate("document.querySelector('[data-testid=\"l2-summary\"]').click()");
  await waitFor("document.querySelector('[data-testid=\"l2-summary\"]')?.getAttribute('aria-expanded') === 'true' && document.querySelectorAll('.chat-narr-reason').length >= 1", "L2 summary reopens with reasoning and steps");
  const l2Meta = await evaluate(`({
    cards: document.querySelectorAll('.chat-narr .chat-narr-step').length,
    tokens: [...document.querySelectorAll('.chat-narr .chat-step-tokens')].map((n) => n.textContent.trim()),
    times: [...document.querySelectorAll('.chat-narr .chat-step-time')].map((n) => n.textContent.trim()),
    avatar: document.querySelector('.chat-ai-avatar')?.textContent.trim(),
    menuBefore: Boolean(document.querySelector('.chat-composer-menu')),
  })`);
  assert.equal(l2Meta.cards, 2, `L2 deduplicates step_start + step by id (${l2Meta.cards})`);
  assert.ok(l2Meta.tokens.some((t) => t.includes("↑") && t.includes("↓")), `Advanced token chips render ${JSON.stringify(l2Meta.tokens)}`);
  assert.ok(l2Meta.times.some((t) => t.includes("0.4s") || t.includes("0.3s")), `Step durations render ${JSON.stringify(l2Meta.times)}`);
  assert.equal(l2Meta.avatar, "D", "Option B AI avatar D renders");
  assert.equal(l2Meta.menuBefore, false, "composer menu closed initially");
  await capture("chat-l2-expanded-1280");
  // On-demand Activity panel toggle opens and closes the right Activity rail on desktop.
  await clickButton("Activity panel");
  await waitFor("document.querySelector('aside[aria-label=\"Activity\"]')", "Activity toggle opens right rail");
  await clickButton("Close activity panel");
  await waitFor("!document.querySelector('#chat-right-pane')", "Close activity button closes right rail");

  await evaluate("document.querySelector('.chat-s1-toggle').click()");
  await waitFor("document.querySelector('[aria-label=\"Used sources\"]')", "S1 Used sources region opens");
  await capture("chat-s1-open-1280");
  await evaluate("document.querySelector('[aria-label=\"Used sources\"] .chat-s1-doc-btn').click()");
  await waitFor("document.querySelector('aside[aria-label=\"Document preview\"]')", "S1 row opens Document preview in right rail");
  await evaluate("[...document.querySelectorAll('.chat-rail-tabs [role=\"tab\"]')].find((t) => t.textContent.trim() === 'Activity')?.click()");
  await waitFor("document.querySelector('aside[aria-label=\"Activity\"]') && !document.querySelector('.chat-rail-backdrop')", "Right rail returns to Activity");

  await clickButton("Composer options");
  await waitFor("document.querySelector('.chat-composer-menu') && document.querySelector('.chat-composer-menu [aria-label=\"Chat mode\"]')", "+ menu shows Chat mode");
  await pressKey("Escape", "Escape", 27);
  await waitFor("!document.querySelector('.chat-composer-menu')", "Escape closes composer options menu");

  await send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 2, mobile: true });
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 });
  await delay(250);
  const phoneLayout = await evaluate(`(() => {
    const input = document.querySelector('.chat-ask-input');
    const nav = document.querySelector('.app-bottom-nav');
    const topbar = document.querySelector('.chat-mobile-topbar');
    const sidebars = [...document.querySelectorAll('.chat-layout > .chat-threads')].map((el) => getComputedStyle(el).display);
    return {
      innerW: window.innerWidth,
      scrollW: document.documentElement.scrollWidth,
      fontSize: parseFloat(getComputedStyle(input).fontSize),
      composerBottom: input.closest('form').getBoundingClientRect().bottom,
      navTop: nav.getBoundingClientRect().top,
      topbarDisplay: getComputedStyle(topbar).display,
      sidebars,
      transcriptW: document.querySelector('.chat-transcript').getBoundingClientRect().width,
      bubbleW: document.querySelector('.chat-user-bubble').getBoundingClientRect().width,
      questionW: document.querySelector('.chat-question').getBoundingClientRect().width,
      questionH: document.querySelector('.chat-question').getBoundingClientRect().height,
    };
  })()`);
  assert.ok(phoneLayout.transcriptW >= 340, `phone chat transcript uses full width (${phoneLayout.transcriptW})`);
  assert.ok(phoneLayout.bubbleW <= 330, `phone chat bubble stays snug right-aligned (${phoneLayout.bubbleW})`);
  assert.ok(phoneLayout.questionW >= 130 && phoneLayout.questionH <= 50, `phone chat question not crushed to one char per line ${JSON.stringify({ w: phoneLayout.questionW, h: phoneLayout.questionH })}`);
  assert.equal(phoneLayout.innerW, 360, "phone chat viewport 360");
  assert.ok(phoneLayout.scrollW <= 360, `phone chat no horizontal overflow ${phoneLayout.scrollW}`);
  assert.ok(phoneLayout.fontSize >= 16, `phone chat input >=16px (${phoneLayout.fontSize})`);
  assert.ok(phoneLayout.composerBottom <= phoneLayout.navTop + 1, `phone chat composer above bottom nav ${JSON.stringify(phoneLayout)}`);
  assert.notEqual(phoneLayout.topbarDisplay, "none", "phone chat mobile topbar visible");
  assert.ok(phoneLayout.sidebars.every((d) => d === "none"), `phone chat inline sidebar hidden ${JSON.stringify(phoneLayout.sidebars)}`);
  await capture("chat-phone-360");

  await evaluate("document.querySelector('[aria-label=\"Open conversations\"]').click()");
  await waitFor("document.querySelector('[role=\"dialog\"][aria-label=\"Conversations drawer\"]')", "Conversations drawer dialog opens");
  await capture("chat-phone-drawer-360");
  await pressKey("Escape", "Escape", 27);
  await waitFor("!document.querySelector('[aria-label=\"Conversations drawer\"]')", "Escape closes Conversations drawer");

  await evaluate("const b = document.querySelector('.chat-s1-toggle'); if (b.getAttribute('aria-expanded') !== 'true') b.click();");
  await waitFor("document.querySelector('.chat-s1-list')", "S1 toggle opens on phone");
  await evaluate("document.querySelector('.chat-s1-doc-btn').click()");
  await waitFor("document.querySelector('.chat-right-pane[data-mobile-sheet=\"true\"][aria-label=\"Document preview\"]')", "Phone preview opens as bottom sheet");
  await capture("chat-phone-preview-sheet-360");
  await evaluate("document.querySelector('[aria-label=\"Close document preview\"]').click()");
  await waitFor("!document.querySelector('[data-mobile-sheet=\"true\"]')", "Phone bottom sheet closes");

  await clickButton("Simple");
  await waitFor("document.querySelector('.chat-page[data-mode=\"simple\"]')", "Simple chat on phone");
  const simplePhone = await evaluate(`({
    activityTabs: [...document.querySelectorAll('[role="tab"]')].filter((t) => t.textContent.trim() === 'Activity').length,
    scrollW: document.documentElement.scrollWidth,
  })`);
  assert.equal(simplePhone.activityTabs, 0, "Simple phone has no Activity tab");
  assert.ok(simplePhone.scrollW <= 360, `Simple phone chat scrollWidth ${simplePhone.scrollW} <= 360`);
  await capture("chat-phone-simple-360");

  await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Emulation.setTouchEmulationEnabled", { enabled: false });
  await evaluate("location.hash = '#/documents'");
  await waitFor("document.querySelector('.datatable, .docs-grid')", "restore desktop documents after chat checks");
  e2eChecks.push("Chat Option B/L2 auto-collapse + tokens, S1 inline sources + right-rail preview, + menu Escape, phone drawer & bottom sheet & 16px composer");

  console.log(JSON.stringify({ viewport: 390, checks: results, paddedLabelSelection: true, overlayFocus: true, e2eChecks }, null, 2));
  console.log("Documents layout and real-App checks passed.");
} finally {
  if (socket) socket.close();
  await Promise.all([chrome, preview].map(async (child) => {
    if (!child || child.exitCode !== null || child.signalCode !== null) return;
    const exited = once(child, "exit");
    child.kill("SIGTERM");
    await exited;
  }));
  if (profile) await rm(profile, { recursive: true, force: true });
}
