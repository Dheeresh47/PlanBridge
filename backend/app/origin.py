"""
Computing a progress report's project-origin state.

Pure: this module takes values, touches no database, performs no mutation
and knows nothing of FastAPI. It decides which project a report belongs to
from the evidence available, and nothing else.

Two rules from the project contract shape it.

Origin is never inferred from similarity. Nothing here reads an activity
name, a matching score, a candidate ranking or anything else the matcher
produces. The gate exists because text similarity cannot establish which
project a report belongs to, so a dependency on the matcher would defeat
it. That is why this module imports nothing from `app.matching`, including
its normalization helper, and why a test pins the two normalizations to the
same behaviour instead.

The state is computed, never stored. There is no `origin_state` column: a
stored copy could drift from the evidence it summarizes, exactly as a
stored routing outcome could. The same evidence always yields the same
state.
"""

from dataclasses import dataclass
from typing import Iterable, Sequence


VERIFIED = "verified"
UNVERIFIED = "unverified"
CONFLICT = "conflict"

#: Every origin state, in no particular order: there is no precedence
#: between states, only between the evidence that produces them.
ORIGIN_STATES = (VERIFIED, UNVERIFIED, CONFLICT)

# How a state was established.
SOURCE_IDENTIFIER = "source_identifier"
HUMAN_CONFIRMATION = "human_confirmation"
HUMAN_REJECTION = "human_rejection"

#: The bases a stored assertion may carry.
ASSERTION_BASES = (HUMAN_CONFIRMATION, HUMAN_REJECTION)

# Why a state was reached, where no basis established it.
SOURCE_NAMES_ANOTHER_PROJECT = "source_identifier_names_another_project"
REVIEWER_REJECTED_ORIGIN = "reviewer_rejected_origin"
IDENTIFIER_NOT_COMPARABLE = "project_identifier_not_comparable"
NO_ORIGIN_EVIDENCE = "no_origin_evidence"


class OriginError(ValueError):
    """Raised for assertion evidence that cannot describe a history."""


def normalize_identifier(value: str | None) -> str:
    """
    The form identifiers are compared in: trimmed and case-folded.

    Deliberately a copy of the matcher's rule rather than an import of it.
    `lower` is used rather than `str.casefold`, because agreeing with the
    matcher's existing normalization is the binding requirement and the two
    differ for a few non-ASCII characters. A test pins that agreement, so
    the duplication cannot drift unnoticed.

    Normalization is applied in application code, never in SQL: PostgreSQL
    `lower()` is locale-dependent, so an SQL-side comparison could disagree
    with this one and reach a different state from the same rows.
    """
    return (value or "").strip().lower()


@dataclass(frozen=True)
class AssertionRecord:
    """One stored assertion, as values rather than an ORM row."""

    sequence: int
    basis: str

    def __post_init__(self) -> None:
        if self.sequence < 1:
            raise OriginError(
                f"An assertion's sequence starts at 1; got {self.sequence}."
            )

        if self.basis not in ASSERTION_BASES:
            raise OriginError(
                f"Unknown assertion basis {self.basis!r}; expected one of "
                f"{ASSERTION_BASES}."
            )


@dataclass(frozen=True)
class OriginState:
    """A report's origin state and the evidence behind it."""

    state: str
    #: What established the state, where something did: a source identifier
    #: or a reviewer's confirmation. None where no evidence established it.
    basis: str | None
    #: Why this state was reached. Always present.
    reason: str
    #: True where a reviewer asserted against conflicting source metadata.
    #: Informational only: it never changes the state, is not a state of
    #: its own and adds no routing outcome. It exists so that such an
    #: assertion is visible rather than silently discarded.
    assertion_against_source_conflict: bool = False

    @property
    def verified(self) -> bool:
        """Whether matching may proceed for this report."""
        return self.state == VERIFIED


def effective_assertion(
    assertions: Iterable[AssertionRecord],
) -> AssertionRecord | None:
    """
    The assertion that decides, which is the one with the highest sequence.

    Earlier assertions are history: a correction supersedes rather than
    overwrites, so a report may hold several and only the latest is read.
    """
    latest: AssertionRecord | None = None
    seen: set[int] = set()

    for assertion in assertions:
        if assertion.sequence in seen:
            raise OriginError(
                "Two assertions share sequence "
                f"{assertion.sequence}; an assertion history has one row "
                "per position."
            )

        seen.add(assertion.sequence)

        if latest is None or assertion.sequence > latest.sequence:
            latest = assertion

    return latest


def compute_origin_state(
    reported_project_id: str | None,
    project_external_id: str | None,
    assertions: Sequence[AssertionRecord] = (),
) -> OriginState:
    """
    The contract's five-step precedence, in order.

    Identifiers are comparable only when the report supplied one and the
    project has an identifier to compare it against. Where either is
    missing there is nothing to compare, which is not the same as a
    comparison that disagreed, so it never yields `conflict`.

    1. Comparable identifiers that differ -> conflict.
    2. Comparable identifiers that match -> verified, by source.
    3. An effective assertion exists -> verified or conflict, by its basis.
    4. An identifier was supplied but could not be compared, and no
       assertion exists -> unverified.
    5. Otherwise -> unverified.

    Comparable source evidence therefore always precedes a human
    assertion, and a source conflict cannot be overridden by a
    confirmation. An uncomparable identifier establishes nothing by itself,
    but it does not block a reviewer: a report in a project with no
    identifier still reaches `verified` by human confirmation.
    """
    assertion = effective_assertion(assertions)

    reported = normalize_identifier(reported_project_id)
    project = normalize_identifier(project_external_id)
    comparable = bool(reported) and bool(project)

    if comparable and reported != project:
        # Step 1. An assertion made against this conflict is reported, but
        # it does not resolve it.
        return OriginState(
            state=CONFLICT,
            basis=SOURCE_IDENTIFIER,
            reason=SOURCE_NAMES_ANOTHER_PROJECT,
            assertion_against_source_conflict=assertion is not None,
        )

    if comparable:
        # Step 2.
        return OriginState(
            state=VERIFIED,
            basis=SOURCE_IDENTIFIER,
            reason=SOURCE_IDENTIFIER,
        )

    if assertion is not None:
        # Step 3.
        if assertion.basis == HUMAN_CONFIRMATION:
            return OriginState(
                state=VERIFIED,
                basis=HUMAN_CONFIRMATION,
                reason=HUMAN_CONFIRMATION,
            )

        return OriginState(
            state=CONFLICT,
            basis=HUMAN_REJECTION,
            reason=REVIEWER_REJECTED_ORIGIN,
        )

    if reported:
        # Step 4. An identifier was supplied; the project has none, so it
        # could not be compared. Unavailable evidence is not disagreement.
        return OriginState(
            state=UNVERIFIED,
            basis=None,
            reason=IDENTIFIER_NOT_COMPARABLE,
        )

    # Step 5. Nothing was supplied and nobody has asserted anything, which
    # is the state every already-imported report is in.
    return OriginState(
        state=UNVERIFIED,
        basis=None,
        reason=NO_ORIGIN_EVIDENCE,
    )
