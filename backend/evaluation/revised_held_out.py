"""
The revised round's held-out evaluation: Phase C steps 7 and 8.

Separate from `held_out.py` for the same two reasons `revised_search` is
separate from `gated_search`. That module is the record of the first gated
round's single held-out run, which failed, and three test modules pin the
configuration it ran under. And it is the wrong instrument for this round:
it passes no locator registry, so `planbridge-matcher-4` would be refused
by the assembly guard, and it applies the superseded point-estimate
criteria rather than gates **G1 to G5** with the upper-bound test.

**The order here is the contract's and is not negotiable.** Generate the
held-out split under **H**; apply **Stage B structural acceptance as a
mandatory gate**; only then run, **once**; record the dataset hash.

**H is spent the moment generation begins** — not when the run completes,
not when a result is produced. This module therefore generates nothing on
import and nothing by default: `run` takes the seed explicitly, and the
caller is the authorized step.

**A Stage B failure is a halt, not a retry.** The dataset is quarantined
with its hash and the failure evidence, H joins the retired splits, and no
replacement seed may be drawn, no assertion changed, and no part of the
lexicon or generator modified to make it pass. `assert_stage_b` raises in
those terms and this module does not catch it to continue.

**A failing run is reported as a failure with its error cases.** It is not
rerun against that data, its results never select a configuration or
revise a criterion, and H joins the retired splits either way.
"""

import time
from dataclasses import dataclass, field
from typing import Mapping

import numpy

from app.locator_lexicon import locator_registry
from app.matching_config import (
    MatcherConfig,
    config_fingerprint,
    revised_selected_matcher_config,
)
from evaluation.bootstrap import PINNED_NUMPY_VERSION
from evaluation.gated_dataset import locator_held_out_dataset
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
from evaluation.held_out import CriterionResult, dataset_hash
from evaluation.revised_search import (
    ConfigurationOutcome,
    evaluate_configuration,
    mechanism_breakdown,
    observations_for,
)
from evaluation.stage_b import assert_stage_b, format_stage_b
from evaluation.synthetic_dataset import (
    LOCATOR_HELD_OUT,
    PARTITION_B,
    SyntheticDataset,
)


class RevisedHeldOutError(RuntimeError):
    """Raised for a held-out run that cannot proceed as specified."""


@dataclass(frozen=True)
class RevisedHeldOutReport:
    """One held-out run's complete record."""

    split: str
    seed: int
    partition: str
    dataset_hash: str
    matcher_version: str
    fingerprint: str
    locator_registry_version: str
    numpy_version: str
    reproducible: bool
    dataset_counts: Mapping[str, int]
    origin_counts: Mapping[str, object]
    gate: GateReport
    envelope: Mapping[str, int]
    stage_b: tuple[CriterionResult, ...]
    outcome: ConfigurationOutcome
    mechanisms: Mapping[str, object]
    runtime_seconds: float = field(compare=False, default=0.0)

    @property
    def rehearsal(self) -> bool:
        """
        True where this is not the round's held-out split.

        A rehearsal on the retired pair runs the same code and produces
        the same shape of report, so the report must say which it is. A
        transcript that did not would be mistakable for a held-out
        result, which is the one thing it must never be.
        """
        return self.split != LOCATOR_HELD_OUT

    @property
    def passed(self) -> bool:
        """Whether every gate held at both ends. A failure is a failure."""
        return self.outcome.eligible

    @property
    def failures(self) -> tuple[str, ...]:
        return self.outcome.failures


def run(
    seed: int,
    config: MatcherConfig | None = None,
    development: SyntheticDataset | None = None,
) -> RevisedHeldOutReport:
    """
    Generate the held-out split and evaluate the frozen configuration once.

    `seed` is required and must be the value commit B2 recorded. Calling
    this **spends H**.

    `development` is the development split, needed because Stage B's
    cross-split assertions are a property of the pair. It is regenerated
    from its committed seed when not supplied.
    """
    config = config or revised_selected_matcher_config()

    if config.provisional:
        raise RevisedHeldOutError(
            f"{config.version} is provisional, so no development selection "
            "froze it. A held-out run evaluates a committed configuration."
        )

    started = time.perf_counter()
    numpy_version = numpy.__version__

    if numpy_version != PINNED_NUMPY_VERSION:
        # Refused before generating, because a non-reproducible run is
        # ineligible for selection and generating would spend H for a
        # result that could not be used.
        raise RevisedHeldOutError(
            f"NumPy {numpy_version} is not the pinned {PINNED_NUMPY_VERSION}. "
            "A run under any other version is non-reproducible and "
            "ineligible, so the held-out split is not generated: spending "
            "H on an unusable result is not permitted."
        )

    registry = locator_registry()

    # This is the line that spends H.
    dataset = locator_held_out_dataset(seed)

    if dataset.split != LOCATOR_HELD_OUT or dataset.partition != PARTITION_B:
        raise RevisedHeldOutError(
            f"Expected the held-out split under partition {PARTITION_B}; "
            f"got {dataset.split!r} under {dataset.partition!r}."
        )

    if development is None:
        from evaluation.gated_dataset import locator_development_dataset

        development = locator_development_dataset()

    return evaluate_split(dataset, development, config, started)


