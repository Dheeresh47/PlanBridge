"""
Tests for the revised round: grid, gates, preferences, figures, re-cut.

Almost everything here is built from constructed observations rather than
from a dataset, for one unavoidable reason: the split this round evaluates
is `locator_development` under seed **D**, which commit B2 has not drawn.
The round's own data cannot exist yet, and these tests must not be the
thing that makes it exist.

Two paths get particular attention because no dataset can exercise them.
The design-effect safeguard measured exactly 1.0000 on the first gated
split, so its **binding** path is reachable only by construction. And the
NumPy-version disqualification cannot be produced by a correctly pinned
environment at all.

Three tests do read a dataset, and each is a **regression and
reproducibility check** on the retired split `20261103`, which the
contract permits for exactly that purpose: that the stored draw moved no
generated row, that a re-cut at the baseline share is the identity, and
what the frozen rule measures there. **None of them selects a
configuration**, and the last is labelled as validation rather than as a
result.
"""

from dataclasses import replace
from uuid import UUID

import pytest

from app.locator import (
    ABSTAINED,
    AGREEMENT,
    CONFLICT,
    LocatorExtraction,
    LocatorVerdict,
)
from app.locator_lexicon import locator_registry
from app.matching import CandidateActivity, ScoredCandidate, ScoringResult
from app.matching_config import (
    MATCHER_CONFIGS,
    MATCHER_VERSION_1,
    MATCHER_VERSION_2,
    MATCHER_VERSION_3,
    config_fingerprint,
)
from app.matching_routing import (
    AMBIGUOUS,
    IDENTIFIER_ABSENT,
    IDENTIFIER_CONFLICT,
    IDENTIFIER_NOT_FOUND,
    LOCATOR_CONFLICT,
    LOW_CONFIDENCE,
    SINGLE_STRONG_CANDIDATE,
    route,
)
from evaluation.bootstrap import (
    AVAILABLE,
    PINNED_NUMPY_VERSION,
    BootstrapInterval,
)
from evaluation.clustering import (
    DESIGN_EFFECT_TRIGGER,
    TOO_FEW_CLUSTERS,
    ClusterCounts,
    compute_clustering,
)
from evaluation.development_search import (
    ACCEPT_FLOORS,
    GRID_SIZE,
    selection_key,
)
from evaluation.gated_dataset import (
    CROSS_DESCRIBED_THRESHOLD,
    GATED_SPLITS,
    ORIGIN_NO_CODE,
    ORIGIN_SELECTED_PROJECT_CODE,
    gated_development_dataset,
    generate_gated_dataset,
    locator_development_dataset,
)
from evaluation.gated_metrics import (
    ENVELOPE_ENDS,
    OPTIMISTIC,
    PESSIMISTIC,
    admitted_event_ids,
    compute_gate_report,
    gate_observations,
)
from evaluation.held_out import dataset_hash
from evaluation.locator_figures import (
    LocatorFigureError,
    LocatorFigures,
    compute_locator_figures,
    evaluated_population,
    locator_blocked,
    would_be_strong,
)
from evaluation.metrics import (
    MIN_STRONG_CLAIMS,
    EventObservation,
    Rate,
    compute_metrics,
    wilson_interval,
)
from evaluation.revised_eligibility import (
    ADDED_CONFIGURATIONS,
    G1_CLASSIFICATION_INEXACT,
    G2_INSUFFICIENT_STRONG_CLAIMS,
    G3_UPPER_BOUND_ABOVE_LIMIT,
    G3_UPPER_BOUND_UNAVAILABLE,
    G4_STORED_RECALL_BELOW_MINIMUM,
    G5_ESCALATION_ABOVE_LIMIT,
    LARGER_OF_WILSON_AND_CLUSTER,
    NON_REPRODUCIBLE_NUMPY_VERSION,
    REVISED_ACCEPT_FLOORS,
    REVISED_CANDIDATE_FLOORS,
    REVISED_FUZZY_WEIGHTS,
    REVISED_GRID_SIZE,
    REVISED_MARGINS,
    UNGATED_ACCEPT_FLOORS,
    WILSON,
    RevisedEligibilityError,
    gate_failures,
    governing_upper_bound,
    grid_facts,
    ordered_failures,
    preference_key,
    revised_base_config,
    revised_grid_configurations,
)
from evaluation.revised_search import (
    evaluate_configuration,
    mechanism_breakdown,
    select,
)
from evaluation.sensitivity import (
    BASELINE_BLIND_SPOT_SHARE,
    BASELINE_LABEL,
    ROBUSTNESS_SHARE,
    SCENARIO_LABEL,
    SENSITIVITY_SHARES,
    SensitivityError,
    recut_blind_spot,
    scenario_datasets,
    share_roles,
)
from evaluation.synthetic_dataset import (
    GATED_DEVELOPMENT,
    LOCATOR_DEVELOPMENT,
    LOCATOR_HELD_OUT,
    VOCABULARY_V2,
)


PROJECT = UUID(int=7)
TRUTH = UUID(int=11)
OTHER = UUID(int=12)
CONFIG = replace(
    revised_base_config(),
    version="revised-grid/test",
    accept_floor=0.70,
    margin=0.05,
    provisional=True,
)

#: The development split's recorded hash, from the vocabulary-v1 round.
#: Pinned here so that adding `origin_draw` to the report layer cannot
#: move it unnoticed.
RECORDED_DEVELOPMENT_HASH = (
    "f17dc78f83191893f6b75d29db5c577a60ea6d123fc3f66b2f71c286491507c4"
)


def activity(activity_id, name="install handrail bay one"):
    return CandidateActivity(
        activity_id=activity_id,
        external_id=f"A-{activity_id.int}",
        name=name,
    )


def candidate(activity_id, score, position, name="install handrail bay one"):
    return ScoredCandidate(
        activity=activity(activity_id, name),
        fuzzy_score=score,
        tfidf_score=score,
        combined_score=score,
        scored_position=position,
        identifier_match=False,
    )


def extraction(kinds=("bay",), values=None, ambiguous=False):
    return LocatorExtraction(
        kinds=frozenset(kinds),
        values={
            family: frozenset(members)
            for family, members in (values or {"ordinal": ("one",)}).items()
        },
        ambiguous=ambiguous,
    )


def verdict(outcome=AGREEMENT, reason=""):
    return LocatorVerdict(
        outcome=outcome,
        statement=extraction(),
        candidate=extraction(),
        reason=reason,
        conflicting_families=("ordinal",) if outcome == CONFLICT else (),
        kind_conflict=False,
    )


