# rubber-ducky

`rubber-ducky` gives a coding agent a second AI reviewer and keeps their
conversation organized. The reviewer examines the actual artifact under review,
while the calling agent remains responsible for deciding whether each concern
is correct and for making any resulting changes. Review history is saved so a
crash or restarted agent does not lose the discussion.

It reviews three kinds of artifact through one shared protocol:

- **Code review** — the reviewed artifact is a real diff. CLI `rubber-ducky-code`,
  MCP tools `rubber_ducky_code_*`, skill `rubber_ducky_code`.
- **Plan review** — the reviewed artifact is a structured plan document. CLI
  `rubber-ducky-plan`, MCP tools `rubber_ducky_plan_*`, skill `rubber_ducky_plan`.
- **ADR review** — the reviewed artifact is exact Proposed ADR Markdown plus
  immutable evidence. CLI `rubber-ducky-adr`, six MCP tools
  `rubber_ducky_adr_*`, skill `rubber_ducky_adr`. Reviewer responses come from
  a separate read-only context; there is no automatic ADR generation tool.

The `rubber_ducky` router skill picks the review mode from the supplied artifact.
All modes share the same rounds, verdicts, escalation, durable audit log,
and reviewer configuration; only the payload differs.

## How a review works

1. The calling agent sends the task and the actual artifact (a code diff or a
   plan document) for review.
2. The reviewer either approves it or identifies blocking concerns.
3. For every blocker, the calling agent must analyze the concern and respond
   with a reasoned `ACCEPT`, `DISPUTE`, or `CLARIFY`:
   - `ACCEPT` includes the revised artifact (revised diff or revised plan).
   - `DISPUTE` explains why the concern does not apply, with evidence when
     possible.
   - `CLARIFY` explains what the reviewer misunderstood.
4. The reviewer checks that response and any revised code. A concern is not
   resolved merely because the calling agent accepted it; the reviewer must
   verify the change.
5. The exchange continues until the reviewer returns `APPROVE`, or until the
   third and final review round.
6. If blockers remain after round three and the calling agent fixes any of them,
   it can ask for one closure check. The reviewer then checks only the concerns
   still open, raises no new ones, and approves the review if all are resolved.
7. Otherwise the agents record their final positions and ask a human to choose
   the best course of action.

There are at most three review rounds and at most one calling-agent
rebuttal after each response—not three sets of three rebuttals. The MCP server
enforces the order and required response fields. The bundled agent skill tells
the calling agent to evaluate concerns honestly rather than automatically
agreeing with the reviewer.

## Installation

Clone the repository and install the CLI and MCP server as a `uv` tool:

```bash
git clone https://github.com/beardfaceguy/rubber_ducky.git
cd rubber_ducky
uv tool install --editable '.[anthropic,openai,openrouter]'
command -v rubber-ducky-mcp
```

This installs nine executables: the `rubber-ducky-code`, `rubber-ducky-plan`,
`rubber-ducky-adr`, `rubber-ducky-measure` and `rubber-ducky-dataset` CLIs, and four
MCP servers — `rubber-ducky-mcp` (all
toolsets), `rubber-ducky-code-mcp`, `rubber-ducky-plan-mcp`, and
`rubber-ducky-adr-mcp`. The final command prints the
absolute path used in the MCP client configuration below. Install only the
provider extras you need.

Install the bundled calling-agent skills (router plus all review modes):

```bash
mkdir -p ~/.agents/skills
cp -R skill/rubber_ducky ~/.agents/skills/rubber_ducky
cp -R skill/rubber_ducky_code ~/.agents/skills/rubber_ducky_code
cp -R skill/rubber_ducky_plan ~/.agents/skills/rubber_ducky_plan
cp -R skill/rubber_ducky_adr ~/.agents/skills/rubber_ducky_adr
cp -R skill/references ~/.agents/skills/references
```

The domain skills link the shared protocol at `../references/review-protocol.md`,
so keep the `references/` directory alongside them.

### Install just the review protocol

For claim checkers and other consumers, install the protocol rather than the CLI.
Pin a full commit SHA rather than a branch name for reproducible installs:

