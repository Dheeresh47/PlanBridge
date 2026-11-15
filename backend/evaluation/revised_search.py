"""
The revised development search, under the 2026-11-09 amendment.

Separate from `gated_search` rather than replacing it, for two reasons
that are structural rather than stylistic.

**The first gated round must stay reproducible.** Its recorded result —
168 of 420 configurations eligible, `planbridge-matcher-2` selected, the
pessimistic interval straddling the limit — is the record of a round that
ran, and two `slow` tests pin it through `run_gated_development_search`.
This module leaves that function and its 420-cell grid untouched.

**They are different splits.** `gated_search` runs the gated development
split under seed `20261103` and `vocabulary-v1`. This round runs
`locator_development`, under `vocabulary-v2` and seed **D**, which commit
**B2** draws. `D` is deliberately absent from `SPLIT_SEEDS`, so generation
refuses with an error naming B2 and **this module cannot produce a dataset
at all** until that commit exists. That refusal is what keeps step 3's
implementation from being able to generate anything.

What this module contributes: the orchestration, the mechanism
decomposition, the NumPy version record and the report. The grid, gates
and preferences come from `revised_eligibility`; the locator figures from
`locator_figures`; the scenarios from `sensitivity`; results from the
production `assemble_result` through `result_for`; outcomes from the
production `route`; metrics from `compute_metrics`. No second
implementation of a matching decision lives here.

**Two choices are recorded here rather than left implicit.**

The preferences read the **pessimistic end**, as the first gated round's
selection did. That is the measurement resting entirely on generated
evidence, with no assumption about reviewers in it. The gates are applied
at both ends, which the contract requires.

The sensitivity scenarios are computed for the **selected
configuration**, which is the run's baseline result. The contract asks for
them "alongside the baseline result", in the singular, and computing 600
configurations times three shares would report a surface rather than a
sensitivity. Where no configuration is eligible there is no baseline
result, so no scenario is reported.
"""

import time
from dataclasses import dataclass, field, replace
from typing import Mapping, Sequence
from uuid import UUID

import numpy

from app.locator_lexicon import locator_registry
from app.matching_config import MatcherConfig, config_fingerprint
from app.matching_routing import route
from evaluation.bootstrap import (
    PINNED_NUMPY_VERSION,
    BootstrapInterval,
    cluster_bootstrap,
)
from evaluation.clustering import ClusteringDiagnostic, compute_clustering
from evaluation.evidence import EvidenceCache, build_evidence_cache, result_for
from evaluation.gated_dataset import (
    ORIGIN_EVIDENCE_KINDS,
    locator_development_dataset,
)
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
from evaluation.locator_figures import (
    LocatorFigures,
    compute_locator_figures,
    locator_blocked,
)
from evaluation.metrics import (
    EventObservation,
    MetricsReport,
    compute_metrics,
    strong_claim_clusters,
)
from evaluation.revised_eligibility import (
    ELIGIBILITY_GATES,
    MAX_ESCALATION_RATE,
    MAX_FALSE_STRONG_MATCH_UPPER_BOUND,
    MIN_STORED_CANDIDATE_RECALL,
    OPTIMIZATION_PREFERENCES,
    REQUIRED_CLASSIFICATION_EXACTNESS,
    REVISED_GRID_SIZE,
    GoverningBound,
    gate_failures,
    governing_upper_bound,
    grid_facts,
    ordered_failures,
    preference_key,
    revised_grid_configurations,
)
from evaluation.metrics import MIN_STRONG_CLAIMS
from evaluation.sensitivity import (
    BASELINE_BLIND_SPOT_SHARE,
    SENSITIVITY_SHARES,
    ScenarioDataset,
    scenario_datasets,
    share_roles,
)
from evaluation.synthetic_dataset import (
    LOCATOR_DEVELOPMENT,
    PARTITION_A,
    SPLIT_VOCABULARIES,
    SyntheticDataset,
)


class RevisedSearchError(RuntimeError):
    """Raised for a revised search that cannot run as specified."""


