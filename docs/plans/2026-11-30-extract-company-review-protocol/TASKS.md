# TASKS — Extract the review protocol for dbunk

Depends on: [PLAN.md](PLAN.md), [INFRA-244](https://linear.app/meetalix/issue/INFRA-244), and the three accepted ADRs in the plan header.
Trace keys: **Boundary**, **Git**, and **Recovery** refer to their respective ADR Confirmation sections. `PKG`, `P` and `A` have the meanings in the plan.
Use independent temporary directories for all install probes. Record versions, full SHAs, commands, exit codes, failures and skips. Never record credentials.

## Phase 0 — Freeze the evidence

Blocks implementation phases. Do not edit production code until a human reviews this plan and checklist.

- [ ] **T001** Verify the two source references and the document digest. Run `git show "$REF:skill/references/review-protocol.md" | sha256sum` for the selected and company refs. Expect `45dc7774e5dc3e75a0cb2e9e87f34ebc21f0f25a9710cd19c922510e37a91169`. Save the reference file bytes and inspect the model and lifecycle diffs. Read the selected reference without writing to the personal repository. (Boundary 1)
- [ ] **T002** Create an isolated, locked installation of the pre-extraction app at `35ad18f7b618b6a08102b52b37cfcf91d8a13781`. With `CodeReviewService`, create two synthetic threads, submit a round-one `REVISE` with `B1` to each, and close writers. Save `status`, ordered events with IDs and metadata, and audit hashes for both. Confirm old module names exist in serialized data. Use only temporary files. Verify `uv run --locked pytest -q` on a clean pre-extraction export. (Recovery 1; scope 3)
- [ ] **T003** Verify the workspace/package packaging controls and installed saver API before using them. Inspect `pyproject.toml`, `uv.lock` and `SqliteSaver.delete_thread`. Confirm it affects only `checkpoints` and `writes` for the given thread. Do not apply it to a real database. (Git 3; Recovery 2)

Checkpoint: two genuine old-path checkpoints and a comparison manifest are available. Validate the saved manifest reports `awaiting_rebuttal`, round 1, and `B1` for both threads. A local baseline dry run passed 237 tests. Each synthetic thread had four checkpoints and ten writes. Counts are observations, not requirements for future versions.

## Phase 1 — A consumer imports and replays the protocol

Depends on Phase 0. Independent check: a clean environment installs `P` by Git subdirectory and replays a legal exchange without the application.

- [ ] **T010** Move the two core files to `PKG/src/rubber_ducky_protocol/{models,lifecycle}.py` (new). Add the package metadata, license and empty initializer from the plan. Switch all importing core, mode and test modules. Use the existing workspace interpreter to verify the new imports. Do not add a shim. Search `src`, `tests` and `PKG` for old-module imports, including `from rubber_ducky.core import ...`. Check that importing each old module fails in a clean environment. (Boundary 1, 5; scope 1–2)
- [ ] **T011** Compare original and candidate sources for **each** module against **both** references. Archive raw diffs and normalized diffs that change only the exact import module name. Expect no normalized differences against company `3b72b16`. Only the accepted helper may remain against `f070f12`. Run `uv run --locked pytest -q tests/core/test_lifecycle.py tests/code/test_models.py tests/core/test_adapters.py`. Use the temporary reference runtime below. Replay the same serialized input corpus in two processes: use the reference Python outside the candidate checkout, then use candidate Python outside the reference checkout. Assert each module path belongs to its intended tree. Compare state, round, concern IDs, terminal verdict and invalid event index. Test optional, valid and unknown dispute replies plus schema rejection of an extra field. Retain evidence and any necessary new regression in `tests/core/test_lifecycle.py`. (Boundary 1–4; errors 1–2)
- [ ] **T012** Configure the same-tree source in root `pyproject.toml`. Update `uv.lock` via `uv lock`. Run `uv sync --locked` and `uv run --locked python -c 'import rubber_ducky_protocol.models as m; print(m.__file__)'`. Check the resolved path is inside `PKG/src`. Build the standalone package with `uv build "$PKG"`. Inspect the wheel for the MIT license and compare its bytes with root `LICENSE`. Exclude tests, fixture data and the application package from that wheel. Verify the only direct runtime dependency in `Requires-Dist` is Pydantic. Push immutable `P` on the named integration branch before creating the commit that references it. That branch is temporary. After the merge, `main` must retain `P` in its ancestry. Install from that actual SHA using the check below. (Git 1, 3; Boundary 5; error 3)

```sh
# Run outside the repository in an empty directory. Set P to the actual 40-character package commit.
uv venv --python 3.12 protocol-env
uv pip install --python protocol-env/bin/python "rubber-ducky-protocol @ git+https://github.com/meetalix/rubber_ducky.git@$P#subdirectory=packages/rubber-ducky-protocol"
protocol-env/bin/python -I -c 'import rubber_ducky_protocol.models, rubber_ducky_protocol.lifecycle; import importlib.util as u; assert all(u.find_spec(n) is None for n in ("rubber_ducky", "langgraph", "mcp", "langchain"))'
protocol-env/bin/python -I -c 'from importlib.metadata import distribution; d=distribution("rubber-ducky-protocol"); print(d.requires, d.read_text("direct_url.json"))'
```

For differential replay, obtain the historical app without writing to the personal repository. Start from a disposable directory. Use Git read access only; never push.

```sh
REF=f070f1278df11564f9dff42af4d6719a25bafbec
ORACLE=$(mktemp -d)
git -C "$ORACLE" init -q
git -C "$ORACLE" fetch --depth=1 https://github.com/beardfaceguy/rubber_ducky.git "$REF"
git -C "$ORACLE" checkout --detach FETCH_HEAD
test "$(git -C "$ORACLE" rev-parse HEAD)" = "$REF"
(cd "$ORACLE" && uv sync --locked)
"$ORACLE/.venv/bin/python" -I -c 'import rubber_ducky.core.lifecycle as m; print(m.__file__)'
```

Use identical JSON for the request and ordered events, not the output of one reducer as the other's input. Include approval after a resolved concern, an optional missing dispute reply, and an invalid reply to an unaddressed concern. Compare JSON outputs rather than cross-interpreter class identity. Retain exact invocations and both exit results with T011.

Checkpoint: record `P`, the checkout-relative package path, raw digest, comparison results, direct dependencies and standalone replay. `P` alone is not the final application pin.

## Phase 2 — Existing reviews resume under the integrated application

Depends on Phase 1. Independent check: install the application candidate outside the checkout, then continue the target thread from its old journal and checkpoint.

- [ ] **T020** Bind `core/checkpointing.py::_REVIEW_CHECKPOINT_TYPES` and its three mode extensions to the new class identities. Do not alias or allow old module names. In `tests/core/test_protocol_migration.py` (new), invoke the T002 executable by absolute path outside the candidate tree. Clear `PYTHONPATH`. Assert its imported source belongs to the old installation. Record the synthetic target and control manifests before closing the old app. Verify old-path serialized bytes. Require this migration lane for delivery; if the executable is absent in a normal unit run, give a specific skip reason. A skipped migration case never satisfies this task. (Recovery 1–4; Boundary 4)
- [ ] **T021** Document and test the scoped offline procedure in `README.md` and the migration regression. On a consistent copy, preflight the mode, thread ID, evidence hashes and journal replay. For an identified legacy target only, use the existing saver without decoding the obsolete snapshot. Call the mode's `status` and compare the recovered state and complete ordered history with T002. Submit one legal rebuttal and require its event ID and audit marker exactly once. Compare the control thread's journal, checkpoint rows and audit hashes before and after without invoking a write on that thread. Verify missing threads, invalid journals, altered ADR evidence and unexpected divergence stop without deleting authoritative data. If writers cannot stop or the backup cannot be validated, the documented procedure must stop before modifying anything. (Recovery 2–4; errors 4–6)
- [ ] **T022** Set the application's immutable dependency to `P` and retain the workspace override. Enable Hatchling direct references and regenerate `uv.lock`. From a clean export run `uv sync --locked`, `uv run --locked pytest` and `uv build`. Inspect the application wheel's `Requires-Dist` for the exact Git URL, SHA and subdirectory. Run the full suite with the old interpreter configured. Run the external application check for the published integration head before requesting merge. (Git 2–3; scope 2–3)

```sh
# Run in the candidate checkout, against only disposable fixture workspaces.
RUBBER_DUCKY_PRE_EXTRACTION_PYTHON="$OLD_PYTHON" uv run --locked pytest -q tests/core/test_protocol_migration.py -rs
uv run --locked pytest -q tests/core/test_checkpointing.py tests/{code,plan,adr}/test_checkpointing.py
uv run --locked pytest -q tests/test_mcp_output_schema.py
```

Checkpoint: the recovered target reaches its next expected state. Exactly one new event exists, the control is unchanged, and no old type enters the allowlist. Record the migration command, not just a same-version test result.

## Phase 3 — Verify delivery and return the handoff

Depends on Phase 2. Independent check: clean installs resolve both immutable commits without a local project source.

- [ ] **T030** Verify an authorized Git install of the package using T012 and of the application using the commands below. Verify the installed package `direct_url.json` names `P` and the correct subdirectory. Verify the app names the actual integration SHA. Do not treat a maintainer's credentials as evidence of CI access. Record a successful read/install under the intended dbunk CI identity if available; otherwise mark that check unverified. Do not change credentials or consumer workflows. (Git 1–4; error 3)
- [ ] **T031** Update `README.md`, `CONTEXT.md` and `CONTEXT-MAP.md` with verified import paths, install coordinates and migration instructions. Preserve historical decisions. Do not edit the protocol text, expose old modules or publish a release. Verify the old imports fail and the tracked Python tree contains one implementation. Scan the diff for logs, synthetic databases, tokens and out-of-scope changes. (Boundary 1, 5; scope 4)
- [ ] **T032** Verify CI on the PR and on the merged commit. If no workflows exist, report that fact. Verify `git merge-base --is-ancestor "$P" "$A"` and `git diff --exit-code "$P" "$A" -- "$PKG"`. Repeat T030 for merged `A`. Run the migration lane on both the final PR head and merged `A`. Record both SHAs, the pinned old executable provenance, the assertion for old checkpoint bytes, and the migration test IDs that passed. Require at least one passed migration case, no skips and exit 0 in each run. `pytest` exit 0 alone does not prove the test ran. Give INFRA-244 and the dbunk agent the actual full commits, distribution, imports, Git requirement, digest, both module comparisons, dependencies, test results and skips, migration proof, and instructions. Report any failed or unavailable check separately. (Git 1–4; Recovery 1–4; scope 4)

```sh
# Run outside both repositories with a fresh environment; A is the candidate or final merged application commit.
uv venv --python 3.12 app-env
uv pip install --python app-env/bin/python "rubber-ducky @ git+https://github.com/meetalix/rubber_ducky.git@$A"
app-env/bin/python -I -c 'from importlib.metadata import distribution as d; import rubber_ducky, rubber_ducky_protocol.lifecycle; print(d("rubber-ducky").read_text("direct_url.json"), d("rubber-ducky-protocol").read_text("direct_url.json"))'
```

Checkpoint: publish only measured results. Keep the old fixture outside version control. Remove temporary environments after collecting evidence. Leave active user workspaces alone.

## Done when

- [ ] The pinned standalone package replays the selected contract. Both file comparisons, the document hash and dependency checks match the accepted boundary.
- [ ] All three modes use the same-tree source in development and the intended Git source outside development. Clean installation results and access limitations are explicit.
- [ ] Non-skipped migration tests on the final PR head and merged `A` prove a genuine pre-extraction review resumes once with identical prior history. Another thread remains untouched. Scope and trust checks pass.
- [ ] The final handoff distinguishes verified delivery from the consumer's separate pin decision. No excluded repository, journal or live database changed.