```bash
uv pip install "rubber-ducky-protocol @ git+https://github.com/beardfaceguy/rubber_ducky.git@${COMMIT:?set a full commit SHA}#subdirectory=packages/rubber-ducky-protocol"
```

Import `rubber_ducky_protocol.models` for message validation and `rubber_ducky_protocol.lifecycle` for transitions and replay.
The package depends directly only on Pydantic.

For an external application install, use pip or tell uv to use published dependency metadata:

```bash
uv pip install --no-sources "rubber-ducky @ git+https://github.com/beardfaceguy/rubber_ducky.git@${APP_COMMIT:?set the full application SHA}"
```

The application's published metadata installs the protocol from one exact commit, so an application commit always brings the same protocol code.
Versions 0.3.0 and older take it from the `main` branch instead, so reinstalling one can bring in a newer protocol.
In development, the `uv` workspace override uses `packages/rubber-ducky-protocol` from the same checkout instead.

`--version` prints the installed version. `rubber-ducky-code`, `rubber-ducky-plan`, `rubber-ducky-adr`, `rubber-ducky-measure`, `rubber-ducky-dataset` and `rubber-ducky-mcp` accept it.

#### Changing the protocol

After changing `packages/rubber-ducky-protocol`, commit the change, then put that commit's full SHA in the `rubber-ducky-protocol` dependency in `pyproject.toml`, run `uv lock`, and commit again. A test fails until you do.
Merge the pull request with a merge commit. Squashing or rebasing would leave the SHA pointing at a commit that isn't on `main`.

## Development

```bash
uv sync --locked
uv run --locked pytest
uv run rubber-ducky-code --help
```

### Resume a review created before the protocol extraction

Skip this procedure for reviews created by the new version. Use it only for a known pre-extraction thread.
The journal is authoritative. Do not add legacy paths to the serializer or delete a journal database.

1. Stop all writers. Back up the entire workspace consistently, including SQLite sidecars and audit artifacts. Keep the backup untouched. Restore a separate working copy for the following checks. Stop if you cannot verify the backup or keep writers stopped.
2. With the **old** installation, run the original mode's `status` on the **copy**. Save its successful JSON output outside the copy. Check the thread, round and open concerns. Check the audit artifact digests against their event markers. ADR `status` also checks its evidence artifacts. Stop on any mismatch, missing thread, invalid event or divergent snapshot. Do not use this procedure to bypass corruption.
3. With the **new** installation, replay the journal on that same copy before removing any derived data. For example, run the following with `MODE`, `COPY`, `THREAD`, and `OLD_STATUS` set explicitly. Use `code`, `plan` or `adr` as `MODE`. `COPY` must refer to the restored test copy, not a running workspace.

```bash
python -I - "$MODE" "$COPY" "$THREAD" "$OLD_STATUS" <<'PY'
import json, sys
from pathlib import Path
from rubber_ducky.adr.service import AdrReviewService
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.plan.service import PlanReviewService
from rubber_ducky.core.persistence import sqlite_review_checkpointer

mode, workspace, thread, saved = sys.argv[1:]
root = Path(workspace).resolve(strict=True)
if not (root / "rubber_ducky" / "reviews.sqlite").is_file():
    raise SystemExit("Missing review database")
service = {"adr": AdrReviewService, "code": CodeReviewService, "plan": PlanReviewService}[mode](root)
before = json.loads(Path(saved).read_text())
canonical = service.store.load_review(thread).model_dump(mode="json")
if not before["ok"] or before["thread_id"] != thread or before["state"] != canonical:
    raise SystemExit("Old state does not match the new journal replay")
with sqlite_review_checkpointer(service.database_path, service.checkpoint_types) as saver:
    saver.delete_thread(thread)  # Derived checkpoints and pending graph writes only.
if service.status(thread).model_dump(mode="json") != canonical:
    raise SystemExit("Rebuilt state differs from the journal")
PY
```

