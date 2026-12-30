import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";

import { ActionToast } from "./ActionToast";
import {
  ApiError,
  deleteTenantAiOverride,
  fetchAiSettings,
  fetchModelCatalog,
  fetchOcrRecommendation,
  fetchOcrSettings,
  putTenantAiOverride,
  testOllamaUrl,
  testOpenAiKey,
  warmupOllama,
  type AiPurpose,
  type AiPurposeSettings,
  type AiSettings,
  type EgressViolation,
  type PurposeEgressStatus,
  type TenantAiSettingsUpdate,
  type ModelCatalog,
  type ModelOption,
  type OcrRecommendation,
  type OcrSettings,
} from "./api";
import { useBackLayer } from "./backLayers";
import "./modelStackPanel.css";

type OverridablePurpose = "pipeline" | "rag" | "quick" | "ner" | "keg" | "rerank";

type SheetTarget =
  | { kind: "purpose"; key: OverridablePurpose }
  | { kind: "embedding" }
  | { kind: "ocr" }
  | { kind: "key" }
  | { kind: "noegress" };

const PURPOSES: {
  key: OverridablePurpose;
  title: string;
  shortTitle: string;
  description: string;
}[] = [
  {
    key: "pipeline",
    title: "Data pipeline",
    shortTitle: "Data pipeline",
    description: "Feature extraction during ingestion (titles, dates, categories, structured records).",
  },
  {
    key: "rag",
    title: "Document interrogation",
    shortTitle: "Document interrogation",
    description: "RAG chat, agents, tools and structured output over your documents.",
  },
  {
    key: "quick",
    title: "Question understanding (quick)",
    shortTitle: "Question understanding",
    description:
      "Fast model for understanding & correcting questions in chat, quick answers, counts, summaries and search refinement.",
  },
  {
    key: "ner",
    title: "Entity recognition (NER)",
    shortTitle: "Entity recognition",
    description: "Model that finds people, organizations and places in your documents.",
  },
  {
    key: "keg",
    title: "Knowledge graph (relations)",
    shortTitle: "Knowledge graph",
    description: "Model that extracts relationships between entities for the knowledge graph.",
  },
  {
    key: "rerank",
    title: "Reranker",
    shortTitle: "Reranker",
    description:
      "Reorders the retrieved passages by relevance before the answer is written. A dedicated on-host Qwen3-Reranker (falls back to the chat model's listwise reranking if the local model isn't installed).",
  },
];

const EMBEDDING_INFO =
  "The model that embeds your documents for semantic search. Read-only: changing it would require re-indexing the whole corpus.";
const OCR_INFO =
  "The OCR engine and how many pages are OCR'd in parallel. Parallelism applies live (~15 s); an engine change applies on the next worker restart.";

function OllamaUrlField({
  label,
  value,
  defaultUrl,
  model,
  onChange,
}: {
  label: string;
  value: string | null | undefined;
  defaultUrl: string;
  model?: string;
  onChange: (next: string | null) => void;
}) {
  const [testing, setTesting] = useState(false);
  const [warming, setWarming] = useState(false);
  const [result, setResult] = useState<{ level: "ok" | "warn" | "fail"; detail: string } | null>(
    null,
  );
  const busy = testing || warming;

  async function runTest() {
    setTesting(true);
    setResult(null);
    try {
      const r = await testOllamaUrl(value ?? null, model);
      const level = !r.ok ? "fail" : r.model_present === false ? "warn" : "ok";
      setResult({ level, detail: r.detail });
    } catch (e) {
      setResult({ level: "fail", detail: e instanceof Error ? e.message : "test failed" });
    } finally {
      setTesting(false);
    }
  }

  async function runWarmup() {
    if (!model) return;
    setWarming(true);
    setResult(null);
    try {
      const r = await warmupOllama(value ?? null, model);
      setResult({ level: r.ok ? "ok" : "fail", detail: r.detail });
    } catch (e) {
      setResult({ level: "fail", detail: e instanceof Error ? e.message : "warm-up failed" });
    } finally {
      setWarming(false);
    }
  }

  const statusClass =
    result?.level === "ok"
      ? "msp-text-ok"
      : result?.level === "warn"
        ? "msp-text-warn"
        : "msp-text-fail";
  const statusWord =
    result?.level === "ok" ? "OK" : result?.level === "warn" ? "Warning" : "Failed";

  return (
    <div className="msp-field msp-url-field">
      <label className="msp-label">
        Ollama server URL
        <input
          type="text"
          className="msp-input"
          aria-label={label}
          placeholder={defaultUrl || "http://localhost:11434"}
          value={value ?? ""}
          onChange={(e) => {
            onChange(e.target.value.trim() || null);
            setResult(null);
          }}
        />
      </label>
      <div className="msp-actions">
        <button type="button" className="msp-btn" disabled={busy} onClick={() => void runTest()}>
          {testing ? "Testing…" : "Test"}
        </button>
        {model && (
          <button
            type="button"
            className="msp-btn"
            disabled={busy}
            onClick={() => void runWarmup()}
            title={`Load ${model} into Ollama now (Test only checks reachability and does not load it)`}
          >
            {warming ? "Warming up…" : "Warm up"}
          </button>
        )}
        <button
          type="button"
          className="msp-btn msp-btn-secondary"
          disabled={!value}
          onClick={() => {
            onChange(null);
            setResult(null);
          }}
        >
          Reset to default
        </button>
      </div>
      {result && (
        <span role="status" className={statusClass}>
          {statusWord} — {result.detail}
        </span>
      )}
    </div>
  );
}

