"""
The held-out evaluation: one configuration, one split, one run.

This is not a search. It evaluates the single configuration the gated
development search selected and froze, against a split generated from its
own recorded seed, and reports every pre-registered criterion as a pass
or a failure.

The protocol it implements, from the contract:

- The configuration and its matcher version are committed first. This run
  evaluates that committed configuration, named explicitly rather than
  taken from the current default.
- It runs once. A failing run is reported as a failure with its error
  cases; it is not rerun against the same data, and its results never
  select a configuration or revise a criterion.
- Held-out results must not be used to tune anything. Nothing here
  searches, ranks configurations or returns a selection.

The runner is deliberately split-agnostic, so that it can be proved
against the development split — data already seen — before it is pointed
at held-out data. Running it on development data reproduces the figures
the development search recorded for the selected configuration, which is
what makes that a real rehearsal rather than a smoke test.
"""

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Mapping

from app.matching_config import (
    MatcherConfig,
    config_fingerprint,
    selected_matcher_config,
)
from evaluation.development_search import (
    MAX_ESCALATION_RATE,
    MAX_FALSE_STRONG_MATCH_RATE,
    MIN_STORED_CANDIDATE_RECALL,
    rejections_for,
)
from evaluation.evidence import build_evidence_cache
from evaluation.gated_dataset import (
    generate_gated_dataset,
    validate_gated_dataset,
)
from evaluation.gated_metrics import (
    ENVELOPE_ENDS,
    OPTIMISTIC,
    PESSIMISTIC,
    GateReport,
    admitted_event_ids,
    compute_gate_report,
    envelope_counts,
    gate_observations,
)
from evaluation.gated_search import (
    GATE_CLASSIFICATION_INEXACT,
    REQUIRED_CLASSIFICATION_EXACTNESS,
    EnvelopeOutcome,
    evaluate_configuration_across_envelope,
)
from evaluation.metrics import MIN_STRONG_CLAIMS, MetricsReport
from evaluation.synthetic_dataset import (
    GATED_DEVELOPMENT,
    GATED_HELD_OUT,
    SPLIT_SEEDS,
    SyntheticDataset,
    matching_text,
    validate_dataset,
    vocabulary_for,
)


class HeldOutError(RuntimeError):
    """Raised when a held-out run cannot proceed as the contract defines."""


@dataclass(frozen=True)
class CriterionResult:
    """One pre-registered criterion, with the evidence behind it."""

    name: str
    passed: bool
    detail: str

    @property
    def verdict(self) -> str:
        return "PASS" if self.passed else "FAIL"


@dataclass(frozen=True)
class HeldOutReport:
    """One held-out run's complete record."""

    split: str
    seed: int
    partition: str
    dataset_hash: str
    dataset_counts: Mapping[str, int]
    origin_counts: Mapping[str, object]
    gate: GateReport
    envelope: Mapping[str, int]
    matcher_version: str
    fingerprint: str
    ends: Mapping[str, EnvelopeOutcome]
    criteria: tuple[CriterionResult, ...]
    leakage_checks: tuple[CriterionResult, ...]
    runtime_seconds: float = field(compare=False, default=0.0)

    @property
    def passed(self) -> bool:
        """Whether every criterion and every leakage check held."""
        return all(item.passed for item in self.criteria) and all(
            item.passed for item in self.leakage_checks
        )

    @property
    def failures(self) -> tuple[CriterionResult, ...]:
        return tuple(
            item
            for item in (*self.criteria, *self.leakage_checks)
            if not item.passed
        )


