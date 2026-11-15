"""
The pre-registered seed-selection procedure, for commit B2.

This module implements the method registered by commit **B1** and nothing
beyond it. Every parameter here is read from that registration rather than
chosen: the range, the exclusions, the minimum separation, the candidate
count and the assertion list are all fixed, and this module may not
weaken, remove or reinterpret any of them to make a pair pass.

**Nobody hand-picks D or H.** Values come from `secrets.randbelow`, and
the user's authority is to permit the draw and approve what it recorded,
never to choose its output. A seeded pseudo-random generator is
deliberately **not** used, because that would move the question to the
choice of its own seed.

**Exactly ten ordered candidate pairs are drawn, no more.** The first pair
passing Stage A is selected. Every rejected pair is recorded with its
exact reason, and assertion-level results are recorded for **every**
candidate pair rather than only the rejected ones. If all ten fail, the
procedure **stops**: there is no eleventh pair, and no further draw may
occur until a separately documented amendment is agreed.

**Stage A is not every structural assertion.** Group 4 compares the two
splits, so evaluating it needs the held-out split to exist, and held-out
generation may not happen before the step 6 freeze. A selected pair has
therefore passed *Stage A candidate-pair eligibility* and **not** every
structural assertion. The two are named separately throughout, because
collapsing them would require either generating held-out data during
Phase B or quietly dropping the only check that the two splits do not
share locator vocabulary.

Groups 2 and 3 need data, so they generate a development split under the
candidate seed through the **validation-only** override. The contract
permits that under four conditions, and all four are met here: it is
documented as validation-only at the point of record, it constitutes no
evaluation, its artifact hash is recorded, and the dataset carries
`validation_only=True` so it cannot be mistaken for the evaluation's own.
**No validation-only held-out generation happens here or anywhere.**
"""

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Sequence

from evaluation.gated_dataset import (
    PROJECT_IDENTIFIER_SHARE,
    GATED_MIN_ACTIVITIES,
    GATED_MIN_EVENTS,
    GATED_MIN_NEGATIVES,
    GATED_MIN_POSITIVES,
    GATED_MIN_PROJECTS,
    generate_gated_dataset,
)
from evaluation.synthetic_dataset import (
    LOCATOR_DEVELOPMENT,
    SPLIT_SEEDS,
    SyntheticDataset,
    validate_dataset,
)


#: The method this module implements, named so a record cannot be mistaken
#: for the output of some other procedure.
METHOD_IDENTIFIER = (
    "project-contract.md section 5, "
    '"Phase B1 pre-registration" > "Seed selection method", '
    "registered by commit B1"
)
METHOD_VERSION = "B1"

# Range and exclusions, as registered. Chosen to be structurally disjoint
# from the eight-digit date-like seed family, so the retired dataset seeds
# and the bootstrap parameter are excluded by the range itself rather than
# only by a list that could be forgotten.
RANGE_LOW = 100000000
RANGE_HIGH = 999999999
RANGE_SPAN = 900000000

#: Retained as well, belt-and-braces: they lie outside the range, and the
#: exclusion is kept because a later range change must not silently
#: re-admit them.
EXCLUDED_SEEDS = (20261103, 20261104)

#: `abs(D - H) >= 1000`. Protection against a known stream-offset
#: collision, not a guarantee of statistical independence: with
#: `ORIGIN_STREAM_OFFSET = 1`, H = D + 1 would seed the held-out split's
#: activity stream identically to the development split's origin-evidence
#: stream.
MINIMUM_SEPARATION = 1000

#: Exactly ten, no more.
CANDIDATE_PAIRS = 10

#: Group 2's identified-project count, by exact equality.
EXPECTED_CODED_PROJECTS = int(PROJECT_IDENTIFIER_SHARE * GATED_MIN_PROJECTS)


class SeedSelectionError(RuntimeError):
    """Raised where the procedure cannot run as registered."""


@dataclass(frozen=True)
class AssertionResult:
    """One assertion's verdict for one candidate pair."""

    group: int
    name: str
    passed: bool
    detail: str

    @property
    def verdict(self) -> str:
        return "PASS" if self.passed else "FAIL"


@dataclass(frozen=True)
class CandidateResult:
    """One candidate pair, with every assertion evaluated for it."""

    #: Position in draw order, from 1.
    position: int
    development_seed: int
    held_out_seed: int
    assertions: tuple[AssertionResult, ...]
    #: The hash of the validation-only split, where one was generated.
    validation_dataset_hash: str | None
    #: Whether Groups 2 and 3 were reached at all.
    data_evaluated: bool

    @property
    def passed(self) -> bool:
        return all(item.passed for item in self.assertions)

    @property
    def rejection_reason(self) -> str | None:
        """The exact reason, recorded for every rejected pair."""
        failed = [item for item in self.assertions if not item.passed]

        if not failed:
            return None

        return "; ".join(
            f"Group {item.group} {item.name}: {item.detail}"
            for item in failed
        )