@dataclass(frozen=True)
class EndOutcome:
    """One configuration's measurement at one end of the envelope."""

    end: str
    admitted_events: int
    report: MetricsReport
    bound: GoverningBound
    clustering: ClusteringDiagnostic
    bootstrap: BootstrapInterval
    failures: tuple[str, ...]

    @property
    def passes(self) -> bool:
        return not self.failures


@dataclass(frozen=True)
class ConfigurationOutcome:
    """One configuration, measured across the whole envelope."""

    config: MatcherConfig
    ends: Mapping[str, EndOutcome]
    locator: Mapping[str, LocatorFigures]

    @property
    def failures(self) -> tuple[str, ...]:
        """Every gate failed at either end. A failure at one end is a failure."""
        return ordered_failures(
            [
                reason
                for outcome in self.ends.values()
                for reason in outcome.failures
            ]
        )

    @property
    def eligible(self) -> bool:
        return not self.failures

    @property
    def fingerprint(self) -> str:
        return config_fingerprint(self.config)

    @property
    def selection_report(self) -> MetricsReport:
        """The metrics the preferences read: the pessimistic end."""
        return self.ends[PESSIMISTIC].report


@dataclass(frozen=True)
class MechanismBreakdown:
    """False strong claims attributed to the evidence they carried."""

    end: str
    false_claims: int
    #: Generated evidence kind -> false claims carried by it.
    by_evidence_kind: Mapping[str, int]
    #: Generated evidence kind -> strong claims carried by it.
    claims_by_evidence_kind: Mapping[str, int]


@dataclass(frozen=True)
class ScenarioOutcome:
    """One blind-spot share's recomputed rate. Never an eligibility input."""

    share: float
    role: str
    moved_reports: int
    blind_spot_band: int
    ends: Mapping[str, MetricsReport]
    admitted: Mapping[str, int]

    def upper_bound(self, end: str) -> float | None:
        """The ordinary Wilson upper bound, and nothing further."""
        interval = self.ends[end].strong_match.interval

        return None if interval is None else interval[1]


@dataclass(frozen=True)
class RevisedSearchReport:
    """The complete record of one revised development search."""

    split: str
    seed: int
    partition: str
    vocabulary: str
    dataset_hash: str
    locator_registry_version: str
    locator_registry_fingerprint: str
    numpy_version: str
    reproducible: bool
    dataset_counts: Mapping[str, int]
    origin_counts: Mapping[str, object]
    gate: GateReport
    envelope: Mapping[str, int]
    grid: Mapping[str, object]
    outcomes: tuple[ConfigurationOutcome, ...]
    selected: ConfigurationOutcome | None
    mechanisms: Mapping[str, MechanismBreakdown]
    scenarios: tuple[ScenarioOutcome, ...]
    thresholds: Mapping[str, float | int]
    gates: tuple[str, ...]
    preferences: tuple[str, ...]
    evaluation_seconds: float = field(compare=False, default=0.0)

    @property
    def eligible(self) -> tuple[ConfigurationOutcome, ...]:
        return tuple(item for item in self.outcomes if item.eligible)

    @property
    def rejected(self) -> tuple[ConfigurationOutcome, ...]:
        return tuple(item for item in self.outcomes if not item.eligible)

    @property
    def binding_gates(self) -> Mapping[str, int]:
        """The first gate each rejected configuration failed."""
        counts: dict[str, int] = {}

        for outcome in self.rejected:
            first = outcome.failures[0]
            counts[first] = counts.get(first, 0) + 1

        return counts

    @property
    def gate_failure_summary(self) -> Mapping[str, int]:
        counts: dict[str, int] = {}

        for outcome in self.rejected:
            for reason in outcome.failures:
                counts[reason] = counts.get(reason, 0) + 1

        return counts


