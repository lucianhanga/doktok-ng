# Architecture: Knowledge Graph, Duplicates, Family Hints, and Favorites

Human-readable architecture overview of entity/relation extraction and graph hygiene, canonical nodes and merges, the Duplicates and Family services and scheduled jobs, and the two favorites storage paths after #1371.

**Read alongside (and link to, without duplicating):**
- **[Knowledge-graph entities: model and particular cases](knowledge-graph-entities.md)** — the deep reference for node id derivation, person name cleaning, OCR-aware matching cascade, lineage-backed split/unite, postal-code split, family hint invariants, and KAG linking. That document is **not edited here**; where its older UI/merge passages predate newer behavior, the deltas below describe current code:
  - Knowledge Graph now lives at top-level **`#/graph`**, **`#/graph/duplicates`**, and **`#/graph/family`** (legacy `#/insights/...` hashes redirect in `App.tsx`), with three inner sections (`Graph view`, `Duplicates inbox`, `Family hints`) in `KnowledgeGraphSection.tsx` — not two inner tabs under Insights.
  - Background scheduled automatic person uniting **does run by default** in the backend API process (`KgAutoMergeScheduler`) and folds high-confidence groups automatically; older "nothing merges in the background on its own" invariant text in that doc predates #1059/#1064 (and #1206 tightened the eligibility and rejection rules).
  - The Duplicates **Merge basket** and laptop custom-name side column are **removed** from `KgDuplicatesPanel.tsx` (CSS classes remain unused in `styles.css`), Unite uses the shared `UniteEntitiesModal.tsx` dialog, and Undo toasts last **5 s** (not 45 s).

**OpenSpec specs (current behavior contracts):**
- [Knowledge Graph specification](../../openspec/specs/knowledge-graph/spec.md)
- [Duplicates and Family specification](../../openspec/specs/duplicates-and-family/spec.md)
- [Favorites specification](../../openspec/specs/favorites/spec.md)

**User manuals:**
- [Knowledge Graph, Duplicates, and Family Hints manual](../manuals/knowledge-graph-duplicates-family.md)
- [Favorites manual](../manuals/favorites.md)

---

## 1. High-level map

Everything in this area follows DokTok NG's hexagonal modular monolith layout, with **tenant isolation** (`tenant_id`) on all graph tables and **per-principal user scoping** on personal favorites and preferences:

```
Extraction / enrichment features (worker reconciler + on-demand feature re-run)
  EntitiesFeature ("entities", v4) ── rule/address/lexical mentions ─┐
  NerFeature ("ner", v1)            ── NER mentions + PLZ split ─────┤─► document_entities
  EntityGraphFeature ("entity_graph", v2, deps: entities, ner)       │   (raw per-doc mentions)
      └─ canonical nodes, aliases, kg_entity_mentions ──────────────► kg_entities / kg_entity_aliases
  RelationExtractFeature ("relations", v1, deps: entities, ner, entity_graph)
      └─ validated triples + deterministic HAS_POSTAL_CODE ────────► kg_edges / kg_edge_provenance

Backend API (apps/backend/doktok_api)
  routers/entities.py  ── graph browse/neighborhood/path/unite/split/merge/rename/decompose
  │                      family-suggestions, family-focus, merge-suggestions, resolution/*
  │                      (mounted with editor write guard)
  │                    KgAutoMergeScheduler (in-process daemon thread, status snapshot)
  kg_hygiene.py        ── one-time CLI dry-run / --apply cleanup (no HTTP route, no UI button)
  routers/documents.py ── /favorites/ids, /favorites, /favorites:bulk + page favorites field
  │                      (mounted with editor write guard) + user_document_favorites adapter
  routers/preferences.py ── GET/PUT/DELETE per-principal UI preference KV (any authenticated role)

React web UI (apps/ui/src)
  KnowledgeGraphSection.tsx ── Graph view | Duplicates inbox | Family hints
  KnowledgeGraphPanel.tsx, KgFlowView.tsx, KgDuplicatesPanel.tsx, KgFamilyHintsPanel.tsx,
  UniteEntitiesModal.tsx, resolutionSchedule.ts, duplicatesStats.ts
  DocumentsPanel.tsx, DocumentDetail.tsx, FavoritesPanel.tsx, FavoriteInlineSelector.tsx,
  DocumentBucket.tsx ── documentFavorites.ts (server store + shared cache) vs
  chatBucketPrefs.ts (localStorage + persist.ts preference sync)
```

Key source locations:
- Domain KG: `core/doktok_core/knowledge_graph/` (`resolve.py`, `person_name.py`, `name_parts.py`, `person_match.py`, `entity_resolution.py`, `resolver.py`, `adjudication.py`, `hygiene.py`, `family_focus.py`, `predicates.py`, `retrieval.py`, `entity_bridge.py`, `inmemory.py`).
- Feature processors & NER helpers: `core/doktok_core/features/processors.py`, `core/doktok_core/entities/ner.py`, `core/doktok_core/entities/extractor.py`.
- API & jobs: `apps/backend/doktok_api/routers/entities.py`, `routers/documents.py`, `routers/preferences.py`, `kg_auto_merge_scheduler.py`, `kg_hygiene.py`, `dependencies.py`, `main.py`.
- Storage: `storage/postgres/doktok_storage_postgres/repositories.py` (`PostgresKnowledgeGraphRepository`), `document_favorites.py`, `migrations/0033`, `0034`, `0035`, `0041`, `0042`, `0044`, `0045`, `0050`, `0051`, `0062`, `0066`, `0076`, `0077`, plus `0048_user_preferences.sql`.
- Ports/schemas: `contracts/doktok_contracts/ports.py` (`KnowledgeGraphRepository`, `DocumentFavoriteRepository`, `EntityNerExtractor`, `RelationExtractor`, `EntityMergeAdjudicator`, `AuditLogRepository`, `UserPreferenceRepository`) and `contracts/doktok_contracts/schemas.py`.

---

## 2. Entity extraction (NER + rules) and relation extraction

### Pluggable ports and AI purposes

NER and relation extraction run behind `EntityNerExtractor` and `RelationExtractor` ports and are resolved **per tenant** from the tenant's model stack (per-purpose AI selectors, ADR-0023):
- **NER** (`ner_provider` / model stack NER purpose): **GLiNER** local span model (`gliner-community/gliner_large-v2.5`), or LLM backends (OpenAI / Ollama). Open-vocabulary labels are mapped into NER-owned types; GLiNER uses stricter per-label thresholds for `JOB_TITLE`. Local GLiNER runs on-host with no egress.
- **Relations** (`RelationExtractor`, KEG purpose): local **GLiNER-Relex** (`knowledgator/gliner-relex-large-v1.0`, `doktok-provider-gliner`, open-vocabulary predicates mapped back to closed vocabulary with direction correction and type checks) or LLM extraction.
- Remote model paths obey tenant AI egress policy (`no_egress`); offline worker model-weight loading flags (`HF_HUB_OFFLINE` etc.) are tracked in open issue #1175 (see [ADR-0023](../adr/ADR-0023-pluggable-ner-and-relation-backends.md) and [search-and-extraction.md](search-and-extraction.md)).

Benchmarks (`scripts/_ner_bench.py`, `make ner-bench` / `make kg-bench`) compare exact/relaxed precision/recall/F1 on `eval/corpus`; results are recorded in ADR-0023.

### Mention layers: `entities` and `ner` never clobber each other

Both features write to `document_entities` (raw per-document mention evidence with `entity_text`, `normalized_value`, `entity_type`, `frequency`, `metadata`) but own **disjoint type sets**, so re-running one deletes only its own rows:

- **`EntitiesFeature` (`name="entities"`, version 4, depends on `extract`):** deterministic rule/address/structured extractors (validated `EMAIL`, `URL`, `PHONE`, `ADDRESS`, `IBAN`, `VAT_ID`, `TAX_NUMBER`, `REGISTRATION_NUMBER`, libpostal `POSTAL_CODE`, etc. — `_NON_NER_TYPES`, keeping `POSTAL_CODE` rows marked `source="ner"`) plus `LexicalTermExtractor` `CUSTOM_TOKEN` keywords (`lexical_terms_limit=200`). `_EXCLUDED_NODE_TYPES` in `resolve.py` keeps `CUSTOM_TOKEN`, `DATE`, `MONEY`, `DOCUMENT_ID`, `INVOICE_ID`, `CONTRACT_ID` out of the KG node set; `KG_NODE_TYPES` is the allowlist.
- **`NerFeature` (`name="ner"`, version 1, depends on `extract`):** owns `PERSON`, `ORG`, `GPE`, `JOB_TITLE` (`NER_ENTITY_TYPES` in `entities/ner.py`) and deletes only those types plus `POSTAL_CODE` rows with `metadata.source == "ner"`.
  - Aggregates one row per `(type, normalize_ner_name(value))` with `frequency = max(1, text.count(entity_text))`.
  - Filters `PERSON` mentions through `is_plausible_person_surface`: requires letters, rejects CJK/Hiragana/Katakana/Hangul/Bopomofo script noise outright, and rejects surfaces where non-Latin letters exceed 1/8 of letters (keeps Latin diacritics/umlauts).
  - **PLZ place split** (`split_postal_place`): only when `GPE`/`LOCATION` value matches `^(\d{4,5})\s+([^\W\d_].+)$` — leading 4–5 digits, whitespace, letter-initial remainder with ≥2 chars (dot does not cross newlines). Produces clean place mention plus a `POSTAL_CODE` mention with metadata `source="ner"`, `place`, `place_type`, `evidence` (original fused span).