def dataset_hash(dataset: SyntheticDataset) -> str:
    """
    A stable digest of everything a split generated.

    Canonical and order-sensitive, so a regenerated split that differs in
    any row, identifier or piece of origin evidence produces a different
    hash. Recorded so the run is reproducible and so a later claim about
    "the same held-out data" can be checked rather than trusted.
    """
    payload = {
        "split": dataset.split,
        "seed": dataset.seed,
        "partition": dataset.partition,
        "projects": [
            {
                "project_id": str(project.project_id),
                "name": project.name,
                "external_id": project.external_id,
                "activities": [
                    {
                        "activity_id": str(activity.activity_id),
                        "external_id": activity.external_id,
                        "name": activity.name,
                    }
                    for activity in project.activities
                ],
            }
            for project in dataset.projects
        ],
        "events": [
            {
                "event_id": str(event.event_id),
                "report_id": str(event.report_id),
                "project_id": str(event.project_id),
                "text": event.text,
                "reported_activity_id": event.reported_activity_id,
                "truth_activity_id": (
                    str(event.truth_activity_id)
                    if event.truth_activity_id
                    else None
                ),
                "kind": event.kind,
                "transformation": event.transformation,
                "identifier_kind": event.identifier_kind,
                "textless": event.textless,
            }
            for event in dataset.events
        ],
        "reports": [
            {
                "report_id": str(report.report_id),
                "project_id": str(report.project_id),
                "event_id": str(report.event_id),
                "origin_true": report.origin_true,
                "reported_project_id": report.reported_project_id,
                "evidence_kind": report.evidence_kind,
                "expected_state": report.expected_state,
            }
            for report in dataset.reports
        ],
    }

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))

    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _criteria_for(
    gate: GateReport,
    ends: Mapping[str, EnvelopeOutcome],
) -> tuple[CriterionResult, ...]:
    """
    Every pre-registered criterion, evaluated end by end.

    The thresholds come from the development search module, so a run
    cannot apply a different limit from the one the selection applied.
    """
    results: list[CriterionResult] = [
        CriterionResult(
            name="gate classification exactness is exactly 1.0",
            passed=(
                gate.classification_exactness.value
                == REQUIRED_CLASSIFICATION_EXACTNESS
            ),
            detail=(
                f"{gate.classification_exactness.numerator}"
                f"/{gate.classification_exactness.denominator} = "
                f"{gate.classification_exactness.value}"
            ),
        )
    ]

    for end in ENVELOPE_ENDS:
        report = ends[end].report
        strong = report.strong_match
        interval = strong.interval
        rate = strong.rate.value

        results.append(
            CriterionResult(
                name=f"false-strong-match rate <= "
                f"{MAX_FALSE_STRONG_MATCH_RATE} [{end}]",
                passed=rate is not None
                and rate <= MAX_FALSE_STRONG_MATCH_RATE,
                detail=(
                    f"{'unavailable' if rate is None else f'{rate:.4f}'} "
                    f"({strong.rate.numerator}/{strong.rate.denominator})"
                    + (
                        ""
                        if interval is None
                        else f", 95% Wilson [{interval[0]:.4f}, "
                        f"{interval[1]:.4f}]"
                    )
                ),
            )
        )
        results.append(
            CriterionResult(
                name=f"strong claims >= {MIN_STRONG_CLAIMS} [{end}]",
                passed=strong.assessable,
                detail=(
                    f"{strong.claims} claims; target 300 "
                    f"{'met' if strong.meets_target else 'unmet'}"
                ),
            )
        )
        recall = report.stored_candidate_recall
        results.append(
            CriterionResult(
                name=f"stored-candidate recall >= "
                f"{MIN_STORED_CANDIDATE_RECALL} [{end}]",
                passed=recall.value is not None
                and recall.value >= MIN_STORED_CANDIDATE_RECALL,
                detail=(
                    f"{'unavailable' if recall.value is None else f'{recall.value:.4f}'}"
                    f" ({recall.numerator}/{recall.denominator})"
                ),
            )
        )
        escalation = report.escalation_rate
        results.append(
            CriterionResult(
                name=f"escalation over positives <= "
                f"{MAX_ESCALATION_RATE} [{end}]",
                passed=escalation.value is not None
                and escalation.value <= MAX_ESCALATION_RATE,
                detail=(
                    f"{'unavailable' if escalation.value is None else f'{escalation.value:.4f}'}"
                    f" ({escalation.numerator}/{escalation.denominator})"
                ),
            )
        )

    return tuple(results)


def locator_pairs(dataset: SyntheticDataset) -> frozenset[tuple[str, str]]:
    """
    The (kind, value) locator pairs that actually occur in a split.

    Read from the activity names rather than from the vocabulary, so the
    check validates the data instead of trusting the declaration that
    produced it. A name is `action element locator`, so the locator is
    whichever of the split's own locators the name ends with.
    """
    locators = vocabulary_for(dataset.split).locators_for(dataset.partition)
    found: set[tuple[str, str]] = set()

    for activity in dataset.activities():
        name = matching_text(activity.name)

        for locator in locators:
            if name.endswith(matching_text(locator)):
                kind, *value = locator.split()
                found.add((kind, " ".join(value)))
                break

    return frozenset(found)


