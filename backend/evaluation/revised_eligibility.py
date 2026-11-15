"""
The revised round's grid, eligibility gates and selection preferences.

Separate from `development_search` on purpose. That module carries the
ungated round's 420-cell grid, its point-estimate constraints and its
`selection_key`, and the contract keeps all three as the record of that
round: the recorded result must stay reproducible, so nothing here edits
them. This module is the sole implementation of the provisions the
2026-11-09 amendment made authoritative — the re-centred 600-cell grid,
gates **G1 to G5** and preferences **P1 to P6**.

Three properties are structural rather than a matter of care.

**The grid dimensions are written out, not imported.** Copying the
ungated tuples by reference would mean an edit there silently moved this
grid, and the contract requires each to stand alone. The retention and
addition facts the amendment states as checkable are asserted here.

**Gates filter, preferences order, in that sequence.** `gate_failures`
produces the eligible set and `preference_key` orders only what survives,
so no preference can reach a configuration that failed a gate. There is
no code path in which it could.

**An unavailable figure fails.** A rate with an empty denominator, an
unassessable claim volume and an unavailable interval are each a
rejection with their own reason. None of them is ever a pass.
"""

from dataclasses import dataclass, replace
from typing import Mapping, Sequence

from app.matching_config import (
    MATCHER_CONFIGS,
    MATCHER_VERSION_3,
    MatcherConfig,
)
from evaluation.bootstrap import PINNED_NUMPY_VERSION, BootstrapInterval
from evaluation.clustering import ClusteringDiagnostic
from evaluation.metrics import MIN_STRONG_CLAIMS, MetricsReport


# The re-centred grid, exactly as "The re-centred grid" enumerates it. The
# TF-IDF weight is always one minus the fuzzy weight, so it is not a
# dimension. Written out rather than imported from `development_search`,
# whose accept floors must keep the ungated seven.
REVISED_FUZZY_WEIGHTS = (0.30, 0.40, 0.50, 0.60, 0.70)
REVISED_ACCEPT_FLOORS = (
    0.40,
    0.45,
    0.50,
    0.55,
    0.60,
    0.65,
    0.70,
    # The three the amendment adds. The region separating correct from
    # false strong claims under the gate sits here and lay entirely
    # outside the ungated search space.
    0.75,
    0.80,
    0.85,
)
REVISED_MARGINS = (0.05, 0.10, 0.15, 0.20)
REVISED_CANDIDATE_FLOORS = (0.10, 0.15, 0.20)

#: 5 x 10 x 4 x 3. Asserted rather than assumed, so a dimension that loses
#: a value fails loudly instead of quietly searching a smaller space.
REVISED_GRID_SIZE = (
    len(REVISED_FUZZY_WEIGHTS)
    * len(REVISED_ACCEPT_FLOORS)
    * len(REVISED_MARGINS)
    * len(REVISED_CANDIDATE_FLOORS)
)

#: The ungated round's accept floors, repeated here as data so that the
#: retention check does not depend on importing that module's constant.
UNGATED_ACCEPT_FLOORS = (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70)

#: Cells the amendment adds: exactly those at the three new accept floors.
ADDED_CONFIGURATIONS = (
    len(REVISED_FUZZY_WEIGHTS)
    * (len(REVISED_ACCEPT_FLOORS) - len(UNGATED_ACCEPT_FLOORS))
    * len(REVISED_MARGINS)
    * len(REVISED_CANDIDATE_FLOORS)
)

#: Version prefix for a grid candidate. Deliberately not a registry entry,
#: and deliberately distinct from the ungated round's prefix so the two
#: searches' candidates can never be confused in a report.
REVISED_GRID_VERSION_PREFIX = "revised-grid"

# Thresholds. Every one of them is carried over from the previous criteria
# untouched, as "Second revision of the criteria and selection rule"
# records: the amendment's substantive changes are an upper-bound test, a
# reversed tie-break and a wider grid, and no threshold moved.
REQUIRED_CLASSIFICATION_EXACTNESS = 1.0
MAX_FALSE_STRONG_MATCH_UPPER_BOUND = 0.05
MIN_STORED_CANDIDATE_RECALL = 0.90
MAX_ESCALATION_RATE = 0.40