### `EntityGraphFeature` (`entity_graph`, version 2)

Pure DB projection — no LLM, no edges:
1. Reads `document_entities` for the document. For each mention whose type is in `KG_NODE_TYPES`, resolves through the alias map (`resolve_canonical_node_id` using `entity_resolution_key` plus legacy raw fallback) so mentions of folded surfaces point straight to the surviving canonical node.
2. `PERSON` mentions go through `clean_person_name` (`person_name.py`): skips `is_joint` two-person blobs (`X und Y`, `X u. Y`, `X & Y`, `X si Y`) and implausible/title-only surfaces; strips titles/degrees (including glued `mrs`), expands comma/slash inversion, keeps nobility particles, produces `node_value`, sorted `sort_key`, and `display_name`.
3. `canonical_entity_id(tenant_id, type, value)` is `uuid5(namespace, tenant | type | entity_resolution_key)` where `entity_resolution_key` is `clean_person_name.sort_key` for `PERSON` and `normalize_entity_name` (casefold, strip punctuation, sort tokens) for non-persons. Id — not `normalized_value` — is uniqueness (migration `0050` dropped the old `UNIQUE` on unsorted value).
4. `upsert_entities` merges metadata and refreshes `display_name` from clean auto candidates **unless** `metadata.display_name_auto` is `"false"` (manual lock). Name parts (`given_name`, `middle_names`, `family_name`, `name_parse_confidence`) live on `kg_entities.metadata`; `family_name` is stored only when at least 2 letters, not a title token, and the name has ≥2 words.
5. Replaces the document's `kg_entity_mentions` links (preserving manual-link safety; merge-chain reads follow `canonical_id` to root) and calls `prune_orphan_entities` to remove canonical nodes left with zero remaining mentions while keeping merged alias rows.

### `RelationExtractFeature` (`relations`, version 1)

