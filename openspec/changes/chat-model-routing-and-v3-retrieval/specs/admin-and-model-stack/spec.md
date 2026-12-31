## ADDED Requirements

### Requirement: Quick model inheritance with decoupled default reasoning
The system SHALL keep model, endpoint and context inheritance from the main answer model when Question understanding (quick) is never explicitly saved, while default reasoning for quick-purpose execution resolves to off unless explicitly configured on the saved quick purpose or overridden per call. Saved model inheritance shown in Model Stack MUST stay unchanged.

#### Scenario: Unset quick inherits model but defaults reasoning to off
- **GIVEN** the quick purpose was never explicitly saved and the main answer purpose is configured with high reasoning
- **WHEN** a quick-purpose call runs without a per-call reasoning override
- **THEN** the call uses the main answer model with reasoning disabled
- **AND** Model Stack resolution still reports and displays the inherited main answer model and settings

#### Scenario: Explicitly saved quick reasoning is respected
- **GIVEN** an administrator explicitly saved the quick purpose with reasoning low
- **WHEN** a quick-purpose call runs without a per-call reasoning override
- **THEN** the call uses the configured quick model and honors the saved low reasoning setting

#### Scenario: Per-call override beats saved quick reasoning
- **GIVEN** the quick purpose has explicitly saved reasoning medium
- **WHEN** a caller explicitly disables reasoning for an individual call
- **THEN** that call executes with reasoning disabled while subsequent calls without override keep the saved medium setting

### Requirement: Per-call reasoning and output budget control on chat model clients
Chat model clients MUST accept optional per-call reasoning overrides and a positive maximum output token budget on blocking and streaming completions while remaining callable with prompt text alone. Disabling reasoning SHALL map to provider non-reasoning mode, an explicit effort density parameter SHALL beat boolean flags, and boolean enabling alone SHALL NOT promote a configured OpenAI none or minimal effort.

#### Scenario: Blocking OpenAI call honors reasoning disabled
- **GIVEN** an OpenAI reasoning-capable chat model configured with high reasoning effort
- **WHEN** a caller explicitly disables reasoning on a blocking completion
- **THEN** the request payload sends the model family's non-reasoning effort level rather than high and returns the completion text

#### Scenario: Ollama blocking call disables thinking for one call
- **GIVEN** an Ollama chat model configured with thinking enabled by default
- **WHEN** a caller disables reasoning on one blocking call and a later caller makes a call without override
- **THEN** the first request sends non-thinking mode and the second request keeps the configured default thinking mode

#### Scenario: Prompt-only callers remain compatible and bounded
- **GIVEN** a non-chat caller invokes a chat model with only the prompt text argument and no output budget argument
- **WHEN** the chat model completes the call
- **THEN** the call succeeds and uses a positive provider default maximum output token budget instead of an unbounded output budget

#### Scenario: Explicit think-on does not override configured off effort
- **GIVEN** an OpenAI reasoning-capable chat model whose configured reasoning effort is none or minimal
- **WHEN** a caller requests reasoning enabled on a per-call basis without supplying an explicit effort level
- **THEN** the provider preserves the configured none or minimal effort rather than promoting it to medium

### Requirement: Safe stream fallback and backoff concurrency
Chat model streams MUST preserve per-call reasoning and output-budget overrides if they fall back before producing any answer tokens and MUST never restart a non-streaming generation after partial answer tokens were already delivered to the caller. Retry backoff sleeps SHALL NOT hold the shared model-request concurrency slot, and total attempts per call MUST remain bounded.

#### Scenario: Pre-token stream fallback preserves overrides
- **GIVEN** an OpenAI streaming request with reasoning disabled and a 1024-token output budget fails before yielding any token
- **WHEN** the client falls back to a non-streaming completion
- **THEN** the fallback request uses the same reasoning-disabled override and 1024-token output budget and emits the resulting answer once

#### Scenario: Stream failure after partial answer tokens does not restart
- **GIVEN** a streaming response has already yielded partial answer text to its caller
- **WHEN** the upstream stream raises an error or closes with an error event
- **THEN** no new non-streaming generation is started, already delivered text is not repeated, and the stream error is surfaced cleanly to the caller

#### Scenario: Backoff sleep releases global request slot
- **GIVEN** the shared OpenAI request concurrency limit is 1 and a first call receives HTTP 429 requiring a backoff sleep
- **WHEN** the client sleeps before its retry
- **THEN** an independent OpenAI call can acquire the concurrency slot during that sleep and each retry attempt reacquires the slot before issuing HTTP traffic

#### Scenario: Transient stream errors retry only before tokens with a bound
- **GIVEN** an OpenAI streaming endpoint repeatedly returns HTTP 429 or HTTP 503 before emitting any token
- **WHEN** the streaming client applies its bounded retry policy
- **THEN** it retries at most the configured bounded number of times and then raises a classified rate-limit or server error without hanging or looping indefinitely

