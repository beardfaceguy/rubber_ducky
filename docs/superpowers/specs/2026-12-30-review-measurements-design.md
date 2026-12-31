# Measuring how good the reviews are

Status: Approved by the project owner on 2026-12-30
Date: 2026-12-30

## Why

rubber_ducky can use any reviewer model, but nothing says whether one reviews better
than another. We want three numbers for a reviewer model:

1. how many real bugs it catches;
2. how often it raises false alarms;
3. how many tokens a review takes.

Assumed purpose: choosing a reviewer model, and noticing when a change to the prompt or
the model makes reviews worse.

## Goals

- Compare models on the same changes, with bugs that really happened.
- Show the everyday numbers for reviews already done, for free.
- Let a person check and overrule every judgement behind a number.
- Say how sure a number is. Never turn unknown into zero.

## Not goals

- Money. Tokens are reported by kind, so any price can be applied.
- Scoring rounds two and three, or how well the worker answers.
- Plan and ADR reviews in the test run. The everyday report covers code and plan reviews.
- Collecting reviews automatically for training or publication.

It has failed if a number looks exact but rests on unchecked guesses, or if the test
cases favour one model without the result saying so.

## Approaches

| Source of known bugs | For | Against |
| --- | --- | --- |
| **Real past bugs (chosen)** | Realistic; the later fix proves the bug | Takes work to collect; needs care to be fair |
| Planted bugs | Quick, easy to grow | Often easier than real bugs, so scores look too good |
| Past reviews only | Free | Shows what was found, never what was missed |

The project owner chose real past bugs on 2026-12-30. Past reviews are still used for
the everyday report.

## Part 1: the everyday report

```text
rubber-ducky-measure report --workspace PATH [--workspace PATH ...]
```

It opens each `reviews.sqlite` read-only, calls no model, and prints JSON like the other
commands; `--format text` prints tables. Results are grouped by mode, provider and model.

**Blocking concerns**, each counted once, by how it ended:

| Outcome | Meaning |
| --- | --- |
| accepted | The worker's last answer to it was ACCEPT |
| dropped after a dispute | Last answer DISPUTE, then the reviewer resolved it |
| dropped after an explanation | Last answer CLARIFY, then the reviewer resolved it |
| unresolved | Answered, not accepted, and still open |
| unanswered | The worker never answered it |

A concern belongs to the model that raised it. The two "dropped" rows are labelled
**possible false alarms**: a reviewer can also drop a valid concern. The report never
calls them confirmed.

**Tokens**: median and total per review for uncached input, cache reads, cache writes and
output, plus model calls. A review with an unknown count is left out of that count's
median, and the report says how many were left out.

**Failed reviews.** A review that ends in an error reports its tokens but doesn't store
them, so past costs look too low. A new table, `failed_generations`, will keep the thread,
event ID, time, provider, model, error type and usage of each one. It is written whenever
at least one model call was made. Older versions ignore an extra table, so they can still
read the database.

## Part 2: the test run

### Cases

A case is one real code change with a known answer. Case files stay **outside this public
repository**, in a folder given with `--cases`, because some come from a private one.

```text
cases/
  case-set.toml            name and version
  <case-id>/
    case.toml              group, source, known bugs, who checked it and when
    request.json           the ReviewRequest the model receives
```

Each known bug has an ID, a description of the wrong behaviour, the file and function, and
its proof: the fixing commit or the accepted concern.

There are three groups, always reported separately as well as together:

| Group | Source | Count |
| --- | --- | --- |
| `escaped` | A merged Daimonos change whose bug a later commit fixed | 10 |
| `caught` | A Konzern review whose blocking concern was accepted and fixed | 10 |
| `clean` | Changes from either repository with no known bug | 10 |

About a dozen Konzern reviews have an accepted concern about code, and some of those won't
meet the rules below. If fewer than 10 do, the group stays smaller; it is not filled with
weak cases.

**Fairness.** The `caught` bugs were found by the reviewer of the time, mostly Claude
Opus 4.6, so that model has an advantage there. The `escaped` bugs got past review, so they
are harder. The result prints this next to any combined number.

**Rules for a case:**

- The request describes the change as its author would have before the bug was known. It
  must not hint at the bug or the fix.
- The diff is at most 80,000 characters, about the largest one reviewed so far.
- The bug can be seen from the request alone. One that needs other files is not used.
- It is a bug in behaviour. Wording, style and missing tests don't count.
- A `clean` change has been on the main branch for at least 14 days, and no later fix
  changed its lines.
- The project owner approves each case before it is used.