4. Compare the complete ordered journal history, event IDs, state and audit bytes before and after. Check another thread is unchanged. If any check fails, discard the working copy and investigate. Do not overwrite newer events with a stale backup.
5. Repeat only for known old threads that need recovery. With writers still stopped, use the verified restored workspace for service. Retain the backup. Do not submit an extra test event to a real review.

Regression: set `RUBBER_DUCKY_PRE_EXTRACTION_PYTHON` to the absolute Python executable from an isolated, locked installation of commit `35ad18f7b618b6a08102b52b37cfcf91d8a13781`. Run `uv run --locked pytest -q tests/core/test_protocol_migration.py -rs`. A skip does not verify migration.

## CLI

The code and plan CLIs accept Pydantic-compatible JSON from a file or stdin and share the
same subcommands and exit codes. `rubber-ducky-code` reviews a diff; `rubber-ducky-plan`
reviews a plan document. Substitute `rubber-ducky-plan` for `rubber-ducky-code` below to
run a plan review.

```bash
rubber-ducky-code --workspace /path/to/project start THREAD SLUG --input request.json
rubber-ducky-code --workspace /path/to/project status THREAD
rubber-ducky-code --workspace /path/to/project review THREAD EVENT --provider openai --model MODEL
rubber-ducky-code --workspace /path/to/project respond THREAD EVENT --input response.json
rubber-ducky-code --workspace /path/to/project rebut THREAD EVENT --input rebuttal.json
rubber-ducky-code --workspace /path/to/project respond-closure THREAD EVENT --input closure.json
rubber-ducky-code --workspace /path/to/project resume THREAD EVENT --input summary.json
rubber-ducky-code --workspace /path/to/project resolve THREAD EVENT --input decision.json
```

`review` asks the configured model for the reviewer's next message: a numbered
response, or the closure check after a rebuttal that requested CLOSURE-CHECK. Use
`respond` and `respond-closure` only for what another reviewer wrote.

`resolve` records what you decided about an escalated review, which ends it as
`resolved`. ADR reviews have no such step. The input is:

```json
{"outcome": "sided_with_worker", "decision": "The guard is not needed."}
```

`outcome` is `sided_with_reviewer`, `sided_with_worker` or `other`.

`respond-closure` takes one finding for each concern that is still open:

```json
{
  "findings": [{"concern_id": "B1", "resolved": true, "reason": "The guard is there."}],
  "verdict": "APPROVE"
}
```

Use a fresh event ID for each `rubber-ducky-code review` command, such as `response-1`.
The code CLI reserves `request` for the initial request in each thread. This is a `review` command check, not a store-wide ban.
If the thread already contains the ID when the command checks it, the command exits with code 2 before calling the reviewer.
Use `status` to inspect a response that the thread already contains.

The check does not reserve a fresh ID. Two commands that first use the same ID concurrently can both call the reviewer.
If both reach the journal, it keeps one entry. Identical responses and metadata reuse that entry (exit 0), even if their token counts differ.
Conflicting responses or metadata produce a persistence conflict (exit 4).

Code review preserves the exact `relevant_diff` and `revised_diff` text so readers can verify the reviewed bytes.
For `revised_diff`, the whole string `Unchanged — see Review Request.` is reserved, ignoring surrounding whitespace.
The log keeps the original marker text, but the review creates no revised artifact.
A unified diff that contains the phrase on one of its lines is still a diff.

A plan review request carries a structured `plan` instead:

```json
{
  "task_id": "AR-8",
  "title": "Add plan review domain",
  "proposed_solution": "Mirror the code domain for plans.",
  "plan": {
    "objective": "Ship durable plan review.",
    "steps": [{ "id": "P1", "description": "Define the plan schema." }],
    "acceptance_criteria": ["tests/plan green"]
  }
}
```

A `rubber-ducky-plan rebut` input carries `revised_plan` (a full plan document, or
`null` when nothing changed) in place of the code domain's `revised_diff`.

`rubber-ducky-adr` exposes `start`, `status`, `respond`, `rebut`,
`respond-closure`, and `resume`
only. Start requires `--evidence evidence.json`; an accepted-concern rebuttal
requires a revised evidence file. See `skill/rubber_ducky_adr/SKILL.md` for the
exact payload and human-acceptance boundary.