def leakage_checks(
    dataset: SyntheticDataset,
    other: SyntheticDataset,
) -> tuple[CriterionResult, ...]:
    """
    Confirm the two splits share nothing that would leak phrasing.

    The contract requires that no project appears in both splits, that no
    normalized activity name occurs in both, that no normalized project
    identifier does, and that **no locator value is shared under the same
    locator kind**. This is a validation of the data, not an inspection of
    held-out results: it reads names and identifiers, never a metric.

    The locator check exists because the locator-agreement rule reads that
    vocabulary, so a value shared between the splits under one kind would
    leak the very distinction the rule is measured on. It is asserted here
    rather than inferred from the vocabulary partition, which is also
    checked when a vocabulary is registered.
    """
    projects = {project.project_id for project in dataset.projects} & {
        project.project_id for project in other.projects
    }
    names = {
        matching_text(activity.name) for activity in dataset.activities()
    } & {matching_text(activity.name) for activity in other.activities()}
    codes = {
        (project.external_id or "").strip().lower()
        for project in dataset.projects
        if project.external_id
    } & {
        (project.external_id or "").strip().lower()
        for project in other.projects
        if project.external_id
    }
    locators = locator_pairs(dataset) & locator_pairs(other)

    return (
        CriterionResult(
            name="no project appears in both splits",
            passed=not projects,
            detail=f"{len(projects)} shared project identifiers",
        ),
        CriterionResult(
            name="no normalized activity name occurs in both splits",
            passed=not names,
            detail=f"{len(names)} shared normalized names",
        ),
        CriterionResult(
            name="no normalized project identifier occurs in both splits",
            passed=not codes,
            detail=f"{len(codes)} shared project identifiers",
        ),
        CriterionResult(
            name=(
                "no locator value is shared between the splits under the "
                "same locator kind"
            ),
            passed=not locators,
            detail=(
                f"{len(locators)} shared locators"
                + (f": {sorted(locators)}" if locators else "")
            ),
        ),
    )


def run_held_out_evaluation(
    split: str = GATED_HELD_OUT,
    config: MatcherConfig | None = None,
    comparison: SyntheticDataset | None = None,
) -> HeldOutReport:
    """
    Evaluate one frozen configuration against one gated split, once.

    `split` defaults to the held-out split and `config` to the frozen
    selected configuration. Both are parameters so the runner can be
    rehearsed against the development split before it is pointed at
    held-out data; neither default is ever read from the current matcher
    default, because a held-out run must evaluate the configuration that
    was committed.
    """
    config = config or selected_matcher_config()

    if config.provisional:
        raise HeldOutError(
            f"{config.version} is provisional, so it was not frozen by a "
            "development selection. A held-out run evaluates a committed "
            "configuration."
        )

    started = time.perf_counter()
    dataset = generate_gated_dataset(split)
    validate_dataset(dataset)
    validate_gated_dataset(dataset)

    if dataset.seed != SPLIT_SEEDS[split]:
        raise HeldOutError(
            f"{split} generated under seed {dataset.seed}, not "
            f"{SPLIT_SEEDS[split]}."
        )

    cache = build_evidence_cache(dataset)
    observations = gate_observations(dataset)
    gate = compute_gate_report(
        observations, dataset.origin_counts.evidence_kinds
    )
    admitted = {
        end: admitted_event_ids(observations, end) for end in ENVELOPE_ENDS
    }
    outcome = evaluate_configuration_across_envelope(
        dataset, cache, config, admitted
    )

    counts = dataset.counts
    origin = dataset.origin_counts

    return HeldOutReport(
        split=dataset.split,
        seed=dataset.seed,
        partition=dataset.partition,
        dataset_hash=dataset_hash(dataset),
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
        matcher_version=config.version,
        fingerprint=config_fingerprint(config),
        ends=outcome.ends,
        criteria=_criteria_for(gate, outcome.ends),
        leakage_checks=(
            leakage_checks(dataset, comparison)
            if comparison is not None
            else ()
        ),
        runtime_seconds=time.perf_counter() - started,
    )


def _rate(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.4f}"


def _metrics_block(end: str, outcome: EnvelopeOutcome) -> list[str]:
    report: MetricsReport = outcome.report
    strong = report.strong_match
    interval = strong.interval

    return [
        f"  {end}",
        f"    admitted events           {outcome.admitted_events}",
        f"    positives / negatives     {report.counts.positives}"
        f" / {report.counts.negatives}",
        f"    top-1 accuracy            "
        f"{_rate(report.top1_accuracy.value)} "
        f"({report.top1_accuracy.numerator}"
        f"/{report.top1_accuracy.denominator})",
        f"    stored-candidate recall   "
        f"{_rate(report.stored_candidate_recall.value)} "
        f"({report.stored_candidate_recall.numerator}"
        f"/{report.stored_candidate_recall.denominator})",
        f"    false-strong-match rate   {_rate(strong.rate.value)} "
        f"({strong.rate.numerator}/{strong.rate.denominator})",
        "    95% Wilson interval       "
        + (
            "unavailable"
            if interval is None
            else f"[{interval[0]:.4f}, {interval[1]:.4f}]"
        ),
        f"    strong claims             {strong.claims} "
        f"(minimum {MIN_STRONG_CLAIMS}, target 300, "
        f"assessable={strong.assessable}, target met={strong.meets_target})",
        f"    escalation over positives "
        f"{_rate(report.escalation_rate.value)} "
        f"({report.escalation_rate.numerator}"
        f"/{report.escalation_rate.denominator})",
        f"    escalation over events    "
        f"{_rate(report.escalation_rate_all_events.value)} "
        f"({report.escalation_rate_all_events.numerator}"
        f"/{report.escalation_rate_all_events.denominator})",
        f"    scored recall at 5 / 3    "
        f"{_rate(report.scored_recall_at_5.value)}"
        f" / {_rate(report.scored_recall_at_3.value)}",
        f"    pruning loss              "
        f"{_rate(report.pruning_loss.value)} "
        f"({report.pruning_loss.numerator}"
        f"/{report.pruning_loss.denominator})",
        f"    negative strong claims    "
        f"{_rate(report.negative_strong_claim_rate.value)} "
        f"({report.negative_strong_claim_rate.numerator}"
        f"/{report.negative_strong_claim_rate.denominator})",
        f"    textless subgroup         "
        f"{report.textless_subgroup.events} events, "
        f"{report.textless_subgroup.escalated} escalated, "
        f"{report.textless_subgroup.strong_claims} strong claims",
    ]