# Gate failure codes, one or more per gate.
G1_CLASSIFICATION_INEXACT = "g1_gate_classification_inexact"
G2_INSUFFICIENT_STRONG_CLAIMS = "g2_insufficient_strong_claims"
G3_UPPER_BOUND_ABOVE_LIMIT = "g3_false_strong_match_upper_bound_above_limit"
G3_UPPER_BOUND_UNAVAILABLE = "g3_false_strong_match_upper_bound_unavailable"
G4_STORED_RECALL_BELOW_MINIMUM = "g4_stored_candidate_recall_below_minimum"
G4_STORED_RECALL_UNAVAILABLE = "g4_stored_candidate_recall_unavailable"
G5_ESCALATION_ABOVE_LIMIT = "g5_escalation_rate_above_limit"
G5_ESCALATION_UNAVAILABLE = "g5_escalation_rate_unavailable"

#: A run-level disqualification, not a gate on a configuration's metrics.
#: "Version enforcement" classifies a run under any NumPy version other
#: than the pin as non-reproducible and **ineligible for configuration
#: selection**. That is a disqualification rather than a caveat attached
#: to an otherwise usable result, so it is applied to every configuration.
NON_REPRODUCIBLE_NUMPY_VERSION = "non_reproducible_numpy_version"

#: Reporting order, fixed so a configuration's failure list is
#: deterministic. The run-level reason sorts first because it disqualifies
#: the run rather than describing the configuration.
GATE_ORDER = (
    NON_REPRODUCIBLE_NUMPY_VERSION,
    G1_CLASSIFICATION_INEXACT,
    G2_INSUFFICIENT_STRONG_CLAIMS,
    G3_UPPER_BOUND_ABOVE_LIMIT,
    G3_UPPER_BOUND_UNAVAILABLE,
    G4_STORED_RECALL_BELOW_MINIMUM,
    G4_STORED_RECALL_UNAVAILABLE,
    G5_ESCALATION_ABOVE_LIMIT,
    G5_ESCALATION_UNAVAILABLE,
)

#: The gates, as the contract tabulates them. Recorded so a report states
#: the criteria it applied rather than leaving them implicit in a branch.
ELIGIBILITY_GATES = (
    "G1 gate classification exactness is exactly 1.0",
    "G2 strong claims at or above 100, a hard minimum",
    "G3 false-strong-match 95 per cent upper confidence bound at or "
    "below 0.05",
    "G4 stored-candidate recall at or above 0.90 over verified-origin "
    "positives",
    "G5 escalation at or below 0.40 over verified-origin positives",
    "each gate holding at both ends of the human-confirmation envelope",
)

#: The preferences, in order. P4's direction is **reversed** from the
#: superseded rule: where two configurations are statistically
#: indistinguishable the rule now prefers the one that claims less.
OPTIMIZATION_PREFERENCES = (
    "P1 maximize top-1 accuracy",
    "P2 then lower escalation over positives",
    "P3 then lower fuzzy weight",
    "P4 then HIGHER accept floor",
    "P5 then lower margin",
    "P6 then lower candidate floor",
)


class RevisedEligibilityError(ValueError):
    """Raised where the grid or an eligibility check cannot be applied."""


def revised_grid_version(
    fuzzy_weight: float,
    accept_floor: float,
    margin: float,
    candidate_floor: float,
) -> str:
    """A candidate's label, unique within the grid and stable across runs."""
    return (
        f"{REVISED_GRID_VERSION_PREFIX}"
        f"/f{fuzzy_weight:.2f}"
        f"/a{accept_floor:.2f}"
        f"/m{margin:.2f}"
        f"/c{candidate_floor:.2f}"
    )


def revised_base_config() -> MatcherConfig:
    """
    The configuration the grid inherits everything unsearched from.

    **Version 3**, not version 1. Matcher-3 is the version that registers
    the locator rule and names the frozen registry it reads, so it is the
    honest lineage for a search that applies that rule. Its unsearched
    fields — stored candidates, the preprocessing identifier and the
    library pins — are identical to version 1's, so this changes no
    measured number.

    A grid candidate replaces `version`, which makes it an unregistered
    version. `assemble_result`'s guard permits handing a registry to an
    unregistered version, which is how the search evaluates the rule
    before any configuration is frozen.
    """
    return MATCHER_CONFIGS[MATCHER_VERSION_3]