Reviewer selection has no model default. Precedence is explicit CLI/MCP values,
then `RUBBER_DUCKY_REVIEWER_PROVIDER` and `RUBBER_DUCKY_REVIEWER_MODEL`, then
the global config. When `XDG_CONFIG_HOME` is an absolute path, the file is
`$XDG_CONFIG_HOME/rubber_ducky/config.json`; otherwise it is
`~/.config/rubber_ducky/config.json`. Provider and model must be supplied
together by the same precedence source; values are never mixed across sources.

Create it from the bundled example:

```bash
mkdir -p ~/.config/rubber_ducky
cp examples/config.json ~/.config/rubber_ducky/config.json
cp examples/.env.example ~/.config/rubber_ducky/.env
chmod 600 ~/.config/rubber_ducky/.env
```

Then edit `provider`, `YOUR_MODEL_ID`, `api_key_env`, and the corresponding key
value in `.env` before running a review.

```json
{
  "reviewer": {
    "provider": "anthropic",
    "model": "YOUR_MODEL_ID",
    "api_key_env": "LLM_PROVIDER_KEY"
  }
}
```

Install the selected integration with `uv sync --extra openai`,
`uv sync --extra anthropic`, or `uv sync --extra openrouter`. The tool loads
credentials from the global `.env` without modifying the process environment;
real process variables override file values. Configuration and audit metadata
contain only environment-variable names, provider, and model. The `.env` is
credential input only: provider/model/XDG settings placed there do not
participate in configuration selection, and variable interpolation is
disabled.

### Newer Claude models

rubber-ducky normally gets a structured review by forcing a tool call. Claude 5.5 and
5.6 models (except Haiku) and Fable or Mythos 5.1 and later reject that. With the
`anthropic` provider, they are asked for JSON output instead, whether the model name is
written `claude-opus-5-6` or, as some gateways do, `claude-opus-5.6`.

These models think before they answer, and the thinking counts toward the output limit.
The limit is 16,000 tokens unless you set `max_tokens` in `options`. A review that
reaches it fails with an error and is not recorded. The Anthropic SDK also needs a
`timeout` in `options` for limits above about 21,000.

### OpenAI reviewer

With the `openai` provider, models are asked for JSON output that follows a strict
schema. `gpt-3.5` and the first `gpt-4` models don't support that and get a tool call.

To use an OpenAI model through a gateway, set `base_url`, including `/v1`:

```json
{
  "reviewer": {
    "provider": "openai",
    "model": "YOUR_MODEL_ID",
    "api_key_env": "LLM_PROVIDER_KEY",
    "options": {
      "base_url": "https://gateway.example.com/v1",
      "max_tokens": 16000
    }
  }
}
```

rubber-ducky sends no output limit unless you set `max_tokens`, so the provider's own
limit applies. A model's reasoning counts toward it. A review that reaches the limit,
is refused or is stopped by the content filter fails with an error, is not retried and
is not recorded. Its token counts are still reported.

### OpenRouter reviewer

OpenRouter uses LangChain's native `langchain-openrouter` integration. Set
`provider` to `openrouter` and use the complete OpenRouter model slug:

```json
{
  "reviewer": {
    "provider": "openrouter",
    "model": "anthropic/claude-sonnet-4.6",
    "api_key_env": "LLM_PROVIDER_KEY",
    "options": {
      "default_headers": {
        "HTTP-Referer": "https://example.com",
        "X-OpenRouter-Title": "Agent Review"
      }
    }
  }
}
```

The attribution headers are optional and must identify your own application.
`LLM_PROVIDER_KEY` remains the generic default credential variable. To use the
conventional OpenRouter name instead, set `api_key_env` to
`OPENROUTER_API_KEY`. Do not put either credential value in `options`.

Reviewer output must pass both the protocol schema and the lifecycle
transition for the current state (for example, new concern IDs continuing the
conversation-wide B/S sequence). A failure of either kind receives one
corrective retry with the error fed back to the model. A successful retry
records its attempt count and redacted validation diagnostics in the durable
audit; a second invalid response fails closed without persisting an event. The
last rejected output and its diagnostics are kept, unrepaired, as
`rubber_ducky/<task>-<slug>/artifacts/rejected-review-<event-id>-<digest>.json`
so the reviewer's position can be inspected.