def observations_for(
    dataset: SyntheticDataset,
    cache: EvidenceCache,
    config: MatcherConfig,
    event_ids: frozenset[UUID],
    registry,
) -> list[EventObservation]:
    """
    Assemble and route every admitted event, through production code.

    `registry` is the frozen locator registry, and passing it is what
    switches the locator rule on. Without it every figure this module
    reports would measure a matcher that never consulted the rule.
    """
    observations: list[EventObservation] = []

    for event in dataset.events:
        if event.event_id not in event_ids:
            continue

        result = result_for(cache, event.event_id, config, registry)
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


def _measure_end(
    end: str,
    observations: Sequence[EventObservation],
    projects: Sequence[UUID],
    classification_exact: bool,
    numpy_version: str,
) -> EndOutcome:
    report = compute_metrics(observations)
    clusters = strong_claim_clusters(observations, projects)

    # Both are computed **every run**, so the decision to compute them can
    # never depend on a result. Which one governs G3 is decided by
    # `governing_upper_bound`, and only where the design effect exceeds
    # 1.5 does the bootstrap bind at all.
    diagnostic = compute_clustering(clusters)
    bootstrap = cluster_bootstrap(clusters)
    bound = governing_upper_bound(report, diagnostic, bootstrap)

    return EndOutcome(
        end=end,
        admitted_events=len(observations),
        report=report,
        bound=bound,
        clustering=diagnostic,
        bootstrap=bootstrap,
        failures=gate_failures(
            report, bound, classification_exact, numpy_version
        ),
    )


def evaluate_configuration(
    dataset: SyntheticDataset,
    cache: EvidenceCache,
    config: MatcherConfig,
    admitted: Mapping[str, frozenset[UUID]],
    registry,
    classification_exact: bool,
    numpy_version: str = PINNED_NUMPY_VERSION,
) -> ConfigurationOutcome:
    """
    One configuration, measured at both ends of the envelope.

    The pessimistic admitted set is a subset of the optimistic one, so
    every admitted event is assembled once and the pessimistic metrics are
    computed over a filter of the same observations.
    """
    optimistic_ids = admitted[OPTIMISTIC]
    pessimistic_ids = admitted[PESSIMISTIC]

    if not pessimistic_ids <= optimistic_ids:
        raise RevisedSearchError(
            "The pessimistic admitted set must be contained in the "
            "optimistic one; otherwise the envelope is not an envelope."
        )

    assembled = observations_for(
        dataset, cache, config, optimistic_ids, registry
    )
    by_end = {
        OPTIMISTIC: assembled,
        PESSIMISTIC: [
            item for item in assembled if item.event_id in pessimistic_ids
        ],
    }
    projects = [project.project_id for project in dataset.projects]

    ends: dict[str, EndOutcome] = {}
    locator: dict[str, LocatorFigures] = {}

    for end in ENVELOPE_ENDS:
        subset = by_end[end]

        if not subset:
            raise RevisedSearchError(
                f"No event is admitted at the {end} end, so no matching "
                "metric can be computed."
            )

        ends[end] = _measure_end(
            end, subset, projects, classification_exact, numpy_version
        )
        locator[end] = compute_locator_figures(subset, config)

    return ConfigurationOutcome(config=config, ends=ends, locator=locator)


def select(
    outcomes: Sequence[ConfigurationOutcome],
) -> ConfigurationOutcome | None:
    """
    The eligible configuration the preferences pick, if any.

    The eligible set is produced first and ordered second, so a preference
    can never reach a configuration that failed a gate. None is a
    reportable result, not an error and not an invitation to relax a gate.
    """
    eligible = [item for item in outcomes if item.eligible]

    if not eligible:
        return None

    return min(
        eligible,
        key=lambda item: preference_key(item.config, item.selection_report),
    )