function EgressStatusNote({ status }: { status?: PurposeEgressStatus }) {
  if (!status) return null;
  const reason = status.blocked_reason;

  if (reason === "openai_selected" || reason === "remote_ollama_url") {
    const why =
      reason === "openai_selected"
        ? "OpenAI sends document content off this host."
        : "this Ollama server is not on this host.";
    return (
      <p role="status" className="msp-status msp-text-fail">
        <span aria-hidden="true">✖ </span>
        <strong>Blocked by no-egress</strong> — {why}{" "}
        <span className="msp-status-detail">
          To use it, set <code>DOKTOK_NO_EGRESS=false</code> on the host.
        </span>
      </p>
    );
  }

  if (reason === "openai_key_missing") {
    return (
      <p role="status" className="msp-status msp-text-warn">
        <span aria-hidden="true">⚠ </span>
        <strong>Needs an OpenAI API key</strong> — add your tenant&apos;s key in the OpenAI API key
        tile below.
      </p>
    );
  }

  if (status.requires_egress && status.usable) {
    return (
      <p role="status" className="msp-status msp-text-warn">
        <span aria-hidden="true">⚠ </span>
        <strong>Sends data off-host</strong> — this purpose uses a remote model, so content leaves
        this host.
      </p>
    );
  }

  return null;
}

type PurposeHealth = "ok" | "fail" | "checking";
const HEALTH_TTL_MS = 60_000;
let modelHealthCache: { at: number; iso: string; results: Record<string, PurposeHealth> } | null =
  null;

export function _resetModelHealthCacheForTests() {
  modelHealthCache = null;
}

async function probePurpose(p: AiPurposeSettings): Promise<PurposeHealth> {
  try {
    if (p.provider === "ollama") {
      const r = await testOllamaUrl(p.ollama_base_url ?? null, p.model);
      return r.ok && r.model_present !== false ? "ok" : "fail";
    }
    if (p.provider === "openai") {
      return (await testOpenAiKey(null)).ok ? "ok" : "fail";
    }
    return "ok";
  } catch {
    return "fail";
  }
}

function HealthDot({ status }: { status?: PurposeHealth }) {
  if (!status) return null;
  if (status === "checking") {
    return (
      <span className="msp-health msp-health-pending" title="Checking this model…" aria-label="checking">
        …
      </span>
    );
  }
  if (status === "ok") {
    return (
      <span
        className="msp-health msp-health-ok"
        title="Health check: this model is reachable and ready"
        aria-label="working"
      >
        ✓
      </span>
    );
  }
  return (
    <span
      className="msp-health msp-health-fail"
      title="Health check: this model is not reachable - check the server/URL/key"
      aria-label="failing"
    >
      ✗
    </span>
  );
}

function OpenAiTestRow() {
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; detail: string } | null>(null);
  return (
    <div className="msp-field">
      <div className="msp-actions">
        <button
          type="button"
          className="msp-btn"
          disabled={testing}
          onClick={() => {
            setTesting(true);
            setResult(null);
            testOpenAiKey(null)
              .then((r) =>
                setResult({
                  ok: r.ok,
                  detail: r.ok ? `✓ key valid — ${r.detail}` : `✖ ${r.detail}`,
                }),
              )
              .catch((e: unknown) =>
                setResult({ ok: false, detail: e instanceof Error ? e.message : "test failed" }),
              )
              .finally(() => setTesting(false));
          }}
        >
          {testing ? "Testing…" : "Test"}
        </button>
        <span className="msp-muted">probes the saved key chain</span>
      </div>
      {result && (
        <p role="status" className={result.ok ? "msp-text-ok" : "msp-text-fail"}>
          {result.detail}
        </p>
      )}
    </div>
  );
}

function violationMessage(violation: EgressViolation): string {
  return violation.reason === "openai_selected"
    ? "OpenAI is not permitted while no-egress is on."
    : "That Ollama server is off this host and not permitted while no-egress is on.";
}