def result(
    top=0.90,
    margin=0.30,
    identifier_state=IDENTIFIER_ABSENT,
    locator=None,
    scored_ids=(TRUTH,),
    text_usable=True,
):
    scored = tuple(
        candidate(activity_id, top - 0.01 * index, index + 1)
        for index, activity_id in enumerate(scored_ids)
    )

    return ScoringResult(
        scored=scored,
        stored=scored[:1],
        top_score=top if scored else None,
        margin=margin if scored else None,
        identifier_state=identifier_state,
        text_usable=text_usable,
        matching_text="install handrail bay one",
        eligible_count=max(len(scored), 1),
        locator=locator,
    )


def observation(
    positive=True,
    index=0,
    project=PROJECT,
    truth=TRUTH,
    scoring=None,
    config=CONFIG,
):
    scoring = scoring if scoring is not None else result()

    return EventObservation(
        event_id=UUID(int=5000 + index),
        project_id=project,
        positive=positive,
        truth_activity_id=truth if positive else None,
        textless=False,
        result=scoring,
        decision=route(scoring, config),
    )


def claims(total, false, project=PROJECT, config=CONFIG):
    """`total` strong claims of which `false` have the wrong leader."""
    built = []

    for index in range(total):
        wrong = index < false
        built.append(
            observation(
                positive=True,
                index=index,
                project=project,
                truth=OTHER if wrong else TRUTH,
                scoring=result(locator=verdict(AGREEMENT)),
                config=config,
            )
        )

    return built


class TestTheGrid:
    def test_it_holds_six_hundred_configurations(self):
        assert REVISED_GRID_SIZE == 600
        assert len(revised_grid_configurations()) == 600

    def test_the_dimensions_are_the_contract_s(self):
        assert REVISED_FUZZY_WEIGHTS == (0.30, 0.40, 0.50, 0.60, 0.70)
        assert REVISED_ACCEPT_FLOORS == (
            0.40,
            0.45,
            0.50,
            0.55,
            0.60,
            0.65,
            0.70,
            0.75,
            0.80,
            0.85,
        )
        assert REVISED_MARGINS == (0.05, 0.10, 0.15, 0.20)
        assert REVISED_CANDIDATE_FLOORS == (0.10, 0.15, 0.20)

    def test_every_ungated_cell_is_retained(self):
        """
        The old grid is a strict subset: 0 configurations removed.

        Checked over whole configurations rather than over the accept-floor
        tuple alone, because retention is a claim about cells.
        """
        revised = {
            (
                item.fuzzy_weight,
                item.accept_floor,
                item.margin,
                item.candidate_floor,
            )
            for item in revised_grid_configurations()
        }
        ungated = {
            (fuzzy, floor, margin, candidate)
            for fuzzy in REVISED_FUZZY_WEIGHTS
            for floor in UNGATED_ACCEPT_FLOORS
            for margin in REVISED_MARGINS
            for candidate in REVISED_CANDIDATE_FLOORS
        }

        assert len(ungated) == GRID_SIZE == 420
        assert ungated <= revised
        assert len(revised - ungated) == ADDED_CONFIGURATIONS == 180

    def test_the_added_cells_differ_only_in_their_accept_floor(self):
        added = [
            item
            for item in revised_grid_configurations()
            if item.accept_floor not in UNGATED_ACCEPT_FLOORS
        ]

        assert len(added) == 180
        assert {item.accept_floor for item in added} == {0.75, 0.80, 0.85}

    def test_the_ungated_grid_constants_are_untouched(self):
        """The recorded 420-cell round must stay reproducible."""
        assert ACCEPT_FLOORS == (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70)
        assert GRID_SIZE == 420

    def test_grid_facts_states_the_amendment_s_claims(self):
        facts = grid_facts()

        assert facts["configurations"] == 600
        assert facts["ungated_configurations"] == 420
        assert facts["added_configurations"] == 180
        assert facts["removed_configurations"] == 0

    def test_candidates_are_provisional_and_unregistered(self):
        for item in revised_grid_configurations()[:5]:
            assert item.provisional is True
            assert item.version not in MATCHER_CONFIGS

    def test_the_base_is_matcher_three(self):
        """
        The version that registers the rule and names its registry.

        Its unsearched fields match version 1's, so this is a statement
        about lineage rather than about any measured number.
        """
        base = revised_base_config()
        version_one = MATCHER_CONFIGS[MATCHER_VERSION_1]

        assert base.version == MATCHER_VERSION_3
        assert base.stored_candidates == version_one.stored_candidates
        assert base.preprocessing == version_one.preprocessing
        assert base.rapidfuzz_version == version_one.rapidfuzz_version

    def test_the_tfidf_weight_is_one_minus_the_fuzzy_weight(self):
        for item in revised_grid_configurations():
            assert item.fuzzy_weight + item.tfidf_weight == pytest.approx(1.0)

    def test_a_grid_candidate_is_not_a_registered_version(self):
        """
        Which is what lets the search hand it the locator registry.

        `assemble_result` refuses to give a registry to a registered
        version that does not declare one, so a grid candidate must stay
        outside the registry. The registered versions' own fingerprints are
        pinned by `test_matching_config`, which this round does not touch.
        """
        candidates = revised_grid_configurations()

        assert {item.version for item in candidates}.isdisjoint(
            set(MATCHER_CONFIGS)
        )
        assert MATCHER_VERSION_2 in MATCHER_CONFIGS


