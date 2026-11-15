# Phase B2 — the seed draw, as executed

**This document is the record commit B2 must contain.** It is written
once, by the commit that executed the draw, and it is never edited: a
record of a draw that could be revised afterwards would establish nothing.

The method it followed was pre-registered by commit **B1**, `44c0444`,
before any value existed. The Git history makes that ordering checkable by
a third party, which is the whole of what the procedure guarantees.

## What was drawn

| | |
|---|---|
**D**, development seed | `173816561` |
**H**, held-out seed | `611310571` |
Candidate pair | **1 of 10**, the first to pass Stage A |
Drawn by | `secrets.randbelow`, as `100000000 + secrets.randbelow(900000000)` |
Chosen by | **no person** — not the user, not an implementer, not a session |
Executed | 2026-11-15T07:36:08.816617+00:00, in a single invocation |
Stage reached | **Stage A candidate-pair eligibility** only |

## What this does not establish

**Stage A is not every structural assertion.** Group 4 compares the two
splits, so evaluating it requires the held-out split to exist, and
held-out generation may not happen before the step 6 freeze. The selected
pair has passed *Stage A candidate-pair eligibility*; **Stage B structural
acceptance** is applied at step 7, after the freeze, and is a mandatory
gate rather than a check.

**Seed selection is not reproducible, and is not described as such.** A
cryptographically secure draw cannot be replayed. What is reproducible is
*dataset generation* from the selected seed, and what is verifiable is the
dataset hash and the ordering of B1 before B2 in the Git history.

**H has not been generated for the held-out run.** It is spent the moment
held-out dataset generation begins — not when a run completes, not when a
result is produced. Nothing in this commit generates it for that purpose,
and nothing may before step 6 has completed.

**One incidental generation under H did occur, and it is recorded rather
than omitted.** Recording both seeds in `SPLIT_SEEDS` made the held-out
split generatable by any caller, and a stale test that still asserted the
pre-B2 refusal called the generator and received a dataset. It ran in
memory inside a failing test, the dataset was discarded, and no hash,
metric, outcome distribution or any other property of it was computed,
read, reported or committed. **The user decided that H stands**, on the
ground that nothing about the split was observed. That decision is the
user's, it is recorded in the contract under "An incidental generation
under H, and the decision taken on it", and it is not a precedent. H is
now kept out of `SPLIT_SEEDS` so that no ordinary call can generate that
split again.

## The validation-only generation Stage A required

Groups 2 and 3 cannot be evaluated without data, so the development split
was generated under the candidate seed through the validation-only
override. The contract permits that under four conditions, and all four
hold:

1. **Documented as validation-only at the point of record** — this
   section is that record.
2. **It constitutes no evaluation.** No matcher was run over it, no metric
   was computed from it, no configuration was compared on it and no
   parameter was tuned from it. Its sole use was to answer the Stage A
   assertions. `build_report` refuses a dataset carrying the
   validation-only label.
3. **Its artifact hash is recorded:**
   `cd5a7c48f47ac577095d7c863adec1fd8e540f49c1401274038309981c14283f`.
   Step 4 regenerates the split from the committed seed and confirms the
   hash matches; a mismatch means the generator changed after Phase B and
   halts the round.
4. **It is labelled so it cannot be mistaken for an evaluation dataset.**
   The dataset carries `validation_only=True`, which travels with it.

**No validation-only held-out generation happened, at any stage, for any
purpose.** The override is refused for every split but
`locator_development`, and that refusal is enforced in
`generate_dataset` rather than left to a caller.

## One realized figure worth noting

Group 3 asserts `blind_spot_reports > 0`. Under **D** it realizes **16**,
against the 15 realized by the first gated split and the roughly 21 that
the 15 per cent generated share alone would suggest. The assertion is
`> 0` and not a target, so this neither qualifies nor disqualifies
anything; it is recorded because the contract requires realized counts to
be the figures of record.

## Verbatim execution output

Included unedited, as the recording requirements for commit B2 demand.

```
PlanBridge Phase B2 - seed selection
==============================================================================

Method              project-contract.md section 5, "Phase B1 pre-registration" > "Seed selection method", registered by commit B1
Method version      B1
Permitted range     100000000-999999999, inclusive
Exclusions          [20261103, 20261104] (outside the range; retained belt-and-braces)
Minimum separation  abs(D - H) >= 1000
Candidate pairs     exactly 10, no more
Source of values    secrets.randbelow - no person chooses them
Executed at         2026-11-15T07:36:08.816617+00:00
Stage               Stage A candidate-pair eligibility

Stage A is NOT every structural assertion. Group 4 compares the
two splits, so it needs the held-out split to exist and is
deferred to Stage B at step 7. A selected pair has passed Stage A
candidate-pair eligibility only.

------------------------------------------------------------------------------

Candidate pair 1 of 10
  D = 173816561
  H = 611310571
  validation-only development split hash:
    cd5a7c48f47ac577095d7c863adec1fd8e540f49c1401274038309981c14283f
  assertions:
    [PASS] Group 1 range
            D=173816561, H=611310571, permitted 100000000-999999999
    [PASS] Group 1 exclusions
            neither value is in [20261103, 20261104]
    [PASS] Group 1 separation
            abs(D - H) = 437494010, required >= 1000
    [PASS] Group 1 distinctness
            implied by separation, and asserted separately: D != H
    [PASS] Group 2 minimum sizes
            projects 30 >= 30, activities 600 >= 600, positives 720 >= 700, negatives 360 >= 350, events 1080 >= 1050
    [PASS] Group 2 one report per event
            1080 reports, 1080 events
    [PASS] Group 2 identified-project threshold
            24 coded projects, exactly 24 required
    [PASS] Group 2 at least one unidentified project
            6 projects carry no identifier
    [PASS] Group 2 identifier uniqueness
            24 distinct of 24
    [PASS] Group 2 partition prefix
            every identifier starts with 'A' followed by a hyphen
    [PASS] Group 3 blind_spot_reports > 0
            16 cross-project reports name the project they were imported into
  verdict: SELECTED

Pairs 2 to 10: not drawn. The procedure stops at the first
pair passing Stage A, so no further pair was generated or evaluated.

------------------------------------------------------------------------------

OUTCOME: candidate pair 1 selected, being the first to pass Stage A.

  D (development) = 173816561
  H (held-out)    = 611310571

H is NOT generated by this commit. It is spent the moment held-out
generation begins, which may not happen before the step 6 freeze.
```

## Pairs 2 to 10

Not drawn. The procedure stops at the first pair passing Stage A, so no
further pair was generated or evaluated. It does not compare pairs and
never chooses among several that pass. Had all ten failed, the procedure
would have stopped: there is no eleventh pair, and no further draw may
occur until a separately documented amendment is agreed.