`rubber-ducky-measure check-cases --cases PATH` validates all of this that code can
validate, and prints the case set's digest.

### Running it

```text
rubber-ducky-measure run --cases PATH --results PATH --provider P --model M [--option ...]
    --matcher-provider P --matcher-model M [--repeat 3] [--yes]
```

- Without `--yes` it calls no model. It prints the number of reviews and an estimate of the
  tokens, then stops.
- Each review is round one only, through the same code path, prompt and corrective retry as
  a normal review. Each has its own thread in a workspace inside the results folder, so
  real review journals are never touched.
- Reviews run one at a time.
- A failed review is a result. It is recorded with its tokens and not tried again.
- An interrupted run continues where it stopped and never repeats a finished review.
- The run records the rubber_ducky version, the case set digest, the settings without
  secrets, and the matcher model. Results are compared only when the case set digest,
  repeat count and matcher are the same.
- The changes are sent to the chosen reviewer and matcher providers, as in a normal review.
  That includes private code from Konzern.
- Three failures in a row that are not about the answer, such as a refused key, stop it.

### Judging the concerns

The **matcher** is a model that gets one blocking concern or suggestion, the diff and the
case's known bugs. It answers with the ID of the bug the concern describes, or none, and a
short reason. It is not told which model wrote the concern. The same matcher must be used
for every model being compared.

A concern matches only if it describes the same wrong behaviour. Naming the same function
is not enough. Several concerns about one bug count as catching it once. If the matcher
fails, the concern stays unjudged: it is listed as unchecked and counted in no number, and
the result says how many there are.

A person can overrule any judgement, and their ruling always wins:

```text
rubber-ducky-measure judgements --results PATH [--unchecked]
rubber-ducky-measure rule --results PATH JUDGEMENT_ID (--bug BUG_ID | --real | --false-alarm)
```

`--real` means the concern is right but describes a bug the case doesn't list.

### The numbers

| Number | Definition |
| --- | --- |
| **Bugs caught** | Known bugs matched by a blocking concern, out of known bugs × repeats |
| Mentioned only | Known bugs matched only by a suggestion; not counted as caught |
| **False alarms** | On `clean` cases: blocking concerns not ruled real, per finished review, and the share of reviews with at least one |
| Extra concerns | On bug cases: blocking concerns that match no known bug. Shown as unchecked until a person rules on them, then counted as real or false alarms |
| **Tokens per review** | Median and total for each kind, including retries and failed reviews |
| Failed reviews | Reviews with no usable answer. Their bugs count as missed; they are left out of the false alarm numbers |

- False alarms show both numbers: how many there are, and how many a person has confirmed.
- Tokens used by the matcher are reported separately and never added to the review's.
- Bugs caught and false alarms come with a 95% range, found by resampling whole cases.
  Repeats of one case are not independent, so they don't count as extra evidence.
- `rubber-ducky-measure results --results PATH [--results PATH ...]` prints one run, or
  several side by side. When the ranges overlap it says the difference may be chance.

With about 20 bugs and 10 clean changes, only large differences will show. More cases can be
added later as a new case set version.

### What a run costs

Thirty cases three times is 90 reviews. At the median of the reviews with complete counts
so far, that is about 1.3 million input and 130,000 output tokens. The candidate changes
are larger than the usual review, so expect up to twice that, plus retries and the matcher.
Only eight reviews had complete counts, so this is rough. `run` prints its own estimate
from the cases.

## Where the code goes

- `src/rubber_ducky/measure/`: the command, the report, cases, the run, matching, results.
- `src/rubber_ducky/core/persistence.py` and `service.py`: only the `failed_generations`
  table and writing to it.
- `ReviewUsage`, `ReviewerModelFactory` and `CodeReviewService` are reused as they are.
- The protocol package, the review prompt and stored review events don't change.

## Testing

- Unit tests use the local stand-in provider. No automated test makes a paid call.
- The report is tested on small databases with every outcome, unknown counts, and databases
  from before token counts existed.
- A stand-in reviewer with known hits and misses must produce exactly the expected numbers.
- An interrupted run is resumed and must make no repeated call.
- 0.4.1 must still read a database that has the new table.

## Order of work

1. The everyday report and stored tokens for failed reviews. Released by itself as 0.5.0.
2. The test run, matching and results. Released as 0.6.0.
3. Collecting the cases. Candidates are prepared for the project owner to approve.
4. The first paid run, only after the owner has seen its estimate.

## Left to the builder

Table layouts, internal names, the JSON field names, the matcher's exact prompt, and the
resampling count. Anything that changes a definition in "The numbers" goes back to the
owner.
