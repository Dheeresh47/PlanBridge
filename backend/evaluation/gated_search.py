"""
The gated development search.

The same 420-cell grid, the same constraints and the same selection rule
as the ungated round. The gate adds no configuration of its own — it is
deterministic logic with nothing to tune — so what changes is only which
events reach the matcher.

A configuration qualifies only if it satisfies every constraint at **both
ends of the human-confirmation envelope**. Meeting them only where every
held report is assumed to have been confirmed correctly establishes
nothing, because reviewer behaviour is not simulated.

The selection rule needs one number to maximize, and it is taken from the
pessimistic end: that is the measurement resting entirely on generated
evidence, with no assumption about reviewers in it. The contract fixes
the rule but not the end, so the choice is recorded here.
"""

import time
from dataclasses import dataclass, field
from typing import Mapping, Sequence
from uuid import UUID

from app.matching_config import (
    MATCHER_VERSION_1,
    MatcherConfig,
    config_fingerprint,
    get_matcher_config,
)
from app.matching_routing import route
from evaluation.development_search import (
    MAX_ESCALATION_RATE,
    MAX_FALSE_STRONG_MATCH_RATE,
    MIN_STORED_CANDIDATE_RECALL,
    REJECTION_ORDER,
    SELECTION_RULE,
    DevelopmentSearchError,
    grid_configurations,
    rejections_for,
    selection_key,
)
from evaluation.evidence import EvidenceCache, build_evidence_cache, result_for
from evaluation.gated_dataset import gated_development_dataset
from evaluation.gated_metrics import (
    ENVELOPE_ENDS,
    OPTIMISTIC,
    PESSIMISTIC,
    GateObservation,
    GateReport,
    admitted_event_ids,
    compute_gate_report,
    envelope_counts,
    gate_observations,
)
from evaluation.metrics import (
    MIN_STRONG_CLAIMS,
    EventObservation,
    MetricsReport,
    compute_metrics,
)
from evaluation.synthetic_dataset import (
    GATED_DEVELOPMENT,
    GATED_DEVELOPMENT_SEED,
    PARTITION_A,
    SyntheticDataset,
)


#: Criterion the gate itself must meet. Unlike the characterization
#: rates, this one is about the implementation: a report classified
#: otherwise than its evidence determines is a bug.
REQUIRED_CLASSIFICATION_EXACTNESS = 1.0

GATE_CLASSIFICATION_INEXACT = "gate_classification_inexact"


class GatedSearchError(RuntimeError):
    """Raised for a gated search that cannot run as specified."""


@dataclass(frozen=True)
class EnvelopeOutcome:
    """One configuration's metrics at one end of the envelope."""

    end: str
    admitted_events: int
    report: MetricsReport
    rejections: tuple[str, ...]

    @property
    def qualifies(self) -> bool:
        return not self.rejections


@dataclass(frozen=True)
class GatedConfigurationOutcome:
    """One configuration, measured across the whole envelope."""

    config: MatcherConfig
    ends: Mapping[str, EnvelopeOutcome]

    @property
    def rejections(self) -> tuple[str, ...]:
        """
        Every constraint failed at either end, in the reporting order.

        A configuration qualifies only across the whole envelope, so a
        failure at one end is a failure.
        """
        failed = {
            reason
            for outcome in self.ends.values()
            for reason in outcome.rejections
        }

        return tuple(
            reason for reason in REJECTION_ORDER if reason in failed
        )

    @property
    def eligible(self) -> bool:
        return not self.rejections

    @property
    def fingerprint(self) -> str:
        return config_fingerprint(self.config)

    @property
    def selection_report(self) -> MetricsReport:
        """The metrics the selection rule reads: the pessimistic end."""
        return self.ends[PESSIMISTIC].report