@dataclass(frozen=True)
class SelectionRecord:
    """The complete record commit B2 must contain."""

    method_identifier: str
    method_version: str
    range_low: int
    range_high: int
    excluded_seeds: tuple[int, ...]
    minimum_separation: int
    candidate_pairs: int
    timestamp: str
    candidates: tuple[CandidateResult, ...]
    selected: CandidateResult | None
    exhausted: bool
    stage: str = field(default="Stage A candidate-pair eligibility")

    @property
    def development_seed(self) -> int | None:
        return self.selected.development_seed if self.selected else None

    @property
    def held_out_seed(self) -> int | None:
        return self.selected.held_out_seed if self.selected else None


def draw_pair() -> tuple[int, int]:
    """
    One ordered candidate pair, drawn cryptographically.

    `100000000 + secrets.randbelow(900000000)` for each value, exactly as
    registered. The first value is D and the second is H.
    """
    return (
        RANGE_LOW + secrets.randbelow(RANGE_SPAN),
        RANGE_LOW + secrets.randbelow(RANGE_SPAN),
    )


def group_one_assertions(
    development_seed: int,
    held_out_seed: int,
) -> tuple[AssertionResult, ...]:
    """
    Properties of the drawn numbers. Evaluable at draw time, needing no
    data.
    """
    in_range = all(
        RANGE_LOW <= value <= RANGE_HIGH
        for value in (development_seed, held_out_seed)
    )
    excluded = [
        value
        for value in (development_seed, held_out_seed)
        if value in EXCLUDED_SEEDS
    ]
    separation = abs(development_seed - held_out_seed)

    return (
        AssertionResult(
            group=1,
            name="range",
            passed=in_range,
            detail=(
                f"D={development_seed}, H={held_out_seed}, permitted "
                f"{RANGE_LOW}-{RANGE_HIGH}"
            ),
        ),
        AssertionResult(
            group=1,
            name="exclusions",
            passed=not excluded,
            detail=(
                f"excluded values drawn: {excluded}"
                if excluded
                else f"neither value is in {list(EXCLUDED_SEEDS)}"
            ),
        ),
        AssertionResult(
            group=1,
            name="separation",
            passed=separation >= MINIMUM_SEPARATION,
            detail=(
                f"abs(D - H) = {separation}, required >= "
                f"{MINIMUM_SEPARATION}"
            ),
        ),
        AssertionResult(
            group=1,
            name="distinctness",
            passed=development_seed != held_out_seed,
            detail=(
                "implied by separation, and asserted separately: "
                f"D {'!=' if development_seed != held_out_seed else '=='} H"
            ),
        ),
    )


def group_two_assertions(
    dataset: SyntheticDataset,
) -> tuple[AssertionResult, ...]:
    """
    The deterministic generator assertions, as a regression guard.

    These hold for *every* seed in the range, so they cannot discriminate
    between candidate pairs. They are asserted against a generator
    regression, not as selection criteria, and the contract lists them for
    exactly that reason.
    """
    counts = dataset.counts
    origin = dataset.origin_counts

    if origin is None:
        raise SeedSelectionError(
            "A gated split must carry origin counts; Stage A cannot be "
            "evaluated without them."
        )

    identifiers = [
        project.external_id
        for project in dataset.projects
        if project.external_id is not None
    ]
    sizes = (
        ("projects", counts.projects, GATED_MIN_PROJECTS),
        ("activities", counts.activities, GATED_MIN_ACTIVITIES),
        ("positives", counts.positives, GATED_MIN_POSITIVES),
        ("negatives", counts.negatives, GATED_MIN_NEGATIVES),
        ("events", counts.events, GATED_MIN_EVENTS),
    )

    return (
        AssertionResult(
            group=2,
            name="minimum sizes",
            passed=all(actual >= minimum for _, actual, minimum in sizes),
            detail=", ".join(
                f"{name} {actual} >= {minimum}"
                for name, actual, minimum in sizes
            ),
        ),
        AssertionResult(
            group=2,
            name="one report per event",
            passed=origin.reports == counts.events,
            detail=f"{origin.reports} reports, {counts.events} events",
        ),
        AssertionResult(
            group=2,
            name="identified-project threshold",
            passed=(
                origin.projects_with_identifier == EXPECTED_CODED_PROJECTS
            ),
            detail=(
                f"{origin.projects_with_identifier} coded projects, "
                f"exactly {EXPECTED_CODED_PROJECTS} required"
            ),
        ),
        AssertionResult(
            group=2,
            name="at least one unidentified project",
            passed=origin.projects_without_identifier > 0,
            detail=(
                f"{origin.projects_without_identifier} projects carry no "
                "identifier"
            ),
        ),
        AssertionResult(
            group=2,
            name="identifier uniqueness",
            passed=len(set(identifiers)) == len(identifiers),
            detail=(
                f"{len(set(identifiers))} distinct of {len(identifiers)}"
            ),
        ),
        AssertionResult(
            group=2,
            name="partition prefix",
            passed=all(
                identifier.startswith(f"{dataset.partition}-")
                for identifier in identifiers
            ),
            detail=(
                f"every identifier starts with {dataset.partition!r} "
                "followed by a hyphen"
            ),
        ),
    )