### Concerns the reviewer takes back

A reviewer sometimes finds a blocking concern wrong while writing it. It can then name
that concern in `withdrawn_concern_ids`, a field that only the reviewer model fills in.
rubber-ducky removes those concerns and renumbers the new ones left, so their IDs stay
consecutive. References to them are updated too. If a reference could also mean
something in the reviewed text, the answer is refused and gets the corrective retry.

The verdict is never changed. If the reviewer withdraws everything and still answers
`REVISE` or `ESCALATE`, that is an error and gets the same retry.

Withdrawn concerns are not in the `review` output. Their text is stored with the event
and in the audit log's event comment, as `reviewer.withdrawn_concerns`. That includes
concerns withdrawn in an answer that was refused and retried: `attempt` says which
answer it was. `raised_as` is the ID the reviewer first gave the concern; another
concern may have that ID now.

In round 2 and later, a generated review must also explain every earlier concern it
keeps open, including those the worker accepted.

### Token usage

The JSON output of `review` has a top-level `usage` object:

```json
{
  "usage": {
    "model_calls": 2,
    "input_tokens": 2500,
    "output_tokens": 640,
    "cache_read_tokens": 0,
    "cache_write_tokens": null,
    "calls": [
      {
        "input_tokens": 1200,
        "output_tokens": 340,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0
      },
      {
        "input_tokens": 1300,
        "output_tokens": 300,
        "cache_read_tokens": 0,
        "cache_write_tokens": null
      }
    ]
  }
}
```

- `model_calls`: calls made to the reviewer model, including the corrective retry.
- `input_tokens`: prompt tokens, leaving out cached tokens. The whole prompt is
  `input_tokens + cache_read_tokens + cache_write_tokens`.
- `output_tokens`: tokens the model wrote.
- `cache_read_tokens`: prompt tokens read from the provider's cache.
- `cache_write_tokens`: prompt tokens written to the provider's cache.
- `calls`: the same four counts for each model call, in the order they were made. All
  four are `null` for a call that failed before its reply arrived.

Each count outside `calls` is a total over every model call made for the review. `null` means
unknown, not 0: if the provider left a count out of any call, that total is `null`.
OpenAI and OpenRouter include cached tokens in their input count. If they don't say
how many were cached, `input_tokens` is `null` too.

If `review` fails after calling the model, the error JSON has the same `usage`
object. It is left out when no model was called, and by every other command.
The MCP `generate` tools return `usage` as well. It is `null` for the other tools,
and MCP tool errors don't include it.

The counts are stored with the review event and in the audit log. Repeating an event
ID (with `rubber-ducky-plan review` or a `generate` tool) returns the stored counts;
they are all `null` for reviews made before 0.2.0. `calls` is `null` for those, and for
reviews made before 0.4.0 with more than one model call.

Since 0.5.0, the counts of a review that failed after calling the model are stored too,
in a table of their own. `rubber-ducky-measure report` includes them.

### Measuring reviews

`rubber-ducky-measure report` shows how the concerns of past reviews ended and how many
tokens the reviews used. It calls no model and changes nothing.

```bash
rubber-ducky-measure report --workspace /path/to/project --format text
```

Repeat `--workspace` to add up several projects. Without `--format text` it prints JSON.
Code and plan reviews are reported apart, and so is each reviewer model. ADR reviews are
left out.

Each blocking concern is counted once, for the model that raised it:

| Outcome | Meaning |
| --- | --- |
| accepted | The worker's last answer was ACCEPT |
| dropped after a dispute | The last answer was DISPUTE, then the reviewer resolved it |
| dropped after an explanation | The last answer was CLARIFY, then the reviewer resolved it |
| unresolved | Answered, not accepted, and still open |
| unanswered | The worker never answered it |

The two "dropped" rows together are **possible** false alarms. A reviewer can also drop a
concern that was right, so they are not proof of a mistake. The report also can't show
bugs that the reviewer missed.