@dataclass(frozen=True)
class GatedSearchReport:
    """The complete record of one gated development search."""

    split: str
    seed: int
    partition: str
    dataset_counts: Mapping[str, int]
    origin_counts: Mapping[str, object]
    gate: GateReport
    envelope: Mapping[str, int]
    base_matcher_version: str
    base_fingerprint: str
    grid_size: int
    outcomes: tuple[GatedConfigurationOutcome, ...]
    selected: GatedConfigurationOutcome | None
    constraints: Mapping[str, float | int]
    selection_rule: tuple[str, ...]
    evaluation_seconds: float = field(compare=False, default=0.0)

    @property
    def eligible(self) -> tuple[GatedConfigurationOutcome, ...]:
        return tuple(item for item in self.outcomes if item.eligible)

    @property
    def rejected(self) -> tuple[GatedConfigurationOutcome, ...]:
        return tuple(item for item in self.outcomes if not item.eligible)

    @property
    def binding_constraints(self) -> Mapping[str, int]:
        counts: dict[str, int] = {}

        for outcome in self.rejected:
            first = outcome.rejections[0]
            counts[first] = counts.get(first, 0) + 1

        return {
            reason: counts[reason]
            for reason in (GATE_CLASSIFICATION_INEXACT, *REJECTION_ORDER)
            if reason in counts
        }

    @property
    def rejection_summary(self) -> Mapping[str, int]:
        counts: dict[str, int] = {}

        for outcome in self.rejected:
            for reason in outcome.rejections:
                counts[reason] = counts.get(reason, 0) + 1

        return counts


def _observations_for(
    dataset: SyntheticDataset,
    cache: EvidenceCache,
    config: MatcherConfig,
    event_ids: frozenset[UUID],
) -> list[EventObservation]:
    """Assemble and route every admitted event, through production code."""
    observations: list[EventObservation] = []

    for event in dataset.events:
        if event.event_id not in event_ids:
            continue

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

    return observations


def evaluate_configuration_across_envelope(
    dataset: SyntheticDataset,
    cache: EvidenceCache,
    config: MatcherConfig,
    admitted: Mapping[str, frozenset[UUID]],
) -> GatedConfigurationOutcome:
    """
    Metrics for one configuration at both ends of the envelope.

    The pessimistic admitted set is a subset of the optimistic one, so
    every admitted event is assembled once and the pessimistic metrics are
    computed over a filter of the same observations.
    """
    optimistic_ids = admitted[OPTIMISTIC]
    pessimistic_ids = admitted[PESSIMISTIC]

    if not pessimistic_ids <= optimistic_ids:
        raise GatedSearchError(
            "The pessimistic admitted set must be contained in the "
            "optimistic one; otherwise the envelope is not an envelope."
        )

    observations = _observations_for(
        dataset, cache, config, optimistic_ids
    )

    by_end = {
        OPTIMISTIC: observations,
        PESSIMISTIC: [
            item for item in observations
            if item.event_id in pessimistic_ids
        ],
    }
    ends: dict[str, EnvelopeOutcome] = {}

    for end in ENVELOPE_ENDS:
        subset = by_end[end]

        if not subset:
            raise GatedSearchError(
                f"No event is admitted at the {end} end, so no matching "
                "metric can be computed."
            )

        report = compute_metrics(subset)
        ends[end] = EnvelopeOutcome(
            end=end,
            admitted_events=len(subset),
            report=report,
            rejections=rejections_for(report),
        )

    return GatedConfigurationOutcome(config=config, ends=ends)


def select(
    outcomes: Sequence[GatedConfigurationOutcome],
) -> GatedConfigurationOutcome | None:
    """
    The eligible configuration the selection rule picks, if any.

    The rule is unchanged: maximize top-1 accuracy, then lower escalation,
    lower fuzzy weight, lower accept floor, lower margin, lower candidate
    floor. It reads the pessimistic end.
    """
    eligible = [item for item in outcomes if item.eligible]

    if not eligible:
        return None

    return min(
        eligible,
        key=lambda item: selection_key(
            _SelectionView(item.config, item.selection_report)
        ),
    )


@dataclass(frozen=True)
class _SelectionView:
    """Adapts a gated outcome to the shape `selection_key` reads."""

    config: MatcherConfig
    report: MetricsReport