def group_three_assertion(
    dataset: SyntheticDataset,
) -> AssertionResult:
    """
    `blind_spot_reports > 0`.

    The only listed assertion that can actually reject a pair on the data.
    Realized at 15 on the first gated split at these parameters, so
    failure is improbable but possible.
    """
    origin = dataset.origin_counts

    return AssertionResult(
        group=3,
        name="blind_spot_reports > 0",
        passed=origin.blind_spot_reports != 0,
        detail=(
            f"{origin.blind_spot_reports} cross-project reports name the "
            "project they were imported into"
        ),
    )


def validate_candidate(
    position: int,
    development_seed: int,
    held_out_seed: int,
) -> CandidateResult:
    """
    Stage A for one candidate pair, assertion by assertion.

    Group 1 is evaluated first and, where it fails, the data assertions
    are **not** reached: generating a split under a seed that is out of
    range or too close to its partner would be generating data under a
    value the procedure has already rejected. The pair is still recorded
    with its Group 1 results and its exact reason, as the contract
    requires of every rejected pair.
    """
    group_one = group_one_assertions(development_seed, held_out_seed)

    if not all(item.passed for item in group_one):
        return CandidateResult(
            position=position,
            development_seed=development_seed,
            held_out_seed=held_out_seed,
            assertions=group_one,
            validation_dataset_hash=None,
            data_evaluated=False,
        )

    # Validation-only generation, development split only. Labelled by the
    # generator itself, and the held-out split is unreachable from here.
    from evaluation.held_out import dataset_hash

    if LOCATOR_DEVELOPMENT in SPLIT_SEEDS:
        # Stage A ran once, before the seed existed, and its results are
        # recorded in docs/phase-b2-seed-draw.md. The override it needed
        # is refused now that a seed is committed, so the data groups
        # cannot be re-evaluated — and must not be, since re-running
        # Stage A against a committed seed would be validating a decision
        # already taken.
        raise SeedSelectionError(
            "Stage A is complete and its results are recorded: a seed is "
            f"already committed for {LOCATOR_DEVELOPMENT!r}, so the "
            "validation-only override is spent and Groups 2 and 3 cannot "
            "be re-evaluated. Group 1 remains checkable from the "
            "committed values."
        )

    dataset = generate_gated_dataset(
        LOCATOR_DEVELOPMENT, validation_seed=development_seed
    )
    validate_dataset(dataset)

    if not dataset.validation_only:
        raise SeedSelectionError(
            "A Stage A split must be labelled validation-only; this one "
            "is not, so it could be mistaken for an evaluation artifact."
        )

    return CandidateResult(
        position=position,
        development_seed=development_seed,
        held_out_seed=held_out_seed,
        assertions=(
            *group_one,
            *group_two_assertions(dataset),
            group_three_assertion(dataset),
        ),
        validation_dataset_hash=dataset_hash(dataset),
        data_evaluated=True,
    )