class TestTheGates:
    def passes(self, **overrides):
        """A configuration that passes every gate, before overrides."""
        report = compute_metrics(claims(200, 0))

        return dict(
            report=report,
            bound=governing_upper_bound(report),
            classification_exact=True,
            numpy_version=PINNED_NUMPY_VERSION,
        ) | overrides

    def test_a_clean_configuration_fails_nothing(self):
        assert gate_failures(**self.passes()) == ()

    def test_g1_fails_on_inexact_gate_classification(self):
        failures = gate_failures(**self.passes(classification_exact=False))

        assert G1_CLASSIFICATION_INEXACT in failures

    def test_g2_fails_below_the_hard_claim_minimum(self):
        report = compute_metrics(claims(MIN_STRONG_CLAIMS - 1, 0))
        failures = gate_failures(
            **self.passes(report=report, bound=governing_upper_bound(report))
        )

        assert G2_INSUFFICIENT_STRONG_CLAIMS in failures

    def test_g2_passes_at_exactly_one_hundred_claims(self):
        report = compute_metrics(claims(MIN_STRONG_CLAIMS, 0))

        assert G2_INSUFFICIENT_STRONG_CLAIMS not in gate_failures(
            **self.passes(report=report, bound=governing_upper_bound(report))
        )

    def test_g3_reads_the_upper_bound_not_the_point_estimate(self):
        """
        The amendment's central change, demonstrated on the figures that
        caused the failure it followed: a point estimate of 0.0401 over 274
        claims whose interval reached 0.0704.
        """
        report = compute_metrics(claims(274, 11))
        bound = governing_upper_bound(report)

        assert report.strong_match.rate.value == pytest.approx(0.0401, abs=1e-4)
        assert report.strong_match.rate.value <= 0.05
        assert bound.governing_upper == pytest.approx(0.0704, abs=1e-4)
        assert G3_UPPER_BOUND_ABOVE_LIMIT in gate_failures(
            **self.passes(report=report, bound=bound)
        )

    def test_g3_fails_where_the_bound_is_unavailable(self):
        """No claims means no bound, which fails rather than passing."""
        report = compute_metrics([observation(scoring=result(top=0.10))])
        bound = governing_upper_bound(report)

        assert report.strong_match.claims == 0
        assert bound.governing_upper is None
        assert G3_UPPER_BOUND_UNAVAILABLE in gate_failures(
            **self.passes(report=report, bound=bound)
        )

    def test_g4_fails_below_the_recall_minimum(self):
        low = [
            observation(
                index=index,
                scoring=result(
                    scored_ids=(OTHER,), locator=verdict(AGREEMENT)
                ),
            )
            for index in range(200)
        ]
        report = compute_metrics(low)
        failures = gate_failures(
            **self.passes(report=report, bound=governing_upper_bound(report))
        )

        assert report.stored_candidate_recall.value == 0.0
        assert G4_STORED_RECALL_BELOW_MINIMUM in failures

    def test_g5_fails_above_the_escalation_limit(self):
        escalating = [
            observation(index=index, scoring=result(top=0.10))
            for index in range(200)
        ]
        report = compute_metrics(escalating)
        failures = gate_failures(
            **self.passes(report=report, bound=governing_upper_bound(report))
        )

        assert report.escalation_rate.value == 1.0
        assert G5_ESCALATION_ABOVE_LIMIT in failures

    def test_a_non_pinned_numpy_version_disqualifies_the_run(self):
        """
        Not a caveat on a usable result: a disqualification.

        Unreachable in a correctly pinned environment, so it is tested by
        construction.
        """
        failures = gate_failures(**self.passes(numpy_version="2.4.0"))

        assert NON_REPRODUCIBLE_NUMPY_VERSION in failures

    def test_failures_are_reported_in_a_fixed_order(self):
        gathered = ordered_failures(
            [
                G5_ESCALATION_ABOVE_LIMIT,
                G1_CLASSIFICATION_INEXACT,
                G3_UPPER_BOUND_ABOVE_LIMIT,
                G1_CLASSIFICATION_INEXACT,
            ]
        )

        assert gathered == (
            G1_CLASSIFICATION_INEXACT,
            G3_UPPER_BOUND_ABOVE_LIMIT,
            G5_ESCALATION_ABOVE_LIMIT,
        )


class TestTheDesignEffectSafeguard:
    def bootstrap(self, upper, available=True):
        return BootstrapInterval(
            lower=0.0,
            upper=upper,
            point_estimate=0.02,
            replicates=4000,
            redraws=0,
            projects=30,
            clusters=24,
            claims=274,
            false_claims=11,
            seed=20261109,
            numpy_version=PINNED_NUMPY_VERSION,
            availability=AVAILABLE if available else "no_claims",
        )

    def clustering(self, design_effect):
        """A diagnostic with a chosen design effect, built by construction."""
        counts = [ClusterCounts(PROJECT, claims=10, false_claims=1)]
        real = compute_clustering(counts)

        return replace(real, design_effect=design_effect)

    def test_wilson_governs_below_the_trigger(self):
        report = compute_metrics(claims(274, 11))
        bound = governing_upper_bound(
            report, self.clustering(1.0), self.bootstrap(0.0576)
        )

        assert bound.exceeds_trigger is False
        assert bound.governed_by == WILSON
        assert bound.governing_upper == bound.wilson_upper

    def test_a_narrower_bootstrap_never_displaces_wilson(self):
        """The safeguard can only ever tighten the gate, never loosen it."""
        report = compute_metrics(claims(274, 11))
        bound = governing_upper_bound(
            report, self.clustering(1.0), self.bootstrap(0.0001)
        )

        assert bound.bootstrap_upper == 0.0001
        assert bound.governing_upper == bound.wilson_upper

    def test_the_larger_bound_governs_above_the_trigger(self):
        report = compute_metrics(claims(274, 11))
        bound = governing_upper_bound(
            report, self.clustering(2.0), self.bootstrap(0.1200)
        )

        assert bound.exceeds_trigger is True
        assert bound.governed_by == LARGER_OF_WILSON_AND_CLUSTER
        assert bound.governing_upper == 0.1200

    def test_it_is_larger_bound_never_whichever_passes(self):
        """
        Where Wilson passes and the cluster bound does not, the cluster
        bound governs and the configuration fails.

        This is the loophole the contract writes the rule as a maximum to
        close, and it is the safeguard's whole point.
        """
        report = compute_metrics(claims(400, 8))
        wilson = governing_upper_bound(report).wilson_upper
        bound = governing_upper_bound(
            report, self.clustering(1.6), self.bootstrap(0.0800)
        )

        assert wilson <= 0.05
        assert bound.governing_upper == 0.0800
        assert G3_UPPER_BOUND_ABOVE_LIMIT in gate_failures(
            report, bound, classification_exact=True
        )

    def test_the_larger_bound_governs_even_where_wilson_is_larger(self):
        report = compute_metrics(claims(274, 11))
        bound = governing_upper_bound(
            report, self.clustering(3.0), self.bootstrap(0.0100)
        )

        assert bound.governing_upper == bound.wilson_upper

    def test_an_unavailable_design_effect_is_not_read_as_below_the_trigger(
        self,
    ):
        """
        It is reported explicitly, and Wilson governs.

        A caller confusing None with False would silently skip the
        safeguard, which the contract names as the error to avoid.
        """
        report = compute_metrics(claims(274, 11))
        single = compute_clustering(
            [ClusterCounts(PROJECT, claims=10, false_claims=1)]
        )

        assert single.availability == TOO_FEW_CLUSTERS
        assert single.design_effect is None
        assert single.exceeds_trigger is None

        bound = governing_upper_bound(report, single, self.bootstrap(0.9))

        assert bound.exceeds_trigger is None
        assert bound.safeguard_binds is False
        assert bound.governed_by == WILSON

    def test_the_trigger_threshold_is_one_point_five(self):
        assert DESIGN_EFFECT_TRIGGER == 1.5

        report = compute_metrics(claims(274, 11))

        assert (
            governing_upper_bound(
                report, self.clustering(1.5), self.bootstrap(0.9)
            ).exceeds_trigger
            is False
        )
        assert (
            governing_upper_bound(
                report, self.clustering(1.51), self.bootstrap(0.9)
            ).exceeds_trigger
            is True
        )

    def test_an_unavailable_bootstrap_leaves_wilson_governing(self):
        report = compute_metrics(claims(274, 11))
        bound = governing_upper_bound(
            report, self.clustering(2.0), self.bootstrap(None, available=False)
        )

        assert bound.bootstrap_upper is None
        assert bound.governed_by == WILSON


