"""
Locator extraction and the conflict test.

Pure. This module reads a statement's text, a candidate activity's name and
a frozen locator registry, and returns a verdict. It touches no database,
computes no score, reads no ground-truth label, and decides no routing
outcome. It behaves identically on real and generated input, and it holds
no synthetic vocabulary: every term it recognizes comes from the registry
it is handed.

**What the verdict is for.** A locator conflict withholds the
`single_strong_candidate` outcome and makes `low_confidence` applicable
instead, with `locator_conflict` recorded as a distinct reason. That
routing change is not made here — this module only answers whether the two
sides conflict. The candidate keeps its score, its rank and its position
in the stored list whatever the verdict.

**Four states, not two.** `AGREEMENT`, `ABSTAINED` and `CONFLICT` partition
the population the rule is consulted for, which is what lets the
evaluation report the abstention rate, the conflict rate and the
true-claim sacrifice as three figures summing to that population. A caller
that never consulted the rule records no verdict at all, which is a fourth
state and not an abstention.

**The asymmetry is deliberate.** Every uncertainty abstains, so the rule
can only ever withhold a strong claim on positive evidence of
disagreement. Withholding a correct claim costs review workload;
manufacturing a conflict from a lexicon gap would be the rule producing
false evidence about the schedule, which the contract names as the one
failure mode it may not have.
"""

from dataclasses import dataclass
from typing import Mapping

from rapidfuzz.distance import Levenshtein

from app.locator_lexicon import (
    LocatorRegistry,
    normalize_locator_token,
)


#: The two sides share at least one member of every comparison both make.
AGREEMENT = "agreement"
#: No comparison could be made, or the evidence was indeterminate.
ABSTAINED = "abstained"
#: Some comparison both sides make has nothing in common.
CONFLICT = "conflict"

VERDICTS = (AGREEMENT, ABSTAINED, CONFLICT)

#: Maximum Levenshtein distance for a near-miss, and the minimum token
#: length it applies to. Both fixed by the contract: shorter tokens must
#: match exactly, so a damaged three-character token resolves to nothing
#: and the side simply stops being locator-bearing.
MAX_EDIT_DISTANCE = 1
MIN_FUZZY_LENGTH = 4

#: The edit-distance step is **asymmetric**: a token resolves to a
#: canonical term only where that term is strictly longer. An equal-length
#: near-miss resolves to nothing. Amended into the contract on 2026-11-14
#: after measurement; see "The edit-distance step is asymmetric". The
#: amendment only ever removes resolutions, so it can turn a missed
#: conflict into a caught one and never the reverse.
EDIT_DISTANCE_IS_ASYMMETRIC = True

#: Why a verdict abstained. Reported so an abstention rate can be read by
#: cause rather than as one undifferentiated number.
NOT_LOCATOR_BEARING_STATEMENT = "statement_not_locator_bearing"
NOT_LOCATOR_BEARING_CANDIDATE = "candidate_not_locator_bearing"
AMBIGUOUS_TOKEN = "token_matches_two_value_families"

#: Why a verdict conflicted.
KIND_SETS_DISJOINT = "kind_sets_disjoint"
VALUE_FAMILY_DISJOINT = "value_family_disjoint"

#: Resolution order, fixed by the contract and recorded here so a reader
#: does not have to infer it from the code. Exact and alias are one lookup
#: because the registry folds aliases into its tables and refuses an alias
#: that shadows a canonical token, so no token can resolve two ways.
RESOLUTION_ORDER = (
    "exact token match",
    "alias-table lookup",
    "prefix match",
    "edit-distance match",
)