def run_selection(
    pairs: Sequence[tuple[int, int]] | None = None,
) -> SelectionRecord:
    """
    Draw ten ordered candidate pairs and select the first passing Stage A.

    `pairs` exists so that the machinery can be exercised on pre-declared
    values without drawing; **a real run passes nothing** and the values
    come from `secrets.randbelow`. Supplying more than ten is refused,
    because the registered procedure forbids an eleventh pair.

    Evaluation **stops at the first passing pair**, so later pairs are
    recorded as undrawn rather than evaluated. That is what "the first
    pair passing Stage A is selected" means: the procedure does not
    compare pairs, and it never chooses among several that pass.
    """
    if pairs is None and LOCATOR_DEVELOPMENT in SPLIT_SEEDS:
        # The prohibition is on a second **draw**. It is scoped to the
        # drawing path, because `pairs` draws nothing: that path evaluates
        # declared values and exists so the registered assertions stay
        # exercisable after the draw has happened.
        raise SeedSelectionError(
            f"A seed is already recorded for {LOCATOR_DEVELOPMENT!r}. The "
            "draw happens once, in commit B2; re-running it would be a "
            "second draw, which the procedure forbids."
        )

    if pairs is not None and len(pairs) > CANDIDATE_PAIRS:
        raise SeedSelectionError(
            f"The procedure draws exactly {CANDIDATE_PAIRS} pairs and "
            f"forbids an eleventh; got {len(pairs)}."
        )

    timestamp = datetime.now(timezone.utc).isoformat()
    results: list[CandidateResult] = []
    selected: CandidateResult | None = None

    for position in range(1, CANDIDATE_PAIRS + 1):
        if pairs is not None:
            if position > len(pairs):
                break

            development_seed, held_out_seed = pairs[position - 1]
        else:
            development_seed, held_out_seed = draw_pair()

        result = validate_candidate(
            position, development_seed, held_out_seed
        )
        results.append(result)

        if result.passed:
            selected = result
            break

    return SelectionRecord(
        method_identifier=METHOD_IDENTIFIER,
        method_version=METHOD_VERSION,
        range_low=RANGE_LOW,
        range_high=RANGE_HIGH,
        excluded_seeds=EXCLUDED_SEEDS,
        minimum_separation=MINIMUM_SEPARATION,
        candidate_pairs=CANDIDATE_PAIRS,
        timestamp=timestamp,
        candidates=tuple(results),
        selected=selected,
        exhausted=selected is None,
    )


def format_record(record: SelectionRecord) -> str:
    """The record as text, for commit B2 to carry verbatim."""
    lines = [
        "PlanBridge Phase B2 - seed selection",
        "=" * 78,
        "",
        f"Method              {record.method_identifier}",
        f"Method version      {record.method_version}",
        f"Permitted range     {record.range_low}-{record.range_high}, "
        "inclusive",
        f"Exclusions          {list(record.excluded_seeds)} (outside the "
        "range; retained belt-and-braces)",
        f"Minimum separation  abs(D - H) >= {record.minimum_separation}",
        f"Candidate pairs     exactly {record.candidate_pairs}, no more",
        f"Source of values    secrets.randbelow - no person chooses them",
        f"Executed at         {record.timestamp}",
        f"Stage               {record.stage}",
        "",
        "Stage A is NOT every structural assertion. Group 4 compares the",
        "two splits, so it needs the held-out split to exist and is",
        "deferred to Stage B at step 7. A selected pair has passed Stage A",
        "candidate-pair eligibility only.",
        "",
        "-" * 78,
        "",
    ]

    for candidate in record.candidates:
        lines += [
            f"Candidate pair {candidate.position} of "
            f"{record.candidate_pairs}",
            f"  D = {candidate.development_seed}",
            f"  H = {candidate.held_out_seed}",
        ]

        if candidate.validation_dataset_hash:
            lines += [
                "  validation-only development split hash:",
                f"    {candidate.validation_dataset_hash}",
            ]

        lines += ["  assertions:"]
        lines += [
            f"    [{item.verdict}] Group {item.group} {item.name}"
            f"\n            {item.detail}"
            for item in candidate.assertions
        ]

        if not candidate.data_evaluated:
            lines += [
                "    Groups 2 and 3 not reached: Group 1 rejected this "
                "pair, so no",
                "    split was generated under it.",
            ]

        lines += [
            f"  verdict: {'SELECTED' if candidate.passed else 'REJECTED'}",
        ]

        if candidate.rejection_reason:
            lines += [f"  rejection reason: {candidate.rejection_reason}"]

        lines += [""]

    undrawn = record.candidate_pairs - len(record.candidates)

    if undrawn > 0:
        lines += [
            f"Pairs {len(record.candidates) + 1} to "
            f"{record.candidate_pairs}: not drawn. The procedure stops at "
            "the first",
            "pair passing Stage A, so no further pair was generated or "
            "evaluated.",
            "",
        ]

    lines += ["-" * 78, ""]

    if record.selected is None:
        lines += [
            "OUTCOME: all ten candidate pairs failed. The procedure STOPS.",
            "",
            "There is no eleventh pair. No further draw may occur until a",
            "separately documented amendment is agreed. Exhaustion is an",
            "outcome to be reported, not a reason to continue drawing.",
        ]
    else:
        lines += [
            f"OUTCOME: candidate pair {record.selected.position} selected, "
            "being the first to pass Stage A.",
            "",
            f"  D (development) = {record.development_seed}",
            f"  H (held-out)    = {record.held_out_seed}",
            "",
            "H is NOT generated by this commit. It is spent the moment "
            "held-out",
            "generation begins, which may not happen before the step 6 "
            "freeze.",
        ]

    return "\n".join(lines)


def main() -> None:
    print(format_record(run_selection()))


if __name__ == "__main__":
    main()
