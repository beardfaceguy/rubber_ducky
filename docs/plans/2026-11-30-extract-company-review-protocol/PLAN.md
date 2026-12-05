# PLAN — Extract the review protocol for dbunk

Status: Draft
Date: 2026-11-30
Spec: https://linear.app/meetalix/issue/INFRA-244
ADRs: [2026-11-30-extract-company-review-protocol](../../adr/2026-11-30-extract-company-review-protocol.md), [2026-11-30-install-protocol-from-company-git](../../adr/2026-11-30-install-protocol-from-company-git.md), [2026-11-30-rebuild-old-protocol-checkpoints](../../adr/2026-11-30-rebuild-old-protocol-checkpoints.md) (Accepted).
Preserve: [2026-10-05-rubber-ducky-adr-review-mode](../../adr/2026-10-05-rubber-ducky-adr-review-mode.md) and [2026-10-05-adr-evidence-handoff](../../adr/2026-10-05-adr-evidence-handoff.md) (Accepted).
Branch:

## Goal

An authorized consumer installs and replays the exact protocol without installing the application. The company application uses the same source and resumes existing reviews without losing events.
Deliver immutable install coordinates and measured results for both installations, source identity, replay, and old-checkpoint recovery. See the [task checklist](TASKS.md).

## In scope

1. Move only the models and deterministic lifecycle. Preserve the MIT license, strict validators, typed dispute replies, subclass bindings and replay. Depend directly only on Pydantic.
2. Switch application and test imports, explicit checkpoint types, package metadata and lockfile. Verify the workspace source and both independent Git installations.
3. Resume a disposable nonterminal review made by the pre-extraction application. Preserve thread, round, concerns, artifacts and ordered history. Apply its next legal event once.
4. Return the full merged and package-source commits, digest, both module comparisons, copyable install requirement, direct dependencies, test and CI results, and migration instructions.

## Out of scope

No dbunk or dbunk-conformance changes, Daimonos work, claim verification rules, model calls for extraction testing, release tag, index publication, personal-repository writes, or automatic mirror. The dbunk agent owns the separate §2.5 compatibility and pin ADR and final consumer replay.

## Design rules

| Owner | Existing behavior to keep |
| --- | --- |
| Protocol | `src/rubber_ducky/core/models.py` owns message validation. `src/rubber_ducky/core/lifecycle.py` owns round transitions and replay. Move the files, not their domain subclasses. |
| Code, plan and ADR modes | Each mode binds its request and rebuttal on its state class. Its service passes concrete types to storage and the serializer. Keep each mode's own payload validation. |
| Application | Keep `core/workflow.py`, `core/adapters.py`, `core/audit.py`, CLI and MCP bindings under `src/rubber_ducky/`. Keep the reviewer independent. Keep generated responses out of ADR mode. |
| Durable store | `SqliteReviewStore.load_history` reads canonical events. `ReviewService.status` replays them before `_reconcile_graph` checks or reconstructs a checkpoint. `AdrReviewService.status` also verifies evidence artifacts. |
| Trust | `core/checkpointing.py::review_checkpoint_serializer` uses an explicit type list. Import the moved class objects into that list. Preserve the three separate mode extensions. No old aliases or wildcard trust. |

**Recorded implementation choices.** Use `packages/rubber-ducky-protocol/` (new, called `PKG` below) with Hatchling, Python ≥3.12 and the existing Pydantic lower bound. Use `src/rubber_ducky_protocol/` under `PKG` (new). Give the package its own `pyproject.toml`, minimal `__init__.py`, and a byte-identical `LICENSE` (all new). Use `0.1.0` for the initial package metadata only. A version number does not identify the reviewed source.

Preserve the company sources at `3b72b16df1022575e2a2dd820f0b7325b5fd81f5` except for the import path. Against the selected behavioral reference `f070f1278df11564f9dff42af4d6719a25bafbec`, retain only the accepted `next_concern_number` difference and the import path. Do not edit the protocol document. Update current glossary and context-map pointers. Keep historical source references attributable to their original commits.

Use the existing SQLite saver for offline checkpoint maintenance. Its `delete_thread(thread_id)` removes only that thread's `writes` and `checkpoints`. Do not add a public CLI or automatically reset on read. Use the mode's existing `status` operation afterward. Document the verified procedure in `README.md`.

No new estate-scoped endpoint, list, seed, generated schema, or application log event is needed. There is no pagination, seed migration or jscpd configuration to change. Verify no duplicate implementation by inspecting tracked source, wheel contents and imports. Generate `uv.lock` with uv. Do not edit it by hand or upgrade unrelated dependencies.

## Interfaces

