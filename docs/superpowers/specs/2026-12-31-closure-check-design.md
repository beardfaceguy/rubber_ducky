# Closure check after round 3

Status: built on branch `round-three-closure`; decisions made by Claude while
Patrick was away, for him to confirm. Task: Vikunja 1445, step 2.

## Problem

After a round-3 REVISE or ESCALATE, the worker could fix every open concern,
but no reviewer message was legal any more, so the review had to be escalated.
In Konzern's logs up to 2026-12-31, 18 reviews were escalated after round 3. In
14 of them the only thing left was to check fixes that had already been made.

## Design

- In round 3 the worker may request `CLOSURE-CHECK`. It needs at least one
  ACCEPT, because there must be a fix to check.
- The reviewer sends one Closure Response: for every concern still open, a
  reason and whether it is resolved. APPROVE if all are, otherwise ESCALATE. It
  has no field for new concerns, and is not a fourth round.
- After APPROVE the review is approved. After ESCALATE, only the unresolved
  concerns go into the escalation summary.
- The worker may still escalate without waiting for the check, so a reviewer
  that is unavailable can't strand a review.
- `*_generate` writes the closure response when one is expected. One written by
  a separate reviewer is recorded with `respond-closure`.

## Approaches considered

1. **A new request value (chosen).** No old journal contains it, so every old
   review replays to the same state and its checkpoint still matches.
2. Reuse FINAL-POSITION when it contains an ACCEPT. No new value, but reviews
   already waiting for a summary would replay to a different state than their
   checkpoint, and be refused.
3. A fourth round. It could raise new concerns, which moves the problem along.

## Not decided here

The v1.4 protocol document was not found, so the version stays 1.3 and the
addition is dated in its changelog. If the document defines this message
differently, the format has to be reconciled.