function PurposeEditor({
  title,
  description,
  options,
  value,
  defaultValue,
  health,
  reasoningLevels,
  ollamaUrlDefault,
  noEgress,
  status,
  violation,
  onChange,
}: {
  title: string;
  description: string;
  options: ModelOption[];
  value: AiPurposeSettings;
  defaultValue?: AiPurposeSettings;
  health?: PurposeHealth;
  reasoningLevels: string[];
  ollamaUrlDefault: string;
  noEgress: boolean;
  status?: PurposeEgressStatus;
  violation?: EgressViolation;
  onChange: (next: AiPurposeSettings) => void;
}) {
  const selected =
    options.find((o) => o.provider === value.provider && o.model === value.model) ?? options[0];
  const USE_DEFAULT = "__default__";
  const modelIsDefault =
    !!defaultValue &&
    value.provider === defaultValue.provider &&
    value.model === defaultValue.model;
  const isDefault = !!defaultValue && samePurpose(value, defaultValue);

  return (
    <div className="msp-purpose-editor">
      <div className="msp-editor-top">
        <span className="msp-muted">
          Default:{" "}
          {defaultValue ? `${defaultValue.provider} · ${defaultValue.model}` : "deployment layer"}
        </span>
        <span className="msp-tag">
          <HealthDot status={health} />
          {isDefault ? "default" : "override"}
        </span>
      </div>
      <p className="msp-desc">{description}</p>
      <div className="msp-field">
        <label className="msp-label">
          Model
          <select
            className="msp-select"
            aria-label={`${title} model`}
            value={modelIsDefault ? USE_DEFAULT : `${value.provider}:${value.model}`}
            onChange={(e) => {
              if (e.target.value === USE_DEFAULT) {
                if (defaultValue) onChange({ ...defaultValue });
                return;
              }
              const [provider, ...rest] = e.target.value.split(":");
              const model = rest.join(":");
              const opt = options.find((o) => o.provider === provider && o.model === model);
              if (!opt) return;
              const num_ctx = opt.contexts.includes(value.num_ctx)
                ? value.num_ctx
                : opt.contexts[0];
              onChange({ ...value, provider, model, num_ctx });
            }}
          >
            {defaultValue && <option value={USE_DEFAULT}>Use default</option>}
            {options.map((o) => {
              const blocked = !!o.requires_egress && noEgress;
              return (
                <option
                  key={`${o.provider}:${o.model}`}
                  value={`${o.provider}:${o.model}`}
                  disabled={blocked}
                  title={
                    blocked
                      ? "Blocked by the no-egress policy on this host (DOKTOK_NO_EGRESS)"
                      : undefined
                  }
                >
                  {o.label}
                  {blocked ? " (blocked by no-egress)" : ""}
                </option>
              );
            })}
          </select>
        </label>
      </div>
      <div className="msp-grid2">
        <div className="msp-field">
          <label
            className="msp-label"
            title={selected?.supports_reasoning ? "" : "This model does not support reasoning"}
          >
            Reasoning
            <select
              className="msp-select"
              aria-label={`${title} reasoning`}
              value={
                defaultValue && value.reasoning === defaultValue.reasoning
                  ? USE_DEFAULT
                  : value.reasoning
              }
              disabled={!selected?.supports_reasoning}
              onChange={(e) =>
                onChange({
                  ...value,
                  reasoning:
                    e.target.value === USE_DEFAULT && defaultValue
                      ? defaultValue.reasoning
                      : e.target.value,
                })
              }
            >
              {defaultValue && <option value={USE_DEFAULT}>Use default</option>}
              {reasoningLevels.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </label>
        </div>
        {selected && selected.contexts.length > 0 && (
          <div className="msp-field">
            <label
              className="msp-label"
              title="Token context budget for prompts, history, and packed context (also Ollama num_ctx)"
            >
              Context
              <select
                className="msp-select"
                aria-label={`${title} context`}
                value={value.num_ctx}
                onChange={(e) => onChange({ ...value, num_ctx: Number(e.target.value) })}
              >
                {(selected.contexts.includes(value.num_ctx)
                  ? [...selected.contexts]
                  : [...selected.contexts, value.num_ctx]
                )
                  .sort((a, b) => a - b)
                  .map((ctx) => (
                    <option key={ctx} value={ctx}>
                      {ctx.toLocaleString("en-US")} tokens
                    </option>
                  ))}
              </select>
            </label>
          </div>
        )}
      </div>
      {value.provider === "ollama" && (
        <OllamaUrlField
          label={`${title} Ollama URL`}
          value={value.ollama_base_url}
          defaultUrl={ollamaUrlDefault}
          model={value.model}
          onChange={(ollama_base_url) => onChange({ ...value, ollama_base_url })}
        />
      )}
      {value.provider === "openai" && <OpenAiTestRow />}
      <EgressStatusNote status={status} />
      {violation && (
        <p role="alert" className="msp-status msp-text-fail">
          <span aria-hidden="true">✖ </span>
          {violationMessage(violation)}{" "}
          <span className="msp-status-detail">({violation.value})</span>
        </p>
      )}
    </div>
  );
}

function ModelSheet({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const sheetRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    sheetRef.current?.focus({ preventScroll: true });
    return () => {
      if (prev && prev.isConnected) prev.focus({ preventScroll: true });
    };
  }, []);

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      onClose();
      return;
    }
    if (e.key !== "Tab") return;
    const focusables = Array.from(
      e.currentTarget.querySelectorAll<HTMLElement>(
        'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
      ),
    );
    if (focusables.length === 0) {
      e.preventDefault();
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey && (document.activeElement === first || document.activeElement === e.currentTarget)) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  return createPortal(
    <div
      className="msp-scrim msp-root"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={sheetRef}
        tabIndex={-1}
        className="msp-sheet"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onKeyDown={onKeyDown}
      >
        <div className="msp-sheet-head">
          <h3 className="msp-sheet-title">{title}</h3>
          <button type="button" className="msp-close" aria-label="Close dialog" onClick={onClose}>
            ✕
          </button>
        </div>
        <div className="msp-sheet-body">{children}</div>
        <div className="msp-sheet-foot">
          <button type="button" className="msp-btn" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

function withQuickFallback(settings: AiSettings): AiSettings {
  return settings.quick ? settings : { ...settings, quick: settings.rag };
}

function samePurpose(a: AiPurposeSettings | undefined, b: AiPurposeSettings | undefined) {
  return (
    !!a &&
    !!b &&
    a.provider === b.provider &&
    a.model === b.model &&
    a.num_ctx === b.num_ctx &&
    a.reasoning === b.reasoning &&
    (a.ollama_base_url ?? null) === (b.ollama_base_url ?? null)
  );
}

export function ModelStackPanel() {
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [ai, setAi] = useState<AiSettings | null>(null);
  const [ocr, setOcr] = useState<OcrSettings | null>(null);
  const [ocrRec, setOcrRec] = useState<OcrRecommendation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [draft, setDraftRaw] = useState<AiSettings | null>(null);
  const setDraft = (next: AiSettings | null) => {
    setDraftRaw(next === null ? null : withQuickFallback(next));
  };
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [purposeViolations, setPurposeViolations] = useState<
    Partial<Record<AiPurpose, EgressViolation>>
  >({});
  const [notice, setNotice] = useState("");
  const [keyInput, setKeyInput] = useState("");
  const [keyClear, setKeyClear] = useState(false);
  const [keyTest, setKeyTest] = useState<{ ok: boolean; detail: string } | null>(null);
  const [keyTesting, setKeyTesting] = useState(false);
  const [filter, setFilter] = useState<"all" | "overrides">("all");
  const [sheet, setSheet] = useState<SheetTarget | null>(null);
  const closeSheet = useBackLayer(sheet !== null, () => setSheet(null), "model-stack-sheet");
  const [health, setHealth] = useState<Record<string, PurposeHealth> | null>(
    modelHealthCache?.results ?? null,
  );
  const [healthAt, setHealthAt] = useState<string | null>(modelHealthCache?.iso ?? null);

  useEffect(() => {
    const c = new AbortController();
    Promise.all([
      fetchModelCatalog(c.signal),
      fetchAiSettings(c.signal),
      fetchOcrSettings(c.signal),
    ])
      .then(([cat, s, o]) => {
        setCatalog(cat);
        setAi(withQuickFallback(s));
        setDraft(s);
        setOcr(o);
        setError(null);
      })
      .catch((err: unknown) => {
        if (c.signal.aborted) return;
        setError(err instanceof Error ? err.message : "unknown error");
      });
    fetchOcrRecommendation(c.signal)
      .then(setOcrRec)
      .catch(() => undefined);
    return () => c.abort();
  }, [reloadNonce]);

  useEffect(() => {
    if (!ai) return;
    if (modelHealthCache && Date.now() - modelHealthCache.at < HEALTH_TTL_MS) {
      setHealth(modelHealthCache.results);
      setHealthAt(modelHealthCache.iso);
      return;
    }
    let cancelled = false;
    const settings = ai;
    setHealth({
      pipeline: "checking",
      rag: "checking",
      ner: "checking",
      keg: "checking",
      quick: "checking",
      rerank: "checking",
      embedding: "checking",
    });
    const probes: Array<readonly [string, Promise<PurposeHealth>]> = [
      ["pipeline", probePurpose(settings.pipeline)],
      ["rag", probePurpose(settings.rag)],
      ["ner", probePurpose(settings.ner)],
      ["keg", probePurpose(settings.keg)],
      ["quick", probePurpose(settings.quick)],
      ["rerank", probePurpose(settings.rerank)],
      [
        "embedding",
        probePurpose({
          provider: "ollama",
          model: settings.embedding_model ?? "",
          num_ctx: settings.embedding_num_ctx ?? 0,
          reasoning: "off",
          ollama_base_url: settings.embedding?.ollama_base_url,
        }),
      ],
    ];
    void Promise.all(probes.map(async ([k, p]) => [k, await p] as const)).then((entries) => {
      if (cancelled) return;
      const results = Object.fromEntries(entries);
      const iso = new Date().toISOString();
      modelHealthCache = { at: Date.now(), iso, results };
      setHealth(results);
      setHealthAt(iso);
    });
    return () => {
      cancelled = true;
    };
  }, [ai]);

  const noEgress = draft?.no_egress ?? ai?.no_egress ?? catalog?.no_egress ?? false;
  const baseTenantDefaults = ai ? (ai.tenant_defaults ?? ai.defaults ?? ai) : null;
  const tenantDefaults = baseTenantDefaults
    ? baseTenantDefaults.quick
      ? baseTenantDefaults
      : { ...baseTenantDefaults, quick: baseTenantDefaults.rag }
    : null;

  const anyOpenAiDraft =
    !!draft &&
    [draft.pipeline, draft.rag, draft.quick, draft.ner, draft.keg, draft.rerank].some(
      (p) => p.provider === "openai",
    );

  function clearPurposeViolation(p: AiPurpose) {
    setPurposeViolations((cur) => {
      if (!cur[p]) return cur;
      const next = { ...cur };
      delete next[p];
      return next;
    });
  }

  async function saveOverride() {
    if (!ai || !draft || !tenantDefaults) return;
    setSaving(true);
    setSaveError(null);
    setPurposeViolations({});
    setNotice("");
    const body: TenantAiSettingsUpdate = { no_egress: draft.no_egress ?? false };
    for (const p of ["pipeline", "rag", "quick", "ner", "keg", "rerank"] as const) {
      body[p] = samePurpose(draft[p], tenantDefaults[p]) ? null : draft[p];
    }
    if (keyClear) body.openai_api_key = "";
    else if (anyOpenAiDraft && keyInput.trim()) body.openai_api_key = keyInput.trim();
    try {
      const saved = await putTenantAiOverride(body);
      setAi(withQuickFallback(saved));
      setDraft(saved);
      setPurposeViolations({});
      setKeyInput("");
      setKeyClear(false);
      setKeyTest(null);
      setNotice("Saved for your tenant.");
    } catch (e) {
      if (e instanceof ApiError && Array.isArray(e.violations)) {
        const byPurpose: Partial<Record<AiPurpose, EgressViolation>> = {};
        for (const v of e.violations) {
          if (v && typeof v === "object" && "purpose" in v) {
            const ev = v as EgressViolation;
            if (typeof ev.purpose === "string") byPurpose[ev.purpose as AiPurpose] = ev;
          }
        }
        setPurposeViolations(byPurpose);
      }
      setSaveError(e instanceof Error ? e.message : "could not save");
    } finally {
      setSaving(false);
    }
  }

  async function resetOverride() {
    setSaving(true);
    setSaveError(null);
    setNotice("");
    try {
      const saved = await deleteTenantAiOverride();
      setAi(withQuickFallback(saved));
      setDraft(saved);
      setPurposeViolations({});
      setKeyInput("");
      setKeyClear(false);
      setKeyTest(null);
      setNotice("Back to the deployment defaults.");
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : "could not reset");
    } finally {
      setSaving(false);
    }
  }

  async function testKey() {
    setKeyTesting(true);
    setKeyTest(null);
    try {
      const r = await testOpenAiKey(keyInput.trim());
      setKeyTest({ ok: r.ok, detail: r.ok ? `✓ ${r.detail}` : `✖ ${r.detail}` });
    } catch (e) {
      setKeyTest({ ok: false, detail: e instanceof Error ? e.message : "test failed" });
    } finally {
      setKeyTesting(false);
    }
  }

  const ready = !!(catalog && ai && ocr && draft && tenantDefaults);
  const isOverridden = (key: OverridablePurpose) =>
    !!draft && !!tenantDefaults && !samePurpose(draft[key], tenantDefaults[key]);
  const overrideCount = tenantDefaults
    ? PURPOSES.filter((p) => isOverridden(p.key)).length
    : 0;
  const dirty =
    !!draft &&
    !!ai &&
    (PURPOSES.some((p) => !samePurpose(draft[p.key], ai[p.key])) ||
      draft.no_egress !== ai.no_egress ||
      keyInput.trim() !== "" ||
      keyClear);

  function optionsFor(key: OverridablePurpose): ModelOption[] {
    if (!catalog) return [];
    if (key === "quick") return catalog.quick && catalog.quick.length ? catalog.quick : catalog.rag;
    return catalog[key] ?? [];
  }

  const sheetTitle =
    sheet?.kind === "purpose"
      ? (PURPOSES.find((p) => p.key === sheet.key)?.title ?? sheet.key)
      : sheet?.kind === "embedding"
        ? "Embedding (index)"
        : sheet?.kind === "ocr"
          ? "OCR"
          : sheet?.kind === "key"
            ? "OpenAI API key (tenant)"
            : sheet?.kind === "noegress"
              ? "No-egress policy"
              : "";

  const visibleViolations = (Object.entries(purposeViolations) as [AiPurpose, EgressViolation][]).filter(
    ([key]) => !(sheet?.kind === "purpose" && sheet.key === key),
  );

  return (
    <section className="msp-root" aria-label="Model Stack">
      {error && (
        <div className="msp-banner msp-error-banner" role="alert">
          <span>{error}</span>
          <button
            type="button"
            className="msp-btn"
            onClick={() => {
              setError(null);
              setReloadNonce((n) => n + 1);
            }}
          >
            Retry
          </button>
        </div>
      )}

      {!ready || !catalog || !ai || !ocr || !draft || !tenantDefaults ? (
        !error && <p role="status" className="msp-muted">Loading settings…</p>
      ) : (
        <div className="msp-content">
          <div className="msp-summary">
            <span className="msp-summary-text">
              {overrideCount === 0 ? (
                "All 6 editable stages follow tenant defaults"
              ) : (
                <>
                  <b>{overrideCount} of 6</b> stages have tenant overrides
                </>
              )}{" "}
              · embedding &amp; OCR are global
            </span>
            <span className="msp-muted msp-summary-key">
              Tenant key:{" "}
              {keyClear
                ? "remove queued"
                : ai.tenant_openai_api_key_set
                  ? "set"
                  : ai.openai_api_key_set
                    ? "using host key"
                    : "none"}
            </span>
          </div>

          <div className="msp-chips" role="group" aria-label="Stage filter">
            <button
              type="button"
              className={`msp-chip${filter === "all" ? " active" : ""}`}
              aria-pressed={filter === "all"}
              onClick={() => setFilter("all")}
            >
              All stages
            </button>
            <button
              type="button"
              className={`msp-chip${filter === "overrides" ? " active" : ""}`}
              aria-pressed={filter === "overrides"}
              onClick={() => setFilter("overrides")}
            >
              Overrides only ({overrideCount})
            </button>
          </div>

          {ai.egress_active && (
            <p className="msp-banner msp-warn-banner" role="status">
              Privacy: a remote (OpenAI) model is active, so document content and chat context are
              sent to api.openai.com. Switch both purposes to a local model to keep data on this
              host.
            </p>
          )}

          <div className="msp-purpose-grid" data-testid="msp-purpose-grid">
            {PURPOSES.filter((p) => filter !== "overrides" || isOverridden(p.key)).map((p) => {
              const value = draft[p.key];
              const over = isOverridden(p.key);
              return (
                <button
                  key={p.key}
                  type="button"
                  className="msp-tile"
                  data-purpose={p.key}
                  aria-haspopup="dialog"
                  aria-label={`${p.title} — ${value.model}`}
                  onClick={() => setSheet({ kind: "purpose", key: p.key })}
                >
                  <span className="msp-tile-top">
                    <span className="msp-tile-title">{p.shortTitle}</span>
                    <HealthDot status={health?.[p.key]} />
                  </span>
                  <span className="msp-tile-model">{value.model}</span>
                  <span className="msp-tile-meta">
                    <span className={over ? "msp-ov-word" : undefined}>{over ? "override" : "default"}</span>
                    {" · "}
                    {value.reasoning} · {value.num_ctx.toLocaleString("en-US")} ctx
                  </span>
                  <span className="msp-tile-default">Default: {tenantDefaults[p.key].model}</span>
                </button>
              );
            })}
          </div>
          {filter === "overrides" && overrideCount === 0 && (
            <p className="msp-muted msp-empty-filter">
              No tenant overrides right now — all stages follow defaults.
            </p>
          )}

          <h4 className="msp-section-title">System, keys &amp; policy</h4>
          <div className="msp-system-grid">
            <button
              type="button"
              className="msp-tile"
              data-system="embedding"
              aria-haspopup="dialog"
              onClick={() => setSheet({ kind: "embedding" })}
            >
              <span className="msp-tile-top">
                <span className="msp-tile-title">Embedding</span>
                <span className="msp-tag">global</span>
              </span>
              <span className="msp-tile-model">{ai.embedding_model ?? "—"}</span>
              <span className="msp-tile-meta">read-only · deployment scope</span>
            </button>
            <button
              type="button"
              className="msp-tile"
              data-system="ocr"
              aria-haspopup="dialog"
              onClick={() => setSheet({ kind: "ocr" })}
            >
              <span className="msp-tile-top">
                <span className="msp-tile-title">OCR</span>
                <span className="msp-tag">global</span>
              </span>
              <span className="msp-tile-model">{ocr.engine || ocrRec?.engine || "(server default)"}</span>
              <span className="msp-tile-meta">{ocr.ocr_concurrency} parallel · read-only</span>
            </button>
            <button
              type="button"
              className="msp-tile"
              data-system="key"
              aria-haspopup="dialog"
              onClick={() => setSheet({ kind: "key" })}
            >
              <span className="msp-tile-top">
                <span className="msp-tile-title">OpenAI API key</span>
                <span className="msp-tag">tenant</span>
              </span>
              <span className="msp-tile-model">
                {keyClear
                  ? "remove queued"
                  : ai.tenant_openai_api_key_set
                    ? "tenant key set"
                    : "using host key"}
              </span>
              <span className="msp-tile-meta">
                host key {ai.openai_api_key_set ? "configured" : "not configured"} · write-only
              </span>
            </button>
            <button
              type="button"
              className="msp-tile"
              data-system="noegress"
              aria-haspopup="dialog"
              onClick={() => setSheet({ kind: "noegress" })}
            >
              <span className="msp-tile-top">
                <span className="msp-tile-title">No-egress</span>
                <span className="msp-tag">policy</span>
              </span>
              <span className="msp-tile-model">{draft.no_egress ? "ON (local-only)" : "OFF"}</span>
              <span className="msp-tile-meta">
                {ai.no_egress_locked ? "locked by host (no_egress_lock)" : "tenant policy"}
              </span>
            </button>
          </div>

          {healthAt && (
            <p className="msp-muted msp-checked">Checked {new Date(healthAt).toLocaleString()}</p>
          )}
        </div>
      )}

      {saveError && (
        <p role="alert" className="msp-banner msp-error-banner">
          {saveError}
        </p>
      )}
      {visibleViolations.length > 0 && (
        <div role="alert" className="msp-banner msp-error-banner msp-violation-summary">
          {visibleViolations.map(([key, v]) => (
            <p key={key} className="msp-violation-line">
              <strong>{PURPOSES.find((p) => p.key === key)?.title ?? key}:</strong>{" "}
              {violationMessage(v)} ({v.value})
            </p>
          ))}
        </div>
      )}

      <div className="msp-savebar">
        <span className={`msp-save-state${dirty ? " msp-dirty" : " msp-muted"}`}>
          {dirty ? "Unsaved model changes" : `Saved · ${overrideCount} ${overrideCount === 1 ? "override" : "overrides"}`}
        </span>
        <div className="msp-save-actions">
          <button
            type="button"
            className="msp-btn msp-btn-secondary"
            disabled={saving || !ai?.override}
            onClick={() => void resetOverride()}
          >
            Reset to defaults
          </button>
          <button
            type="button"
            className="msp-btn msp-btn-primary"
            disabled={!dirty || saving}
            onClick={() => void saveOverride()}
          >
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </div>

      <ActionToast
        key={notice || "empty"}
        open={notice !== ""}
        message={notice}
        variant="success"
        durationMs={5000}
        onClose={() => setNotice("")}
      />

      {sheet && (
        <ModelSheet title={sheetTitle} onClose={closeSheet}>
          {sheet.kind === "purpose" && draft && tenantDefaults && catalog && ai && (
            <PurposeEditor
              title={PURPOSES.find((p) => p.key === sheet.key)!.title}
              description={PURPOSES.find((p) => p.key === sheet.key)!.description}
              options={optionsFor(sheet.key)}
              value={draft[sheet.key]}
              defaultValue={tenantDefaults[sheet.key]}
              health={health?.[sheet.key]}
              reasoningLevels={catalog.reasoning_levels}
              ollamaUrlDefault={ai.ollama_base_url_default ?? ""}
              noEgress={noEgress}
              status={ai.purpose_status?.[sheet.key]}
              violation={purposeViolations[sheet.key]}
              onChange={(next) => {
                clearPurposeViolation(sheet.key);
                setDraft({ ...draft, [sheet.key]: next });
              }}
            />
          )}

          {sheet.kind === "embedding" && ai && (
            <div className="msp-stack">
              <p className="msp-desc">{EMBEDDING_INFO}</p>
              <div className="msp-kv">
                <span className="msp-muted">Scope</span>
                <span>deployment-global (read-only)</span>
              </div>
              <div className="msp-kv">
                <span className="msp-muted">Context</span>
                <span>
                  {ai.embedding_num_ctx ? `${ai.embedding_num_ctx.toLocaleString("en-US")} tokens` : "—"}
                </span>
              </div>
              <div className="msp-field">
                <label className="msp-label">
                  Embedding model
                  <span className="msp-readonly-row">
                    <input
                      className="msp-input"
                      type="text"
                      aria-label="Embedding model"
                      value={ai.embedding_model ?? ""}
                      readOnly
                      disabled
                      title="Deployment-global; not overridable per tenant"
                    />
                    <HealthDot status={health?.embedding} />
                  </span>
                </label>
              </div>
            </div>
          )}

          {sheet.kind === "ocr" && ocr && (
            <div className="msp-stack">
              <p className="msp-desc">{OCR_INFO}</p>
              <div className="msp-kv">
                <span className="msp-muted">Scope</span>
                <span>deployment-global (read-only)</span>
              </div>
              <div className="msp-kv">
                <span className="msp-muted">Engine</span>
                <span>{ocr.engine || ocrRec?.engine || "(server default)"}</span>
              </div>
              <div className="msp-kv">
                <span className="msp-muted">Parallelism</span>
                <span>{ocr.ocr_concurrency}</span>
              </div>
              <div className="msp-kv">
                <span className="msp-muted">Parallel OCR processes</span>
                <span>{ocr.ocr_concurrency}</span>
              </div>
              {ocrRec && (
                <p className="msp-ocr-rec" role="note">
                  <strong>Recommended for this device:</strong> {ocrRec.engine} @{" "}
                  {ocrRec.concurrency} parallel — {ocrRec.reason}
                </p>
              )}
            </div>
          )}

          {sheet.kind === "key" && ai && (
            <div className="msp-stack msp-key-fields">
              <div className="msp-kv">
                <span className="msp-muted">Host deployment key</span>
                <span>{ai.openai_api_key_set ? "configured (host console)" : "not configured"}</span>
              </div>
              <div className="msp-kv">
                <span className="msp-muted">Tenant key status</span>
                <span>
                  {keyClear
                    ? "Will be removed on Save"
                    : ai.tenant_openai_api_key_set
                      ? "configured (write-only)"
                      : "using deployment key"}
                </span>
              </div>
              <div className="msp-field">
                <label className="msp-label">
                  Key
                  <input
                    type="password"
                    className="msp-input"
                    aria-label="Tenant OpenAI API key"
                    autoComplete="off"
                    disabled={!anyOpenAiDraft}
                    placeholder={
                      ai.tenant_openai_api_key_set
                        ? "configured — enter to replace"
                        : ai.openai_api_key_set
                          ? "using the deployment key"
                          : "no key configured"
                    }
                    value={keyInput}
                    onChange={(e) => {
                      setKeyInput(e.target.value);
                      setKeyClear(false);
                      setKeyTest(null);
                    }}
                  />
                </label>
              </div>
              {!anyOpenAiDraft && (
                <p className="msp-muted">Only needed when a stage uses an OpenAI model.</p>
              )}
              <div className="msp-actions">
                <button
                  type="button"
                  className="msp-btn"
                  disabled={!anyOpenAiDraft || keyTesting || !keyInput.trim()}
                  onClick={() => void testKey()}
                >
                  {keyTesting ? "Testing…" : "Test"}
                </button>
                {((ai.tenant_openai_api_key_set ?? false) || keyClear) && (
                  <button
                    type="button"
                    className="msp-btn msp-btn-secondary"
                    onClick={() => {
                      if (keyClear) {
                        setKeyClear(false);
                      } else {
                        setKeyClear(true);
                        setKeyInput("");
                        setKeyTest(null);
                      }
                    }}
                  >
                    {keyClear ? "Undo remove" : "Remove tenant key"}
                  </button>
                )}
              </div>
              {keyClear && (
                <p className="msp-muted">Tenant key removed on Save (back to the deployment key).</p>
              )}
              {keyTest && (
                <p role="status" className={keyTest.ok ? "msp-text-ok" : "msp-text-fail"}>
                  {keyTest.detail}
                </p>
              )}
              <p className="msp-muted msp-help">
                Leave blank to keep the saved key unchanged. Stored encrypted; never shown after
                saving.
              </p>
            </div>
          )}

          {sheet.kind === "noegress" && draft && ai && (
            <div className="msp-stack">
              <p role="status" className={`msp-posture ${draft.no_egress ? "msp-posture-secure" : "msp-posture-open"}`}>
                {draft.no_egress ? "Data stays on this host" : "Remote models permitted"}
              </p>
              <div className="msp-kv">
                <span className="msp-muted">Policy scope</span>
                <span>tenant no_egress (applies on Save)</span>
              </div>
              <label className="msp-switch">
                <input
                  type="checkbox"
                  role="switch"
                  checked={draft.no_egress ?? false}
                  disabled={ai.no_egress_locked}
                  onChange={(e) => setDraft({ ...draft, no_egress: e.target.checked })}
                  title={
                    ai.no_egress_locked
                      ? "Enforced by the host (DOKTOK_NO_EGRESS_LOCK)"
                      : "Your tenant's posture; applies on Save"
                  }
                />
                <span>Keep data on this host (no-egress)</span>
              </label>
              <p className="msp-muted">
                Applies to your tenant on Save. Blocks OpenAI and off-host Ollama providers.
              </p>
              {ai.no_egress_locked && (
                <p className="msp-banner msp-warn-banner">
                  Enforced by the host (<code>DOKTOK_NO_EGRESS_LOCK</code> / <code>no_egress_lock</code>)
                  — you cannot turn it off.
                </p>
              )}
              {draft.no_egress && anyOpenAiDraft && (
                <p className="msp-banner msp-warn-banner">
                  One or more stages still select OpenAI — Save will reject those stages until
                  switched to a local model.
                </p>
              )}
            </div>
          )}
        </ModelSheet>
      )}
    </section>
  );
}