Tokens are given per review, as the median and the total. A review with an unknown count
is left out of that count and listed under `unknown`, so with many unknowns the total is
too low. Attempts that failed are included since 0.5.0; older ones were never stored.

### Testing a reviewer model on known bugs

`rubber-ducky-measure run` has a model review real past changes whose bugs are known, so
that you can see how many bugs it catches, how often it is wrong, and how many tokens it
takes. Use it to compare reviewer models. **It costs money**, and it sends the changes to
both the reviewer's and the matcher's provider.

#### The cases

Cases are files that you collect yourself. Keep them, and the results, outside this
repository: it is public, and they contain the reviewed code.

```text
cases/
  case-set.toml          name = "example" and version = 1
  first-item/            one folder per case: lowercase words joined by hyphens
    case.toml
    request.json         the review request, as for rubber-ducky-code start
```

```toml
# case.toml
group = "escaped"
source = "example 1a2b3c4"
checked_by = "owner"
checked_on = 2026-12-30

[[bugs]]
id = "empty-list"
description = "Returns the first item of an empty list, so it raises IndexError."
file = "src/example.py"
function = "first"
proof = "fixed by 5d6e7f8"
```

The group says where the case comes from:

| Group | A change |
| --- | --- |
| `escaped` | whose bug got past review and was fixed later |
| `caught` | whose bug a reviewer found at the time; this favours that reviewer |
| `clean` | with no known bug, and with `merged_on` at least 14 days before `checked_on` |

A fair case follows these rules. The command can only check the diff's size, so a person
has to check the rest and then fill in `checked_by` and `checked_on`:

- The request describes the change as its author would have before the bug was known.
- The bug can be seen from the request alone, and it is wrong behaviour, not style.
- The diff has at most 80,000 characters.
- No later fix changed the lines of a `clean` change.

```bash
rubber-ducky-measure check-cases --cases ~/cases
```

This reports every mistake in the files, the cases nobody has checked, and the requests
with `known_concerns`, which could give the bug away.

#### A run

```bash
rubber-ducky-measure run --cases ~/cases --results ~/results/model-a \
  --provider openai --model MODEL --api-key-env OPENAI_API_KEY \
  --option 'max_tokens=16000' \
  --matcher-provider anthropic --matcher-model OTHER_MODEL \
  --matcher-api-key-env ANTHROPIC_API_KEY
```

This only prints an estimate of the tokens. Add `--yes` to make the calls.

- Every case is reviewed three times; change that with `--repeat`.
- The reviewer settings in `config.json` are not used, because the models are named here.
  Give options such as `base_url` with `--option` and `--matcher-option`.
- `--api-key-env` and `--matcher-api-key-env` name the environment variables that hold the
  keys. When the two models have different providers or addresses, one key is only sent to
  both if you name it in both options.
- Run the same command again to continue an interrupted run. Saved reviews, failed ones
  included, are not repeated.
- A failure that isn't about the answer, such as a refused connection, is only saved once
  the model answers again. After three in a row, or if the run ends with one, the run stops
  as unfinished, and continuing tries those reviews again.
- The tokens of a review that was interrupted or tried again are not in the results.

The matcher is a second model that decides which known bug, if any, each concern describes.
Use the same one for every model you compare, and preferably not one of those models.
Check its decisions, starting with the ones it couldn't make:

```bash
rubber-ducky-measure judgements --results ~/results/model-a --unchecked
rubber-ducky-measure rule --results ~/results/model-a 12 --bug empty-list
```

Instead of `--bug`, use `--real` for a concern that is right but about a bug the case
doesn't list, or `--false-alarm`. Your ruling always wins over the matcher.

#### The numbers

```bash
rubber-ducky-measure results --results ~/results/model-a --results ~/results/model-b \
  --format text
```

- **Bugs caught**: known bugs that a blocking concern describes. A bug that only a
  suggestion describes is counted apart, as "only mentioned". A failed review misses its
  bugs.
- **False alarms**: blocking concerns on `clean` changes that nobody has ruled real. The
  number that a person confirmed is shown beside it.