def run_gated_development_search(
    configurations: Sequence[MatcherConfig] | None = None,
) -> GatedSearchReport:
    """
    Run the gated development search and return its report.

    Takes no split argument. The gated development split is generated
    here from its own recorded seed, and the held-out split is not
    reachable from this function.
    """
    dataset = gated_development_dataset()

    if (
        dataset.split != GATED_DEVELOPMENT
        or dataset.seed != GATED_DEVELOPMENT_SEED
        or dataset.partition != PARTITION_A
    ):
        raise DevelopmentSearchError(
            "The gated development search runs against the gated "
            f"development split only; got {dataset.split!r} under seed "
            f"{dataset.seed}."
        )

    cache = build_evidence_cache(dataset)
    observations = gate_observations(dataset)
    gate = compute_gate_report(
        observations, dataset.origin_counts.evidence_kinds
    )

    admitted = {
        end: admitted_event_ids(observations, end)
        for end in ENVELOPE_ENDS
    }

    grid = (
        tuple(configurations)
        if configurations is not None
        else grid_configurations()
    )

    started = time.perf_counter()
    outcomes: list[GatedConfigurationOutcome] = []

    for config in grid:
        outcome = evaluate_configuration_across_envelope(
            dataset, cache, config, admitted
        )

        if not gate.classification_exact:
            # A gate that misclassifies any report fails the run outright,
            # whatever the matcher does with what it admitted.
            outcome = GatedConfigurationOutcome(
                config=outcome.config,
                ends={
                    end: EnvelopeOutcome(
                        end=item.end,
                        admitted_events=item.admitted_events,
                        report=item.report,
                        rejections=(
                            GATE_CLASSIFICATION_INEXACT,
                            *item.rejections,
                        ),
                    )
                    for end, item in outcome.ends.items()
                },
            )

        outcomes.append(outcome)

    evaluation_seconds = time.perf_counter() - started
    counts = dataset.counts
    origin = dataset.origin_counts

    return GatedSearchReport(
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
        origin_counts={
            "reports": origin.reports,
            "projects_with_identifier": origin.projects_with_identifier,
            "projects_without_identifier": (
                origin.projects_without_identifier
            ),
            "origin_true_reports": origin.origin_true_reports,
            "origin_false_reports": origin.origin_false_reports,
            "evidence_kinds": dict(origin.evidence_kinds),
            "blind_spot_reports": origin.blind_spot_reports,
        },
        gate=gate,
        envelope=envelope_counts(observations),
        base_matcher_version=MATCHER_VERSION_1,
        base_fingerprint=config_fingerprint(
            get_matcher_config(MATCHER_VERSION_1)
        ),
        grid_size=len(grid),
        outcomes=tuple(outcomes),
        selected=select(outcomes),
        constraints={
            "max_false_strong_match_rate": MAX_FALSE_STRONG_MATCH_RATE,
            "min_strong_claims": MIN_STRONG_CLAIMS,
            "min_stored_candidate_recall": MIN_STORED_CANDIDATE_RECALL,
            "max_escalation_rate": MAX_ESCALATION_RATE,
            "required_classification_exactness": (
                REQUIRED_CLASSIFICATION_EXACTNESS
            ),
        },
        selection_rule=SELECTION_RULE,
        evaluation_seconds=evaluation_seconds,
    )


def _rate(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.4f}"


def _end_line(outcome: EnvelopeOutcome) -> str:
    report = outcome.report
    strong = report.strong_match

    return " | ".join(
        (
            f"{outcome.end}",
            f"events={outcome.admitted_events}",
            f"top1={_rate(report.top1_accuracy.value)}"
            f" ({report.top1_accuracy.numerator}"
            f"/{report.top1_accuracy.denominator})",
            f"recall={_rate(report.stored_candidate_recall.value)}"
            f" ({report.stored_candidate_recall.numerator}"
            f"/{report.stored_candidate_recall.denominator})",
            f"fsmr={_rate(strong.rate.value)}"
            f" ({strong.rate.numerator}/{strong.rate.denominator})",
            f"claims={strong.claims}",
            f"escalation={_rate(report.escalation_rate.value)}"
            f" ({report.escalation_rate.numerator}"
            f"/{report.escalation_rate.denominator})",
            "OK" if outcome.qualifies else ",".join(outcome.rejections),
        )
    )