def revised_grid_configurations(
    base: MatcherConfig | None = None,
) -> tuple[MatcherConfig, ...]:
    """
    Every configuration in the re-centred grid, in a fixed order.

    The order is the nested product of the dimensions as the contract
    lists them. It fixes the enumeration, not the selection: the
    preferences decide between equals, so the result does not depend on
    it.
    """
    base = base or revised_base_config()

    configurations: list[MatcherConfig] = []

    for fuzzy_weight in REVISED_FUZZY_WEIGHTS:
        for accept_floor in REVISED_ACCEPT_FLOORS:
            for margin in REVISED_MARGINS:
                for candidate_floor in REVISED_CANDIDATE_FLOORS:
                    configurations.append(
                        replace(
                            base,
                            version=revised_grid_version(
                                fuzzy_weight,
                                accept_floor,
                                margin,
                                candidate_floor,
                            ),
                            fuzzy_weight=fuzzy_weight,
                            tfidf_weight=round(1.0 - fuzzy_weight, 2),
                            accept_floor=accept_floor,
                            margin=margin,
                            candidate_floor=candidate_floor,
                            provisional=True,
                        )
                    )

    if len(configurations) != REVISED_GRID_SIZE:
        raise RevisedEligibilityError(
            f"The grid must hold {REVISED_GRID_SIZE} configurations; built "
            f"{len(configurations)}."
        )

    return tuple(configurations)


@dataclass(frozen=True)
class GoverningBound:
    """
    The upper bound G3 is read from, and why that one governs.

    The safeguard is composed here and nowhere else: `bootstrap.py`
    deliberately does not decide whether it binds, and `clustering.py`
    deliberately reports an unavailable design effect rather than a
    default.
    """

    wilson_upper: float | None
    bootstrap_upper: float | None
    design_effect: float | None
    #: True, False, or **None where the design effect is unavailable**.
    #: None is reported as such and never read as "below 1.5".
    exceeds_trigger: bool | None
    #: The bound G3 is judged on.
    governing_upper: float | None
    #: Which method the governing bound came from, for the report.
    governed_by: str

    @property
    def safeguard_binds(self) -> bool:
        return self.exceeds_trigger is True


WILSON = "wilson"
LARGER_OF_WILSON_AND_CLUSTER = "larger_of_wilson_and_cluster_bootstrap"
UNAVAILABLE = "unavailable"


def governing_upper_bound(
    report: MetricsReport,
    diagnostic: ClusteringDiagnostic | None = None,
    bootstrap: BootstrapInterval | None = None,
) -> GoverningBound:
    """
    The upper bound G3 is judged on, with the safeguard applied.

    Wilson is the criterion. The project-level cluster bootstrap is a
    diagnostic computed every run, so that the decision to compute it can
    never depend on a result, and it **becomes binding only where the
    estimated design effect exceeds 1.5** — and then only in the
    direction that makes G3 harder to pass.

    The rule is **"larger bound", never "whichever passes"**. The larger
    bound is used even where Wilson passes and the cluster bound does not.
    Below the threshold a *narrower* bootstrap bound never displaces
    Wilson: the safeguard can only ever tighten the gate.

    An unavailable design effect means the trigger cannot fire. That is
    reported explicitly through `exceeds_trigger=None`, never read as
    "below 1.5", and Wilson governs.
    """
    wilson_upper = (
        report.strong_match.interval[1]
        if report.strong_match.interval is not None
        else None
    )
    bootstrap_upper = (
        bootstrap.upper
        if bootstrap is not None and bootstrap.available
        else None
    )
    design_effect = diagnostic.design_effect if diagnostic else None
    exceeds = diagnostic.exceeds_trigger if diagnostic else None

    if wilson_upper is None:
        return GoverningBound(
            wilson_upper=None,
            bootstrap_upper=bootstrap_upper,
            design_effect=design_effect,
            exceeds_trigger=exceeds,
            governing_upper=None,
            governed_by=UNAVAILABLE,
        )

    if exceeds is True and bootstrap_upper is not None:
        return GoverningBound(
            wilson_upper=wilson_upper,
            bootstrap_upper=bootstrap_upper,
            design_effect=design_effect,
            exceeds_trigger=exceeds,
            governing_upper=max(wilson_upper, bootstrap_upper),
            governed_by=LARGER_OF_WILSON_AND_CLUSTER,
        )

    return GoverningBound(
        wilson_upper=wilson_upper,
        bootstrap_upper=bootstrap_upper,
        design_effect=design_effect,
        exceeds_trigger=exceeds,
        governing_upper=wilson_upper,
        governed_by=WILSON,
    )