def mechanism_breakdown(
    dataset: SyntheticDataset,
    observations: Sequence[EventObservation],
    end: str,
) -> MechanismBreakdown:
    """
    False strong claims attributed to the origin evidence they carried.

    Report-layer metadata only. The matcher never sees an evidence kind;
    this joins the two after the fact, which is what the first gated
    round's analysis had to do by hand.
    """
    reports = dataset.reports_by_event()
    by_kind: dict[str, int] = {kind: 0 for kind in ORIGIN_EVIDENCE_KINDS}
    claims_by_kind: dict[str, int] = {
        kind: 0 for kind in ORIGIN_EVIDENCE_KINDS
    }
    false_claims = 0

    for observation in observations:
        if not observation.strong_claim:
            continue

        report = reports.get(observation.event_id)
        kind = report.evidence_kind if report is not None else "unknown"
        claims_by_kind[kind] = claims_by_kind.get(kind, 0) + 1

        if not observation.leader_is_truth:
            false_claims += 1
            by_kind[kind] = by_kind.get(kind, 0) + 1

    return MechanismBreakdown(
        end=end,
        false_claims=false_claims,
        by_evidence_kind=by_kind,
        claims_by_evidence_kind=claims_by_kind,
    )


def evaluate_scenario(
    scenario: ScenarioDataset,
    cache: EvidenceCache,
    config: MatcherConfig,
    registry,
    role: str,
) -> ScenarioOutcome:
    """
    One scenario's recomputed metrics, with an ordinary Wilson interval.

    Admission is re-derived from the recomputed states and every metric is
    recomputed over the resulting admitted set. The evidence cache is
    reused unchanged, because component scores do not depend on origin and
    the cache covers every event rather than only the admitted ones — which
    is why the 20 per cent scenario extrapolates nothing.

    **No cluster bootstrap, no design effect and no 1.5 threshold.** A
    scenario decides no eligibility, so the safeguard that protects an
    eligibility decision does not extend to it.
    """
    observations = gate_observations(scenario.dataset)
    admitted = {
        end: admitted_event_ids(observations, end) for end in ENVELOPE_ENDS
    }

    ends: dict[str, MetricsReport] = {}
    counts: dict[str, int] = {}

    for end in ENVELOPE_ENDS:
        subset = observations_for(
            scenario.dataset, cache, config, admitted[end], registry
        )

        if not subset:
            raise RevisedSearchError(
                f"The {scenario.share} scenario admits no event at the "
                f"{end} end, so no metric can be recomputed."
            )

        ends[end] = compute_metrics(subset)
        counts[end] = len(subset)

    return ScenarioOutcome(
        share=scenario.share,
        role=role,
        moved_reports=scenario.moved_reports,
        blind_spot_band=scenario.blind_spot_band,
        ends=ends,
        admitted=counts,
    )


def run_revised_development_search(
    configurations: Sequence[MatcherConfig] | None = None,
) -> RevisedSearchReport:
    """
    Run the revised development search and return its report.

    Takes no split argument. The split is generated here from the seed
    recorded for `locator_development`, and the held-out split is not
    reachable from this function. Until commit B2 records **D**, dataset
    generation refuses and this call raises.
    """
    dataset = locator_development_dataset()

    if (
        dataset.split != LOCATOR_DEVELOPMENT
        or dataset.partition != PARTITION_A
    ):
        raise RevisedSearchError(
            "The revised development search runs against the locator "
            f"development split only; got {dataset.split!r} under "
            f"partition {dataset.partition!r}."
        )

    return build_report(dataset, configurations)