Depends on `("entities", "ner", "entity_graph")` and version remains 1 (tightened #1128 rules apply to new/re-run features without forcing a corpus-wide LLM re-run):
1. Loads document NER anchor entities (`PERSON`, `ORG`, `GPE`, `LOCATION`), cleans person anchors, builds a surface→canonical normalization map plus aliases (`kg_entity_aliases`) for resolving triple endpoints to canonical node ids.
2. Runs the per-tenant `RelationExtractor` over windowed text and applies the **circuit breaker** per triple:
   - `predicate` in `ALLOWED_PREDICATES` (`predicates.py` — 11 predicates with `PREDICATE_TYPE_PAIRS` subject/object type constraints) **and** not in `MODEL_EXCLUDED_PREDICATES` = `{"HAS_POSTAL_CODE"} ∪ {"RELATED_TO"}` (`DETERMINISTIC_PREDICATES ∪ NON_MODEL_PREDICATES`).
   - `(subject_type, object_type)` in `PREDICATE_TYPE_PAIRS[predicate]`, non-empty `evidence`, and both normalized endpoints present in the document's anchor map.
   - For `EMPLOYED_BY`: `employment_evidence_verdict(evidence)` (`hygiene.py`) checks DE/EN/RO employment regexes (`arbeitet bei/als/für`, `employed by`, `angajat la`, etc.), customer regexes (`kunde`, `customer`, `client`, etc.), and patient-context cues (`patient`, `arztpraxis`, `klinik`, `praxis`, `labor`). Explicit employment without patient cue → keep `EMPLOYED_BY`; customer cue without employment cue → reclassify `CUSTOMER_OF` (note code checks `PREDICATE_TYPE_PAIRS` against the original triple's type pair, both `PERSON→ORG` so compatible); otherwise drop.
3. Resolves endpoints to canonical node ids and skips `src_id == dst_id` (self-loops); `repositories.add_edges` also guards against self-loop insertion. Edge id is `canonical_edge_id(tenant, src, pred, dst)` (deterministic uuid5 per directed triple). Adds `kg_edge_provenance` rows (`document_id`, `chunk_id`, verbatim `evidence`) and recomputes `evidence_count` from provenance rows; replaces this document's derived edges idempotently.
4. `_postal_edges` emits `HAS_POSTAL_CODE` **deterministically** from NER PLZ-place metadata: direction is **place → postal code** (`PREDICATE_TYPE_PAIRS`: `GPE|LOCATION` → `POSTAL_CODE`), never from the model.

---

## 3. Canonicalization, hygiene, and matching cascade

### Person display-name voting (`choose_auto_person_display`, `person_name.py`)

- Candidate pool: cleaned labels from document mentions (votes capped at 200 per mention label), folded alias labels, and canonical normalized value. Only labels whose `clean_person_name(...).sort_key` **equals** canonical `normalized_value`'s `sort_key` are eligible — OCR spelling variants can never beat canonical spelling, only casing/inversion variants of the same clean tokens.
- Ranking: natural word order matching canonical `node_value` first → highest votes → cleanliness penalty (`label_cleanliness_key`) → deterministic string.
- OCR letter-spaced runs are collapsed before parsing (`person_name.py`), and 1-letter surnames never enter `metadata.family_name`, preventing fake surname hints like `'A'`.

### `PersonOcrCascade` (`person_match.py`) and Tier-A auto-unite gate

Deterministic pair scoring with hard vetoes (bare surname-only mismatches, numeral-only differences, two distinct frequent given names, too many unmatched tokens):
- `token_set` — score **1.00**: identical expanded clean token sets (segmenting concatenated names against tenant person-token vocabulary).
- `token_subset` — score **0.85**: proper subset with ≥2 tokens on smaller side.
- `ocr_typo` — score **0.82** (equal cardinality; `0.78` branch is review-only): one differing token pair within weighted OCR edit distance (confusable `l/i/1`, `o/0` cost 0.5, `rn→m` 1.0, transposition 0.8; first-char difference requires ≥2 other shared exact tokens).
- `ocr_near` (**0.66**) and `fuzzy_trgm` — Tier-B review/adjudication signals only.

`qualifies_for_tier_a_auto_unite(a, b, method, score)` narrows further for **unattended** auto-unite (#1206):
- `token_set`: score ≥0.99 and token sets equal.
- `token_subset`: proper subset, smaller side ≥2 tokens and **no token of length ≤2** (initials like `L Hanga` excluded from auto-unite; unambiguous target check enforced by planner).
- `ocr_typo`: score ≥0.80, exactly one remaining token on each side, both differing tokens ≥4 chars, and either digit-letter OCR confusable or both in **family-name position** (given-name position `ocr_typo` stays in review).

### Merge rejections (`kg_merge_rejection`, migration `0044`)

Rejections are keyed by `merge_adjudication_pair_key` — order-independent normalized name pair — so they survive direction flips and KG rebuilds (canonical entity ids also derive from normalized keys). Both planners and auto-unite re-check rejections:
- `plan_person_merges` excludes rejected pair suggestions and, during union-find over safe Tier-A edges, **never unions two components containing a rejected pair** (prevents transitive bridging around a rejection).
- Subset edges require compatible target neighborhoods: equal token counts go to review, and a smaller name's multiple superset targets are accepted only when targets are themselves mutually scoreable by the cascade.
- `run_auto_unite_pass` re-verifies each candidate alias directly against the survivor (`score_pair` + `qualifies_for_tier_a_auto_unite`), checks `rejected_pair_keys` on the survivor-alias pair, and checks **all unordered pairs** inside the final member set before calling `_fold_auto_unite_cluster` (chunks of 49 `unite_entities` calls with `method="auto_unite"`).

---

## 4. Merge primitives, manual Unite, and resolution APIs

### Repository merge & lineage

- `merge_entities(tenant, survivor_id, alias_id, method, score, actor)`: pairwise fold — sets alias `canonical_id`, re-points `kg_entity_mentions` and edges, folds parallel duplicate edges and recomputes `evidence_count`, drops edges that would become self-loops, writes `kg_entity_aliases` and a `kg_entity_merge_log` / `kg_merge_lineage` snapshot (migration `0062`), bumps `_kg_epoch` (invalidates cached linking dictionaries). Re-merging an already-same-root pair is a no-op returning false/200 without duplicate audit at the single-merge route.
- `unite_entities(...)`: multi-node variant executed in **one Postgres transaction** per call, writing per-alias lineage snapshots and returning fold count.
- `split_entity(tenant, alias_id, actor)` (migration `0062` lineage): under a per-tenant advisory lock in one transaction, promotes alias back to `canonical_id = NULL`, restores exactly the snapshotted `mention_ids` and original edges + provenance rows (recomputing `evidence_count` and removing zero-evidence survivor duplicates), re-attaches direct child aliases that belonged under this alias, restores chain alias keys, removes only this merge's alias/lineage rows, and lets the router emit `entity.split`. Because Undo calls `/split` per alias from the toast, reversing a merge never tears down later independent merges.

### `routers/entities.py` surface (all tenant-scoped)

Mounted in `main.py` with `editor_writes = [Depends(make_write_guard(Role.EDITOR))]`: **all GET/HEAD endpoints pass for any authenticated role (incl. viewer)**; **all non-safe methods require editor+ or return 403**. Static routes are declared before `/{entity_id}`.

| Endpoint (prefix `/api/v1/entities`) | Method & role | Notes |
| --- | --- | --- |
| `/nodes`, `/stats`, `/{entity_id}`, `/{entity_id}/neighborhood`, `/{entity_id}/documents`, `/path-between` | GET — any role | `/nodes`: `connected_only` (degree>0 sorted by degree desc, name asc), folded `ILIKE` + trigram (`pg_trgm` threshold 0.35 for query ≥4 chars), limit ≤500. Neighborhood: `hops` 1–3 (default 1), `edge_limit` 1–2000 (default 250; UI passes 1200), canonical seed resolution, star edges prioritized over cross edges. Documents: via `kg_entity_mentions` (`total` exact distinct docs, `limit` ≤200 default 50; UI pages by 50). Path: `max_hops` 1–6 default 4, bounded BFS, ordered chain. |
| `/merge-suggestions` | GET — any role | Deterministic & side-effect-free by default; filters `rejected_pair_keys` first; `adjudicate=true` only runs `adjudicate_suggestions` when caller role ≥ editor AND adjudicator exists; `retarget_to_cluster_root` resolves one-hop chains after adjudication. |
| `/resolution/status` | GET — any role | Live `KgAutoMergeScheduler.snapshot(tid)` (`running`, `run_phase`, `run_progress`, timestamps ISO-8601 UTC, `interval_seconds`, `guard_active`, `last_*`, `enabled`). |
| `/unite` | POST — editor+ | `canonical_id` + `alias_ids` (1–49 alias ids) + optional `display_name` (≤200 chars). Resolves `get_entity` chain roots, validates existence (404), same type (400), ≥2 distinct roots (400), ≤50 total nodes (400). Uses `unite_entities` on Postgres, custom name verbatim or `best_person_display_label`, returns `unite_warnings` soft warnings, writes `entity.merged` audit. |
| `/{canonical_id}/merge` | POST — editor+ | Single-pair fold. 400 self-merge, 404 unknown, 409 type mismatch/conflict, 200 no-op when already same canonical root. Audit `entity.merged`. |
| `/{alias_id}/split` | POST — editor+ | Lineage split. 404 when unknown or not a merged alias; writes `entity.split` audit on success. |
| `/{entity_id}/rename` | POST — editor+ | `display_name` override (blank → `display_name` NULL fallback to normalized value); preserves id and edges; writes `entity.renamed` audit and sets manual display lock in repository. |
| `/{entity_id}/decompose` | POST — editor+ | Part A must match source `entity_type` (400) and differ from Part B (400). Creates/reuses A and B, folds fused node into A, adds chosen predicate edge A→B with original mention documents as provenance, `entity.split` audit. |
| `/merge-suggestions/bulk` | POST — editor+ | 1–100 decisions `approve`/`reject`. Approve calls `merge_entities` (increments `approved` or `skipped`); reject resolves values and calls `reject_merge` (`rejected`). Writes one `entity.merged` activity summary (`bulk merge review: ...`). Used by Duplicates UI for both bulk and single pair reject. |
| `/merge-suggestions/reject` | POST — editor+ | Direct single normalized-pair reject endpoint (204), `entity.merge_rejected` audit. Idempotent. |
| `/resolution/preview` | POST — editor+ | `run_person_resolution(apply=False, include_llm=body.use_llm, max_llm_calls=1..500 default 200)` — dry-run, 409 on lock busy. Returns clusters, review, `person_node_count`, `adjudicated_count`. |
| `/resolution/run` | POST — editor+ | `run_person_resolution(apply=True, ...)` under `_RUN_LOCK` (non-blocking, 409 `kg_resolution_busy` on overlap). Optional Tier-B LLM adjudication capped at `max_llm_calls`, accepts only `llm_same=True` with `llm_confidence >= TIER_B_MIN_CONFIDENCE` (**0.90**); refreshes auto-managed survivor labels; merges via `merge_entities`; writes summary `entity.merged` audit when `merged_count > 0`. |
| `/resolution/auto-merge` | POST — editor+ | Calls `scheduler.run_tracked(trigger="duplicates_inbox", actor=caller, ...)` with `min_docs_exclusive` (default 3, 0–1000), `min_survivor_share_exclusive` (default 0.7, 0–1), `max_groups_per_run` (default 100, 1–200). Then runs a read-only `run_person_resolution(apply=False)` for remaining groups/clusters and returns `auto_merged_groups` / `auto_merged_aliases`. Lock busy → 409. |

Neighborhood/path/decompose details for KAG chat linking (`retrieval.py` `KGLinkingDictionary` and `DefaultGraphRetriever`, plus cross-lingual `entity_bridge.py`) are documented in [knowledge-graph-entities.md](knowledge-graph-entities.md) §12 and [search-and-extraction.md](search-and-extraction.md) — unchanged by the UI route moves.

---

## 5. Automatic resolution scheduler, auto-unite, and jobs

### `KgAutoMergeScheduler` (`apps/backend/doktok_api/kg_auto_merge_scheduler.py`)

Runs **inside the backend API process** (production runs one uvicorn process), created lazily as `app.state.kg_auto_merge_scheduler` by `get_or_create_scheduler(app)` and started on FastAPI lifespan startup in `main.py` when `settings.env != "test"` and `settings.kg_auto_merge`:
- **Tenants:** `sorted(set(settings.tenant_tokens.values()))` (static configured tenant-token tenants). State is per tenant `_TenantRunState` with a non-blocking `threading.Lock` and shared `_states_guard` for metadata.
- **Config values:**
  - `kg_auto_merge: bool = True` (`DOKTOK_KG_AUTO_MERGE`; also in `docker-compose.prod.yml` default `true`).
  - `kg_auto_merge_interval_seconds: float = 60.0` (`DOKTOK_KG_AUTO_MERGE_INTERVAL_SECONDS`) → passed as `base_interval_seconds`.
  - Constants: `BASE_INTERVAL_SECONDS = 60.0`, `SLOW_THRESHOLD_SECONDS = 30.0`, `SLOW_INTERVAL_SECONDS = 180.0`. Slow interval is a constructor default (180 s), not separately wired to env in `get_or_create_scheduler`.
- **Loop & timing:**
  - `start_background` sets `next_run_at = now + min(10.0, base_interval_seconds)` on states without one and starts daemon thread `kg-auto-merge-scheduler`; loop wakes every `1.0 s` (`_stop_event.wait(1.0)`), collects due tenants (`next_run_at <= now`, not running) and runs `run_tracked(trigger="schedule", actor="kg-auto-merge-worker", actor_kind="worker")` sequentially. Per-tenant exceptions are logged and never kill the loop; `stop(timeout=5.0)` sets stop event and joins on shutdown.
  - `_apply_timing_locked` after a finished pass sets `interval_seconds = 180` if `duration_s > 30` else base interval and `next_run_at = now + interval_seconds`; records `last_duration_ms`, `last_finished_at`, and `last_scheduled_finished_at` **only when trigger == `"schedule"`**.
  - Busy skip (`RuntimeError` containing `kg_resolution_busy` inside pass) → `_finish_run(..., busy=True)` sets `running=False`, `next_run_at = now + 15.0`, `last_error=None` (keeps prior merged counts). Non-busy exceptions → normal interval timing with `last_error = str(exc)[:300]` and re-raise. Lock acquire failure on `run_tracked` itself raises `RuntimeError("kg_resolution_busy")` immediately (HTTP layer maps to 409).
  - Progress state while running: starts at `run_phase="planning"`, `run_progress=0.05`; `_on_progress(done, total)` maps to `0.1 + 0.88 * (done/total)` (or 0.9 when total=0), `run_phase="folding"` when total>0, capped at `0.98`; resets to `running=False`, `run_progress=0.0` at finish.

### `run_auto_unite_pass` and ORG pass (`resolver.py`)

- Eligibility (`qualifies_for_auto_unite`): `total_docs = cl.canonical_docs + sum(cl.alias_docs)` strictly `> min_docs_exclusive` (default `AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE = 3`), `canonical_docs / total_docs` strictly `> min_share_exclusive` (`0.7`), `cl.alias_ids` non-empty, and `cl.methods` non-empty subset of `{"token_set", "token_subset", "ocr_typo"}`. Pure planner (`run_person_resolution(apply=False)`) supplies clusters — note `plan_person_merges` already restricted clusters to unambiguous Tier-A-safe edges, and `qualifies_for_auto_unite` is then re-applied to cluster-level `methods` and docs.
- Ordering: `(-share, -total, canonical_id)`, sliced to `max_groups_per_run` (100 in scheduler & HTTP default).
- Re-verification & fold: `_fold_auto_unite_cluster` calls `unite_entities` in chunks of ≤49 with `method="auto_unite"` and `best_person_display_label` of member labels (survivor id unchanged). `unite_entities` writes lineage so every fold is reversible via split; `kg_entity_aliases` keeps old surface forms resolving to survivor.
- Audit: exactly one `record_activity(..., AuditEventType.ENTITY_AUTO_MERGED, ...)` per merged group (`record_kind="entity"`, actor/actor_kind of caller or worker, description includes total docs & rounded share/thresholds, `details` includes ids, labels, `previous_display_name`, `total_docs`, `canonical_docs`, `survivor_share` rounded 4, thresholds, `merged_count`, `reversible_via: "entity.split"`). Zero merges → no audit rows. Failures are isolated per group (`failed_groups` counter) and never abort remaining groups.
- **ORG fold after pass:** `auto_fold_exact_orgs` (`max_per_run=200`) plans pairs via `plan_org_duplicate_folds` / `org_merge_key` (`hygiene.py`): folded NFKD + `ß→ss` casefold, combining marks and non-`[a-z0-9]` stripped, length ≥6 and not `isdigit()`. Survivor order `(label_cleanliness_key, len(normalized_value), normalized_value, id)`. Calls `kg.merge_entities(..., method="auto_org_exact", score=1.0, actor=...)` (writes merge lineage, reversible via split) and logs `logger.info` — it does **not** write `entity.auto_merged` Activity events. Any exception in the ORG pass is caught and logged (`obvious ORG auto-fold skipped`), leaving person pass results intact.
- Separate worker flag `kg_alias_fold` (`DOKTOK_KG_ALIAS_FOLD`) defaults to `False` (config.py comment #1206: non-PERSON only when enabled).

### One-time `kg_hygiene` CLI vs runtime and UI

`apps/backend/doktok_api/kg_hygiene.py` is **not** a router or UI endpoint. Run inside backend container with `DOKTOK_DATABASE_URL` in environment (operator action — run dry-run first, production execution by the user only):

```bash
# Dry run (default — computes and prints JSON counts, writes NOTHING):
docker exec doktok-prod-backend python -m doktok_api.kg_hygiene

# Apply changes (optionally scope to one tenant):
docker exec doktok-prod-backend python -m doktok_api.kg_hygiene --apply
docker exec doktok-prod-backend python -m doktok_api.kg_hygiene --tenant <tenant_id>
```

Order inside `run_kg_hygiene(apply, tenant_id)` matters:
1. **Person plan (read-only computation per tenant):** mention votes per canonical person (each normalized label vote capped at 200 per label bucket), alias votes (non-canonical `kg_entities` rows grouped by `canonical_id`), canonical normalized label seeded (+2), `choose_auto_person_display` (respects existing `display_name_auto=False` — keeps current display if locked), and name-part metadata always derived from canonical `normalized_value` order (preserving `display_name_auto=False` when locked).
2. **ORG folds first (on `--apply`):** `plan_org_duplicate_folds` applied via `kg.merge_entities(..., method="auto_org_exact", score=1.0, actor="kg-hygiene-cli")` so merges and self-loop-producing merges happen before edge cleanup.
3. **Person metadata/labels write (on `--apply`):** batches of 500 ids updated in one transaction (`display_name`, `metadata`, `updated_at`), writing planned votes too.
4. **Edge cleanup and `EMPLOYED_BY` review (on `--apply`):**
   - Deletes self-loops (`src_entity_id = dst_entity_id`) and `RELATED_TO` edges where `COALESCE(metadata->>'source','') <> 'manual_family'` (deleting their `kg_edge_provenance` first).
   - Aggregates all provenance `evidence` strings per `EMPLOYED_BY` edge and runs `employment_evidence_verdict`: keep `EMPLOYED_BY`; for `CUSTOMER_OF` create new `canonical_edge_id` edge with copied provenance rows and `metadata.reclassified_from="EMPLOYED_BY"` via `add_edges` and schedule old edge deletion; else drop. Deletes provenance and edges for drops in one transaction.
   - Returns JSON summary counts (`persons_scanned`, `person_display_changed`, `family_name_changed`, `org_folds_planned`, `org_folds_applied`, `self_loops_deleted`, `related_to_noise_deleted`, `employed_by_kept`, `employed_by_reclassified_customer`, `employed_by_dropped`, `applied`). No feature version bump is needed; runtime rules in processors and `add_edges` prevent re-creating the noise on new runs.

---

## 6. Duplicates and Family UI + family services

### Component and route wiring

- `App.tsx`:
  - `LEGACY_HASH_REDIRECTS` maps `#/insights/graph`, `#/insights/duplicates`, `#/insights/family` to `#/graph`, `#/graph/duplicates`, `#/graph/family` (`normalizeLegacyHash`).
  - `viewFromHash` maps first segment `graph` to the Knowledge Graph view and `favorites` to `FavoritesPanel`.
  - `isPhone = useMediaQuery("(max-width: 640px)")` controls phone bottom nav and panel phone branches.
- `KnowledgeGraphSection.tsx`:
  - `kgInnerFromHash` parses `graph` / `graph/duplicates` / `graph/family` (anything else → `graph`); listens to `hashchange` while `parts[0] === "graph"`.
  - Holds `graphSeedId` used by Family's **View in graph** callback: sets seed id, switches inner state to `graph`, and sets `window.location.hash = "#/graph"` (passes `key={graphSeedId ?? "default"}` so `KnowledgeGraphPanel` remounts cleanly with `initialSeedId`). Selecting inner Graph tab resets seed to null.
  - Phone (`isPhone`) omits `.kg-e-header` tabs; `MobileBottomNav.tsx` renders `KnowledgeGraphBottomNav` (**Back · Graph · Duplicates · Family**) via real hash links. `App.tsx` tracks `backHref` from last non-graph view.
- `KnowledgeGraphPanel.tsx`:
  - State defaults: `graphMode` from `kg-presentation-mode` (canvas default), `showIsolated` from `doktok.kg.showIsolated` (default **false** → `connected_only: !showIsolated`), `enabledPredicates` initialized to `DEFAULT_MEANINGFUL_PREDICATES` (`kgGraphFilters.ts`), `spread` = 2, rail width from `kg-entity-rail-width-px` (default 240, clamp 180–600).
  - `kgGraphFilters.ts` `computePredicateVisibleNodeIds` unions endpoints of edges whose predicate is enabled with `keepIds` (focus, selected node, focus roots). `nodeVisible` also requires `!hiddenTypes.has(entityType)`; `linkVisible` requires enabled predicate and neither endpoint type hidden.
  - Neighborhood fetch: `fetchKgNeighborhood(id, { edge_limit: 1200 })` (API default `hops=1`); `applyMerge` uses monotonic `reqRef` to discard stale responses, accumulates `nodeDataRef`/`edgeDataRef`, prunes at `MAX_NODES=200` (lowest degree then oldest `addedAt`, never focus or `rootIdsRef`) and sets selected node to `nb.focus`.
  - Details documents fetch: pages of `limit: 50, offset: entityDocs.length` with sequence guard `entityDocsSeqRef` (stale responses after switching entity ignored).
  - Unite from rail (`checkedRailEntities`) opens `UniteEntitiesModal` (`initialSurvivorId` = first checked item; modal re-defaults name on survivor radio switch unless edited). On complete: removes alias nodes/edges from refs, updates root chips, reloads neighborhood & stats, clears selection, sets `railUndo` rendered in an `ActionToast` (`durationMs=5000`, `pauseOnHover`). Undo splits each alias (ignoring errors) and renames survivor if `rename` flag was true, then clears graph refs and reloads survivor neighborhood.
- `KgFlowView.tsx`:
  - Fetches `fetchKgNeighborhood(seedId, { hops: includeSecondHop ? 2 : 1, edge_limit: 300 })` (`includeSecondHop` default true).
  - Constants: `MAX_FLOW_TARGETS = 80`, `MAX_FLOW_HOP2 = 14`, `TRACE_MAX_HOPS = 4`. Builds predicate lanes sorted alphabetically and targets deduplicated/grouped per predicate; predicate pills placed at mean target Y and nudged apart vertically. Path trace calls `fetchKgPathBetween(from, to, 4)` (backend BFS shortest undirected path within max hops; UI orders chain direction-aware from `path_node_ids` + edges).

### `KgDuplicatesPanel.tsx` data flow and layouts

- **Load (`loadPreview`):**
  - Normal mode (`skipAutoMerge` false): calls `autoMergeSuggestedDuplicates({ minDocsExclusive: 3, minSurvivorShareExclusive: 0.7 })` (`POST /resolution/auto-merge`; `max_groups_per_run` omitted → backend default 100). Sets `autoNote` when `auto_merged_groups > 0`. Any thrown error (409 busy, network, non-editor 403 for viewer) falls back to `previewKgResolution({ use_llm: false })` — but note for viewers the fallback `POST /resolution/preview` is **also** editor-gated and fails into `error` (`KgDuplicatesPanel` error state). Simple stats thus show an error for a pure viewer account; viewers with read-only API tools can still call GET endpoints.
  - If `useLlm` checked and not silent, also calls `previewKgResolution({ use_llm: true })` and overlays `review` + `adjudicated_count` onto the auto-merge report's remaining clusters.
  - Non-silent resets `reviewChecked` all true, `groupPicks` to suggested canonical per group, and clears `selectedGroupIds`. Silent refresh preserves existing `reviewChecked` for surviving pairs (defaults true for newly seen ones), `groupPicks` (defaults canonical for new groups), and intersects `selectedGroupIds` with current clusters.
- **Simple branch:** computed from `report.clusters` and `familySummary` (fetched separately via `fetchFamilySuggestions(100)` on mount + `summarizeFamilyHints`). Known stale copy: `autoNote` banner text hardcodes `rule: >5 docs, >70% on survivor` even though request sent `minDocsExclusive: 3`.
- **Laptop branch:** group sort persisted under `kg-duplicates-group-sort` (`loadJSON`/`saveJSON` — note this key is *not* principal-scoped, it's a view preference, and syncs via preference layer only under its plain key; `sortClusters` pure stable sort with documented tie-breaks). Batch group run (`runSelectedGroupsBatch`) loops sequentially over `selectedClusters`, calls `uniteKgEntities` per group with survivor pick and `plainLabel` survivor label as `display_name`, tracks `groupsDone`/`failed`/`allUndoPairs`, shows `batchProgress` string, refreshes via `loadPreview()` (note: this post-action `loadPreview()` also runs auto-unite once more to reload — normal for non-silent `loadPreview`), and shows combined `UndoRecord` toast. Undo (`handleUndo`) splits each recorded pair ignoring already-split errors, restores `previousDisplayNames` for touched canonicals, reloads, and shows status note.
  - Bulk pair decisions call `bulkMergeDecisions` (up to 100 items — UI doesn't slice `report.review` beyond that limit, so if review exceeds 100 selected items API returns 422 and `errorMessage` is shown). `handleBulk` shows Undo only when `action === "approve" && result.approved > 0` (pairs array takes `selected.slice(0, result.approved)`); reject sets `statusNote` and hides undo toast.
- **Phone branch (`isPhone`):**
  - `phoneSec` `"groups" | "pairs"`, wrap-around index modulo list length (`deckIdx % sortedClusters.length`, `pairIdx % review.length`).
  - Groups: survivor radio in `groupPicks`, editable name state `phoneName`/`phoneNameEdited` (un-edited default `plainLabel(curSurvItem.label)`), **Unite** calls `executeUnite` directly (not modal); `Skip ›` advances `deckIdx` and resets rename state.
  - Pairs: `pairSurvOverrides` keyed by `canonical:alias` for **Swap**; **Approve** executes `executeUnite` with `bestPlainDisplayLabel` of pair labels; **Reject** calls `rejectSinglePair` (bulk reject of 1 item); **Rename & merge…** opens modal via `openModalForSuggestion` (which passes `s.canonical_id` as preferred survivor, independent of Swap override).
  - Subscribes to schedule finish only when `mode === "advanced"` (`useEffect` depends on `mode`), so Advanced phone also silently refreshes after scheduled runs.

### `resolutionSchedule.ts` and header hairline (`App.tsx`)

- Module-level singleton state `{status, serverOffsetMs}` with `serverOffsetMs = Date.parse(server_time) - Date.now()`. `subscribeResolutionSchedule` adds listener (receiving cached state immediately if present) and starts one `setInterval(pollOnce, 2000)` when `listeners.size === 1`; removes interval when last listener unsubscribes. `pollOnce` skips when `inflight`, ignores malformed payloads (`running` not boolean), updates shared state, compares `data.last_scheduled_finished_at` to module-level `prevScheduledFinish` (first observation only initializes, so pre-existing timestamp at page load does not trigger a redundant refresh), calls `onUpdate` on all listeners then `onScheduledFinish` callbacks if changed, and swallows errors keeping last state.
- `buildDuplicatesProgressProps(state, nowMs)`:
  - No status → `frac: 0`, dim amber `BURNDOWN_DIM_COLOR` (`color-mix(in srgb, var(--warning) 38%, transparent)`), tooltip `Checking auto-merge schedule…`.
  - `!status.enabled || !status.next_run_at` → `frac: 0`, tooltip `Automatic merge paused or disabled`.
  - `intervalMs = max(5_000, (status.interval_seconds || 60) * 1000)`; `remainingMs = nextMs - (nowMs + serverOffsetMs)`; `frac` clamped 0..1 (`remainingMs / intervalMs`); `remainS = ceil(remainingMs/1000)` (min 0).
  - `tooltip` when `status.running`: `Auto-merge running now · next countdown after finish · interval <label>` (note `frac` is still computed from remaining vs next run, typically 0 once overdue); else `remainS > 0` → `Next auto-merge in ${remainS}s · interval <label>`; else `Auto-merge call starting…`. `intervalLabel` formats whole minutes as `N min`, otherwise rounded seconds `N s`.
- `App.tsx` `onDuplicates` requires `view === "graph" && openDoc === null && kgInnerFromHash() === "duplicates"`. Only then does it subscribe and run a `useInterval` 1 s clock tick and render `<HairlineProgress className="header-edge header-edge-right" testId="app-header-progress" .../>` in header. `.ph-track.header-edge-right` has `justify-content: flex-end`, and `.ph-line` width is `pct%`, so the bar shrinks from the left toward the right edge (right-anchored right-to-left burndown). Overview explicitly has no top auto-merge bar (`#1313` comment in `App.tsx`).

### Family hints domain, storage, and UI

- **Storage:**
  - `kg_family_focus` (migration `0066`): `PRIMARY KEY (tenant_id, id)`, unique index on `(tenant_id, lower(label))`, partial index on `(tenant_id, entity_id)`. Columns `label`, nullable `entity_id`, `actor`, `created_at`. **Tenant-scoped, not user-scoped.** Migration `0066` also ran `DELETE FROM kg_family_dismissal` once on upgrade to clear pre-focus dismissals.
  - `kg_family_dismissal` (migration `0051`): stores `(tenant_id, pair_key)` with `pair_key = family_pair_key(a,b)` = sorted ids joined by `|`, `ON CONFLICT DO NOTHING`. `dismiss_family_pair` and `list_shared_surname_groups` use this pair key (order-independent).
- **Shared-surname query (`repositories.py` `list_shared_surname_groups`):**
  - Canonical-only persons (`_KG_CANONICAL_ONLY`), `metadata->>'family_name' <> ''`, surname `lower(...)` appearing in `HAVING count(*) > 1` among canonical persons, ordered by `_fam, normalized_value`.
  - Computes all unordered member pairs; `hidden` = pairs in `_related_person_pairs` (`RELATED_TO` edges with `COALESCE(metadata->>'source','') = 'manual_family'` touching two candidate member ids) **union** `dismissed_family_pairs` (all dismissals for tenant). Because all member ids of a group are passed, matching is by sorted `family_pair_key`.
  - Skips groups where `len(hidden) == len(pairs)` (all resolved); otherwise emits `KgSurnameGroup(family_name, members, hidden_pairs)` up to `limit`.
- **Router `GET /family-suggestions` (`entities.py`):**
  - Reads `kg.list_family_focus(tid)`. If empty → `list_shared_surname_groups(tid, limit=limit)`.
  - If non-empty → builds `resolved` map `{entry.id: [ent.id]}` for linked entries via `kg.get_entity` (which follows canonical merge chains to survivor id), fetches up to **500** raw groups, runs `apply_focus_filter`, and slices to `limit` (default 100, range 1–500).
  - Note: `list_shared_surname_groups` itself already excludes `hidden_pairs` in the UI's pair filter and marks them; `apply_focus_filter` also skips `hidden_pairs` when building `focus_pairs`.
- **Focus CRUD endpoints:**
  - `GET /family-focus` (any role), `POST /family-focus` (editor+, 201; `FamilyFocusBody` label 1–120 chars + optional `entity_id`; trims label, 400 blank, 404 unknown entity, 400 non-`PERSON` entity; `kg.add_family_focus` computes deterministic id `uuid5(NAMESPACE_URL, "family-focus:{tid}:{label.lower()}")`, checks existing row by `entity_id` and `lower(label)` to update/reuse rather than duplicate, writes `entity.family_focus_added` audit).
  - `DELETE /family-focus/{focus_id}` (editor+, 204; 404 if not removed; `entity.family_focus_removed` audit). No `ON DELETE` FK from `entity_id` to `kg_entities` (stored as text column); linked id resolution uses `get_entity`.
  - `POST /family-suggestions/confirm` (editor+, 201): rejects self (400), unknown (404), non-person (400); sorts `src_id, dst_id` for one symmetric `RELATED_TO` edge id, `metadata={"source": "manual_family"}`, one `KgEdgeProvenance` row with sentinel `document_id="manual"` and evidence string naming the two normalized values; `kg.add_edges` (repo dedups provenance/idempotency by deterministic edge & provenance shape); records `entity.related` audit and returns stored edge from `edges_for_entity`.
  - `POST /family-suggestions/dismiss` (editor+, 204): 400 self, stores sorted `family_pair_key`, `entity.family_dismissed` audit; idempotent; asserts no edge.
- **Matching (`family_focus.py`):**
  - `fold_person_tokens`: `fold_search_text` (lowercase, `ß→ss`, single-char diacritic map — note `ü→u`, not `ue` expansion) → regex `[a-z0-9]+` minus `_TITLES`.
  - `_token_match(f, c)`: exact equality; or `len(f) == 1 and c.startswith(f)` (focus initial only); or `min(len(f), len(c)) >= 6` with Levenshtein `_edit_within` limit `1` when `min(len) < 7` (i.e. length 6) and `2` when `>= 7`.
  - `name_matches_focus`: `f_set == c_set or f_set.issubset(c_set)`, or (`len(c_tokens) >= 2 and c_set.issubset(f_set)`), or `_tokens_cover` (sorts focus tokens longest-first, greedily matches each against remaining candidate tokens — exact loop before fuzzy loop for that token).
  - `focus_matches_entity`: non-`PERSON` always false; linked `entry.entity_id` matches only `entity.id == entry.entity_id` or `entity.id in resolved_ids` (never label fallback); unlinked calls `name_matches_focus` on `[display_name, normalized_value]`.
  - `apply_focus_filter`: returns deep-copied groups unchanged when focus empty; otherwise builds unordered pairs of group members excluding `hidden_pairs`, keeps pairs where any focus entry matches either endpoint, sets `focus_pairs` on a copy, and drops groups with zero kept pairs.
- **`KgFamilyHintsPanel.tsx`:**
  - Fetches `fetchFamilySuggestions(100)` and `fetchFamilyFocus()` on mount (focus load failure leaves empty focus box usable without crashing hints). `familyView` filters `familyGroups` by `focus_pairs` (if present), server `hidden_pairs`, and local `dismissedPairKeys`. `applyFreshGroups` replaces groups and **resets** `dismissedPairKeys`, `confirmedPairKeys`, `familyErrorKey` — called after add/remove focus, Rescan, and Same-person unite/undo refetch.
  - Local `focusSuggestions` effect: 200 ms timeout → `fetchKgNodes({ type: "PERSON", q, limit: 6 })`; UI also filters suggestions already present by `entity_id` or case-insensitive display name.
  - `handleConfirmFamily`: sets `confirmingPairKey`, awaits `confirmFamilyRelation`, adds key to `confirmedPairKeys` (`justConfirmedKeyRef` moves keyboard focus to **View in graph** button), error → `familyErrorKey` displayed inline. Confirmed row renders `✓ Related — confirmed` and `View in graph` (passes `a`, first sorted-by-display member of pair, to `onViewInGraph`).
  - `handleDismissFamily`: optimistic add to `dismissedPairKeys`, `dismissFamilyPair(...).catch(() => {})` (fire-and-forget; failure keeps local hide until next refresh).
  - `handleUniteCompleted` (from `UniteEntitiesModal`): removes merged-away ids from `familyGroups` members and drops groups `<2`, builds `undoState` (`prevName` = survivor item's `prevDisplayName`), shows `ActionToast` (`durationMs=5000`, `pauseOnHover`, `showDrain`), then tries `fetchFamilySuggestions(100)` with catch ignored (optimistic removal already applied). `handleUndoUnite` splits each alias id (try/catch continue), best-effort `renameEntity(survivorId, prevName)` when `prevName !== null`, closes toast, and refetches groups.
  - `handleRescan`: guards concurrent call, `setRescanning(true)`, fetches suggestions, `applyFreshGroups`, counts undecided pairs via `countUndecidedPairs` (respects `hidden_pairs` and `focus_pairs`), sets `Rescanned from current graph — N pair(s) to review.` or error text, finally `setRescanning(false)`. Button disabled on `rescanning || familyLoading`.
  - Simple branch renders before focus box and before triage list — `summarizeFamilyHints` in `duplicatesStats.ts` counts pairs excluding `hidden_pairs` and restricted by `focus_pairs`; its `people` count adds all members of groups with undecided pairs when `focus_pairs` is absent, vs only `groupPeople` (people in undecided pairs) when `focus_pairs` is set.

---

## 7. Favorites architecture after #1371

Two distinct mechanisms coexist. The key post-#1371 invariant: **all single-document stars are backed by one server table and one client cache**, while **chat answer buckets remain preference-synced multi-document groups**. The old single-document helper in `chatBucketPrefs.ts` (`toggleDocumentFavorite` / `isDocumentStarred`, which stored a one-doc bucket under `key = docId`) is **no longer called by any production UI component** — only its unit tests still import it.

### Unified server store for single-document favorites

- **Table:** `user_document_favorites` (migration `0077_user_document_favorites.sql`):
  - Columns `tenant_id text`, `user_id text` (holds the **principal** string), `document_id text REFERENCES documents(id) ON DELETE CASCADE`, `created_at timestamptz default now()`.
  - `PRIMARY KEY (tenant_id, user_id, document_id)` and index `(tenant_id, user_id, created_at DESC)`.
  - FK on `document_id` + `ON DELETE CASCADE` guarantees deleting a document automatically removes its favorite rows; cross-tenant star writes are prevented in SQL below (and `documents.id` is globally unique).
- **Principal resolution:** routers pass `memory_principal(tenant)` (`dependencies.py`):
  - `tenant.user_id` when present (named users, including user-bound API tokens);
  - else `token:{tenant.token_id}` when `token_id` is set and `via != "static"` (standalone DB API tokens);
  - else `tenant.tenant_id` (static operator callers).
- **Port & adapters:** `DocumentFavoriteRepository` protocol in `contracts/doktok_contracts/ports.py`. Production adapter `PostgresDocumentFavoriteRepository` (`storage/postgres/doktok_storage_postgres/document_favorites.py`); `InMemoryDocumentFavoriteRepository` (`core/doktok_core/documents/favorites_inmemory.py`) when in-memory repositories are used (`get_document_favorite_repository` in `dependencies.py`).
  - `set_favorites(tenant_id, user_id, document_ids, favorite)`: dedupes non-empty ids in one transaction. For `favorite=True`, `INSERT ... SELECT %s, %s, d.id FROM documents d WHERE d.tenant_id=%s AND d.id = ANY(%s) ON CONFLICT DO NOTHING` — only existing documents of that tenant are inserted, idempotent. For `False`, `DELETE` scoped by `(tenant_id, user_id, document_id = ANY(...))`. Returns `max(0, cur.rowcount or 0)`.
  - `list_favorite_ids`: `ORDER BY created_at DESC, document_id ASC`.
  - `favorite_ids_for_documents`: batch `IN` filter for `DocumentPage.favorites` list in document list responses (`documents.py` list endpoint returns sorted matching ids per page).
- **Endpoints (`routers/documents.py`, prefix `/api/v1/documents`):**
  - `GET /favorites/ids` → `FavoriteIdsResponse{document_ids: [...]}`.
  - `GET /favorites` → `FavoriteDocumentsPage{items, total}`; query `limit` 1–1000 default 200, `offset` ≥0; `total = len(ids)`; slices page ids, `repo.get_many` batch-loads, reorders items to match `page_ids` order and fills `metadata.size_bytes` via `_size_bytes_for_list` when missing/different.
  - `POST /favorites:bulk` → `BulkFavoriteUpdate{document_ids: 1..500 items, favorite: bool}` → `{"updated": n}`.
  - Static `/favorites/ids` and `/favorites` are declared **above** `/{document_id}` so they never match a document id.
  - RBAC: `documents.router` is included with `editor_writes` in `main.py` → GET endpoints allowed for viewers; `POST /favorites:bulk` returns **403** for viewers (`make_write_guard(Role.EDITOR)`). `preferences.router` is deliberately included **without** `editor_writes` (self-scoped personal prefs).

### Client document-favorites cache (`apps/ui/src/documentFavorites.ts`)

- Module cache: `cacheScope` = `"${tenant_id}:${user.id}"` derived from `currentUser()` (with `"default"` / `"anon"` fallbacks), `cacheIds` Set, `cacheAt` timestamp, `inflight` shared Promise, `TTL_MS = 15_000`.
- `ensureScope()` resets ids/timestamp/inflight whenever the session `(tenant_id, user.id)` key changes. (For a userless static operator session, client cache scope ends in `anon` while server principal is `tenant_id` — still consistent because server answers come from the caller's actual principal.)
- `loadFavoriteDocIds(force = false)`: returns cached copy when fresh (<15 s) unless forced; otherwise shares `inflight` promise, records `reqScope` before fetch, applies response only if `cacheScope === reqScope` still holds (protects against account-switch race), updates `cacheAt` and dispatches `CustomEvent("doktok:doc-favorites-changed")` **only if the set changed** (`sameSet`).
- `applyLocalFavoriteChange(ids, favorite)`: mutates a copy of the set, updates `cacheAt`, dispatches event with `{ids, favorite}` detail.
- `writeDocumentFavorites(ids, favorite)`: dedupes/filters ids, loops in slices of **500** calling `bulkUpdateDocumentFavorites`, and calls `applyLocalFavoriteChange` **after all chunks succeed** (throws on failure without mutating shared cache itself — callers decide optimistic behavior and rollback).
- Subscribers attach `window` listener for `DOC_FAVORITES_EVENT`; this is an **in-tab** event bus (not cross-tab `BroadcastChannel`).

**Consumers after #1371:**
- `DocumentsPanel.tsx`:
  - Seeds `state.favorites` from list page `page.favorites` (`documents.py` server store). `runFavoriteChunks` sends 500-id chunks of `bulkUpdateDocumentFavorites` and calls `applyLocalFavoriteChange` per chunk; `subscribeDocumentFavorites` updates `state.favorites` when `detail?.ids?.length` is present.
  - `toggleOneFavorite` (tile star): awaits write then updates state and shows toast `Added to favorites` / `Removed from favorites` with Undo re-running the inverse chunk write. Tile buttons render in both laptop (`doc-tile-fav-laptop`) and phone (`doc-tile-fav-btn`) thumbnail cards; list column and non-phone card render a read-only `★` indicator when `favorite` is true.
  - `applyBulkFavoritesSimple` (Simple selection banner **Favorite**): `nextVal = !ids.every(id => state.favorites.has(id))`, tracks `prevTrue`/`prevFalse`, `setBulkProgress` label `Adding favorites` / `Removing favorites`, Undo restores both sets (`prevTrue` starred, `prevFalse` unstarred) with `favUndoBusy` state on `ActionToast` (default 5 s). Wired only into `belowControls` when `mode === "simple"`.
- `DocumentDetail.tsx`:
  - Loads `loadFavoriteDocIds(true)` on document id mount and subscribes to `subscribeDocumentFavorites` (calling `loadFavoriteDocIds(false)` on events). Guards initial load with `favOpSeq` sequence counter incremented on user toggle.
  - `toggleFavoriteStar` optimistically sets local star and calls `applyLocalFavoriteChange([id], next)`, then `writeDocumentFavorites([id], next)`; catch reverts both star and cache and sets `favError`.
- `FavoritesPanel.tsx`:
  - `fetchFavoriteDocuments({ limit: 500 })` on mount and whenever `docFavsRetry` changes; `subscribeDocumentFavorites` bumps `docFavsRetry` on **any** document-favorites event.
  - `handleUnstarDoc`: saves `prev = docFavs`, optimistically filters `docFavs`, calls `writeDocumentFavorites([d.id], false)` → on success `showUndoToast("Removed ... from favorites", () => void writeDocumentFavorites([d.id], true).catch(...))` (Undo re-stars on server, dispatches local change event, which triggers Favorites refetch). On failure restores `prev`, bumps retry to refetch, and sets error toast.
  - Renders `Documents` section only when `docFavsFiltered.length > 0`, then bucket content if `list.length > 0`; global empty placeholder only when both empty and not loading/error. Header count is `list.length + docFavs.length` (so while a search filter is active, `list` is filtered buckets while `docFavs` is unfiltered loaded documents — a minor UI quirk in count vs filter).

---

## 8. Chat bucket store and race-safe preference sync

### `chatBucketPrefs.ts` — local-first per-principal state

- State shape: `{ good: Record<string, boolean>, notGood: Record<string, boolean>, favorites: FavoriteBucket[] }` where `FavoriteBucket` is `{ key, title, docIds, description?, good, createdAt }`.
- Browser storage key: `scopedLocalStorageKey("doktok.favorites.v3", tenant_id, user.id)` → `doktok.favorites.v3.<encodeURIComponent(tid)>.<encodeURIComponent(uid)>` (`userScope.ts` `scopedUserKey`). `user.id` for operator sessions without user object falls back to `"anon"` locally; server `preference_subject` for those operator callers is `tenant_id`. For all normal named-user and token-bound sessions, client principal `user.id` and server `preference_subject`/`memory_principal` are the same user id.
- `writeState` saves via `saveJSON(scopedKey, state)` (which triggers both `localStorage` write and preference mirror once sync is active) and dispatches `doktok:bucket-prefs-changed`. `subscribeBucketPrefs` subscribes to both that custom event and browser `storage` (cross-tab same-browser updates).
- `sanitizeState` drops non-object items, non-string or duplicate keys, non-array `docIds`, keeps string doc ids, defaults missing title to `key` and missing `createdAt` to `Date.now()`, and keeps only boolean rating values.
- `ensureMigrated()` (guarded by `${scopedKey}.migrated` in `localStorage`):
  - Merges current `base` + `prevV2` (`doktok.favorites.v2.<tid>.<uid>`) favorites without duplicate keys (base wins); merges legacy tenant `v1` (`doktok.chat.buckets.v1.<tid>`) **only** when `prevV2Raw === null && legacyV1Raw !== null && currentUser() === null` (operator session with no prior per-user v2 — avoids cross-user bleed).
  - Merges `good`/`notGood` maps with `base` winning; saves if any legacy/source data existed and sets per-principal flag to `"1"`.
- Key/upsert semantics:
  - `bucketKeyForDocs(docIds)` = sorted `docIds.join("|")`. Both Simple `DocumentBucket` and `AdvancedChatFavorite` pass `allIds` (all source rows from citations, not just selected kept ids) as `key`, and pass `ordered`/`orderedIds` (kept selection in source order) as `docIds`.
  - `saveFavoriteFromChat` upserts by key: existing entry keeps `createdAt` and `good` while replacing `title` (`input.title.trim() || key`), deduped `docIds`, and `description` (trimmed, omitted when empty); new entry prepends with `createdAt = Date.now()` and `good = Boolean(s.good[key])`.
  - `renameFavoriteBucket` ignores blank trimmed titles. `updateFavoriteBucketDescription` trims and removes key when empty. `updateFavoriteBucketDocs` dedupes ids. `addDocsToFavoriteBucket` appends only unseen ids and returns added ids.
  - `removeFavoriteBucket` returns `{ bucket, index }`; `restoreFavoriteBucket` reinserts a deep-ish copy at clamped `index` if key not already present (used by Favorites Undo to restore exact position and metadata).
  - `setBucketRating` sets `good[key] = (rating==="good")` and `notGood[key] = (rating==="bad")` and updates any matching favorite's `good` — mutually exclusive Good/Not good. (Ratings and favorites share one state object, so `Not good` cleanup of memories in chat is a separate service call in `DocumentBucket.tsx` — bucket prefs only record the rating.)
  - `getFavoriteBuckets` returns sorted by `createdAt` descending (newest first). Note `ensureMigrated` runs on read, so server-hydrated `localStorage` values also pass through `sanitizeState` on every read.

### `persist.ts` — synchronous `localStorage` cache + server preference mirror

- Backend store: `user_preferences` (migration `0048_user_preferences.sql`) via `routers/preferences.py` (`GET /api/v1/preferences`, `PUT /api/v1/preferences` partial merge via `set_many`, `DELETE /api/v1/preferences/{key}` idempotent). `preference_subject` is identical formula to `memory_principal` (`user_id`, else `token:<token_id>` when non-static, else `tenant_id`).
- Validation limits in `preferences.py`: `_MAX_KEYS_PER_PUT = 50`, `_MAX_TOTAL_KEYS = 300`, `_MAX_KEY_LENGTH = 120`, `_MAX_VALUE_BYTES = 64 * 1024`, `_MAX_BATCH_BYTES = 256 * 1024`, `_MAX_NESTING_DEPTH = 8`, `_RESERVED_KEY_PREFIX = "__"` (GET and PUT responses omit reserved keys). All authenticated roles including viewers can use their own preferences.
- Because `chatBucketPrefs` stores the **entire `{good, notGood, favorites}` object under one key** via `saveJSON`, edits and removals both propagate as overwrites of that single server value — no per-item delete calls needed.

`persist.ts` state machine and guards:
- Module flags: `syncEnabled` (set by `enablePrefSync()`), `hydrated` (set true only after a successful `fetchPreferences()` in `hydratePreferences()`), `pending: Record<string, unknown>`, `inFlightValues: Record<string, unknown>`, `flushTimer`, `flushLoopPromise`.
- `saveJSON(key, value)`: writes `localStorage` inside try/catch (quota/unavailable safe); queues `pending[key] = value` and schedules a **500 ms** timer **only if `syncEnabled && hydrated`**.
- `hydratePreferences()`:
  - `try`: `server = await fetchPreferences()`; for each `[key, value]`, if `key in pending || key in inFlightValues` **skip** (protects newer local edits); else `localStorage.setItem(key, JSON.stringify(value))` (per-key quota try/catch). Sets `hydrated = true`.
  - `catch`: leaves `hydrated` false — local runs local-only and never uploads unread server keys or overwrites them with defaults.
- `pushBatchNow()`:
  - Atomically swaps `batch = pending; pending = {}`; if non-empty sets `inFlightValues = { ...inFlightValues, ...batch }`.
  - `await putPreferences(batch)`; on catch `pending = { ...batch, ...pending }` (newer local edits win on same key); `finally` deletes batch keys from `inFlightValues`.
- `flushPreferencesNow(): Promise<void>`:
  - Cancels pending timer; returns `Promise.resolve()` if `!syncEnabled || !hydrated`.
  - If `flushLoopPromise` is already active, returns `flushLoopPromise.then(() => Object.keys(pending).length > 0 ? flushPreferencesNow() : undefined)` — chains follow-up batches **sequentially**, never overlapping `PUT`s, and resolves after both the current and any newly pending batch have run (or failed/re-queued).
  - Otherwise starts `flushLoopPromise = pushBatchNow().finally(() => { flushLoopPromise = null; })`. Failed `putPreferences` is caught inside `pushBatchNow`, so `flushPreferencesNow()` itself resolves cleanly after re-queueing.
- Lifecycle callers:
  - `AuthGate.tsx`: races `hydratePreferences()` against `HYDRATE_TIMEOUT_MS = 4000`; if result is `"ok"` calls `enablePrefSync()`, then sets gate mode to ready (login required check). On timeout/error, sync stays disabled for that session (local-only preferences; a later successful `hydratePreferences` inside `refreshFavoritesFromServer` sets `hydrated=true` but `syncEnabled` still false → local-only).
  - `main.tsx`: `window.addEventListener("pagehide", flushPreferencesNow)` — starts a best-effort immediate flush on tab close/navigation instead of waiting for the 500 ms debounce timer.
  - `refreshFavoritesFromServer()` (`chatBucketPrefs.ts`): `await flushPreferencesNow(); await hydratePreferences(); window.dispatchEvent(bucket-prefs-changed)`. Called on `FavoritesPanel` mount so local unsynced edits upload before pulling server state and subscribers re-read from `localStorage`.

### `FavoritesPanel.tsx` chat bucket behaviors and caching

- Bucket doc summaries: module-level `docSummaryCache` Map and `inFlightPromises` Map keyed by document id; `ensureDocSummary` fetches `fetchDocument(id)` and stores `{title, filename, ingestedAt, activatedAt, status}`; `useDocSummaries` fetches uncached ids and bumps a local revision counter on completion (failures ignored → fallback id/filename display). `thumbCacheKeyOf` combines ingested/activated/status so rotated or re-processed documents invalidate cached `<AuthImg>` thumbnails (fix from #1227).
- Derived lists:
  - `list` (buckets): filters by `search` against `f.title` or any contained document's cached title, sorts by `sort` (`name` localeCompare, `count` descending `docIds.length`, else `createdAt` descending).
  - `docFavsFiltered` (document cards): filters `docFavs` by lowercase `title` or `original_filename`; not re-sorted by bucket sort.
- Undo wiring:
  - Bucket remove (`handleUnstar`): `removeFavoriteBucket` snapshot → toast `Removed “title” from Favorites` with `restoreFavoriteBucket(snap)` on Undo. On full-page view `closePage=true` also clears `openPageKey`.
  - Doc remove from bucket (`handleRemoveDoc`): saves `prev` docIds, writes filtered list, Undo calls `updateFavoriteBucketDocs(favKey, prev)` (restores full prior list).
  - Add docs (`FavoritesAddDocsModal` `onAdd`): `addDocsToFavoriteBucket` returns added ids → toast `Added N document(s) to “title”` with Undo filtering `added` out of current bucket `docIds` (so ids removed independently meanwhile stay removed).
  - All Favorites toasts rendered through one `ActionToast` (`durationMs={5000}` default pause-on-hover; `FavoritesPanel` omits `pauseOnHover` prop → defaults true).
- Layout branches in `FavoritesPanel`:
  - `openPageFav` full-page branch renders `renderDocBody(f, !isSimple)` and description editor and Rename/Remove links.
  - Desktop master-detail (`fav-desktop-split`) renders `renderViewSwitch()` in all modes, pencil rename in all modes, Good button/`+ Add docs` only when `!isSimple`, description block in all modes, `renderDocBody(selected, !isSimple)`.
  - Mobile feed (`fav-mobile-feed`) renders all modes via CSS breakpoints (CSS hides `.fav-mobile-feed` on laptop and `.fav-desktop-split` on phone — React renders both structures on laptop main branch): groups `["Today", "Yesterday", "This week", "Earlier"]` via `groupLabel` (`<20h`, `<48h`, `<7d`), expanded rows pass `showRemove={false}` for thumbnails and offer **Open full view** and **Rename**.
  - Note because desktop and mobile DOM both render in main branch, CSS visibility controls which layout the user sees; automated tests should query visible/appropriate roles or layout classes rather than assuming only one DOM subtree exists.

### `FavoriteInlineSelector.tsx` and `DocumentBucket.tsx` details

- `AdvancedChatFavorite` (rendered in `ChatPanel.tsx` when `mode !== "simple"` and `turn.citations.length > 0`):
  - `rows = aggregateSourceRows(citations, answer)` (`favoriteCreation.ts`), `key = bucketKeyForDocs(allIds)` on all row ids.
  - `startEdit` pre-fills from `fav` if already saved (`title`, `description || plainAnswerForDescription(answer)`, `docIds`), else `cleanBucketTitle(question)`, `plainAnswerForDescription(answer)`, and `defaultKeepDocIds(rows)`.
  - `save` guards `selected.size === 0`, orders kept ids by `allIds` order, calls `saveFavoriteFromChat` with `description: descVal.trim() || plainAnswerForDescription(answer)`, and sets toast with Undo restoring `prev` via `saveFavoriteFromChat` or removing new key via `removeFavoriteBucket`.
  - `FavoriteInlineSelector` renders `Cited` and `Default` quick links only when `citedCount > 0` (when no citations exist initial selection is still top-3 `defaultKeepDocIds`, and All/None/manual toggles are available), plus `All`, `None`; Save button label `★ Save favorite ({selected.size})` disabled at 0.
- `DocumentBucket.tsx` (rendered in `ChatPanel.tsx` Simple branch when `turn.citations.length > 0`):
  - Initial `selected` = saved `fav.docIds` or `defaultKeepDocIds(srcRows)`; initial `nameDraft` = saved `fav.title` or `cleanName` (`cleanBucketTitle(question || title)`).
  - `defaultDesc()` = `plainAnswerForDescription(answer)` or best relevance snippet of first row. Initial `descDraft = defaultDesc()` (does not pre-fill from existing saved description on mount — saving without editing description when a saved bucket already has a custom description uses `descDraft`, so editing description via the bucket's **Description** textarea before Update is the way to preserve custom text; Favorites page edits descriptions directly). This is a small UI nuance worth knowing for support.
  - `Relevant (N)` tab shows `relevantRows` (explicitly cited rows; empty-state text `No explicitly cited documents in this answer — see All sources` when empty; tab still defaults to `all` when `srcRows` has no cited rows) — note initial tab logic is `srcRows.some(r => r.cited) ? "relevant" : "all"`. Only **All sources** tab shows the source checkboxes (`Tick sources to include` + `Reset to relevant` + `selected` ticking) directly above the bottom favorite bar; switching tabs preserves `selected` state.
  - `defaultKeepDocIds` in `favoriteCreation.ts`: `rows.filter(r => r.cited)` (flag or `[n]` marker found in answer via `aggregateSourceRows`), else `rows.slice(0, Math.min(3, rows.length))`. `cleanBucketTitle` strips prefixes via `QUESTION_PHRASE_PREFIX`, `CLAUSE_CUT`, citizen phrase normalization, and punctuation. Its token loop skips `INTERROGATIVES` only while `leading` is still true and skips `FILLER_TOKENS` at any position (both `continue` without clearing `leading`); `leading` becomes false on the first token that is neither a leading interrogative nor a filler word. It then keeps up to 7 words, truncates strings >56 chars at index 53 with `…` (cutting at last space when that space is after index 20), and falls back to `"Saved answer documents"` when empty.
- Legacy `toggleBucketFavorite` in `chatBucketPrefs.ts` is exported and unit-tested but unused by current chat or favorites UI components (chat components use `saveFavoriteFromChat` and `removeFavoriteBucket`).

---

## 9. Security, tenancy, and cross-cutting guarantees to preserve

- **Tenant isolation:** every KG query, edge id, node id, focus row, merge lock/advisory lock, and preference/favorite lookup filters by `tenant_id` (or `tenant_id` inside deterministic ids). Unite and bulk endpoints resolve all target nodes through `kg.get_entity(tenant_id, ...)` or SQL `d.tenant_id = %s`, never trusting client-supplied raw ids across tenants.
- **Per-principal personal resources:** document favorites (`user_document_favorites.user_id` ← `memory_principal`) and bucket preference subjects (`preference_subject`) share identical principal derivation — named user id, `token:<token_id>` for standalone non-user DB tokens, tenant id only for static operator callers. Never widen bucket favorites to tenant-wide storage or expose another principal's favorites in admin views.
- **Editor write guard vs self-service prefs:** `documents.router` and `entities.router` writes are editor+ by router-level `make_write_guard(Role.EDITOR)`; `preferences.router` intentionally omits that guard so viewers can save their own UI preferences. Never move document favorite writes into the preferences KV store — their server authorization is deliberately editor+ while their storage is a relational table.
- **Local-first model / egress:** KG NER/relation extractors resolve per tenant and obey AI-purpose model stack settings and `no_egress` egress policy. Deterministic name cleaning, matching cascade, focus matching, canonical ids, PLZ split, and auto-unite rules run **without LLM calls**. LLM adjudication is never triggered by plain viewer reads (`GET /merge-suggestions` defaults to deterministic and `adjudicate=true` is ignored for viewers).
- **Reversibility:** every merge path (manual unite, bulk approve, single merge, scheduled auto-unite, ORG exact fold, decompose fold) goes through repository `merge_entities` / `unite_entities` with lineage and alias persistence — never raw SQL deletion of alias nodes — so split/Unmerge and 5-second Undo remain sound. Direct SQL updates in `kg_hygiene` are restricted to display metadata and edge/provenance cleanup and run only under explicit `--apply`.