- **Extra concerns**: blocking concerns on the other cases that match no known bug. They
  may be right, so they are not counted as false alarms until you rule on them.
- **Tokens per review**: including retries and failed reviews. The matcher's tokens are
  shown apart.

The 95% range shows how much a number could change with other cases like these. When the
ranges of two runs overlap, the difference may be chance. With about 20 bugs, only large
differences show. No range is given when there are too few cases or they all agree; that
does not make the number certain. Runs are only compared when they used the same cases,
repeat count and matcher.

### Collecting reviews in a dataset

rubber-ducky can keep a copy of every finished code or plan review in one file, across
all your projects, for training models or for finding rules that help coding agents. It
is off until you turn it on in `~/.config/rubber_ducky/config.json`, next to `reviewer`:

```json
{
  "dataset": {
    "capture": "issues_only"
  }
}
```

| Setting | Values | Default |
| --- | --- | --- |
| `capture` | `off`; `issues_only`: reviews that raised a concern or suggestion; `all` | `off` |
| `corpus_path` | an absolute path, or one that starts with `~` | `~/.local/share/rubber_ducky/dataset/corpus.jsonl` |
| `scrub` | `true`, `false` | `true` |
| `payload` | `full`; `hash`: a digest in place of each diff and plan | `full` |

`RUBBER_DUCKY_DATASET_CAPTURE` and `RUBBER_DUCKY_DATASET_PATH` override the first two.
`rubber-ducky-dataset settings` shows what is in effect.

The file has one JSON object per line: the request, every message, how the review
ended, and when. A review that you `resolve` later replaces its escalated entry. If an
entry can't be written, the review still succeeds and a warning goes to stderr. ADR
reviews and the test reviews of `rubber-ducky-measure` are not collected.

**Privacy.** The file stays on your computer, readable only by your account. With
`scrub` on, the usual ways to write these are replaced before an entry is written:

- private keys, and keys that start the way a known provider's keys do;
- passwords in URLs, connection strings and `curl -u`, `Authorization` headers and
  `Cookie` headers;
- values given to a name with `password`, `passwd`, `pass`, `pwd`, `passphrase`,
  `secret`, `token`, `credential`, or a word such as `api`, `access`, `private`,
  `signing` or `encryption` before `key`: `name = "value"` in code, `"name": "value"`
  in JSON, `name: value` in YAML, `NAME=value` in `.env` files, and `--name value`;
  but not to a name that ends in a word such as `url`, `path`, `type`, `name` or `limit`;
- email addresses, and the account name in a home folder.

It looks for patterns, so it can't find everything. For example, these stay in:

- names of people, projects and accounts;
- secrets that nothing marks as one, for example in a sentence;
- short values: under 6 characters, or under 8 without quotes in YAML and code;
- values that look like something else: a variable (`"DB_PASSWORD"`, `$password`), a
  file path, or a placeholder in brackets;
- values without quotes that look like a word, a number or a name, such as
  `password: letters`, `password: 12345678` or `password: my_pass_123`. Random letters
  without a digit count as a word.

Sometimes harmless text is replaced too.
`payload: hash` leaves out the code itself, but not what the messages say about it.
Read the entries before you share them.

To collect reviews made earlier, or with other settings, write them to a new file. The
journals are not changed:

```bash
rubber-ducky-dataset export --workspace /path/to/project --output reviews.jsonl
```

Repeat `--workspace` for more projects. `--issues-only`, `--no-scrub` and
`--payload hash` work like the settings. `rubber-ducky-dataset stats reviews.jsonl`
counts and measures the entries. In 164 reviews of one project an entry took 30 KB in
the middle case and 192 KB at most; gzip makes the file about four times smaller.

Collecting needs file locks, which Windows lacks: there it only gives a warning, but
`export` can still be used.

Nothing is ever uploaded. The file loads with
`datasets.load_dataset("json", data_files="reviews.jsonl")`.

### Going back to an older version

Older versions reject a review that contains data they don't know, with
`unsupported event metadata`. Back up the workspace before upgrading if you might need
to go back.