@dataclass(frozen=True)
class LocatorExtraction:
    """
    One side's locators: its kind set, and its values per family.

    `ambiguous` records that some token resolved to more than one value
    family. The contract abstains in that case rather than choosing, so an
    ambiguous extraction is carried here and refused by the conflict test
    rather than silently reduced.
    """

    #: Canonical kind ids.
    kinds: frozenset[str]
    #: Family id -> the canonical value ids of that family present here.
    values: Mapping[str, frozenset[str]]
    #: True when a token matched two value families.
    ambiguous: bool

    @property
    def locator_bearing(self) -> bool:
        """
        Whether this side takes part in a comparison at all.

        At least one kind **and** at least one value. A side carrying kinds
        but no values, or values but no kinds, is a partial extraction and
        establishes nothing. Decided at the level of the side, because
        tokens are compared individually and never by position or
        adjacency, so which value accompanies which kind is not
        determinable and a fragment-level rule could not be implemented
        deterministically.
        """
        return bool(self.kinds) and bool(self.values)

    @property
    def families(self) -> frozenset[str]:
        """The families this side mentions at all."""
        return frozenset(self.values)


@dataclass(frozen=True)
class LocatorVerdict:
    """One comparison's outcome, with the evidence behind it."""

    outcome: str
    statement: LocatorExtraction
    candidate: LocatorExtraction
    #: Why it abstained or conflicted. Empty for agreement.
    reason: str
    #: The value families whose comparison was disjoint, in registry order.
    conflicting_families: tuple[str, ...]
    #: True when the kind sets themselves were disjoint.
    kind_conflict: bool

    def __post_init__(self) -> None:
        if self.outcome not in VERDICTS:
            raise ValueError(
                f"Unknown locator verdict {self.outcome!r}; expected one of "
                f"{list(VERDICTS)}."
            )

    @property
    def conflicted(self) -> bool:
        return self.outcome == CONFLICT

    @property
    def abstained(self) -> bool:
        return self.outcome == ABSTAINED

    @property
    def agreed(self) -> bool:
        return self.outcome == AGREEMENT


def _resolve(
    token: str,
    table: Mapping[str, object],
) -> tuple[object | None, bool]:
    """
    Resolve one token against one lookup table, in the fixed order.

    Returns the table's value and whether the resolution was ambiguous.
    Exact and alias first, because the registry folds aliases in; then
    prefix; then edit distance. The order matters because an alias and a
    near-miss could otherwise resolve differently depending on which was
    tried first.

    A token matching two canonical entries at the same step is ambiguous,
    and the caller abstains rather than choosing between them.
    """
    exact = table.get(token)

    if exact is not None:
        return exact, False

    if len(token) >= MIN_FUZZY_LENGTH:
        # Prefix: the shorter of the two is a prefix of the longer and is
        # itself at least MIN_FUZZY_LENGTH characters.
        prefixed = [
            value
            for canonical, value in table.items()
            if canonical != token
            and (
                canonical.startswith(token)
                or (
                    len(canonical) >= MIN_FUZZY_LENGTH
                    and token.startswith(canonical)
                )
            )
        ]

        if len(prefixed) == 1:
            return prefixed[0], False

        if len(prefixed) > 1:
            return None, True

        # Asymmetric: a near-miss resolves only where the canonical term
        # is strictly longer than the token. The symmetric rule resolved
        # the generated actions `pour` to the ordinal `four` and `test` to
        # the compass `west`, both 4 characters, which injected a spurious
        # value into roughly a fifth of generated text and cleared
        # comparisons the rule exists to catch. Every variant the
        # generator produces is shorter than its canonical term, because
        # its typo transformation deletes a character and its abbreviation
        # transformation truncates, so none of those is lost.
        near = [
            value
            for canonical, value in table.items()
            if len(canonical) > len(token)
            and Levenshtein.distance(
                token, canonical, score_cutoff=MAX_EDIT_DISTANCE
            )
            <= MAX_EDIT_DISTANCE
        ]

        if len(near) == 1:
            return near[0], False

        if len(near) > 1:
            return None, True

    return None, False