def evaluate_split(
    dataset: SyntheticDataset,
    development: SyntheticDataset,
    config: MatcherConfig | None = None,
    started: float | None = None,
) -> RevisedHeldOutReport:
    """
    Gate, evaluate and report one already-generated split.

    Split out of `run` so the whole path after generation — Stage B, the
    evaluation, the mechanism decomposition and the report — can be
    rehearsed on the **retired** gated pair, which the contract keeps
    valid for regression checks, before it is pointed at data that spends
    a seed. It generates nothing.

    A rehearsal is not a held-out result and must not be reported as one.
    """
    config = config or revised_selected_matcher_config()
    started = time.perf_counter() if started is None else started
    numpy_version = numpy.__version__
    registry = locator_registry()

    # The mandatory gate, applied BEFORE the run. It raises on failure, in
    # the custody rule's own terms, and nothing here catches it.
    stage_b = assert_stage_b(development, dataset, registry)

    cache_started = time.perf_counter()
    from evaluation.evidence import build_evidence_cache

    cache = build_evidence_cache(dataset)
    observations = gate_observations(dataset)
    gate = compute_gate_report(
        observations, dataset.origin_counts.evidence_kinds
    )
    admitted = {
        end: admitted_event_ids(observations, end) for end in ENVELOPE_ENDS
    }
    outcome = evaluate_configuration(
        dataset,
        cache,
        config,
        admitted,
        registry,
        gate.classification_exact,
        numpy_version,
    )

    mechanisms = {}

    for end in ENVELOPE_ENDS:
        subset = observations_for(
            dataset, cache, config, admitted[end], registry
        )
        mechanisms[end] = mechanism_breakdown(dataset, subset, end)

    counts = dataset.counts
    origin = dataset.origin_counts
    del cache_started

    return RevisedHeldOutReport(
        split=dataset.split,
        seed=dataset.seed,
        partition=dataset.partition,
        dataset_hash=dataset_hash(dataset),
        matcher_version=config.version,
        fingerprint=config_fingerprint(config),
        locator_registry_version=registry.version,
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
        stage_b=stage_b,
        outcome=outcome,
        mechanisms=mechanisms,
        runtime_seconds=time.perf_counter() - started,
    )


def _rate(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.4f}"


def _figure(rate) -> str:
    return f"{_rate(rate.value)} ({rate.numerator}/{rate.denominator})"