class TestThePreferences:
    def report_for(self, top1, escalation):
        """A metrics report with chosen top-1 accuracy and escalation."""
        total = 100
        hits = int(round(top1 * total))
        escalated = int(round(escalation * total))

        built = []

        for index in range(total):
            correct = index < hits
            strong = index >= escalated
            built.append(
                observation(
                    index=index,
                    truth=TRUTH if correct else OTHER,
                    scoring=result(
                        top=0.90 if strong else 0.10,
                        locator=verdict(AGREEMENT),
                    ),
                )
            )

        return compute_metrics(built)

    def test_p4_prefers_the_higher_accept_floor(self):
        """
        Reversed from the superseded rule, which preferred a lower one.

        The reversal is the bias correction: where two configurations are
        statistically indistinguishable, the rule now prefers the one that
        claims less.
        """
        report = self.report_for(0.96, 0.17)
        low = replace(CONFIG, accept_floor=0.65)
        high = replace(CONFIG, accept_floor=0.85)

        assert preference_key(high, report) < preference_key(low, report)

    def test_the_ungated_key_still_prefers_the_lower_floor(self):
        """The recorded round's rule is untouched by the reversal."""
        from evaluation.development_search import ConfigurationOutcome

        report = self.report_for(0.96, 0.17)
        low = ConfigurationOutcome(
            config=replace(CONFIG, accept_floor=0.65),
            report=report,
            rejections=(),
        )
        high = ConfigurationOutcome(
            config=replace(CONFIG, accept_floor=0.85),
            report=report,
            rejections=(),
        )

        assert selection_key(low) < selection_key(high)

    def test_p1_outranks_everything_else(self):
        better = self.report_for(0.98, 0.40)
        worse = self.report_for(0.90, 0.10)

        assert preference_key(
            replace(CONFIG, accept_floor=0.40), better
        ) < preference_key(replace(CONFIG, accept_floor=0.85), worse)

    def test_p2_breaks_a_top1_tie_on_lower_escalation(self):
        low = self.report_for(0.96, 0.10)
        high = self.report_for(0.96, 0.30)

        assert preference_key(CONFIG, low) < preference_key(CONFIG, high)

    def test_the_key_order_is_p1_to_p6(self):
        report = self.report_for(0.96, 0.17)
        key = preference_key(
            replace(
                CONFIG,
                fuzzy_weight=0.30,
                tfidf_weight=0.70,
                accept_floor=0.80,
                margin=0.10,
                candidate_floor=0.15,
            ),
            report,
        )

        assert key == (
            -report.top1_accuracy.value,
            report.escalation_rate.value,
            0.30,
            -0.80,
            0.10,
            0.15,
        )

    def test_an_unavailable_figure_is_an_error_not_an_ordering(self):
        """The gates should have rejected it, so reaching here is a bug."""
        negatives_only = compute_metrics(
            [observation(positive=False, truth=None, index=1)]
        )

        with pytest.raises(RevisedEligibilityError):
            preference_key(CONFIG, negatives_only)


class TestGatesFilterBeforePreferencesOrder:
    def outcome(self, accept_floor, failures, top1=0.96):
        """A configuration outcome with chosen failures, built directly."""
        from evaluation.revised_search import ConfigurationOutcome, EndOutcome

        report = TestThePreferences().report_for(top1, 0.17)
        bound = governing_upper_bound(report)
        config = replace(CONFIG, accept_floor=accept_floor)
        ends = {
            end: EndOutcome(
                end=end,
                admitted_events=100,
                report=report,
                bound=bound,
                clustering=compute_clustering(()),
                bootstrap=BootstrapInterval(
                    lower=None,
                    upper=None,
                    point_estimate=None,
                    replicates=0,
                    redraws=0,
                    projects=0,
                    clusters=0,
                    claims=0,
                    false_claims=0,
                    seed=20261109,
                    numpy_version=PINNED_NUMPY_VERSION,
                    availability="no_claims",
                ),
                failures=failures,
            )
            for end in ENVELOPE_ENDS
        }

        return ConfigurationOutcome(
            config=config,
            ends=ends,
            locator={
                end: LocatorFigures(
                    population=0,
                    abstention=Rate(numerator=0, denominator=0),
                    conflict=Rate(numerator=0, denominator=0),
                    agreement=Rate(numerator=0, denominator=0),
                    true_claim_sacrifice=Rate(numerator=0, denominator=0),
                )
                for end in ENVELOPE_ENDS
            },
        )

    def test_a_preference_cannot_reach_an_ineligible_configuration(self):
        """
        The failing configuration would win on every preference.

        It has the higher top-1 accuracy and the higher accept floor, so if
        preferences were applied before the filter it would be selected.
        """
        failing = self.outcome(
            0.85, (G3_UPPER_BOUND_ABOVE_LIMIT,), top1=0.99
        )
        passing = self.outcome(0.40, (), top1=0.90)

        assert select([failing, passing]) is passing

    def test_no_eligible_configuration_selects_nothing(self):
        failing = self.outcome(0.85, (G3_UPPER_BOUND_ABOVE_LIMIT,))

        assert select([failing]) is None

    def test_a_failure_at_one_end_is_a_failure(self):
        from evaluation.revised_search import ConfigurationOutcome

        both = self.outcome(0.70, ())
        one_end = ConfigurationOutcome(
            config=both.config,
            ends={
                PESSIMISTIC: replace(
                    both.ends[PESSIMISTIC],
                    failures=(G3_UPPER_BOUND_ABOVE_LIMIT,),
                ),
                OPTIMISTIC: both.ends[OPTIMISTIC],
            },
            locator=both.locator,
        )

        assert both.eligible is True
        assert one_end.eligible is False
        assert one_end.failures == (G3_UPPER_BOUND_ABOVE_LIMIT,)


