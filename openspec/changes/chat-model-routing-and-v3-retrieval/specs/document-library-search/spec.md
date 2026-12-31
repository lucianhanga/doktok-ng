## ADDED Requirements

### Requirement: Batched query embeddings and bounded tenant-scoped vector cache
Multi-query passage retrieval MUST embed distinct query texts in batched embedding requests rather than one embedding request per query and reuse computed query vectors within the answer turn. Query vector caches SHALL be keyed by tenant identifier and exact normalized query text, bounded in size and lifetime, and supplied to vector retrieval as precomputed vectors so a cached query is not embedded again.

#### Scenario: Multiple variants embedded in one batch
- **GIVEN** a chat turn produces six unique non-blank query variants and the query vector cache is empty
- **WHEN** multi-query passage retrieval starts
- **THEN** the query embedding provider receives one batched embedding request for the unique texts rather than six per-query requests
- **AND** each underlying vector retrieval receives its precomputed query vector without issuing another embedding request

#### Scenario: Later stage reuses vectors within the turn
- **GIVEN** the standalone query and four variants were already embedded during early retrieval in one answer turn
- **WHEN** a later retrieval stage searches overlapping variants in that same turn
- **THEN** no new embedding request is issued for those overlapping query texts and their cached vectors are reused

#### Scenario: Cache is tenant-scoped bounded and turn-lived
- **GIVEN** tenant A populated query vector cache entries during its turn
- **WHEN** tenant B embeds an identical query text or a turn exceeds the configured maximum cached query vectors
- **THEN** tenant B never reuses tenant A's tenant-keyed cache entry and cache size stays within its bound with entries discarded when the answer turn finishes

### Requirement: Turn-scoped retrieval and graph result reuse
Within one chat answer run, retrieval results for identical tenant, normalized query text and canonical filter scope SHALL be reused across pipeline stages and agent tool calls rather than re-executed, and cached broader result pools SHALL serve narrower requested limits as slices whenever the cached pool covers the requested limit. Identical graph retrievals within a turn MUST likewise be reused.

#### Scenario: Narrower limit served from cached broader pool
- **GIVEN** a query and filter scope already returned and cached a 30-passage pool during one answer turn
- **WHEN** a later stage or agent tool requests a limit of 20 for the same normalized query and canonical filter scope
- **THEN** the cached pool is sliced to its first 20 hits without executing a new retrieval search and ordering matches the cached prefix

#### Scenario: Escalation fetches only genuinely wider scopes
- **GIVEN** early retrieval cached filtered pools for query variants and a later escalation stage requests those variants plus an unfiltered relaxed standalone search
- **WHEN** the later stage gathers candidates
- **THEN** already-covered query-and-filter pools are reused and only missing or wider scopes such as the relaxed-filter search or insufficient limit are fetched before merging

#### Scenario: Identical graph retrieval not repeated
- **GIVEN** an early retrieval stage already fetched graph relationships and hits for a normalized seed text and result limit
- **WHEN** a later stage in the same answer run requests graph retrieval with the identical seed text and limit
- **THEN** the cached graph result is returned without invoking graph retrieval again

#### Scenario: Turn caches never leak across turns or threads unsafely
- **GIVEN** two answer runs execute concurrently or for different tenants or questions
- **WHEN** each turn builds its retrieval cache and worker threads query it concurrently
- **THEN** each turn uses its own thread-safe cache scope, keyed by tenant, and discards that scope at turn completion

### Requirement: Single-flight and bounded fan-out for substring scan lanes
Expensive lexical substring scans for question-answering retrieval MUST coalesce concurrent identical parameter requests into one shared in-flight database query (single-flight deduplication) and bound concurrent distinct substring scans per process rather than running an unbounded scan per variant. Cache reads MUST NOT block behind in-flight substring queries, and existing per-scan statement timeouts SHALL still apply.

#### Scenario: Concurrent identical scans share one execution
- **GIVEN** five concurrent query variants resolve to identical substring terms, filters and query parameters with a cold scan cache
- **WHEN** they request the substring lane concurrently
- **THEN** exactly one database scan executes and all five callers receive equivalent result lists

#### Scenario: Distinct scans bounded and cache hits non-blocking
- **GIVEN** a fresh cached entry exists for term set A and the maximum number of concurrent distinct substring scans are already running for other term sets
- **WHEN** a caller requests term set A from cache
- **THEN** the cached result returns immediately without waiting on running database scans, and new distinct scans never exceed the configured concurrency bound

