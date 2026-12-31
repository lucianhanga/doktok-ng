## MODIFIED Requirements

### Requirement: Background learning quality and queue guardrails
Background learning SHALL run only for non-failed, non-stopped answers outside Incognito when learning is enabled and no explicit-save command was stored, with grounded=true, cited in-range document evidence and passed grounding gates. Memory-shortcut, SQL-shortcut, unverified-fallback and refusal turns are skipped, as are turns with question or answer under 12 characters. It uses 2 workers, 16 queued slots and at most 5 active auto items per turn, and discards noise.

#### Scenario: Low-quality topic summaries filtered out
- **GIVEN** background extraction proposes items starting with "User is interested in" or shorter than 10 or longer than 400 characters
- **WHEN** the post-extraction quality filter runs
- **THEN** those items are deleted immediately and never persist, while surviving items receive classified categories

#### Scenario: Short or refusal turns skipped
- **WHEN** a turn has a question under 12 characters, an answer under 12 characters, or a recognized localized refusal answer
- **THEN** no background extraction call is made

#### Scenario: Full learning queue drops non-blockingly
- **GIVEN** all 16 background learning slots are occupied
- **WHEN** another completed turn requests learning
- **THEN** the new learning task is skipped immediately without blocking the response and a queue-full warning is recorded in the status tracker

#### Scenario: Turn suppression during background run
- **GIVEN** a turn's background extraction starts while not suppressed and the user marks Not good before extraction finishes
- **WHEN** extraction completes
- **THEN** items saved by that run are deleted because suppression is re-checked in the database after saving, and non-suppressed stored items carry a message-derived turn key and source message link

#### Scenario: Verified document-grounded answer eligible for learning
- **GIVEN** learning enabled, Incognito off, and a turn that saved no explicit memory
- **WHEN** the answer completes with grounded=true, at least one cited in-range document passage and all deterministic grounding gates passed
- **THEN** background learning is scheduled on the bounded pool and its surviving stored items are tagged with the turn key and source message reference

#### Scenario: Memory shortcut answers never enter learning
- **GIVEN** an answer produced by the direct memory-only shortcut with zero document citations and non-empty recalled memories
- **WHEN** the turn completes with non-refusal text of at least 12 characters and grounded=true under the memory-only basis
- **THEN** no background learning task is scheduled and no extraction model call runs

#### Scenario: SQL shortcut answers never enter learning
- **GIVEN** an answer produced by an exact count, list, extremum, group-count or money SQL shortcut with grounded=true
- **WHEN** the turn finishes and is persisted
- **THEN** no background learning task is scheduled for that turn

#### Scenario: Unverified fallback and aborted turns never enter learning
- **GIVEN** an unverified fallback draft with grounded=false, or a turn stopped or failed mid-stream
- **WHEN** the turn ends with non-refusal text of at least 12 characters
- **THEN** background learning is never scheduled for that text

#### Scenario: Per-turn cap enforced on active persisted items
- **GIVEN** background extraction persists 8 quality-passing auto-learned items for one turn
- **WHEN** post-extraction filtering and cap enforcement finish
- **THEN** at most 5 auto-learned items from that turn remain active in the memory store and recall, and the excess items are deleted with redacted history cleanup rather than left silently active

### Requirement: Per-turn memory feedback and suppression
The system SHALL bind turn saves and suppression to the canonical assistant message identity and the caller's principal, persisting suppression in the database so it survives restart and applies across workers. Endpoints SHALL list a turn's saved items, suppress a turn and delete its tagged items (plus turn explicit saves supplied for feedback), and lift suppression. Auto-learned items SHALL carry a message-derived turn key and source message reference.

#### Scenario: Turn saves endpoint returns matching items
- **GIVEN** two assistant messages in the caller's thread, including two with identical question and answer text, whose learned items carry their respective message links
- **WHEN** the caller queries turn saves for one assistant message identity
- **THEN** only items in that caller's own pool linked to that specific message (up to 20) are returned, and other turns' or other users' items are excluded

#### Scenario: Forget-turn deletes turn items and records reason
- **WHEN** forget-turn is called for one assistant message identity and its supplied turn explicit-save identifiers
- **THEN** that message is marked suppressed durably for the caller's principal, the owned auto items tagged to that message and the verified owned supplied explicit items are deleted together and returned as full snapshots, and an audit event records reason chat_not_good with turn key and count but no memory text

#### Scenario: Unsuppress-turn re-enables learning for pair
- **WHEN** unsuppress-turn is called after a turn was suppressed, naming that assistant message identity
- **THEN** the durable suppression record for that principal and message is removed so subsequent learning runs for that message are no longer blocked, and suppression for other messages is unchanged