def build_report(
    dataset: SyntheticDataset,
    configurations: Sequence[MatcherConfig] | None = None,
) -> RevisedSearchReport:
    """
    Measure a split and assemble the report.

    Separated from `run_revised_development_search` so that the
    orchestration, the mechanism decomposition, the scenarios and the
    formatter can be exercised over the **retired** split `20261103`,
    which the contract keeps valid for regression and reproducibility
    checks. It takes a dataset rather than generating one, so it cannot
    reach a split that does not already exist, and in particular it
    cannot reach the held-out split.

    A caller using it for that purpose is performing a regression check,
    **not** a selection: no configuration may be frozen on the strength of
    a retired split.
    """
    # Imported here rather than at module scope so that importing this
    # module never reaches for a dataset.
    from evaluation.held_out import dataset_hash

    if dataset.validation_only:
        raise RevisedSearchError(
            f"Split {dataset.split!r} was generated under Stage A's "
            "validation-only seed override, which "
            "'does not constitute an evaluation': no matcher is run over "
            "it, no metric is computed from it, no configuration is "
            "compared on it and no parameter is tuned from it. Step 4 "
            "regenerates from the committed seed."
        )

    registry = locator_registry()
    numpy_version = numpy.__version__
    cache = build_evidence_cache(dataset)

    observations = gate_observations(dataset)
    gate = compute_gate_report(
        observations, dataset.origin_counts.evidence_kinds
    )
    admitted = {
        end: admitted_event_ids(observations, end) for end in ENVELOPE_ENDS
    }

    grid = (
        tuple(configurations)
        if configurations is not None
        else revised_grid_configurations()
    )

    started = time.perf_counter()
    outcomes = [
        evaluate_configuration(
            dataset,
            cache,
            config,
            admitted,
            registry,
            gate.classification_exact,
            numpy_version,
        )
        for config in grid
    ]
    selected = select(outcomes)
    evaluation_seconds = time.perf_counter() - started

    mechanisms: dict[str, MechanismBreakdown] = {}
    scenarios: tuple[ScenarioOutcome, ...] = ()

    if selected is not None:
        roles = share_roles()

        for end in ENVELOPE_ENDS:
            subset = observations_for(
                dataset, cache, selected.config, admitted[end], registry
            )
            mechanisms[end] = mechanism_breakdown(dataset, subset, end)

        scenarios = tuple(
            evaluate_scenario(
                scenario,
                cache,
                selected.config,
                registry,
                roles.get(scenario.share, "sensitivity analysis only"),
            )
            for scenario in scenario_datasets(dataset)
        )

    counts = dataset.counts
    origin = dataset.origin_counts

    return RevisedSearchReport(
        split=dataset.split,
        seed=dataset.seed,
        partition=dataset.partition,
        vocabulary=SPLIT_VOCABULARIES[dataset.split],
        dataset_hash=dataset_hash(dataset),
        locator_registry_version=registry.version,
        locator_registry_fingerprint=registry.fingerprint,
        numpy_version=numpy_version,
        reproducible=numpy_version == PINNED_NUMPY_VERSION,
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
        grid=grid_facts() if configurations is None else {
            "configurations": len(grid),
            "note": "a caller-supplied subset, not the registered grid",
        },
        outcomes=tuple(outcomes),
        selected=selected,
        mechanisms=mechanisms,
        scenarios=scenarios,
        thresholds={
            "required_classification_exactness": (
                REQUIRED_CLASSIFICATION_EXACTNESS
            ),
            "min_strong_claims": MIN_STRONG_CLAIMS,
            "max_false_strong_match_upper_bound": (
                MAX_FALSE_STRONG_MATCH_UPPER_BOUND
            ),
            "min_stored_candidate_recall": MIN_STORED_CANDIDATE_RECALL,
            "max_escalation_rate": MAX_ESCALATION_RATE,
            "baseline_blind_spot_share": BASELINE_BLIND_SPOT_SHARE,
        },
        gates=ELIGIBILITY_GATES,
        preferences=OPTIMIZATION_PREFERENCES,
        evaluation_seconds=evaluation_seconds,
    )


def _rate(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.4f}"


def _figure(rate) -> str:
    return f"{_rate(rate.value)} ({rate.numerator}/{rate.denominator})"


def _end_line(outcome: EndOutcome) -> str:
    report = outcome.report
    strong = report.strong_match

    return " | ".join(
        (
            outcome.end,
            f"events={outcome.admitted_events}",
            f"top1={_figure(report.top1_accuracy)}",
            f"recall={_figure(report.stored_candidate_recall)}",
            f"fsmr={_figure(strong.rate)}",
            f"upper={_rate(outcome.bound.governing_upper)}"
            f" [{outcome.bound.governed_by}]",
            f"claims={strong.claims}",
            f"escalation={_figure(report.escalation_rate)}",
            "OK" if outcome.passes else ",".join(outcome.failures),
        )
    )