class TestTheEvaluatedPopulation:
    def test_a_strong_event_is_in_the_population(self):
        item = observation(scoring=result(locator=verdict(AGREEMENT)))

        assert item.decision.outcome == SINGLE_STRONG_CANDIDATE
        assert would_be_strong(item, CONFIG) is True

    def test_a_locator_blocked_event_is_in_the_population(self):
        """
        It is in it precisely because the rule withheld its claim.

        Its outcome is `low_confidence`, so a test reading the outcome
        alone would wrongly exclude it.
        """
        item = observation(scoring=result(locator=verdict(CONFLICT)))

        assert item.decision.outcome == LOW_CONFIDENCE
        assert LOCATOR_CONFLICT in item.decision.reasons
        assert would_be_strong(item, CONFIG) is True

    def test_a_sub_floor_event_is_outside_it(self):
        item = observation(
            scoring=result(top=0.10, locator=verdict(CONFLICT))
        )

        assert item.decision.outcome == LOW_CONFIDENCE
        assert would_be_strong(item, CONFIG) is False

    def test_an_ambiguous_event_is_outside_it(self):
        item = observation(
            scoring=result(margin=0.01, locator=verdict(CONFLICT))
        )

        assert item.decision.outcome == AMBIGUOUS
        assert would_be_strong(item, CONFIG) is False

    def test_an_identifier_blocked_event_is_outside_it(self):
        """
        The case a reason-list reading gets wrong.

        It records `locator_conflict` as a reason, because the router keeps
        the reason where a higher-precedence outcome outranks it, but the
        rule is not consulted for it and it is not in the population.
        """
        item = observation(
            scoring=result(
                identifier_state=IDENTIFIER_CONFLICT,
                locator=verdict(CONFLICT),
            )
        )

        assert item.decision.outcome == IDENTIFIER_CONFLICT
        assert LOCATOR_CONFLICT in item.decision.reasons
        assert would_be_strong(item, CONFIG) is False

    def test_an_identifier_not_found_event_is_outside_it(self):
        item = observation(
            scoring=result(
                identifier_state=IDENTIFIER_NOT_FOUND,
                locator=verdict(CONFLICT),
            )
        )

        assert item.decision.outcome == IDENTIFIER_NOT_FOUND
        assert would_be_strong(item, CONFIG) is False

    def test_a_textless_event_is_outside_it(self):
        item = observation(
            positive=False,
            truth=None,
            scoring=result(scored_ids=(), text_usable=False),
        )

        assert would_be_strong(item, CONFIG) is False

    def test_the_population_tracks_the_accept_floor(self):
        """
        The rule is consulted for fewer events as the floor rises, which is
        why the population is the denominator basis rather than every
        scored candidate.
        """
        items = [
            observation(
                index=index,
                scoring=result(top=top, locator=verdict(AGREEMENT)),
            )
            for index, top in enumerate((0.95, 0.82, 0.60))
        ]

        assert len(evaluated_population(items, replace(CONFIG, accept_floor=0.55))) == 3
        assert len(evaluated_population(items, replace(CONFIG, accept_floor=0.80))) == 2
        assert len(evaluated_population(items, replace(CONFIG, accept_floor=0.90))) == 1


class TestTheLocatorFigures:
    def test_the_three_verdicts_partition_the_population(self):
        items = [
            observation(index=0, scoring=result(locator=verdict(AGREEMENT))),
            observation(index=1, scoring=result(locator=verdict(ABSTAINED))),
            observation(index=2, scoring=result(locator=verdict(CONFLICT))),
            observation(index=3, scoring=result(locator=verdict(CONFLICT))),
            # Outside the population, so it enters no figure.
            observation(index=4, scoring=result(top=0.10)),
        ]
        figures = compute_locator_figures(items, CONFIG)

        assert figures.population == 4
        assert figures.agreement.numerator == 1
        assert figures.abstention.numerator == 1
        assert figures.conflict.numerator == 2
        figures.assert_partition()

    def test_a_broken_partition_is_refused(self):
        figures = LocatorFigures(
            population=4,
            abstention=Rate(numerator=1, denominator=4),
            conflict=Rate(numerator=1, denominator=4),
            agreement=Rate(numerator=1, denominator=4),
            true_claim_sacrifice=Rate(numerator=0, denominator=0),
        )

        with pytest.raises(LocatorFigureError):
            figures.assert_partition()

    def test_true_claim_sacrifice_counts_withheld_correct_claims(self):
        items = [
            # Correct leader, conflict: a sacrificed true claim.
            observation(index=0, scoring=result(locator=verdict(CONFLICT))),
            # Correct leader, agreement: in the denominator only.
            observation(index=1, scoring=result(locator=verdict(AGREEMENT))),
            # Wrong leader, conflict: a caught false claim, outside both
            # parts of this fraction.
            observation(
                index=2,
                truth=OTHER,
                scoring=result(locator=verdict(CONFLICT)),
            ),
        ]
        figures = compute_locator_figures(items, CONFIG)

        assert figures.true_claim_sacrifice == Rate(
            numerator=1, denominator=2
        )

    def test_a_negative_is_outside_the_sacrifice_denominator_entirely(self):
        items = [
            observation(
                index=0,
                positive=False,
                truth=None,
                scoring=result(locator=verdict(CONFLICT)),
            )
        ]
        figures = compute_locator_figures(items, CONFIG)

        assert figures.conflict.numerator == 1
        assert figures.true_claim_sacrifice.denominator == 0
        assert figures.true_claim_sacrifice.value is None

    def test_an_empty_population_reports_unavailable_not_zero(self):
        """
        A split producing no strong claims reports all three as
        unavailable rather than as a perfect score.
        """
        items = [observation(scoring=result(top=0.10))]
        figures = compute_locator_figures(items, CONFIG)

        assert figures.population == 0
        assert figures.abstention.value is None
        assert figures.conflict.value is None
        assert figures.agreement.value is None
        assert figures.true_claim_sacrifice.value is None

    def test_a_missing_verdict_is_an_error_not_an_abstention(self):
        """
        Reporting a rule that never ran as a rule that found nothing
        comparable would make the abstention figure meaningless.
        """
        items = [observation(scoring=result(locator=None))]

        with pytest.raises(LocatorFigureError):
            compute_locator_figures(items, CONFIG)

    def test_blocked_events_leave_the_claim_denominator_visibly(self):
        """
        G3's denominator shrinks, and that movement is exactly what the
        conflict figure reports.
        """
        items = claims(10, 0) + [
            observation(index=99, scoring=result(locator=verdict(CONFLICT)))
        ]
        report = compute_metrics(items)
        figures = compute_locator_figures(items, CONFIG)

        assert report.strong_match.claims == 10
        assert figures.population == 11
        assert figures.conflict.numerator == 1
        assert len(locator_blocked(items, CONFIG)) == 1