#### Scenario: Multi-query variant execution stays bounded
- **GIVEN** multi-query search is given six unique non-empty query variants
- **WHEN** variant retrievals are dispatched
- **THEN** at most four variant retrievals execute concurrently within that multi-query call

### Requirement: Reranker scoring inputs align context and query intent
Every question-answering reranker call, including Deep, Simple cascade and the agent passage tool, SHALL score candidates wrapped with document title and summary context and a scoring query combining the standalone query with bounded primary multilingual topic phrases. Returned hits MUST carry scores on unmodified original chunk hits so displayed, cited and stored passage text never contains wrapper labels.

#### Scenario: Wrapped inputs scored and clean hits returned
- **GIVEN** candidate chunks have titles, summaries and noisy body text and a model reranker returns a new order with scores
- **WHEN** reranking completes
- **THEN** reranker scoring saw document title and summary before passage text and callers receive original unwrapped chunk hits with unchanged text and updated relevance scores

#### Scenario: Multilingual scoring query bounded
- **GIVEN** a standalone query in one language and primary search phrases in German, English or Romanian
- **WHEN** the reranker scoring query is assembled
- **THEN** it combines the standalone query with leading primary phrases within a bounded length of at most 500 characters, falling back to the standalone query alone when no phrases exist

#### Scenario: Listwise reranker sees document context too
- **GIVEN** LLM listwise reranking is selected and candidates have document titles or summaries
- **WHEN** the listwise prompt is formatted
- **THEN** each numbered candidate passage includes bounded document title and summary context alongside its text rather than body text alone

### Requirement: Post-gate candidate order diversifies when unreranked
When document-level gating keeps chunks from multiple documents and no cross-encoder reranker scores and reorders those candidates, the resulting candidate list SHALL be ordered round-robin with one chunk per surviving document in gate rank order before second or third chunks per document. Cross-encoder reranked order MUST remain unchanged when cross-encoder scoring actually ran.

#### Scenario: Passthrough after doc gate interleaves across documents
- **GIVEN** document gating kept at least three documents with up to three candidate chunks each and reranking runs in explicit RRF or degraded passthrough mode
- **WHEN** the post-gate candidate pool is ordered for composition or packing
- **THEN** the first three candidates come from three distinct surviving documents in gate rank order before any second chunk from an already-represented document, subject to chunk availability

#### Scenario: Active cross-encoder order is preserved
- **GIVEN** document gating kept multiple documents and an active cross-encoder reranker actually scored candidates with relevance scores
- **WHEN** the final reranked top-k pool is produced
- **THEN** candidates follow cross-encoder score order rather than forced round-robin interleaving

### Requirement: Document gate verdicts reused within a turn
Within a single chat answer turn, document-level gate verdicts SHALL be cached by normalized scoring query and candidate document identifiers and reused by later pipeline stages or repeated agent passage-tool calls when candidate document identifiers are unchanged or a subset of an already-gated set for the same query. New document identifiers or a changed query MUST run a fresh gate once per distinct set.

#### Scenario: Repeated passage-tool calls skip repeated gate model call
- **GIVEN** the first agent passage-tool call in a turn already ran document gating on a set of 12 candidate documents
- **WHEN** a second passage-tool call in the same turn gathers the same 12 candidate documents under the same normalized query
- **THEN** cached gate verdicts and document scores are applied with zero new document-gate model calls

#### Scenario: Subset of gated documents reuses cached scores
- **GIVEN** an earlier document gate for one query scored documents A, B and C
- **WHEN** a later tool call in the same turn presents a candidate pool containing only documents A and B for that same query
- **THEN** cached per-document scores filter and rank A and B without a new model call, and fail-open behavior still returns the original pool when no applicable cached verdict exists

#### Scenario: Gate cache isolated by turn and query
- **GIVEN** two different chat turns or two different normalized queries in one turn involve overlapping document sets
- **WHEN** document gating runs for the second turn or second query
- **THEN** cached verdicts from the other turn or other query are not applied and a fresh gate runs

### Requirement: Title or summary changes requeue chunk embeddings at current version
Whenever a document's stored title or summary value changes after commit, including manual rename, reset-to-auto and subsequent automatic metadata updates, the system MUST mark that document's chunk-embedding feature pending at its current feature version for background reconciliation without bumping the version number. Unchanged values MUST NOT trigger re-embedding, and chunk embedding itself MUST NOT modify title or summary.

#### Scenario: Manual rename requeues embeddings after commit
- **GIVEN** an active document has a completed chunk-embedding feature at the current version
- **WHEN** an editor renames the document to a different non-empty title and the rename commits
- **THEN** the chunk-embedding feature entry returns to claimable pending status with attempts reset and the exact same feature version so background reconciliation re-embeds with the new title