def format_gated_report(report: GatedSearchReport) -> str:
    """The complete gated report as text, every configuration included."""
    gate = report.gate
    lines = [
        "PlanBridge gated development search",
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
        f"  {name}: {value}"
        for name, value in report.dataset_counts.items()
    ]

    lines += ["", "Origin evidence, as generated:"]
    lines += [
        f"  {name}: {value}"
        for name, value in report.origin_counts.items()
    ]

    lines += [
        "",
        "GATE CRITERION",
        f"  classification exactness  "
        f"{_rate(gate.classification_exactness.value)} "
        f"({gate.classification_exactness.numerator}"
        f"/{gate.classification_exactness.denominator}) "
        f"required {REQUIRED_CLASSIFICATION_EXACTNESS}",
        "",
        "GATE CHARACTERIZATION - not criteria, because these rates are",
        "set by the generated distribution rather than by implementation",
        "quality. A threshold on them would test the generator.",
        f"  false-verified     {_rate(gate.false_verified.value)} "
        f"({gate.false_verified.numerator}"
        f"/{gate.false_verified.denominator})",
        f"  wrongly-blocked    {_rate(gate.wrongly_blocked.value)} "
        f"({gate.wrongly_blocked.numerator}"
        f"/{gate.wrongly_blocked.denominator})",
        f"  held               {_rate(gate.hold.value)} "
        f"({gate.hold.numerator}/{gate.hold.denominator})",
        f"  not comparable     {_rate(gate.not_comparable.value)} "
        f"({gate.not_comparable.numerator}"
        f"/{gate.not_comparable.denominator})",
        "",
        f"  Blind spot: {gate.blind_spot_reports} cross-project reports "
        f"name the project they were imported into, and "
        f"{gate.blind_spot_verified} of them were verified. The gate "
        "cannot detect these, and no synthetic threshold changes that.",
        "",
        "Human-confirmation envelope (reviewer behaviour is not "
        "simulated):",
    ]
    lines += [
        f"  {end}: {count} events admitted"
        for end, count in report.envelope.items()
    ]

    lines += ["", "Constraints applied, unrelaxed:"]
    lines += [
        f"  {name}: {value}" for name, value in report.constraints.items()
    ]

    lines += ["", "Selection rule:"]
    lines += [f"  {step}" for step in report.selection_rule]

    lines += [
        "",
        f"Grid: {report.grid_size} configurations, "
        f"{len(report.eligible)} eligible across the whole envelope, "
        f"{len(report.rejected)} rejected.",
        "",
        "Rejections by constraint (a configuration may fail several, at "
        "either end):",
    ]
    summary = report.rejection_summary
    lines += (
        [f"  {reason}: {count}" for reason, count in summary.items()]
        if summary
        else ["  none"]
    )

    lines += ["", "-" * 78, ""]

    if report.selected is None:
        lines += [
            "SELECTED CONFIGURATION: none.",
            "",
            "No configuration satisfied every constraint across the whole "
            "envelope. No constraint is relaxed and no configuration is "
            "selected. The held-out split is not generated and not run, "
            "and the matcher is not evaluation-approved.",
            "",
            "Binding constraint counts (the first constraint each "
            "configuration failed):",
        ]
        lines += [
            f"  {reason}: {count}"
            for reason, count in report.binding_constraints.items()
        ]
    else:
        selected = report.selected
        lines += [
            "SELECTED CONFIGURATION",
            f"  fuzzy weight       {selected.config.fuzzy_weight:.2f}",
            f"  tfidf weight       {selected.config.tfidf_weight:.2f}",
            f"  accept floor       {selected.config.accept_floor:.2f}",
            f"  margin             {selected.config.margin:.2f}",
            f"  candidate floor    {selected.config.candidate_floor:.2f}",
            f"  fingerprint        {selected.fingerprint}",
            "",
            "  Across the envelope:",
        ]
        lines += [
            f"    {_end_line(selected.ends[end])}" for end in ENVELOPE_ENDS
        ]

    lines += ["", "-" * 78, "", "Every configuration, both ends:", ""]

    for outcome in report.outcomes:
        config = outcome.config
        header = (
            f"f={config.fuzzy_weight:.2f} | a={config.accept_floor:.2f} | "
            f"m={config.margin:.2f} | c={config.candidate_floor:.2f} | "
            + ("ELIGIBLE" if outcome.eligible else ",".join(outcome.rejections))
        )
        lines.append(header)
        lines += [
            f"    {_end_line(outcome.ends[end])}" for end in ENVELOPE_ENDS
        ]

    lines += [
        "",
        "-" * 78,
        "",
        f"Evaluation runtime: {report.evaluation_seconds:.3f} s "
        f"({report.grid_size} configurations, both ends).",
        "",
        "Held-out data was neither generated nor read.",
    ]

    return "\n".join(lines)


def main() -> None:
    print(format_gated_report(run_gated_development_search()))


if __name__ == "__main__":
    main()