def format_report(report: RevisedHeldOutReport) -> str:
    """The held-out result as text, with every denominator."""
    if report.rehearsal:
        lines = [
            "PlanBridge revised held-out runner - REHEARSAL, NOT A RESULT",
            "=" * 78,
            "",
            f"This ran against {report.split!r}, which is NOT the round's",
            "held-out split. It exercises the runner on data the contract",
            "keeps valid for regression checks. **It is not a held-out",
            "result, it selects nothing, and it must never be reported or",
            "quoted as one.** Whatever verdict appears below means only",
            "that the code ran.",
            "",
            f"Split              {report.split}",
            f"Seed               {report.seed}  (not H)",
        ]
    else:
        lines = [
            "PlanBridge revised held-out evaluation",
            "=" * 78,
            "",
            "Run once, against the configuration frozen at Phase C step 6.",
            "This result stands whatever it says: a failing run is reported",
            "as a failure with its error cases, is never rerun against this",
            "data, and never selects a configuration or revises a criterion.",
            "",
            f"Split              {report.split}",
            f"Seed               {report.seed}  (H - now spent)",
        ]

    lines += [
        f"Partition          {report.partition}",
        f"Dataset hash       {report.dataset_hash}",
        f"Matcher            {report.matcher_version}",
        f"Fingerprint        {report.fingerprint}",
        f"Locator registry   {report.locator_registry_version}",
        f"NumPy              {report.numpy_version} "
        f"(pinned {PINNED_NUMPY_VERSION})",
        "",
        "Dataset counts:",
    ]
    lines += [
        f"  {name}: {value}"
        for name, value in report.dataset_counts.items()
    ]
    lines += ["", "Origin evidence, as generated:"]
    lines += [
        f"  {name}: {value}" for name, value in report.origin_counts.items()
    ]

    lines += ["", format_stage_b(report.stage_b), ""]

    gate = report.gate
    lines += [
        "GATE CRITERION",
        f"  classification exactness  "
        f"{_figure(gate.classification_exactness)}",
        "",
        "GATE CHARACTERIZATION - not criteria:",
        f"  false-verified     {_figure(gate.false_verified)}",
        f"  wrongly-blocked    {_figure(gate.wrongly_blocked)}",
        f"  held               {_figure(gate.hold)}",
        f"  not comparable     {_figure(gate.not_comparable)}",
        f"  blind spot: {gate.blind_spot_reports} reports, "
        f"{gate.blind_spot_verified} verified",
        "",
        "Envelope:",
    ]
    lines += [
        f"  {end}: {count} events admitted"
        for end, count in report.envelope.items()
    ]

    lines += ["", "-" * 78, ""]

    for end in ENVELOPE_ENDS:
        item = report.outcome.ends[end]
        metrics = item.report
        strong = metrics.strong_match
        bound = item.bound
        figures = report.outcome.locator[end]
        mech = report.mechanisms[end]

        lines += [
            end.upper(),
            f"  admitted events        {item.admitted_events}",
            f"  top-1 accuracy         {_figure(metrics.top1_accuracy)}",
            f"  stored-candidate recall "
            f"{_figure(metrics.stored_candidate_recall)}",
            f"  false-strong-match     {_figure(strong.rate)}",
            f"  claims                 {strong.claims} "
            f"(minimum 100, target 300 "
            f"{'met' if strong.meets_target else 'unmet'})",
            f"  Wilson upper           {_rate(bound.wilson_upper)}",
            f"  cluster bootstrap      {_rate(bound.bootstrap_upper)}",
            f"  design effect          "
            + (
                f"unavailable: {item.clustering.availability}"
                if bound.design_effect is None
                else f"{bound.design_effect:.4f}"
            ),
            f"  safeguard              "
            + (
                "cannot fire - design effect unavailable"
                if bound.exceeds_trigger is None
                else (
                    "BINDS: the larger bound governs"
                    if bound.exceeds_trigger
                    else "does not bind; Wilson governs"
                )
            ),
            f"  G3 read from           {_rate(bound.governing_upper)} "
            f"[{bound.governed_by}]",
            f"  escalation             {_figure(metrics.escalation_rate)}",
            f"  locator abstention     {_figure(figures.abstention)}",
            f"  locator conflict       {_figure(figures.conflict)}",
            f"  locator agreement      {_figure(figures.agreement)}",
            f"  true-claim sacrifice   "
            f"{_figure(figures.true_claim_sacrifice)}",
            f"  false claims by evidence kind, of {mech.false_claims}:",
        ]
        lines += [
            f"      {kind}: {count} false of "
            f"{mech.claims_by_evidence_kind.get(kind, 0)} claims"
            for kind, count in mech.by_evidence_kind.items()
            if mech.claims_by_evidence_kind.get(kind, 0) or count
        ]
        lines += [
            "  gates: "
            + ("ALL HELD" if item.passes else ",".join(item.failures)),
            "",
        ]

    lines += ["-" * 78, ""]

    if report.passed:
        lines += [
            "OUTCOME: PASS. Every gate held at both ends of the envelope.",
            "",
            f"{report.matcher_version} is held-out validated under seed "
            f"{report.seed}.",
        ]
    else:
        lines += [
            "OUTCOME: FAIL.",
            "",
            "Gates failed, at one end or both: "
            + ", ".join(report.failures),
            "",
            "This result stands. The run is not repeated against this "
            "data, its",
            "figures never select a configuration or revise a criterion, "
            "and H",
            "joins the retired splits. The permitted responses are to "
            "accept and",
            "document the limitation, or to change the design and evaluate "
            "against",
            "a new held-out split from a new seed, with criteria "
            "pre-registered",
            "before that run.",
        ]

    lines += [
        "",
        f"Runtime: {report.runtime_seconds:.3f} s.",
        "",
        "H is spent. It joins the retired splits either way.",
    ]

    return "\n".join(lines)