### Requirement: Truthful Reranker configuration options and execution status
Model Stack Reranker options SHALL map to executable reranking modes: explicit RRF passthrough labeled RRF (no cross-encoder rerank), local cross-encoder reranking, LLM listwise reranking, and hosted cross-encoder reranking. Selecting a model reranker MUST run that reranker or report an explicit degraded fallback with actual execution mode none, and status indicators MUST reflect real reranker readiness and execution rather than assuming success.

#### Scenario: Explicit RRF passthrough option runs no reranker model
- **GIVEN** an administrator selects RRF (no cross-encoder rerank) in the Reranker sheet and saves
- **WHEN** chat candidates are reranked
- **THEN** no cross-encoder or listwise model call runs, input order is kept, and rerank trace step detail reports execution mode none (explicit passthrough)

#### Scenario: Local Qwen cross-encoder runs from cached weights and reuses instance
- **GIVEN** Qwen3-Reranker 0.6B is selected, local scoring libraries and model weights are already cached on the backend host, and egress rules permit
- **WHEN** two consecutive chat turns rerank candidate passages
- **THEN** the local cross-encoder scores the candidates, reuses one loaded model instance across both turns, downloads no weights during the request, and step detail reports its cross-encoder mode and model

#### Scenario: Missing local reranker runtime reports degraded fallback
- **GIVEN** Qwen3-Reranker is selected but local scoring libraries or cached weights are missing on the backend host
- **WHEN** candidates are reranked and the Model Stack tile health is displayed
- **THEN** candidates keep RRF order with reported execution mode none, no weights are downloaded mid-request, and the Model Stack status and health indicator show the explicit degraded or unavailable reason rather than a healthy active cross-encoder

#### Scenario: LLM listwise option runs listwise with reasoning off
- **GIVEN** an administrator selects the LLM listwise reranker option and saves
- **WHEN** multiple candidates are reranked and the listwise call succeeds
- **THEN** the listwise prompt runs on the configured chat model with reasoning disabled and a bounded output token budget, and rerank trace step detail reports listwise model reranking

#### Scenario: Cohere reranker blocked by no-egress with 422
- **GIVEN** tenant or deployment no-egress is enabled
- **WHEN** an administrator attempts to save the Cohere cross-encoder reranker option
- **THEN** the settings save fails with HTTP 422 listing the reranker egress violation and no candidate text is sent to Cohere at runtime

#### Scenario: Cohere selected without API key reports degraded mode
- **GIVEN** Cohere cross-encoder reranking is selected, no-egress is off, and no Cohere API key is configured
- **WHEN** Model Stack status is read and chat reranking executes
- **THEN** Model Stack shows a missing-key reason rather than healthy cross-encoder status and chat keeps RRF order with reported execution mode none and explicit missing-key reason

### Requirement: Persistent HTTP pooling and context budget guardrails for chat models
Chat model HTTP clients MUST reuse persistent pooled connections across requests instead of creating a fresh TCP/TLS client per call and MUST pass authentication per request so credentials are never shared across tenants. OpenAI context window budgets MUST remain client-side packing limits and MUST NOT be sent as OpenAI API context parameters, and default context budgets MUST stay at or below 256,000 tokens.

#### Scenario: Persistent client pool reused and closed cleanly
- **GIVEN** an application process handles multiple OpenAI chat calls to the same base URL
- **WHEN** HTTP transport usage is inspected across the calls
- **THEN** all calls use the shared persistent HTTP client connection pool and application shutdown cleanup closes that pool cleanly

#### Scenario: Per-request authorization prevents cross-tenant credential sharing
- **GIVEN** tenant A and tenant B have different OpenAI API keys and share the connection pool
- **WHEN** each tenant issues an OpenAI chat request
- **THEN** tenant A's request carries only tenant A's authorization header and tenant B's request carries only tenant B's authorization header with no pool-level default authorization header

#### Scenario: Context window size omitted from OpenAI payload and default below cliff
- **GIVEN** a Model Stack OpenAI model whose default context budget is 256,000 tokens
- **WHEN** an OpenAI chat or Responses payload is built for that model
- **THEN** the payload contains no context window size parameter and the model's default context budget remains at most 256,000 tokens, below the 272,000-token pricing threshold

### Requirement: Stable prompt-cache routing keys on remote chat requests
OpenAI chat requests, both streaming Responses and blocking completions, SHALL include a stable prompt-cache routing key derived from tenant scope, pipeline role and prompt template version without embedding raw question or document text in the key. Cache routing keys MUST be identical for repeat calls of the same tenant role and distinct across tenants or roles; provider cache hits are best-effort.

#### Scenario: Same tenant and role produce identical cache key
- **GIVEN** two OpenAI chat requests for the same tenant and same pipeline role but different user question text
- **WHEN** their request payloads are constructed
- **THEN** both payloads carry the same non-empty prompt-cache routing key and neither question text appears inside that key

#### Scenario: Different tenants or roles produce distinct stable keys
- **GIVEN** requests for tenant A versus tenant B or for two different pipeline roles in one tenant
- **WHEN** their OpenAI request payloads are constructed twice each
- **THEN** each distinct tenant-role pair yields its own stable key and repeated calls for the same pair reproduce the exact same key
