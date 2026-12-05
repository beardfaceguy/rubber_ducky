# Give the company application and dbunk one protocol implementation

Status: Accepted
Date: 2026-11-30
Deciders: Patrick Clawson
Consulted: None recorded.
Informed: None recorded.
Spec: https://linear.app/meetalix/issue/INFRA-244
Supersedes: None.
Superseded by: None.

## Context

Patrick selected the dispute-response contract at `f070f1278df11564f9dff42af4d6719a25bafbec`. All implementation belongs in `meetalix/rubber_ducky`.
The [accepted dbunk ADR](https://github.com/beardfaceguy/dbunk/blob/1f998184c635ee9d11a0b8ac7bd88e7b43d234c7/docs/adr/2026-10-26-share-negotiation-through-extracted-protocol-package.md) establishes the consumer boundary. Its original pin checks describe the October contract, not Patrick's selected baseline.
At company commit `3b72b16df1022575e2a2dd820f0b7325b5fd81f5`, the models and protocol document match the selected reference exactly.
The document SHA-256 is `45dc7774e5dc3e75a0cb2e9e87f34ebc21f0f25a9710cd19c922510e37a91169`.
The lifecycle differs: the company code names the concern-count calculation so its reviewer prompt and validator can share it.
Which code should consumers share without changing either the selected protocol or the company reviewer?

## Decision drivers

- Consumers need the same rules, not the same application stack.
- The reviewer prompt must not announce IDs that the validator rejects.
- Source comparisons must expose every exception. Matching version labels do not prove equivalence.

## Decision

We will move only the message models and deterministic lifecycle into `rubber_ducky_protocol`, distributed as `rubber-ducky-protocol` (names proposed).
The package will depend directly only on Pydantic and include the MIT license. It will not import the application.
Keep all existing validators, `extra="forbid"`, request and rebuttal subclass bindings, and typed dispute replies. Keep the same legal transitions and replay errors.
Retain `next_concern_number` as the sole pre-existing, non-import lifecycle difference from `f070f12`.
For `B` and `S`, both implementations count all previously raised concerns of that kind, then add one. The company adapter uses that same function.
Against company `3b72b16`, allow only import-path changes in the two moved modules.
The application owns mode bindings, prompts, adapters, CLI, MCP, persistence and orchestration. It imports the new package directly. No old-module re-exports.
No dbunk verification, projection code or extension fields enter this package. The dbunk agent owns its separate compatibility and pin decision.

## Alternatives

- Move the personal reference verbatim. This removes the helper that the company reviewer calls. Restoring its logic in the adapter creates two calculations.
- Use the October sources. This drops typed dispute replies and conflicts with Patrick's decision.
- Depend on the application or copy the rules. The first adds unnecessary dependencies. The second permits consumers to disagree about valid histories.

## Consequences

Existing imports of the two old modules must change. The explicit source exception is visible to the consumer's pin reviewer.
Distribution and old checkpoint recovery require their own decisions. No package release, pin or consumer compatibility approval follows from this ADR.

## Confirmation

1. Hash the raw protocol document. Compare both moved files with both named commits. Report both diffs, including empty diffs.
2. Replay the same legal and illegal exchanges against the reference and candidate. Compare terminal states, rounds, concern IDs and invalid-transition outcomes.
3. Run the existing dispute-response tests. Check that omitted replies remain replayable and that replies to unknown prior dispositions fail.
4. Verify that an unknown message field fails. Confirm each domain reconstructs its own request and rebuttal subclasses.
5. Inspect imports, distribution metadata and the built wheel. Verify no application import, shim, extra runtime dependency or missing license.

## Anchors

_Anchors:_ `src/rubber_ducky/core/models.py::ProtocolModel`, `src/rubber_ducky/core/models.py::ReviewResponse`, `src/rubber_ducky/core/lifecycle.py::ReviewState`, `src/rubber_ducky/core/lifecycle.py::apply_review_response`, `src/rubber_ducky/core/lifecycle.py::next_concern_number`, `src/rubber_ducky/core/lifecycle.py::replay_review`, `src/rubber_ducky/core/adapters.py::_reviewer_turn_briefing`.

## Revisit when

Revisit if either module differs beyond the stated exception or a consumer requests a different transition or extension field.

## Open questions

None. Patrick accepted the shared concern-number helper as the explicit source exception.