class TestTheSensitivityRecut:
    def test_the_baseline_share_is_the_generator_s_own_cut(self):
        assert BASELINE_BLIND_SPOT_SHARE == 0.15
        assert SENSITIVITY_SHARES == (0.05, 0.10, 0.20)

    def test_a_recut_at_the_baseline_is_the_identity(self):
        """
        The strongest available evidence that the re-cut is exact: moving
        the cut to where it already is changes no report at all.
        """
        dataset = gated_development_dataset()
        recut = recut_blind_spot(dataset, BASELINE_BLIND_SPOT_SHARE)

        assert recut.moved_reports == 0
        assert recut.dataset.reports == dataset.reports
        assert (
            recut.dataset.origin_counts.evidence_kinds
            == dataset.origin_counts.evidence_kinds
        )

    def test_the_blind_spot_band_grows_with_the_share(self):
        dataset = gated_development_dataset()
        bands = [
            recut_blind_spot(dataset, share).blind_spot_band
            for share in (0.05, 0.10, BASELINE_BLIND_SPOT_SHARE, 0.20)
        ]

        assert bands == sorted(bands)
        assert bands[0] < bands[-1]

    def test_only_the_two_bands_above_the_described_cut_can_move(self):
        dataset = gated_development_dataset()
        before = {item.report_id: item for item in dataset.reports}
        recut = recut_blind_spot(dataset, 0.20)

        for after in recut.dataset.reports:
            original = before[after.report_id]

            if (
                original.origin_true
                or original.origin_draw < CROSS_DESCRIBED_THRESHOLD
            ):
                assert after == original
            else:
                assert after.evidence_kind in (
                    ORIGIN_NO_CODE,
                    ORIGIN_SELECTED_PROJECT_CODE,
                )

    def test_no_generated_row_changes(self):
        """
        A scenario is a derived view, not a second dataset. Projects,
        activities and events are identical, so the split keeps the single
        hash it is recorded under.
        """
        dataset = gated_development_dataset()
        recut = recut_blind_spot(dataset, 0.20).dataset

        assert recut.projects == dataset.projects
        assert recut.events == dataset.events
        assert recut.seed == dataset.seed
        assert recut.split == dataset.split

    def test_expected_states_are_recomputed_so_g1_stays_exact(self):
        dataset = gated_development_dataset()

        for share in SENSITIVITY_SHARES:
            recut = recut_blind_spot(dataset, share).dataset
            observations = gate_observations(recut)
            gate = compute_gate_report(
                observations, recut.origin_counts.evidence_kinds
            )

            assert gate.classification_exact is True

    def test_a_share_outside_the_movable_band_is_refused(self):
        dataset = gated_development_dataset()

        with pytest.raises(SensitivityError):
            recut_blind_spot(dataset, 0.80)

    def test_a_split_without_a_report_layer_is_refused(self):
        from evaluation.synthetic_dataset import development_dataset

        with pytest.raises(SensitivityError):
            recut_blind_spot(development_dataset(), 0.20)

    def test_the_scenarios_come_in_the_fixed_order(self):
        dataset = gated_development_dataset()
        shares = [item.share for item in scenario_datasets(dataset)]

        assert shares == list(SENSITIVITY_SHARES)

    def test_the_baseline_and_the_scenarios_are_labelled_differently(self):
        """
        So that no reader takes all four rows of a table to have undergone
        the same interval adjustment.
        """
        roles = share_roles()

        assert BASELINE_LABEL in roles[BASELINE_BLIND_SPOT_SHARE]
        assert "baseline" in roles[BASELINE_BLIND_SPOT_SHARE]

        for share in SENSITIVITY_SHARES:
            assert SCENARIO_LABEL in roles[share]
            assert "sensitivity analysis only" in roles[share]

        assert "fragile" in roles[ROBUSTNESS_SHARE]

    def test_a_scenario_interval_is_an_ordinary_wilson_interval(self):
        """
        No scenario-specific bootstrap, design effect or 1.5 threshold.

        Checked against `wilson_interval` directly, which is the primary
        method statement the contract points the scenarios at.
        """
        from evaluation.evidence import build_evidence_cache
        from evaluation.revised_search import evaluate_scenario

        dataset = gated_development_dataset()
        cache = build_evidence_cache(dataset)
        scenario = recut_blind_spot(dataset, 0.20)
        outcome = evaluate_scenario(
            scenario, cache, CONFIG, locator_registry(), "sensitivity"
        )

        for end in ENVELOPE_ENDS:
            strong = outcome.ends[end].strong_match
            expected = wilson_interval(
                strong.rate.numerator, strong.rate.denominator
            )

            assert outcome.upper_bound(end) == expected[1]


class TestTheReportLayerAddition:
    def test_the_recorded_development_hash_is_unmoved(self):
        """
        `origin_draw` is absent from `dataset_hash` by design: it is the
        draw that produced the data rather than data in its own right.
        Pinned here so adding it cannot move a recorded hash unnoticed.
        """
        assert dataset_hash(gated_development_dataset()) == (
            RECORDED_DEVELOPMENT_HASH
        )

    def test_every_report_carries_its_draw(self):
        for report in gated_development_dataset().reports:
            assert 0.0 <= report.origin_draw < 1.0

    def test_the_draw_decides_the_evidence_kind_it_recorded(self):
        """
        The stored draw really is the one the generator branched on, which
        is what makes the re-cut exact rather than an estimate.
        """
        dataset = gated_development_dataset()

        for report in dataset.reports:
            if report.origin_true:
                continue

            if report.origin_draw >= 0.85:
                assert report.evidence_kind in (
                    ORIGIN_SELECTED_PROJECT_CODE,
                    # Falls back where the project has no code at all.
                    ORIGIN_NO_CODE,
                )
            elif report.origin_draw >= CROSS_DESCRIBED_THRESHOLD:
                assert report.evidence_kind == ORIGIN_NO_CODE


