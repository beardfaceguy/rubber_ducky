"""Workflow instructions that MCP servers send to connecting agents.

Clients such as Claude Code add server instructions to the agent's context, so
an agent can follow the review loop without having the rubber ducky skills
installed. Keep this in step with skill/references/review-protocol.md.
"""

from collections.abc import Sequence

_MODES = {
    "code": "code: rubber_ducky_code_* tools; the reviewed artifact is a code diff.",
    "plan": "plan: rubber_ducky_plan_* tools; the reviewed artifact is a plan document.",
    "adr": (
        "adr: rubber_ducky_adr_* tools; the reviewed artifact is a Proposed ADR "
        "plus its evidence file."
    ),
}

_INTRO = """\
Rubber ducky runs a structured review of one change between two separate \
parties. The WORKER made the change and calls these tools. The REVIEWER is \
independent and is never the worker. Never write a reviewer response for your \
own change, and never approve your own change.

Review modes (one mode per review; the loop is the same in each):"""

_GENERATE_STEP = """\
   - code/plan: call *_generate. The configured reviewer model writes the \
response and it is recorded. This is the normal way to get each round's review.
   - code/plan: only when a separate reviewer (another agent or a person) \
wrote a response, record it verbatim with *_respond."""

_ADR_STEP = """\
   - adr: there is no generate tool. Run a separate, read-only reviewer that \
checks the ADR and its evidence itself, then record its response verbatim \
with rubber_ducky_adr_respond."""

_LOOP_HEAD = """\
The review loop:
1. *_start: submit the review request with the actual artifact, never a \
summary of it.
2. Get reviewer response N (round N) from someone other than you:"""

_CLOSURE_STEP = {
    True: "*_generate, or *_respond_closure to record one a separate reviewer wrote",
    False: "record it with *_respond_closure",
}
_NO_ADR_GENERATE = "; adr has only *_respond_closure"

_RESOLVE_STEP = """\
   - code/plan: once the operator has told you their decision, record it with \
*_resolve. Never decide yourself.
"""

_LOOP_TAIL = """\
3. Act on the verdict:
   - APPROVE: consensus; the review is finished. Open suggestions do not \
block it.
   - REVISE: call *_rebut. Answer every blocking concern by ID with ACCEPT \
(it is valid; apply the fix and include the revised artifact), DISPUTE \
(counter-argument with evidence) or CLARIFY (explain the misreading). In \
rounds 1-2 request RE-REVIEW, which returns to step 2 for the next round.
   - ESCALATE: in rounds 1-2 go to step 5; in round 3 see step 4.
4. There are at most three rounds (three reviewer responses). If round 3 is \
not APPROVE, call *_rebut once more. If you fixed a concern, ACCEPT it, include \
the revised artifact and request CLOSURE-CHECK: the reviewer checks once whether \
the concerns still open are resolved, raises no new ones, and answers APPROVE or \
ESCALATE. If you can't get that check, call *_resume without it. If you \
fixed none, request FINAL-POSITION to record your final view. \
Requesting WITHDRAWN abandons the review in any round.
5. Escalation: call *_resume with an escalation summary (unresolved concerns, \
both final positions, the decision needed). Then stop work on the task and \
hand the decision to the human operator.
{resolve_step}
Next step: every result has expected_event. review_response means step 2, \
rebuttal means *_rebut, closure_response means get the closure check from \
someone other than you ({closure_step}), escalation_summary means *_resume, and null means the \
review is finished (state.status is approved, withdrawn, escalated or resolved). \
*_status reloads a review.

Rules:
- Give each call that adds to a review a new event_id. Retrying a call with \
the same event_id is safe.
- workspace is the project root; the review log is written under \
rubber_ducky/ there.
- Concern IDs are stable: the reviewer allocates B (blocking) and S \
(suggestion) IDs, the worker allocates R IDs. Refer to them; never renumber.
- ACCEPT does not resolve a concern. Only the reviewer resolves it, after \
checking the revision.
- Before you ACCEPT a claim about behavior, check the code that produces that \
behavior yourself and say what you checked. If the reviewer's evidence does not \
show the claim, CLARIFY.
- Do not concede just to finish. When you disagree, DISPUTE with evidence."""


def server_instructions(modes: Sequence[str]) -> str:
    """Return the workflow instructions for a server exposing ``modes``."""

    unknown = set(modes) - set(_MODES)
    if unknown or not modes:
        raise ValueError(f"unknown or missing review modes: {sorted(unknown)}")
    parts = [_INTRO, *(f"- {_MODES[mode]}" for mode in modes), "", _LOOP_HEAD]
    can_generate = bool({"code", "plan"} & set(modes))
    if can_generate:
        parts.append(_GENERATE_STEP)
    if "adr" in modes:
        parts.append(_ADR_STEP)
    closure_step = _CLOSURE_STEP[can_generate]
    if can_generate and "adr" in modes:
        closure_step += _NO_ADR_GENERATE
    parts.append(
        _LOOP_TAIL.format(
            closure_step=closure_step,
            resolve_step=_RESOLVE_STEP if can_generate else "",
        )
    )
    return "\n".join(parts)