#### Scenario: Suppression survives restart and applies across workers
- **GIVEN** a turn suppression committed to the database and a cleared or fresh process-local status cache
- **WHEN** a background learning worker in any process checks that turn before extraction or after saving
- **THEN** the suppression is observed from the database and no auto-learned items remain active for that suppressed message

#### Scenario: Suppression and forget isolated per principal
- **GIVEN** two different users in the same tenant with separate memory pools
- **WHEN** user A marks one of their assistant messages Not good and user B later runs learning on a question with identical text
- **THEN** only user A's message suppression and user A's items are affected, user B learns normally, and user B cannot delete or list user A's turn items through feedback endpoints

#### Scenario: Identical answers in one thread tracked separately
- **GIVEN** two assistant messages in the same thread with identical question and answer text and separate message IDs
- **WHEN** the user marks only the second message Not good
- **THEN** only items learned from the second message are deleted and suppressed while items learned from the first message stay active

## ADDED Requirements

### Requirement: Turn feedback restore with original provenance
Restoring a forgotten turn SHALL re-create its removed items from the deleted snapshots or stored restore record with original category, auto or explicit origin, turn key and source message link, returning the restored records with new identifiers. Restore SHALL be idempotent per forget operation and atomically lift that message's suppression so restored items are not deleted by a late pass. Cross-principal restores SHALL change nothing and reveal no text.

#### Scenario: Undo restores original tags and records new IDs
- **GIVEN** forget-turn deleted one auto preference item and one explicit item and returned their snapshots
- **WHEN** the caller invokes turn restore with the forget result or its restore token
- **THEN** both items exist again with their original text, category, auto or explicit origin, turn key and source message link, the response returns their new identifiers, and the message suppression is removed

#### Scenario: Restore is idempotent under double click or retry
- **GIVEN** a completed turn forget operation already restored once
- **WHEN** restore is called again with the same forget or restore token concurrently or sequentially
- **THEN** no duplicate active memory items are created and the operation returns the same already-restored item identifiers

#### Scenario: Cross-principal restore rejected without leak
- **GIVEN** a forget restore reference belonging to user A
- **WHEN** user B in the same tenant submits that restore reference
- **THEN** no memory is created in either pool, no suppression belonging to user A is lifted, and the response contains no memory text or identifiers belonging to user A

#### Scenario: Restore audited without memory content
- **GIVEN** a turn forget followed by restore
- **WHEN** audit records are inspected for both operations
- **THEN** entries contain identifiers, reason codes and item counts only and never the restored or deleted memory text

### Requirement: Auto-learned contradiction supersession
After background extraction and cap cleanup, conflicting auto-learned facts on the same subject SHALL be reconciled in the background pool so newer durable facts supersede prior conflicting auto memories to prevent active contradictions. Superseded items SHALL be marked inactive with a replacement link and excluded from recall and default lists. Explicit-origin, explicit-category, user-edited or unknown-provenance memories SHALL never be auto-superseded or deleted.

#### Scenario: Newer auto fact supersedes conflicting prior auto fact
- **GIVEN** an active auto-learned memory stating an older standing preference or profile value and a new verified-grounded turn whose auto-learned fact conflicts on the same subject
- **WHEN** background contradiction reconciliation runs after cap cleanup
- **THEN** the prior auto item is marked superseded with a link to the active replacement and excluded from recall and default memory lists, and the surviving auto item keeps auto-learned origin and records lineage to the superseded item

#### Scenario: Explicit and user-edited memories protected by default
- **GIVEN** an existing memory with explicit origin, explicit category, user-edited marker or missing origin provenance and an extracted auto candidate that contradicts it
- **WHEN** background contradiction reconciliation evaluates the pair
- **THEN** the existing protected memory remains unchanged and active and the conflicting auto candidate is dropped or left inactive rather than overriding user-managed knowledge

#### Scenario: Superseded items excluded from recall and default list
- **GIVEN** an item marked superseded with a replacement link and its active replacement item
- **WHEN** memory recall runs or memories are listed without a special historical filter
- **THEN** only the active item appears in recall results and default list results and counts

#### Scenario: Supersession runs off answer critical path
- **GIVEN** a verified-grounded turn scheduled for learning
- **WHEN** reconciliation of extracted facts against prior auto memories runs
- **THEN** reconciliation executes inside the bounded background learning pool after the answer has finished and never delays the answer response or stream completion