#### Scenario: Unchanged title value does not requeue
- **GIVEN** a document already stores a title
- **WHEN** a rename request submits the identical trimmed title so the stored value does not change
- **THEN** the chunk-embedding feature remains completed and no re-embedding is scheduled

#### Scenario: Metadata updates requeue only on real title or summary change
- **GIVEN** background document metadata extraction updates a document's metadata
- **WHEN** the stored title or summary after the update differs from before the update
- **THEN** the chunk-embedding feature is marked pending at its unchanged feature version, and if neither value changed the feature remains completed without a new embedding run

#### Scenario: Running embedding row deferred without concurrent writer
- **GIVEN** a document's chunk-embedding feature is currently running when its title changes and immediate reset refuses running rows
- **WHEN** post-commit invalidation handles the refusal
- **THEN** bounded deferred requeue attempts wait for the current run to finish before resetting to pending so a later run reads the latest committed title or summary without launching a concurrent writer

#### Scenario: Invalidation scoped to owning tenant
- **GIVEN** a document owned by tenant A undergoes a title or summary update
- **WHEN** chunk-embedding invalidation is requested
- **THEN** only feature entries under tenant A and that document identifier are marked pending and no other tenant's entries change

### Requirement: Configurable vector similarity floor before candidate truncation
Question-answering vector candidate selection SHALL apply a configurable minimum cosine similarity bound before truncating the vector candidate pool to its size limit, using a conservative default validated by the retrieval benchmark. When no vector candidates meet the bound, retrieval MUST proceed cleanly with its non-vector candidate lanes rather than filling the pool with below-threshold neighbors.

#### Scenario: Below-threshold neighbors excluded before pool limit
- **GIVEN** a configured minimum cosine similarity bound and nearest vector rows that include candidates both above and below that bound
- **WHEN** vector candidates for passage retrieval are selected
- **THEN** only rows meeting or exceeding the minimum cosine similarity are eligible and the pool is filled up to its size cap only from qualifying rows

#### Scenario: Zero qualifying vectors falls back to other lanes
- **GIVEN** a query for which no vector rows meet the minimum cosine similarity bound but lexical text lanes find matching passages
- **WHEN** multi-lane passage retrieval fuses candidates
- **THEN** the vector lane contributes zero below-threshold passages and fused results come from lexical and other enabled lanes with normal filters and per-document caps applied

#### Scenario: Configured bound changes candidate filtering
- **GIVEN** a deployment supplies a valid configured minimum cosine similarity value within the documented range
- **WHEN** the passage retriever is built and serves vector queries
- **THEN** the vector lane applies that configured bound rather than ignoring it or using an uncalibrated hardcoded cutoff

### Requirement: Retrieval benchmark scores packed candidate pools against baselines
The retrieval benchmark SHALL score a stratified golden corpus of at least 40 curated cases spanning body-versus-title, person identity, DE/EN/RO cross-lingual and recency strata on the actual fused, gated and reranked candidate pool passed to answer composition. It SHALL report recall@k, mean reciprocal rank, citation precision and citation recall, and MUST fail when retrieval recall or citation precision drops below recorded baselines.

#### Scenario: Metrics computed on composed candidate pool
- **GIVEN** a golden case with expected source documents and known relevant passages
- **WHEN** the benchmark evaluates the candidate pool handed to answer composition
- **THEN** metrics are computed on that packed and reranked candidate set rather than a separate standalone retriever query and the report includes recall@k, mean reciprocal rank, citation precision and citation recall overall and per stratum

#### Scenario: Baseline regression fails the benchmark
- **GIVEN** committed baseline thresholds for retrieval recall and citation precision
- **WHEN** a candidate configuration scores below either threshold
- **THEN** the benchmark exits with non-zero status and prints per-case metric differences against the recorded baseline

#### Scenario: Dataset size and strata validated before scoring
- **GIVEN** a candidate golden dataset file is loaded
- **WHEN** benchmark input validation runs
- **THEN** a dataset with fewer than 40 cases or missing any required stratum is rejected with a clear error before metric scoring

#### Scenario: Offline benchmark run is deterministic
- **GIVEN** the committed golden corpus, baseline file and deterministic offline evaluation mode
- **WHEN** the benchmark runner command is executed locally or in CI without external model credentials
- **THEN** it completes without external model network calls and produces identical metrics and pass or fail outcome on repeated runs