- 0.1.0 cannot read reviews with token counts (added in 0.2.0).
- 0.2.0 and older cannot read reviews with withdrawn concerns (added in 0.3.0).
- 0.3.2 and older cannot read reviews that took more than one model call and were made
  by 0.4.0 or later.
- 0.6.0 and older cannot read reviews that used a closure check (added in 0.7.0).
- 0.7.0 and older cannot read reviews with a human decision (added in 0.8.0).

## MCP

The unified server `rubber-ducky-mcp` exposes all review modes on one process: the
code tools `rubber_ducky_code_start`, `rubber_ducky_code_status`, `rubber_ducky_code_generate`,
`rubber_ducky_code_respond`, `rubber_ducky_code_rebut`,
`rubber_ducky_code_respond_closure`, `rubber_ducky_code_resume`, `rubber_ducky_code_resolve`, and the
plan tools `rubber_ducky_plan_start`, `rubber_ducky_plan_status`, `rubber_ducky_plan_generate`,
`rubber_ducky_plan_respond`, `rubber_ducky_plan_rebut`,
`rubber_ducky_plan_respond_closure`, `rubber_ducky_plan_resume`, `rubber_ducky_plan_resolve`, and
the six `rubber_ducky_adr_*` tools. It uses stdio;
MCP clients start it automatically. The standalone `rubber-ducky-code-mcp` and
`rubber-ducky-plan-mcp` and `rubber-ducky-adr-mcp` servers expose only their
own toolset if you prefer to register a single review mode.

To share one long-running instance between several local agents, serve it over
streamable HTTP instead. It binds to `127.0.0.1:8765` by default; `--host`,
`--port` and `--path` override that:

```bash
rubber-ducky-mcp --http
```

Clients that support HTTP MCP servers then connect to `http://127.0.0.1:8765/mcp`.

Use the absolute path printed by `command -v rubber-ducky-mcp`. The examples
below use `/absolute/path/to/rubber-ducky-mcp`. Merge each entry into an
existing configuration rather than replacing unrelated servers.

### Cursor

Add this to `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "rubber-ducky": {
      "command": "/absolute/path/to/rubber-ducky-mcp",
      "args": []
    }
  }
}
```

### Claude Code

Register it for all projects:

```bash
claude mcp add --scope user rubber-ducky -- /absolute/path/to/rubber-ducky-mcp
claude mcp get rubber-ducky
```

### Claude Desktop

On Linux, add this to
`~/.config/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "rubber-ducky": {
      "command": "/absolute/path/to/rubber-ducky-mcp",
      "args": []
    }
  }
}
```

### OpenAI Codex

Register it with:

```bash
codex mcp add rubber-ducky -- /absolute/path/to/rubber-ducky-mcp
codex mcp get rubber-ducky
```

The corresponding `~/.codex/config.toml` entry is:

```toml
[mcp_servers.rubber-ducky]
command = "/absolute/path/to/rubber-ducky-mcp"
```

### Zed

Merge this into `~/.config/zed/settings.json`:

```json
{
  "context_servers": {
    "rubber-ducky": {
      "enabled": true,
      "command": "/absolute/path/to/rubber-ducky-mcp",
      "args": [],
      "timeout": 600
    }
  }
}
```

### Daimonos

Add this to the `mcpServers` object in
`~/.config/daimonos/mcp_servers.json`:

```json
{
  "mcpServers": {
    "rubber-ducky": {
      "command": "/absolute/path/to/rubber-ducky-mcp",
      "args": []
    }
  }
}
```

Restart clients that were already running, then verify that all 22
`rubber_ducky_code_*`, `rubber_ducky_plan_*`, and `rubber_ducky_adr_*` tools are available. A quick end-to-end
check should start a review in a disposable workspace, generate a reviewer
response, and query its status.

Tool failures use MCP `ToolError` with a stable `TypeName: message` string, such
as `ReviewNotFound: 'missing'` or `InvalidTransition: ...`.

The bundled router and review-mode skills are under `skill/`; the
shared authoritative protocol is `skill/references/review-protocol.md`.

## License

MIT. See [LICENSE](LICENSE).