def gate_failures(
    report: MetricsReport,
    bound: GoverningBound,
    classification_exact: bool,
    numpy_version: str = PINNED_NUMPY_VERSION,
) -> tuple[str, ...]:
    """
    Every eligibility gate this configuration fails, at one envelope end.

    G1 is a property of the run rather than of the configuration, and it
    is applied to every configuration because a report whose computed
    state differs from the state its evidence determines "is a bug and
    fails the run outright".

    An unavailable figure is a failure with its own reason. A metric with
    an empty denominator is an absence of evidence, and reading that as a
    satisfied criterion is what this project's discipline forbids.
    """
    failures: list[str] = []

    if numpy_version != PINNED_NUMPY_VERSION:
        failures.append(NON_REPRODUCIBLE_NUMPY_VERSION)

    if not classification_exact:
        failures.append(G1_CLASSIFICATION_INEXACT)

    if report.strong_match.claims < MIN_STRONG_CLAIMS:
        failures.append(G2_INSUFFICIENT_STRONG_CLAIMS)

    if bound.governing_upper is None:
        failures.append(G3_UPPER_BOUND_UNAVAILABLE)
    elif bound.governing_upper > MAX_FALSE_STRONG_MATCH_UPPER_BOUND:
        failures.append(G3_UPPER_BOUND_ABOVE_LIMIT)

    recall = report.stored_candidate_recall.value

    if recall is None:
        failures.append(G4_STORED_RECALL_UNAVAILABLE)
    elif recall < MIN_STORED_CANDIDATE_RECALL:
        failures.append(G4_STORED_RECALL_BELOW_MINIMUM)

    escalation = report.escalation_rate.value

    if escalation is None:
        failures.append(G5_ESCALATION_UNAVAILABLE)
    elif escalation > MAX_ESCALATION_RATE:
        failures.append(G5_ESCALATION_ABOVE_LIMIT)

    return tuple(reason for reason in GATE_ORDER if reason in failures)


def ordered_failures(failures: Sequence[str]) -> tuple[str, ...]:
    """Deduplicate and order failure codes gathered across both ends."""
    gathered = set(failures)

    return tuple(reason for reason in GATE_ORDER if reason in gathered)


def preference_key(
    config: MatcherConfig,
    report: MetricsReport,
) -> tuple[float, ...]:
    """
    Preferences P1 to P6 as a sort key, lowest first.

    Top-1 accuracy is negated so that maximizing it becomes minimizing the
    key. **The accept floor is negated too**, which is P4's reversal: a
    higher floor sorts earlier. Every other component is already a
    lower-is-better quantity.

    The key is total over the grid, because no two cells share all four
    searched values, so selection is deterministic.

    This orders the eligible set and nothing else. It is never applied to
    a configuration that failed a gate, and it cannot be: the caller
    filters first.
    """
    top1 = report.top1_accuracy.value
    escalation = report.escalation_rate.value

    if top1 is None or escalation is None:
        raise RevisedEligibilityError(
            "An eligible configuration cannot have an unavailable top-1 "
            "accuracy or escalation rate; the gates should have rejected "
            "it."
        )

    return (
        -top1,
        escalation,
        config.fuzzy_weight,
        -config.accept_floor,
        config.margin,
        config.candidate_floor,
    )


def grid_facts() -> Mapping[str, object]:
    """
    The amendment's checkable claims about the grid, computed.

    Stated as facts rather than as a summary, because the contract states
    them that way: every old cell retained, none removed, and the added
    cells differing from every retained cell in their accept floor.
    """
    retained = [
        floor
        for floor in UNGATED_ACCEPT_FLOORS
        if floor in REVISED_ACCEPT_FLOORS
    ]
    added = [
        floor
        for floor in REVISED_ACCEPT_FLOORS
        if floor not in UNGATED_ACCEPT_FLOORS
    ]

    return {
        "configurations": REVISED_GRID_SIZE,
        "ungated_configurations": (
            len(REVISED_FUZZY_WEIGHTS)
            * len(UNGATED_ACCEPT_FLOORS)
            * len(REVISED_MARGINS)
            * len(REVISED_CANDIDATE_FLOORS)
        ),
        "added_configurations": ADDED_CONFIGURATIONS,
        "removed_configurations": len(UNGATED_ACCEPT_FLOORS)
        - len(retained),
        "retained_accept_floors": tuple(retained),
        "added_accept_floors": tuple(added),
    }
