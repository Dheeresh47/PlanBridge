"""
The development configuration search.

This is the selection round the project contract pre-registers: every
configuration in the frozen grid is evaluated against the development split
alone, the eligibility constraints are applied without relaxation, and the
fixed selection rule picks at most one winner.

Three boundaries are structural here rather than a matter of care.

The development split only. `run_development_search` takes no split
argument and refuses a dataset that is not the development split under seed
`20261101` and partition A. Held-out data is neither generated nor read by
anything in this module, so a search cannot see it even by mistake.

No second matching implementation. Results come from `result_for`, which
assembles through the production `assemble_result`; outcomes come from the
production `route`; metrics come from `compute_metrics`. This module
contributes the grid, the constraint check, the selection rule and the
report, and nothing else.

Nothing is relaxed. The constraints and the tie-break order are module
constants fixed before the run. A configuration that fails any constraint
is recorded with its reasons and excluded. Where none qualifies, the search
reports that no configuration was selected; it never widens a bound, and
the held-out set stays ungenerated.

A grid configuration is a candidate, not a registered matcher version. The
registry in `app.matching_config` stays append-only and untouched: the
selected configuration is registered under a new version in a separate,
deliberate commit, after these results have been read.
"""

import time
from dataclasses import dataclass, field, replace
from typing import Mapping, Sequence

from app.matching_config import (
    MATCHER_VERSION_1,
    MatcherConfig,
    config_fingerprint,
    get_matcher_config,
)
from app.matching_routing import route
from evaluation.evidence import EvidenceCache, build_evidence_cache, result_for
from evaluation.metrics import (
    MIN_STRONG_CLAIMS,
    EventObservation,
    MetricsReport,
    compute_metrics,
)
from evaluation.synthetic_dataset import (
    DEVELOPMENT,
    DEVELOPMENT_SEED,
    PARTITION_A,
    SyntheticDataset,
    development_dataset,
)


# The frozen search grid, exactly as the contract enumerates it. The TF-IDF
# weight is always one minus the fuzzy weight, so it is not a dimension.
FUZZY_WEIGHTS = (0.30, 0.40, 0.50, 0.60, 0.70)
ACCEPT_FLOORS = (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70)
MARGINS = (0.05, 0.10, 0.15, 0.20)
CANDIDATE_FLOORS = (0.10, 0.15, 0.20)

#: The grid's size, asserted rather than assumed, so a dimension that loses
#: a value fails loudly instead of quietly searching a smaller space.
GRID_SIZE = (
    len(FUZZY_WEIGHTS)
    * len(ACCEPT_FLOORS)
    * len(MARGINS)
    * len(CANDIDATE_FLOORS)
)

# Eligibility constraints. Pre-registered; never relaxed by a run.
MAX_FALSE_STRONG_MATCH_RATE = 0.05
MIN_STORED_CANDIDATE_RECALL = 0.90
MAX_ESCALATION_RATE = 0.40

# Rejection reason codes, one per constraint.
FSMR_ABOVE_LIMIT = "false_strong_match_rate_above_limit"
FSMR_UNAVAILABLE = "false_strong_match_rate_unavailable"
INSUFFICIENT_STRONG_CLAIMS = "insufficient_strong_claims"
STORED_RECALL_BELOW_MINIMUM = "stored_candidate_recall_below_minimum"
STORED_RECALL_UNAVAILABLE = "stored_candidate_recall_unavailable"
ESCALATION_ABOVE_LIMIT = "escalation_rate_above_limit"
ESCALATION_UNAVAILABLE = "escalation_rate_unavailable"

#: Reporting order for rejection reasons, fixed so the list is
#: deterministic for a given configuration.
REJECTION_ORDER = (
    FSMR_ABOVE_LIMIT,
    FSMR_UNAVAILABLE,
    INSUFFICIENT_STRONG_CLAIMS,
    STORED_RECALL_BELOW_MINIMUM,
    STORED_RECALL_UNAVAILABLE,
    ESCALATION_ABOVE_LIMIT,
    ESCALATION_UNAVAILABLE,
)

