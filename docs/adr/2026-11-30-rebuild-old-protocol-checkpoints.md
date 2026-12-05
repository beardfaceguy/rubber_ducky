# Recover old protocol checkpoints from the event journal

Status: Accepted
Date: 2026-11-30
Deciders: Patrick Clawson
Consulted: None recorded.
Informed: None recorded.
Spec: https://linear.app/meetalix/issue/INFRA-244
Supersedes: None.
Superseded by: None.

## Context

The checkpoint serializer trusts named Python types. The extraction changes module paths. Stored requests and events remain canonical; graph snapshots do not.
`ReviewService.status` replays the journal, then reconciles the graph. Reconciliation reads the existing snapshot before deciding which events remain.
How should an operator recover an existing review without trusting obsolete types or losing its history?

## Decision drivers

- Keep caller event IDs, canonical events, audit artifacts and domain-specific state intact.
- Preserve the explicit trust boundary. An old product version must generate the migration evidence.

## Decision

We will document a scoped rebuild of derived checkpoints from the journal. We will not deserialize obsolete paths through aliases or add them to the trusted type list.
Keep the workflow, store, serializer and recovery procedure in the application. Use only moved types and current mode-specific extensions in the allowlist.
Stop writers and make a consistent backup before maintenance. Remove only the target thread's derived checkpoint data using the verified procedure.
Keep journal events and audit files. Reconcile the missing snapshot through the existing service for the review mode.
Do not delete a user's database, rewrite the journal, or silently discard a divergent canonical history.

## Alternatives

- Trust old module aliases. This preserves obsolete imports and expands the supported deserialization surface.
- Rewrite serialized snapshots. This couples recovery to internal binary formats instead of authoritative events.
- Start a new review or delete the database. Either loses evidence or breaks thread continuity.

## Consequences

Operators need a backup and a verified procedure. Journal replay costs grow with thread length. A corrupt journal needs investigation, not an automatic reset.
No operator-facing command name or backup format is decided here.

## Confirmation

1. Use the pre-extraction application to create a disposable, nonterminal review with a real old-path checkpoint. Retain its journal, artifacts, thread ID, round and open concern IDs.
2. On a copy, use the documented procedure with the new application. Compare the recovered domain state and the full ordered event history with the originals.
3. Submit the next legal event once. Verify one state advance, one journal entry and the expected audit record. Verify an unrelated thread remains unchanged.
4. Check all three mode-specific type lists and run their checkpoint tests. Reject a migration test that generates its starting checkpoint with the new serializer.

## Anchors

_Anchors:_ `src/rubber_ducky/core/checkpointing.py::_REVIEW_CHECKPOINT_TYPES`, `src/rubber_ducky/core/checkpointing.py::review_checkpoint_serializer`, `src/rubber_ducky/core/service.py::ReviewService.status`, `src/rubber_ducky/core/service.py::ReviewService._reconcile_graph`, `src/rubber_ducky/core/persistence.py::SqliteReviewStore.load_history`, `src/rubber_ducky/adr/service.py::AdrReviewService.status`.

## Revisit when

Revisit if a supported checkpoint format contains authoritative data absent from the journal, or if a scoped rebuild cannot preserve other threads.

## Open questions

Depends on `2026-11-30-extract-company-review-protocol`. No additional product choice is known. Acceptance does not establish that migration works; the pre-extraction recovery check must pass before delivery.