class TestWhatTheRoundMayGenerate:
    """
    Updated after commit B2 recorded D and H.

    Before B2 both splits refused generation with an error naming that
    commit. Now the development split generates from its recorded seed —
    which step 4 requires — while **the held-out split still refuses**,
    and must, because generating it spends H irreversibly.
    """

    def test_the_locator_splits_are_declared_as_gated_splits(self):
        assert LOCATOR_DEVELOPMENT in GATED_SPLITS
        assert LOCATOR_HELD_OUT in GATED_SPLITS

    def test_the_held_out_split_still_refuses_to_generate(self):
        """
        The guard that matters most in this file.

        H is recorded but kept out of `SPLIT_SEEDS`, so no incidental
        call — a test, a fixture, a helper — can start a generation that
        spends it. Only a call naming the seed explicitly, at the
        authorized step, may do that.
        """
        with pytest.raises(ValueError, match="spends H irreversibly"):
            generate_gated_dataset(LOCATOR_HELD_OUT)

        from evaluation.synthetic_dataset import SPLIT_SEEDS

        assert LOCATOR_HELD_OUT not in SPLIT_SEEDS

    def test_the_development_split_generates_from_its_recorded_seed(self):
        """
        Asserted on the recorded seed rather than by generating here, so
        this test costs nothing and cannot drift into running the search.
        """
        from evaluation.synthetic_dataset import (
            LOCATOR_DEVELOPMENT_SEED,
            SPLIT_SEEDS,
        )

        assert SPLIT_SEEDS[LOCATOR_DEVELOPMENT] == LOCATOR_DEVELOPMENT_SEED
        assert LOCATOR_DEVELOPMENT_SEED == 173816561

    def test_the_search_is_not_invoked_by_any_test(self):
        """
        `run_revised_development_search` now *would* run: D is recorded
        and the split generates. Running it is **Phase C step 5**, a
        recorded evaluation run under its own authorization, not something
        a test suite performs in passing — it searches 600 configurations
        and its result would be a selection.

        So this asserts that nothing calls it, rather than calling it.
        """
        import pathlib

        # Built at runtime so this check does not match its own source.
        needle = "run_revised_development_search" + "()"
        callers = [
            path.name
            for path in pathlib.Path("tests").glob("test_*.py")
            if needle in path.read_text(encoding="utf-8")
        ]

        assert callers == []

    def test_the_splits_carry_vocabulary_v2(self):
        from evaluation.synthetic_dataset import SPLIT_VOCABULARIES

        assert SPLIT_VOCABULARIES[LOCATOR_DEVELOPMENT] == VOCABULARY_V2
        assert SPLIT_VOCABULARIES[LOCATOR_HELD_OUT] == VOCABULARY_V2


class TestTheFrozenRevisedConfiguration:
    """
    The configuration the revised search selected, frozen at step 6.

    Pinned so the registry entry and the search result cannot drift apart:
    if a later change to the dataset, the gate, the metrics or the locator
    rule moved the selection, this fails rather than leaving a stale
    frozen version in place.
    """

    def test_the_registry_holds_it_with_the_searched_values(self):
        from app.matching_config import (
            REVISED_SELECTED_MATCHER_VERSION,
            revised_selected_matcher_config,
        )

        config = revised_selected_matcher_config()

        assert config.version == REVISED_SELECTED_MATCHER_VERSION
        assert config.fuzzy_weight == 0.30
        assert config.tfidf_weight == 0.70
        assert config.accept_floor == 0.70
        assert config.margin == 0.05
        assert config.candidate_floor == 0.10
        assert config.stored_candidates == 5
        assert config.provisional is False
        assert config_fingerprint(config) == (
            "2d0b37345bf7c4dce3b5e0e66b1ca78e05225eab78e61410612477b37813daf0"
        )

    def test_it_reads_the_frozen_locator_registry(self):
        """
        Unlike versions 1 and 2, this one applies the locator rule, so it
        must declare the registry it was defined against.
        """
        from app.locator_lexicon import (
            LOCATOR_REGISTRY_FINGERPRINT,
            LOCATOR_REGISTRY_VERSION,
        )
        from app.matching_config import (
            REVISED_SELECTED_MATCHER_VERSION,
            locator_registry_for,
        )

        assert locator_registry_for(REVISED_SELECTED_MATCHER_VERSION) == (
            LOCATOR_REGISTRY_VERSION,
            LOCATOR_REGISTRY_FINGERPRINT,
        )

    def test_the_accept_floor_is_one_the_re_centring_added_or_kept(self):
        """
        0.70 is the top of the *ungated* range, so the re-centring did not
        reach past it to select this one. Recorded because it bears on how
        much the wider grid actually contributed: the three added floors
        were eligible too, and the preferences did not choose them.
        """
        from app.matching_config import revised_selected_matcher_config

        assert revised_selected_matcher_config().accept_floor in (
            UNGATED_ACCEPT_FLOORS
        )

    def test_it_is_neither_the_default_nor_the_first_round_s_selection(self):
        from app.matching_config import (
            CURRENT_MATCHER_VERSION,
            MATCHER_VERSION_1,
            REVISED_SELECTED_MATCHER_VERSION,
            SELECTED_MATCHER_VERSION,
        )

        # Freezing records a configuration; promoting it is separate.
        assert CURRENT_MATCHER_VERSION == MATCHER_VERSION_1
        assert REVISED_SELECTED_MATCHER_VERSION != CURRENT_MATCHER_VERSION
        # The first gated round's selection is left as it was: its
        # held-out run failed, and that constant records what failed.
        assert REVISED_SELECTED_MATCHER_VERSION != SELECTED_MATCHER_VERSION
        assert SELECTED_MATCHER_VERSION == MATCHER_VERSION_2

    def test_it_is_not_held_out_validated(self):
        """
        No held-out run has happened under it. The seed exists; the split
        does not, and generating it spends H.
        """
        from evaluation.synthetic_dataset import (
            LOCATOR_HELD_OUT,
            SPLIT_SEEDS,
        )

        assert LOCATOR_HELD_OUT not in SPLIT_SEEDS