| Interface | Contract |
| --- | --- |
| `rubber_ducky_protocol.models` (new import path) | Preserve all existing value types, fields and validators, including `ProtocolModel`, `ReviewRequestBase`, `RebuttalBase` and `ReviewResponse`. Keep `extra="forbid"`. |
| `rubber_ducky_protocol.lifecycle` (new import path) | Preserve `ReviewState`, `ReviewStatus`, `ReviewEvent`, `InvalidTransition`, `next_concern_number`, and all existing transition signatures. `replay_review(request, events, *, state_cls=ReviewState) -> ReviewState` keeps concrete domain bindings. |
| Git package source | `rubber-ducky-protocol @ git+https://github.com/meetalix/rubber_ducky.git@<P>#subdirectory=packages/rubber-ducky-protocol`. `P` is an actual reachable 40-character package commit. Never put a credential in metadata. |
| Application install | `rubber-ducky @ git+https://github.com/meetalix/rubber_ducky.git@<A>`. `A` is the verified app commit. Wheel metadata must name `P`, not `A` or a filesystem path. Enable direct references in Hatchling for the application. |
| Development install | Root uv workspace member `PKG`, with `rubber-ducky-protocol = {workspace = true}` under `tool.uv.sources`. `uv sync --locked` must import from `PKG/src`, not an old cache. |
| Recovery test (new) | `tests/core/test_protocol_migration.py` takes an isolated pre-extraction Python executable via `RUBBER_DUCKY_PRE_EXTRACTION_PYTHON` (proposed test-only input). Run the old generator outside the new checkout. Never load a live workspace. |

## Error and edge behavior

| Condition | Required outcome and check |
| --- | --- |
| Unknown message field or illegal transition | Preserve Pydantic `ValidationError` and the package's `InvalidTransition`. Replay the same exchange against the reference and candidate. T011. |
| Reply to a concern absent from the previous rebuttal | Reject. A valid reply remains optional for replay. Test resolved, unresolved and previously raised concern numbers. T011. |
| Wrong ref, missing access, or external install needs a local path | Install fails the delivery gate. No anonymous fallback, branch pin or credential change. Check external identities and direct URL metadata. T012, T030. |
| Old checkpoint contains obsolete type paths | On an isolated workspace copy, validate the journal first. Rebuild only that thread's derived state. Do not deserialize its old snapshot to decide what to discard. T020. |
| Missing thread, invalid journal or altered ADR evidence | Stop on `ReviewNotFound`, validation/transition failure, or `ArtifactConflict`. Do not rewrite events or ignore artifact verification. A divergent non-legacy checkpoint remains a `PersistenceConflict`. T021. |
| Other thread, concurrent writer, or incomplete backup | Require a quiescent workspace and consistent backup. Abort maintenance if either is unavailable. Remaining threads, audit artifacts and journal rows retain their values. T020–T021. |

## Rollout

1. Freeze the pre-extraction oracle at `35ad18f7b618b6a08102b52b37cfcf91d8a13781`. Generate two synthetic threads and an expected-state manifest outside the repository. The old application must produce an old-path checkpoint, not just journal JSON.
2. On a company integration branch, create package-source commit `P`. Move the files, switch consumers and lock the workspace in the same tree. Use a name-only requirement at this intermediate revision; it is **not** an externally installable application release. Push `P` first to `refs/heads/infra-244-protocol-integration` (new, implementation branch). Keep that branch until the final merge. Only the protocol subdirectory at `P` is supported. Never advertise `P` or another intermediate revision as an application install.
3. Build the final integration commit on top of `P`. Change the root requirement to `P`, retain the workspace override, and regenerate the lockfile. Keep the standalone package at this commit identical to `P`. Test an authorized external package install from `P`, an external app install from the integration head, and the full workspace suite. Prove old-review recovery before merge.
4. Merge the integration branch without squashing or rebasing away `P`. Verify `P` is an ancestor of the merged `A`. Verify `PKG` is identical at both SHAs. `refs/heads/main` then keeps `P` reachable through the merge ancestry even after integration-branch deletion. Publish only `A` as the application install. Repeat the clean Git install from `A` and rerun the non-skipped legacy migration lane on `A`. Keep `P` reachable. A later package change needs a new reachable pin before a tag.
5. Report checks on `A`, including any workflow results. Verify dbunk CI's authorized read path when that identity is available. Report it as unverified if unavailable. Do not infer CI access from a developer install. Do not change the consumer pin.

There is no runtime flag, canonical schema migration or backfill. Before maintenance, stop writers and back up the database and audit directory consistently. Validate a copy before any operational use. Roll back code to the last known working application. Do not restore stale journal rows over newer events. If newer events exist, retain and validate the full journal and rebuild derived state under the chosen compatible binary. Never delete a live database.

## Risks

- A workspace override can hide a broken wheel requirement. Test an ordinary pip-compatible Git install from outside both repositories, with no workspace override.
- A same-version checkpoint round trip can pass while migration fails. Generate the starting fixture with the pinned old executable and verify old module names before recovery.
- Legacy tests inspect repository-local review logs. Run from a clean checkout with disposable workspaces. Never remove a developer's journals to make tests pass.
- A test fixture or credential can leak through an artifact. Use synthetic threads, scoped temporary directories and credential-free URLs. Do not commit SQLite databases or logs.
- A queued CI failure or unavailable consumer identity can delay delivery. Record the exact check and outcome on INFRA-244 rather than claiming an untested pin.
