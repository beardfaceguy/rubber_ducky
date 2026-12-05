# Protocol extraction verification — INFRA-244

Date: 2026-12-01. Scope: company `meetalix/rubber_ducky`. This record does not change dbunk’s pin.

## Source identity

Package commit `P`: `c9d14ab8053fbc9265e8507077d5686c78359bd5`; subdirectory: `packages/rubber-ducky-protocol`.
Distribution: `rubber-ducky-protocol`. Imports: `rubber_ducky_protocol.models` and `rubber_ducky_protocol.lifecycle`.

| Evidence | Result |
| --- | --- |
| Raw `skill/references/review-protocol.md` against selected `f070f1278df11564f9dff42af4d6719a25bafbec` | SHA-256 `45dc7774e5dc3e75a0cb2e9e87f34ebc21f0f25a9710cd19c922510e37a91169` in both trees. |
| `models.py` | Identical bytes at the selected reference, company baseline, and `P`. SHA-256 `c480f6ad68cddc9c0352da20715a2665539f189957e62b85d55e0b3866dcfc57`. |
| `lifecycle.py` | Against company `3b72b16df1022575e2a2dd820f0b7325b5fd81f5`, only the model import changes. Against `f070f12`, the additional difference is the accepted `next_concern_number` refactor. Candidate SHA-256 `ccaefc49d1c54e738388740d581395dbb1e7bd726dfd6d0deca6a83759deb6eb`. |

Reproduce both file comparisons from a company clone with the named reference commit fetched read-only. Run under Bash. A difference against the historical lifecycle is expected.

```bash
P=c9d14ab8053fbc9265e8507077d5686c78359bd5
for ref in 3b72b16df1022575e2a2dd820f0b7325b5fd81f5 f070f1278df11564f9dff42af4d6719a25bafbec; do
  git show "$ref:skill/references/review-protocol.md" | sha256sum
  for name in models lifecycle; do
    diff -u <(git show "$ref:src/rubber_ducky/core/$name.py") \
      <(git show "$P:packages/rubber-ducky-protocol/src/rubber_ducky_protocol/$name.py")
  done
done
```

## Checks performed

- Clean authorized Git install of `P`: metadata reported only `pydantic>=2.13.4` as a direct runtime dependency. Both protocol modules imported without the application, LangGraph, MCP or LangChain. The wheel contained the original MIT license and only the two modules and their initializer outside distribution metadata.
- Differential replay: the historical locked interpreter and the standalone Git installation produced identical JSON. Resolving `B1` ended in `approved`. Both an omitted reply and a valid reply to `B1` left the review `awaiting_rebuttal`. A reply to `B2` raised `InvalidTransition` at event 3. Both models rejected an extra field.
- Clean external application install at `fc59a142b7841c780dd0305b50e73c8a9d5333b4`: pip and `uv pip install --no-sources` resolved the protocol at `P`. Default uv instead selected the workspace member at the application SHA. The [installation instructions](../../../README.md#installation) explain this distinction. Old module imports were unavailable in the new application.
- Same-tree development: `uv sync --locked` resolved the protocol inside the checkout at `packages/rubber-ducky-protocol/src`. No source alias is required.

## Historical checkpoint proof

Old application: clean `git archive` of `35ad18f7b618b6a08102b52b37cfcf91d8a13781`, installed with `uv sync --locked`. CPython 3.12.14, uv 0.12.10. The old models imported from that export. No user database, credential or reviewer invocation was involved.

Candidate tested: clean export of `9a03f433500e3b51b2c10fa746a5c5bf5990765e`. With `RUBBER_DUCKY_PRE_EXTRACTION_PYTHON` set to the old export’s `.venv/bin/python`:

```text
uv run --locked pytest -q -rs                                  → 238 passed
uv run --locked pytest -q tests/core/test_protocol_migration.py -rs → 1 passed, 0 skipped
```

The [regression](../../../tests/core/test_protocol_migration.py) starts real old CLI processes and verifies old module bytes in checkpoint data. It compares the complete recovered state, ordered journal rows, audit markers and artifact digests before accepting another event. Only the target thread advanced. The other thread's journal, checkpoints, writes and audit files stayed unchanged. The [recovery instructions](../../../README.md#resume-a-review-created-before-the-protocol-extraction) also reproduced the original status JSON byte for byte on a separate saved fixture.

Run the same migration lane on the final integration head and merged application SHA. Record those SHAs and actual results in [INFRA-244](https://linear.app/meetalix/issue/INFRA-244). A skip or an unset old interpreter is not a successful migration test. The maintainer’s authenticated install did not verify access under dbunk’s CI identity.