class TestTheMechanismDecomposition:
    def test_false_claims_are_attributed_to_their_evidence_kind(self):
        dataset = gated_development_dataset()
        reports = list(dataset.reports)
        events = {report.event_id: report for report in reports}
        chosen = [
            event
            for event in dataset.events
            if event.event_id in events
        ][:3]

        items = [
            EventObservation(
                event_id=event.event_id,
                project_id=event.project_id,
                positive=False,
                truth_activity_id=None,
                textless=False,
                result=result(locator=verdict(AGREEMENT)),
                decision=route(
                    result(locator=verdict(AGREEMENT)), CONFIG
                ),
            )
            for event in chosen
        ]
        breakdown = mechanism_breakdown(dataset, items, PESSIMISTIC)

        assert breakdown.false_claims == len(items)
        assert sum(breakdown.by_evidence_kind.values()) == len(items)
        assert sum(breakdown.claims_by_evidence_kind.values()) == len(items)

        for event, item in zip(chosen, items):
            kind = events[event.event_id].evidence_kind

            assert breakdown.by_evidence_kind[kind] >= 1


@pytest.mark.slow
class TestValidationAgainstTheRetiredSplit:
    """
    A regression and reproducibility check, never a selection.

    Seed `20261103` is retired from selection as inspected, and the
    contract keeps it valid for exactly this use. These tests assert that
    the revised machinery runs end to end over a real split and that its
    invariants hold on real data; they assert **no threshold verdict** and
    select nothing.
    """

    def measured(self):
        from evaluation.evidence import build_evidence_cache

        dataset = gated_development_dataset()
        cache = build_evidence_cache(dataset)
        observations = gate_observations(dataset)
        gate = compute_gate_report(
            observations, dataset.origin_counts.evidence_kinds
        )
        admitted = {
            end: admitted_event_ids(observations, end)
            for end in ENVELOPE_ENDS
        }
        config = replace(
            revised_base_config(),
            version="validation/frozen-values",
            fuzzy_weight=0.60,
            tfidf_weight=0.40,
            candidate_floor=0.10,
            accept_floor=0.65,
            margin=0.05,
            provisional=True,
        )

        return evaluate_configuration(
            dataset,
            cache,
            config,
            admitted,
            locator_registry(),
            gate.classification_exact,
        )

    def test_the_population_equals_the_recorded_claim_count(self):
        """
        274 claims were recorded under the frozen values without the rule,
        and the evaluated population is exactly the events that would
        otherwise be strong. The two must agree.
        """
        outcome = self.measured()

        assert outcome.locator[PESSIMISTIC].population == 274

    def test_the_figures_partition_the_population_on_real_data(self):
        outcome = self.measured()

        for end in ENVELOPE_ENDS:
            outcome.locator[end].assert_partition()

    def test_top1_and_escalation_are_unmoved_by_the_rule(self):
        """
        The contract is explicit: top-1 accuracy and stored-candidate
        recall are computed from the scored set and the stored list, so a
        locator conflict changes neither. Escalation moves only where a
        true claim is sacrificed, and none is on this split.
        """
        outcome = self.measured()
        report = outcome.ends[PESSIMISTIC].report

        assert report.top1_accuracy.value == pytest.approx(0.9621, abs=1e-4)
        assert report.stored_candidate_recall.value == 1.0
        assert report.escalation_rate.value == pytest.approx(
            0.1703, abs=1e-4
        )
        assert outcome.locator[PESSIMISTIC].true_claim_sacrifice.numerator == 0

    def test_the_rule_removes_claims_from_the_denominator(self):
        """
        270 claims against the 274 recorded without the rule, and the four
        that left are exactly the conflicts. The movement is visible, which
        is what the contract requires of it.
        """
        outcome = self.measured()
        report = outcome.ends[PESSIMISTIC].report
        figures = outcome.locator[PESSIMISTIC]

        assert report.strong_match.claims == 274 - figures.conflict.numerator

    def test_the_orchestration_and_the_report_run_end_to_end(self):
        """
        Over the retired split, with a two-cell grid. A regression check on
        the plumbing, not a selection: nothing here freezes anything, and
        the split is retired from selection as inspected.

        It exists because the formatter is otherwise never exercised: the
        round's own split cannot be generated until commit B2, so without
        this the first real run would be the first time the report was
        rendered.
        """
        from evaluation.revised_search import build_report, format_revised_report

        base = revised_base_config()
        grid = (
            replace(
                base,
                version="validation/a0.65",
                fuzzy_weight=0.60,
                tfidf_weight=0.40,
                candidate_floor=0.10,
                accept_floor=0.65,
                margin=0.05,
                provisional=True,
            ),
            replace(
                base,
                version="validation/a0.85",
                fuzzy_weight=0.60,
                tfidf_weight=0.40,
                candidate_floor=0.10,
                accept_floor=0.85,
                margin=0.05,
                provisional=True,
            ),
        )
        report = build_report(gated_development_dataset(), grid)
        text = format_revised_report(report)

        assert report.dataset_hash == RECORDED_DEVELOPMENT_HASH
        assert report.numpy_version == PINNED_NUMPY_VERSION
        assert report.reproducible is True
        assert len(report.outcomes) == 2
        assert report.locator_registry_version == "locator-lexicon-v1"

        # Whatever the verdict, the report must render every section.
        assert "PlanBridge revised development search" in text
        assert "GATE CRITERION" in text
        assert "Eligibility gates (a filter)" in text
        assert "P4 then HIGHER accept floor" in text

        if report.selected is None:
            assert "SELECTED CONFIGURATION: none." in text
        else:
            assert "Locator figures, reported separately" in text
            assert "BASELINE" in text
            assert len(report.scenarios) == len(SENSITIVITY_SHARES)

            for end in ENVELOPE_ENDS:
                assert report.mechanisms[end].false_claims >= 0

    def test_the_design_effect_does_not_bind_here(self):
        """
        Measured at 1.0000 by sub-step 3d, so the safeguard is reported and
        never binds on this data. Its binding path is covered by
        construction instead, which is why those tests exist.
        """
        outcome = self.measured()
        bound = outcome.ends[PESSIMISTIC].bound

        assert bound.exceeds_trigger is False
        assert bound.governed_by == WILSON
        assert bound.bootstrap_upper is not None