def extract_locators(
    text: str | None,
    registry: LocatorRegistry,
) -> LocatorExtraction:
    """
    Extract one side's locators from text.

    Order-insensitive and typographically tolerant, both of which are
    load-bearing rather than refinements: a positional, exact-match variant
    was measured against this one and wrongly withheld 28 of 263 true
    claims, because reordered text breaks adjacency and because
    abbreviations and single-character typos read as conflicting values.

    Tokens the registry does not recognize are ignored, never treated as
    locators.
    """
    normalized = normalize_locator_token(text or "")

    kinds: set[str] = set()
    values: dict[str, set[str]] = {}
    ambiguous = False

    for token in normalized.split():
        kind, kind_ambiguous = _resolve(token, registry.kind_tokens)
        value, value_ambiguous = _resolve(token, registry.value_tokens)

        if kind_ambiguous or value_ambiguous:
            ambiguous = True
            continue

        if kind is not None and value is not None:
            # One token reading as both a kind and a value would put it on
            # both sides of a comparison. The registry refuses such a
            # lexicon, so this is a guard rather than an expected path.
            ambiguous = True
            continue

        if kind is not None:
            kinds.add(str(kind))
            continue

        if value is not None:
            family, value_id = value
            values.setdefault(family, set()).add(value_id)

    return LocatorExtraction(
        kinds=frozenset(kinds),
        values={
            family: frozenset(members) for family, members in values.items()
        },
        ambiguous=ambiguous,
    )


def compare_locators(
    statement: LocatorExtraction,
    candidate: LocatorExtraction,
    registry: LocatorRegistry,
) -> LocatorVerdict:
    """
    The conflict test, over two already-extracted sides.

    A **conflict** exists if and only if there is at least one kind set or
    value family that both sides mention and in which their sets are
    disjoint. Equivalently: compare only what both sides speak about, and
    conflict on any such comparison where they have nothing in common.

    Partial overlap is **not** a conflict. Where both sides mention a
    family and their value sets intersect without being equal, the
    comparison is cleared: a shared member is positive evidence of
    agreement, and the extra values make the comparison ambiguous about
    scope rather than contradictory about place. A single shared member
    clears that comparison whatever else either side mentions.
    """
    def abstain(reason: str) -> LocatorVerdict:
        return LocatorVerdict(
            outcome=ABSTAINED,
            statement=statement,
            candidate=candidate,
            reason=reason,
            conflicting_families=(),
            kind_conflict=False,
        )

    if statement.ambiguous or candidate.ambiguous:
        return abstain(AMBIGUOUS_TOKEN)

    if not statement.locator_bearing:
        return abstain(NOT_LOCATOR_BEARING_STATEMENT)

    if not candidate.locator_bearing:
        return abstain(NOT_LOCATOR_BEARING_CANDIDATE)

    kind_conflict = statement.kinds.isdisjoint(candidate.kinds)

    shared_families = statement.families & candidate.families
    conflicting = tuple(
        family
        for family in registry.families
        if family in shared_families
        and statement.values[family].isdisjoint(candidate.values[family])
    )

    if kind_conflict or conflicting:
        return LocatorVerdict(
            outcome=CONFLICT,
            statement=statement,
            candidate=candidate,
            reason=(
                KIND_SETS_DISJOINT if kind_conflict else VALUE_FAMILY_DISJOINT
            ),
            conflicting_families=conflicting,
            kind_conflict=kind_conflict,
        )

    # Every comparison both sides make has been cleared, so this is
    # agreement. That includes the case where the kind sets intersect and
    # the two sides name values from no family in common: the kind-set
    # comparison was made and shared, and the contract's test is "conflict
    # if and only if some comparison both sides make is disjoint", with
    # every other case not a conflict. Abstaining here instead would add an
    # abstention case the contract's tables do not list. See the module
    # note on `bay one` against `bay alpha`.
    return LocatorVerdict(
        outcome=AGREEMENT,
        statement=statement,
        candidate=candidate,
        reason="",
        conflicting_families=(),
        kind_conflict=False,
    )


def locator_verdict(
    statement_text: str | None,
    candidate_name: str | None,
    registry: LocatorRegistry,
) -> LocatorVerdict:
    """
    Extract both sides and compare them.

    The statement's own text and the candidate activity's name, both raw:
    this rule applies its own normalization, not the matcher's
    `matching_text`, which may change under its own matcher version.

    Nothing here reads a truth field, a score, a rank or an origin state.
    """
    return compare_locators(
        extract_locators(statement_text, registry),
        extract_locators(candidate_name, registry),
        registry,
    )