def _locator_lines(figures: LocatorFigures) -> list[str]:
    return [
        f"    population        {figures.population}",
        f"    abstention        {_figure(figures.abstention)}",
        f"    conflict          {_figure(figures.conflict)}",
        f"    agreement         {_figure(figures.agreement)}",
        f"    true-claim sacrifice "
        f"{_figure(figures.true_claim_sacrifice)}",
    ]


def format_revised_report(report: RevisedSearchReport) -> str:
    """The complete revised report as text, every configuration included."""
    gate = report.gate
    lines = [
        "PlanBridge revised development search",
        "=" * 78,
        "",
        f"Split              {report.split}",
        f"Seed               {report.seed}",
        f"Partition          {report.partition}",
        f"Vocabulary         {report.vocabulary}",
        f"Dataset hash       {report.dataset_hash}",
        f"Locator registry   {report.locator_registry_version} "
        f"({report.locator_registry_fingerprint})",
        f"NumPy              {report.numpy_version} "
        f"(pinned {PINNED_NUMPY_VERSION})",
        "",
    ]

    if not report.reproducible:
        lines += [
            "RUN CLASSIFIED NON-REPRODUCIBLE.",
            "",
            "This run executed under a NumPy version other than the one "
            "pinned in backend/requirements.txt, so it is ineligible for "
            "configuration selection until the discrepancy is resolved - "
            "either by running under the pinned version or by "
            "pre-registering a new pinned version and re-running. This is "
            "a disqualification, not a caveat on an otherwise usable "
            "result, and nothing here authorizes changing the pin.",
            "",
        ]

    lines += ["Dataset counts:"]
    lines += [
        f"  {name}: {value}"
        for name, value in report.dataset_counts.items()
    ]

    lines += ["", "Origin evidence, as generated:"]
    lines += [
        f"  {name}: {value}" for name, value in report.origin_counts.items()
    ]

    lines += [
        "",
        "GATE CRITERION",
        f"  classification exactness  "
        f"{_figure(gate.classification_exactness)} "
        f"required {REQUIRED_CLASSIFICATION_EXACTNESS}",
        "",
        "GATE CHARACTERIZATION - not criteria. These rates are set by the",
        "generated distribution rather than by implementation quality, so a",
        "threshold on them would test the generator.",
        f"  false-verified     {_figure(gate.false_verified)}",
        f"  wrongly-blocked    {_figure(gate.wrongly_blocked)}",
        f"  held               {_figure(gate.hold)}",
        f"  not comparable     {_figure(gate.not_comparable)}",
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

    lines += ["", "Grid:"]
    lines += [f"  {name}: {value}" for name, value in report.grid.items()]

    lines += ["", "Thresholds applied, unrelaxed:"]
    lines += [
        f"  {name}: {value}" for name, value in report.thresholds.items()
    ]

    lines += ["", "Eligibility gates (a filter):"]
    lines += [f"  {item}" for item in report.gates]

    lines += ["", "Optimization preferences (an ordering):"]
    lines += [f"  {item}" for item in report.preferences]

    lines += [
        "",
        f"{len(report.outcomes)} configurations, "
        f"{len(report.eligible)} eligible across the whole envelope, "
        f"{len(report.rejected)} rejected.",
        "",
        "Gate failures (a configuration may fail several, at either end):",
    ]
    summary = report.gate_failure_summary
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
            "No configuration satisfied every gate across the whole "
            "envelope. No gate is relaxed and no configuration is "
            "selected. The held-out split is not generated and not run.",
            "",
            "The first gate each rejected configuration failed:",
        ]
        lines += [
            f"  {reason}: {count}"
            for reason, count in report.binding_gates.items()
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

        lines += ["", "  Interval detail:"]

        for end in ENVELOPE_ENDS:
            outcome = selected.ends[end]
            bound = outcome.bound
            lines += [
                f"    {end}",
                f"      Wilson upper        {_rate(bound.wilson_upper)}",
                f"      cluster bootstrap   "
                f"{_rate(bound.bootstrap_upper)} "
                f"(diagnostic, {outcome.bootstrap.replicates} replicates, "
                f"{outcome.bootstrap.redraws} redraws)",
                f"      design effect       "
                + (
                    "unavailable: "
                    f"{outcome.clustering.availability}"
                    if bound.design_effect is None
                    else f"{bound.design_effect:.4f}"
                ),
                f"      safeguard trigger   "
                + (
                    "cannot fire - design effect unavailable, which is "
                    "not read as below 1.5"
                    if bound.exceeds_trigger is None
                    else (
                        "binds: the larger bound governs"
                        if bound.exceeds_trigger
                        else "does not bind; Wilson governs"
                    )
                ),
                f"      G3 read from        {_rate(bound.governing_upper)} "
                f"[{bound.governed_by}]",
                f"      claim target 300    "
                + (
                    "met"
                    if outcome.report.strong_match.meets_target
                    else "unmet (aspirational, not a gate)"
                ),
            ]

        lines += ["", "  Locator figures, reported separately:"]

        for end in ENVELOPE_ENDS:
            lines += [f"    {end}"]
            lines += [
                f"  {line}" for line in _locator_lines(selected.locator[end])
            ]

        lines += ["", "  False strong claims by origin evidence kind:"]

        for end in ENVELOPE_ENDS:
            breakdown = report.mechanisms[end]
            lines += [
                f"    {end}: {breakdown.false_claims} false of "
                f"{sum(breakdown.claims_by_evidence_kind.values())} claims"
            ]
            lines += [
                f"      {kind}: {count} false of "
                f"{breakdown.claims_by_evidence_kind.get(kind, 0)} claims"
                for kind, count in breakdown.by_evidence_kind.items()
            ]

        lines += [
            "",
            "  Blind-spot sensitivity. The baseline determines pass and",
            "  fail and is the only share eligibility is read at. The three",
            "  scenarios are sensitivity analysis only: none can qualify a",
            "  configuration and none can disqualify one. The baseline's",
            "  bound is the safeguard-governed eligibility bound; each",
            "  scenario's is an ordinary Wilson bound, with no cluster",
            "  bootstrap, no design effect and no 1.5 threshold applied.",
            "",
        ]

        for end in ENVELOPE_ENDS:
            baseline = report.selected.ends[end]
            lines += [
                f"    {end}",
                f"      {BASELINE_BLIND_SPOT_SHARE:.2f}  "
                f"fsmr={_figure(baseline.report.strong_match.rate)} "
                f"upper={_rate(baseline.bound.governing_upper)}  "
                f"BASELINE - {baseline.bound.governed_by}",
            ]
            lines += [
                f"      {scenario.share:.2f}  "
                f"fsmr={_figure(scenario.ends[end].strong_match.rate)} "
                f"upper={_rate(scenario.upper_bound(end))}  "
                f"{scenario.role}"
                for scenario in report.scenarios
            ]

    lines += ["", "-" * 78, "", "Every configuration, both ends:", ""]

    for outcome in report.outcomes:
        config = outcome.config
        lines.append(
            f"f={config.fuzzy_weight:.2f} | a={config.accept_floor:.2f} | "
            f"m={config.margin:.2f} | c={config.candidate_floor:.2f} | "
            + (
                "ELIGIBLE"
                if outcome.eligible
                else ",".join(outcome.failures)
            )
        )
        lines += [
            f"    {_end_line(outcome.ends[end])}" for end in ENVELOPE_ENDS
        ]

    lines += [
        "",
        "-" * 78,
        "",
        f"Evaluation runtime: {report.evaluation_seconds:.3f} s "
        f"({len(report.outcomes)} configurations, both ends).",
        "",
        "Held-out data was neither generated nor read.",
    ]

    return "\n".join(lines)


def main() -> None:
    print(format_revised_report(run_revised_development_search()))


if __name__ == "__main__":
    main()