def format_held_out_report(report: HeldOutReport) -> str:
    """The run's complete record as text."""
    gate = report.gate
    lines = [
        "PlanBridge held-out gated evaluation",
        "=" * 78,
        "",
        f"Split              {report.split}",
        f"Seed               {report.seed}",
        f"Partition          {report.partition}",
        f"Dataset hash       {report.dataset_hash}",
        f"Matcher version    {report.matcher_version}",
        f"Fingerprint        {report.fingerprint}",
        "",
        "This run evaluates one committed configuration once. It searches",
        "nothing, selects nothing and tunes nothing.",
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
        "GATE",
        f"  classification exactness  "
        f"{_rate(gate.classification_exactness.value)} "
        f"({gate.classification_exactness.numerator}"
        f"/{gate.classification_exactness.denominator})",
        "",
        "  Characterization, not criteria:",
        f"    false-verified     {_rate(gate.false_verified.value)} "
        f"({gate.false_verified.numerator}"
        f"/{gate.false_verified.denominator})",
        f"    wrongly-blocked    {_rate(gate.wrongly_blocked.value)} "
        f"({gate.wrongly_blocked.numerator}"
        f"/{gate.wrongly_blocked.denominator})",
        f"    held               {_rate(gate.hold.value)} "
        f"({gate.hold.numerator}/{gate.hold.denominator})",
        f"    not comparable     {_rate(gate.not_comparable.value)} "
        f"({gate.not_comparable.numerator}"
        f"/{gate.not_comparable.denominator})",
        f"    blind spot         {gate.blind_spot_reports} reports, "
        f"{gate.blind_spot_verified} verified",
        "",
        "Human-confirmation envelope (reviewer behaviour is not "
        "simulated):",
    ]
    lines += [
        f"  {end}: {count} events admitted"
        for end, count in report.envelope.items()
    ]

    lines += ["", "MATCHING METRICS, BOTH ENDS", ""]

    for end in ENVELOPE_ENDS:
        lines += _metrics_block(end, report.ends[end])
        lines.append("")

    lines += ["-" * 78, "", "PRE-REGISTERED CRITERIA", ""]
    lines += [
        f"  [{item.verdict}] {item.name}\n          {item.detail}"
        for item in report.criteria
    ]

    if report.leakage_checks:
        lines += ["", "LEAKAGE CHECKS", ""]
        lines += [
            f"  [{item.verdict}] {item.name}\n          {item.detail}"
            for item in report.leakage_checks
        ]

    lines += [
        "",
        "-" * 78,
        "",
        f"RESULT: {'PASS' if report.passed else 'FAIL'}",
        "",
    ]

    if report.passed:
        lines += [
            "Every pre-registered criterion held. This is a held-out "
            "result for the committed configuration and is not used to "
            "select or revise anything.",
        ]
    else:
        lines += ["Failing criteria:"]
        lines += [
            f"  {item.name}: {item.detail}" for item in report.failures
        ]
        lines += [
            "",
            "Reported as a failure. The run is not repeated against this "
            "data, no threshold is relaxed, and no configuration is "
            "retuned on these results.",
        ]

    lines += [
        "",
        f"Runtime: {report.runtime_seconds:.3f} s.",
    ]

    return "\n".join(lines)


def main() -> None:
    """
    Run the held-out evaluation once and print it.

    The development split is generated here only as the comparison for
    the leakage checks, which read names and identifiers rather than any
    metric.
    """
    comparison = generate_gated_dataset(GATED_DEVELOPMENT)
    print(
        format_held_out_report(
            run_held_out_evaluation(comparison=comparison)
        )
    )


if __name__ == "__main__":
    main()