#: The selection rule, in order. Recorded here so the report can state the
#: rule it applied rather than leaving it implicit in a sort key.
SELECTION_RULE = (
    "maximize top-1 accuracy",
    "then lower escalation rate over positives",
    "then lower fuzzy weight",
    "then lower accept floor",
    "then lower margin",
    "then lower candidate floor",
)

#: Version prefix for a grid candidate. Deliberately not a registry entry.
GRID_VERSION_PREFIX = "development-grid"


class DevelopmentSearchError(ValueError):
    """Raised for a search that cannot be run as the contract defines it."""


def grid_version(
    fuzzy_weight: float,
    accept_floor: float,
    margin: float,
    candidate_floor: float,
) -> str:
    """A candidate's label, unique within the grid and stable across runs."""
    return (
        f"{GRID_VERSION_PREFIX}"
        f"/f{fuzzy_weight:.2f}"
        f"/a{accept_floor:.2f}"
        f"/m{margin:.2f}"
        f"/c{candidate_floor:.2f}"
    )


def grid_configurations(
    base: MatcherConfig | None = None,
) -> tuple[MatcherConfig, ...]:
    """
    Every configuration in the frozen grid, in a fixed order.

    The order is the nested product of the grid dimensions as the contract
    lists them. It fixes the enumeration, not the selection: the tie-break
    rule decides between equals, so the result does not depend on this
    order.

    Everything outside the four searched dimensions is inherited from the
    base configuration, so the search varies only what the contract says it
    varies. Candidates are marked provisional, because none of them has
    been selected yet.
    """
    # This round started from version 1, whatever the default becomes.
    base = base or get_matcher_config(MATCHER_VERSION_1)

    configurations: list[MatcherConfig] = []

    for fuzzy_weight in FUZZY_WEIGHTS:
        for accept_floor in ACCEPT_FLOORS:
            for margin in MARGINS:
                for candidate_floor in CANDIDATE_FLOORS:
                    configurations.append(
                        replace(
                            base,
                            version=grid_version(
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

    if len(configurations) != GRID_SIZE:
        raise DevelopmentSearchError(
            f"The grid must hold {GRID_SIZE} configurations; built "
            f"{len(configurations)}."
        )

    return tuple(configurations)


@dataclass(frozen=True)
class ConfigurationOutcome:
    """One configuration's metrics, eligibility and rejection reasons."""

    config: MatcherConfig
    report: MetricsReport
    #: Every failed constraint, in `REJECTION_ORDER`. Empty when eligible.
    rejections: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return not self.rejections

    @property
    def fingerprint(self) -> str:
        return config_fingerprint(self.config)


@dataclass(frozen=True)
class SearchTimings:
    """Runtime, excluded from equality so a rerun can be compared."""

    generation_seconds: float
    precompute_seconds: float
    evaluation_seconds: float
    pairs: int
    configurations: int

    @property
    def total_seconds(self) -> float:
        return (
            self.generation_seconds
            + self.precompute_seconds
            + self.evaluation_seconds
        )

    @property
    def seconds_per_configuration(self) -> float | None:
        if self.configurations == 0:
            return None

        return self.evaluation_seconds / self.configurations


@dataclass(frozen=True)
class DevelopmentSearchReport:
    """
    The complete record of one development search.

    Everything a reader needs to reproduce or audit the run is here: the
    split and seed, the grid, every configuration's metrics with its
    denominators, the constraints applied, the rule used, and the selection
    or its absence.

    `timings` is excluded from equality, because wall-clock figures differ
    between runs while the metrics and the selection must not.
    """

    split: str
    seed: int
    partition: str
    dataset_counts: Mapping[str, int]
    base_matcher_version: str
    base_fingerprint: str
    grid_size: int
    outcomes: tuple[ConfigurationOutcome, ...]
    selected: ConfigurationOutcome | None
    constraints: Mapping[str, float | int]
    selection_rule: tuple[str, ...]
    timings: SearchTimings = field(compare=False)

    @property
    def eligible(self) -> tuple[ConfigurationOutcome, ...]:
        return tuple(
            outcome for outcome in self.outcomes if outcome.eligible
        )

    @property
    def rejected(self) -> tuple[ConfigurationOutcome, ...]:
        return tuple(
            outcome for outcome in self.outcomes if not outcome.eligible
        )

    @property
    def rejection_summary(self) -> Mapping[str, int]:
        """
        How many configurations each constraint rejected.

        A configuration failing several constraints contributes to each, so
        these counts overlap and do not sum to the rejected count.
        """
        counts = {reason: 0 for reason in REJECTION_ORDER}

        for outcome in self.rejected:
            for reason in outcome.rejections:
                counts[reason] += 1

        return {reason: count for reason, count in counts.items() if count}

    @property
    def binding_constraints(self) -> Mapping[str, int]:
        """
        How often each constraint was the first one a configuration failed.

        Reported where nothing qualifies, so the report names the binding
        constraint per configuration as the contract requires.
        """
        counts: dict[str, int] = {}

        for outcome in self.rejected:
            first = outcome.rejections[0]
            counts[first] = counts.get(first, 0) + 1

        return {
            reason: counts[reason]
            for reason in REJECTION_ORDER
            if reason in counts
        }

    @property
    def held_out_touched(self) -> bool:
        """
        False by construction.

        The search reads one dataset, which it has already verified to be
        the development split. Stated as a field of the report so a reader
        does not have to take it on trust from the prose.
        """
        return self.split != DEVELOPMENT or self.seed != DEVELOPMENT_SEED


def evaluate_configuration(
    dataset: SyntheticDataset,
    cache: EvidenceCache,
    config: MatcherConfig,
) -> MetricsReport:
    """
    Metrics for one configuration over the whole development split.

    Every event is assembled through the production path and routed by the
    production router. Nothing here reimplements a ranking, a threshold
    comparison or a metric.
    """
    observations: list[EventObservation] = []

    for event in dataset.events:
        result = result_for(cache, event.event_id, config)

        observations.append(
            EventObservation(
                event_id=event.event_id,
                project_id=event.project_id,
                positive=event.truth_activity_id is not None,
                truth_activity_id=event.truth_activity_id,
                textless=event.textless,
                result=result,
                decision=route(result, config),
            )
        )

    return compute_metrics(observations)


def rejections_for(report: MetricsReport) -> tuple[str, ...]:
    """
    Every eligibility constraint this configuration fails.

    An unavailable rate is a rejection with its own reason, never a pass: a
    metric with an empty denominator is an absence of evidence, and the
    contract forbids reading that as a satisfied criterion. An unassessable
    false-strong-match rate fails for the same reason, through the claim
    volume guard.
    """
    failures: list[str] = []

    fsmr = report.strong_match.rate.value

    if fsmr is None:
        failures.append(FSMR_UNAVAILABLE)
    elif fsmr > MAX_FALSE_STRONG_MATCH_RATE:
        failures.append(FSMR_ABOVE_LIMIT)

    if not report.strong_match.assessable:
        failures.append(INSUFFICIENT_STRONG_CLAIMS)

    recall = report.stored_candidate_recall.value

    if recall is None:
        failures.append(STORED_RECALL_UNAVAILABLE)
    elif recall < MIN_STORED_CANDIDATE_RECALL:
        failures.append(STORED_RECALL_BELOW_MINIMUM)

    escalation = report.escalation_rate.value

    if escalation is None:
        failures.append(ESCALATION_UNAVAILABLE)
    elif escalation > MAX_ESCALATION_RATE:
        failures.append(ESCALATION_ABOVE_LIMIT)

    return tuple(reason for reason in REJECTION_ORDER if reason in failures)


def selection_key(outcome: ConfigurationOutcome):
    """
    The contract's selection rule as a sort key, lowest first.

    Top-1 accuracy is negated so that maximizing it becomes minimizing the
    key, and every later component is already a lower-is-better quantity.
    The key is total over the grid, because no two cells share all four
    searched values, so selection is deterministic.
    """
    top1 = outcome.report.top1_accuracy.value
    escalation = outcome.report.escalation_rate.value

    if top1 is None or escalation is None:
        raise DevelopmentSearchError(
            "An eligible configuration cannot have an unavailable top-1 "
            "accuracy or escalation rate; the constraint check should have "
            "rejected it."
        )

    return (
        -top1,
        escalation,
        outcome.config.fuzzy_weight,
        outcome.config.accept_floor,
        outcome.config.margin,
        outcome.config.candidate_floor,
    )


def select(
    outcomes: Sequence[ConfigurationOutcome],
) -> ConfigurationOutcome | None:
    """
    The eligible configuration the selection rule picks, if any.

    Returns None where nothing qualifies. None is a reportable result, not
    an error and not an invitation to relax a constraint.
    """
    eligible = [outcome for outcome in outcomes if outcome.eligible]

    if not eligible:
        return None

    return min(eligible, key=selection_key)


def _require_development(dataset: SyntheticDataset) -> None:
    if (
        dataset.split != DEVELOPMENT
        or dataset.seed != DEVELOPMENT_SEED
        or dataset.partition != PARTITION_A
    ):
        raise DevelopmentSearchError(
            "The development search runs against the development split "
            f"only: expected {DEVELOPMENT!r} under seed {DEVELOPMENT_SEED} "
            f"and partition {PARTITION_A!r}; got {dataset.split!r} under "
            f"seed {dataset.seed} and partition {dataset.partition!r}."
        )


def run_development_search(
    base: MatcherConfig | None = None,
    configurations: Sequence[MatcherConfig] | None = None,
) -> DevelopmentSearchReport:
    """
    Run the whole search and return its report.

    Takes no split argument: the development dataset is generated here from
    its own recorded seed, and the held-out split is not reachable from this
    function. The evidence cache is built once and reused by every
    configuration, which is sound because component scores do not depend on
    the configuration.

    `configurations` exists for tests that need a smaller grid. It defaults
    to the full frozen grid, and a run that supplies its own grid records
    its real size in the report rather than claiming the frozen one.
    """
    started = time.perf_counter()
    dataset = development_dataset()
    generation_seconds = time.perf_counter() - started

    _require_development(dataset)

    started = time.perf_counter()
    cache = build_evidence_cache(dataset)
    precompute_seconds = time.perf_counter() - started

    grid = (
        tuple(configurations)
        if configurations is not None
        else grid_configurations(base)
    )

    if not grid:
        raise DevelopmentSearchError("A search needs at least one candidate.")

    started = time.perf_counter()
    outcomes: list[ConfigurationOutcome] = []

    for config in grid:
        report = evaluate_configuration(dataset, cache, config)
        outcomes.append(
            ConfigurationOutcome(
                config=config,
                report=report,
                rejections=rejections_for(report),
            )
        )

    evaluation_seconds = time.perf_counter() - started

    counts = dataset.counts
    base_config = base or get_matcher_config(MATCHER_VERSION_1)

    return DevelopmentSearchReport(
        split=dataset.split,
        seed=dataset.seed,
        partition=dataset.partition,
        dataset_counts={
            "projects": counts.projects,
            "activities": counts.activities,
            "events": counts.events,
            "positives": counts.positives,
            "negatives": counts.negatives,
            "textless_negatives": counts.textless_negatives,
        },
        base_matcher_version=base_config.version,
        base_fingerprint=config_fingerprint(base_config),
        grid_size=len(grid),
        outcomes=tuple(outcomes),
        selected=select(outcomes),
        constraints={
            "max_false_strong_match_rate": MAX_FALSE_STRONG_MATCH_RATE,
            "min_strong_claims": MIN_STRONG_CLAIMS,
            "min_stored_candidate_recall": MIN_STORED_CANDIDATE_RECALL,
            "max_escalation_rate": MAX_ESCALATION_RATE,
        },
        selection_rule=SELECTION_RULE,
        timings=SearchTimings(
            generation_seconds=generation_seconds,
            precompute_seconds=precompute_seconds,
            evaluation_seconds=evaluation_seconds,
            pairs=cache.pair_count(),
            configurations=len(grid),
        ),
    )


def _rate(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.4f}"


def _configuration_line(outcome: ConfigurationOutcome) -> str:
    config = outcome.config
    report = outcome.report
    strong = report.strong_match

    return " | ".join(
        (
            f"f={config.fuzzy_weight:.2f}",
            f"a={config.accept_floor:.2f}",
            f"m={config.margin:.2f}",
            f"c={config.candidate_floor:.2f}",
            f"top1={_rate(report.top1_accuracy.value)}"
            f" ({report.top1_accuracy.numerator}"
            f"/{report.top1_accuracy.denominator})",
            f"stored_recall={_rate(report.stored_candidate_recall.value)}"
            f" ({report.stored_candidate_recall.numerator}"
            f"/{report.stored_candidate_recall.denominator})",
            f"fsmr={_rate(strong.rate.value)}"
            f" ({strong.rate.numerator}/{strong.rate.denominator})",
            f"claims={strong.claims}",
            f"escalation={_rate(report.escalation_rate.value)}"
            f" ({report.escalation_rate.numerator}"
            f"/{report.escalation_rate.denominator})",
            "ELIGIBLE" if outcome.eligible else ",".join(outcome.rejections),
        )
    )


def _selected_block(report: DevelopmentSearchReport) -> list[str]:
    selected = report.selected

    if selected is None:
        lines = [
            "SELECTED CONFIGURATION: none.",
            "",
            "No configuration satisfied every constraint. No constraint is "
            "relaxed and no configuration is selected. The held-out set is "
            "not generated and not run.",
            "",
            "Binding constraint counts (the first constraint each "
            "configuration failed):",
        ]
        lines += [
            f"  {reason}: {count}"
            for reason, count in report.binding_constraints.items()
        ]
        return lines

    metrics = selected.report
    strong = metrics.strong_match
    interval = strong.interval

    return [
        "SELECTED CONFIGURATION",
        f"  fuzzy weight       {selected.config.fuzzy_weight:.2f}",
        f"  tfidf weight       {selected.config.tfidf_weight:.2f}",
        f"  accept floor       {selected.config.accept_floor:.2f}",
        f"  margin             {selected.config.margin:.2f}",
        f"  candidate floor    {selected.config.candidate_floor:.2f}",
        f"  stored candidates  {selected.config.stored_candidates}",
        f"  candidate label    {selected.config.version}",
        f"  fingerprint        {selected.fingerprint}",
        "",
        "  Acceptance metrics, with denominators:",
        f"    top-1 accuracy            "
        f"{_rate(metrics.top1_accuracy.value)} "
        f"({metrics.top1_accuracy.numerator}"
        f"/{metrics.top1_accuracy.denominator})",
        f"    stored-candidate recall   "
        f"{_rate(metrics.stored_candidate_recall.value)} "
        f"({metrics.stored_candidate_recall.numerator}"
        f"/{metrics.stored_candidate_recall.denominator})",
        f"    false-strong-match rate   "
        f"{_rate(strong.rate.value)} "
        f"({strong.rate.numerator}/{strong.rate.denominator})",
        f"    95% Wilson interval       "
        + (
            "unavailable"
            if interval is None
            else f"[{interval[0]:.4f}, {interval[1]:.4f}]"
        ),
        f"    strong claims             {strong.claims} "
        f"(minimum {MIN_STRONG_CLAIMS}, target 300, "
        f"assessable={strong.assessable}, target met={strong.meets_target})",
        f"    escalation over positives "
        f"{_rate(metrics.escalation_rate.value)} "
        f"({metrics.escalation_rate.numerator}"
        f"/{metrics.escalation_rate.denominator})",
        "",
        "  Diagnostics:",
        f"    scored recall at 5        "
        f"{_rate(metrics.scored_recall_at_5.value)} "
        f"({metrics.scored_recall_at_5.numerator}"
        f"/{metrics.scored_recall_at_5.denominator})",
        f"    scored recall at 3        "
        f"{_rate(metrics.scored_recall_at_3.value)} "
        f"({metrics.scored_recall_at_3.numerator}"
        f"/{metrics.scored_recall_at_3.denominator})",
        f"    pruning loss              "
        f"{_rate(metrics.pruning_loss.value)} "
        f"({metrics.pruning_loss.numerator}"
        f"/{metrics.pruning_loss.denominator})",
        f"    escalation over events    "
        f"{_rate(metrics.escalation_rate_all_events.value)} "
        f"({metrics.escalation_rate_all_events.numerator}"
        f"/{metrics.escalation_rate_all_events.denominator})",
        f"    negative strong claims    "
        f"{_rate(metrics.negative_strong_claim_rate.value)} "
        f"({metrics.negative_strong_claim_rate.numerator}"
        f"/{metrics.negative_strong_claim_rate.denominator})",
        f"    textless subgroup         "
        f"{metrics.textless_subgroup.events} events, "
        f"{metrics.textless_subgroup.escalated} escalated, "
        f"{metrics.textless_subgroup.strong_claims} strong claims",
        "",
        "  Selection is not registration. This configuration becomes "
        "authoritative only once it is committed under a new matcher "
        "version, which must happen before any held-out run.",
    ]


def format_report(report: DevelopmentSearchReport) -> str:
    """
    The complete report as text, every configuration included.

    Deterministic for a given dataset and grid apart from the runtime
    lines, which are explicitly labelled as such.
    """
    lines = [
        "PlanBridge development configuration search",
        "=" * 78,
        "",
        f"Split              {report.split}",
        f"Seed               {report.seed}",
        f"Partition          {report.partition}",
        f"Base matcher       {report.base_matcher_version}",
        f"Base fingerprint   {report.base_fingerprint}",
        "",
        "Dataset counts:",
    ]

    lines += [
        f"  {name}: {count}"
        for name, count in report.dataset_counts.items()
    ]

    lines += [
        "",
        "Constraints applied, unrelaxed:",
    ]
    lines += [
        f"  {name}: {value}" for name, value in report.constraints.items()
    ]

    lines += ["", "Selection rule:"]
    lines += [f"  {step}" for step in report.selection_rule]

    lines += [
        "",
        f"Grid: {report.grid_size} configurations, "
        f"{len(report.eligible)} eligible, {len(report.rejected)} rejected.",
        "",
        "Rejections by constraint (a configuration may fail several):",
    ]
    summary = report.rejection_summary
    lines += (
        [f"  {reason}: {count}" for reason, count in summary.items()]
        if summary
        else ["  none"]
    )

    lines += ["", "-" * 78, ""]
    lines += _selected_block(report)
    lines += ["", "-" * 78, "", "Every configuration:", ""]
    lines += [_configuration_line(outcome) for outcome in report.outcomes]

    timings = report.timings
    per_config = timings.seconds_per_configuration

    lines += [
        "",
        "-" * 78,
        "",
        "Runtime (not part of the result; it differs between runs):",
        f"  generation    {timings.generation_seconds:.3f} s",
        f"  precompute    {timings.precompute_seconds:.3f} s "
        f"({timings.pairs} pairs)",
        f"  evaluation    {timings.evaluation_seconds:.3f} s "
        f"({timings.configurations} configurations"
        + (
            ""
            if per_config is None
            else f", {per_config:.3f} s each"
        )
        + ")",
        f"  total         {timings.total_seconds:.3f} s",
        "",
        "Held-out data was neither generated nor read.",
    ]

    return "\n".join(lines)


def main() -> None:
    """Run the full search and print its report."""
    print(format_report(run_development_search()))


if __name__ == "__main__":
    main()
