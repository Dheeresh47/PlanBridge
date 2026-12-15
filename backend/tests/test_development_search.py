"""
Tests for the development configuration search.

The constraint check and the selection rule are tested on hand-built
metrics, so a boundary is exercised exactly rather than approached through
whatever the dataset happens to produce. The grid, the dataset guard and
report completeness are tested directly, and one `slow` test runs the whole
420-cell search twice to confirm that a rerun selects the same
configuration with identical metrics.

Nothing here generates held-out data or touches a database.
"""

import dataclasses
from uuid import UUID

import pytest

from app.matching_config import (
    config_fingerprint,
    get_matcher_config,
)
from evaluation.development_search import (
    ACCEPT_FLOORS,
    CANDIDATE_FLOORS,
    ESCALATION_ABOVE_LIMIT,
    ESCALATION_UNAVAILABLE,
    FSMR_ABOVE_LIMIT,
    FSMR_UNAVAILABLE,
    FUZZY_WEIGHTS,
    GRID_SIZE,
    INSUFFICIENT_STRONG_CLAIMS,
    MARGINS,
    MAX_ESCALATION_RATE,
    MAX_FALSE_STRONG_MATCH_RATE,
    MIN_STORED_CANDIDATE_RECALL,
    REJECTION_ORDER,
    SELECTION_RULE,
    STORED_RECALL_BELOW_MINIMUM,
    STORED_RECALL_UNAVAILABLE,
    ConfigurationOutcome,
    DevelopmentSearchError,
    format_report,
    grid_configurations,
    grid_version,
    rejections_for,
    run_development_search,
    select,
    selection_key,
)
from evaluation.metrics import (
    MIN_STRONG_CLAIMS,
    MetricCounts,
    MetricsReport,
    Rate,
    StrongMatchAssessment,
    SubgroupReport,
    wilson_interval,
)
from evaluation.synthetic_dataset import (
    DEVELOPMENT,
    DEVELOPMENT_SEED,
    HELD_OUT,
    HELD_OUT_SEED,
    PARTITION_A,
    PARTITION_B,
    development_dataset,
)

POSITIVES = 400
NEGATIVES = 200
EVENTS = 600


def metrics_report(
    top1=0.90,
    stored_recall=0.95,
    fsmr=0.02,
    claims=300,
    escalation=0.20,
    positives=POSITIVES,
    version=None,
):
    """
    A MetricsReport with chosen rates, built from exact integer counts.

    Rates are expressed as counts over the given denominators, so a
    boundary such as 0.05 is exact rather than a float approximation.
    """
    false_claims = round(fsmr * claims)

    return MetricsReport(
        matcher_version=version or "planbridge-matcher-1",
        counts=MetricCounts(
            events=EVENTS,
            positives=positives,
            negatives=NEGATIVES,
            textless=4,
            strong_claims=claims,
        ),
        top1_accuracy=Rate(
            numerator=round(top1 * positives), denominator=positives
        ),
        stored_candidate_recall=Rate(
            numerator=round(stored_recall * positives), denominator=positives
        ),
        scored_recall_at_5=Rate(numerator=positives, denominator=positives),
        scored_recall_at_3=Rate(numerator=positives, denominator=positives),
        pruning_loss=Rate(numerator=0, denominator=positives),
        strong_match=StrongMatchAssessment(
            rate=Rate(numerator=false_claims, denominator=claims),
            interval=wilson_interval(false_claims, claims),
            claims=claims,
        ),
        escalation_rate=Rate(
            numerator=round(escalation * positives), denominator=positives
        ),
        escalation_rate_all_events=Rate(numerator=200, denominator=EVENTS),
        negative_strong_claim_rate=Rate(numerator=4, denominator=NEGATIVES),
        textless_subgroup=SubgroupReport(
            name="textless",
            events=4,
            escalated=4,
            strong_claims=0,
            outcome_counts={"insufficient_text": 4},
        ),
    )


def empty_metrics_report():
    """Every denominator empty, so every rate is unavailable."""
    return MetricsReport(
        matcher_version="planbridge-matcher-1",
        counts=MetricCounts(
            events=0, positives=0, negatives=0, textless=0, strong_claims=0
        ),
        top1_accuracy=Rate(numerator=0, denominator=0),
        stored_candidate_recall=Rate(numerator=0, denominator=0),
        scored_recall_at_5=Rate(numerator=0, denominator=0),
        scored_recall_at_3=Rate(numerator=0, denominator=0),
        pruning_loss=Rate(numerator=0, denominator=0),
        strong_match=StrongMatchAssessment(
            rate=Rate(numerator=0, denominator=0), interval=None, claims=0
        ),
        escalation_rate=Rate(numerator=0, denominator=0),
        escalation_rate_all_events=Rate(numerator=0, denominator=0),
        negative_strong_claim_rate=Rate(numerator=0, denominator=0),
        textless_subgroup=SubgroupReport(
            name="textless",
            events=0,
            escalated=0,
            strong_claims=0,
            outcome_counts={},
        ),
    )


def outcome(
    fuzzy_weight=0.50,
    accept_floor=0.55,
    margin=0.10,
    candidate_floor=0.15,
    report=None,
    **rates,
):
    config = dataclasses.replace(
        get_matcher_config("planbridge-matcher-1"),
        version=grid_version(fuzzy_weight, accept_floor, margin, candidate_floor),
        fuzzy_weight=fuzzy_weight,
        tfidf_weight=round(1.0 - fuzzy_weight, 2),
        accept_floor=accept_floor,
        margin=margin,
        candidate_floor=candidate_floor,
    )
    metrics = report if report is not None else metrics_report(**rates)

    return ConfigurationOutcome(
        config=config,
        report=metrics,
        rejections=rejections_for(metrics),
    )


@pytest.fixture(scope="module")
def small_report():
    """One real six-cell run, shared by the report tests."""
    return run_development_search(configurations=grid_configurations()[:6])


class TestGrid:
    def test_grid_holds_exactly_the_contract_dimensions(self):
        assert FUZZY_WEIGHTS == (0.30, 0.40, 0.50, 0.60, 0.70)
        assert ACCEPT_FLOORS == (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70)
        assert MARGINS == (0.05, 0.10, 0.15, 0.20)
        assert CANDIDATE_FLOORS == (0.10, 0.15, 0.20)
        assert GRID_SIZE == 420

    def test_grid_is_complete_and_is_the_full_product(self):
        grid = grid_configurations()

        assert len(grid) == GRID_SIZE

        searched = {
            (
                config.fuzzy_weight,
                config.accept_floor,
                config.margin,
                config.candidate_floor,
            )
            for config in grid
        }
        expected = {
            (fuzzy, accept, margin, floor)
            for fuzzy in FUZZY_WEIGHTS
            for accept in ACCEPT_FLOORS
            for margin in MARGINS
            for floor in CANDIDATE_FLOORS
        }

        assert searched == expected
        assert len(searched) == GRID_SIZE

    def test_every_candidate_has_a_distinct_label(self):
        grid = grid_configurations()

        assert len({config.version for config in grid}) == GRID_SIZE

    def test_weights_always_sum_to_one(self):
        for config in grid_configurations():
            assert config.fuzzy_weight + config.tfidf_weight == pytest.approx(
                1.0
            )

    def test_unsearched_fields_are_inherited_unchanged(self):
        base = get_matcher_config("planbridge-matcher-1")

        for config in grid_configurations():
            assert config.stored_candidates == base.stored_candidates
            assert config.preprocessing == base.preprocessing
            assert config.rapidfuzz_version == base.rapidfuzz_version
            assert config.scikit_learn_version == base.scikit_learn_version
            assert config.provisional is True

    def test_grid_order_is_deterministic(self):
        first = [config.version for config in grid_configurations()]
        second = [config.version for config in grid_configurations()]

        assert first == second

    def test_candidates_are_not_registry_entries(self):
        # The registry stays append-only: a grid candidate is never
        # registered by the search.
        from app.matching_config import MATCHER_CONFIGS

        for config in grid_configurations():
            assert config.version not in MATCHER_CONFIGS


class TestEligibilityBoundaries:
    def test_a_configuration_meeting_every_constraint_is_eligible(self):
        assert rejections_for(metrics_report()) == ()

    def test_false_strong_match_rate_boundary(self):
        # 0.05 is permitted; the constraint is "at or below".
        at_limit = metrics_report(fsmr=MAX_FALSE_STRONG_MATCH_RATE, claims=300)
        over = metrics_report(fsmr=0.06, claims=300)

        assert at_limit.strong_match.rate.value == 0.05
        assert rejections_for(at_limit) == ()
        assert FSMR_ABOVE_LIMIT in rejections_for(over)

    def test_claim_volume_boundary(self):
        at_minimum = metrics_report(claims=MIN_STRONG_CLAIMS, fsmr=0.0)
        below = metrics_report(claims=MIN_STRONG_CLAIMS - 1, fsmr=0.0)

        assert rejections_for(at_minimum) == ()
        assert INSUFFICIENT_STRONG_CLAIMS in rejections_for(below)

    def test_stored_candidate_recall_boundary(self):
        # 0.90 is permitted; the constraint is "at or above".
        at_minimum = metrics_report(stored_recall=MIN_STORED_CANDIDATE_RECALL)
        below = metrics_report(stored_recall=0.8975)

        assert at_minimum.stored_candidate_recall.value == 0.90
        assert rejections_for(at_minimum) == ()
        assert STORED_RECALL_BELOW_MINIMUM in rejections_for(below)

    def test_escalation_boundary(self):
        # 0.40 is permitted; the constraint is "at or below".
        at_limit = metrics_report(escalation=MAX_ESCALATION_RATE)
        over = metrics_report(escalation=0.4025)

        assert at_limit.escalation_rate.value == 0.40
        assert rejections_for(at_limit) == ()
        assert ESCALATION_ABOVE_LIMIT in rejections_for(over)

    def test_unavailable_rates_are_rejections_not_passes(self):
        rejections = rejections_for(empty_metrics_report())

        assert FSMR_UNAVAILABLE in rejections
        assert INSUFFICIENT_STRONG_CLAIMS in rejections
        assert STORED_RECALL_UNAVAILABLE in rejections
        assert ESCALATION_UNAVAILABLE in rejections

    def test_every_failure_is_reported_not_only_the_first(self):
        rejections = rejections_for(
            metrics_report(fsmr=0.50, stored_recall=0.10, escalation=0.90)
        )

        assert FSMR_ABOVE_LIMIT in rejections
        assert STORED_RECALL_BELOW_MINIMUM in rejections
        assert ESCALATION_ABOVE_LIMIT in rejections

    def test_rejections_follow_the_fixed_reporting_order(self):
        rejections = rejections_for(
            metrics_report(fsmr=0.50, stored_recall=0.10, escalation=0.90)
        )
        positions = [REJECTION_ORDER.index(reason) for reason in rejections]

        assert positions == sorted(positions)

    def test_constraints_are_the_contract_values(self):
        assert MAX_FALSE_STRONG_MATCH_RATE == 0.05
        assert MIN_STRONG_CLAIMS == 100
        assert MIN_STORED_CANDIDATE_RECALL == 0.90
        assert MAX_ESCALATION_RATE == 0.40


class TestSelection:
    def test_highest_top_one_accuracy_wins(self):
        best = outcome(fuzzy_weight=0.70, top1=0.95)
        worse = outcome(fuzzy_weight=0.30, top1=0.90)

        # Chosen despite its higher fuzzy weight: accuracy comes first.
        assert select([worse, best]) is best

    def test_ineligible_configurations_are_never_selected(self):
        ineligible = outcome(fuzzy_weight=0.30, top1=0.99, fsmr=0.50)
        eligible = outcome(fuzzy_weight=0.70, top1=0.80)

        assert ineligible.eligible is False
        assert select([ineligible, eligible]) is eligible

    def test_tie_broken_by_lower_escalation(self):
        lower = outcome(fuzzy_weight=0.70, top1=0.90, escalation=0.10)
        higher = outcome(fuzzy_weight=0.30, top1=0.90, escalation=0.20)

        assert select([higher, lower]) is lower

    def test_tie_broken_by_lower_fuzzy_weight(self):
        lower = outcome(fuzzy_weight=0.30, accept_floor=0.70)
        higher = outcome(fuzzy_weight=0.60, accept_floor=0.40)

        assert select([higher, lower]) is lower

    def test_tie_broken_by_lower_accept_floor(self):
        lower = outcome(fuzzy_weight=0.50, accept_floor=0.45, margin=0.20)
        higher = outcome(fuzzy_weight=0.50, accept_floor=0.65, margin=0.05)

        assert select([higher, lower]) is lower

    def test_tie_broken_by_lower_margin(self):
        lower = outcome(margin=0.05, candidate_floor=0.20)
        higher = outcome(margin=0.20, candidate_floor=0.10)

        assert select([higher, lower]) is lower

    def test_tie_broken_by_lower_candidate_floor(self):
        lower = outcome(candidate_floor=0.10)
        higher = outcome(candidate_floor=0.20)

        assert select([higher, lower]) is lower

    def test_selection_is_independent_of_input_order(self):
        outcomes = [
            outcome(fuzzy_weight=0.30, top1=0.90),
            outcome(fuzzy_weight=0.40, top1=0.92),
            outcome(fuzzy_weight=0.50, top1=0.92, escalation=0.10),
            outcome(fuzzy_weight=0.60, top1=0.85),
        ]
        forwards = select(outcomes)
        backwards = select(list(reversed(outcomes)))

        assert forwards is not None
        assert forwards.config.version == backwards.config.version

    def test_selection_key_is_the_contract_order(self):
        key = selection_key(
            outcome(
                fuzzy_weight=0.40,
                accept_floor=0.50,
                margin=0.15,
                candidate_floor=0.20,
                top1=0.90,
                escalation=0.25,
            )
        )

        assert key == (-0.90, 0.25, 0.40, 0.50, 0.15, 0.20)
        assert len(SELECTION_RULE) == 6

    def test_an_eligible_outcome_with_unavailable_metrics_is_an_error(self):
        broken = ConfigurationOutcome(
            config=get_matcher_config("planbridge-matcher-1"),
            report=empty_metrics_report(),
            rejections=(),
        )

        with pytest.raises(DevelopmentSearchError):
            selection_key(broken)


def no_eligible_report(base_report):
    """
    A report whose every configuration failed, built from a real run.

    The outcomes are hand-built so that the empty eligible set is exact.
    Forcing it through the matcher is not possible by raising a threshold:
    a verbatim event scores exactly 1.0, so even an accept floor of 1.0
    still yields strong claims.
    """
    return dataclasses.replace(
        base_report,
        outcomes=(
            outcome(fuzzy_weight=0.30, fsmr=0.50),
            outcome(fuzzy_weight=0.40, stored_recall=0.10),
            outcome(fuzzy_weight=0.70, escalation=0.90),
        ),
        selected=None,
    )


class TestNoEligibleConfiguration:
    def test_select_returns_none(self):
        outcomes = [
            outcome(fuzzy_weight=0.30, fsmr=0.50),
            outcome(fuzzy_weight=0.70, stored_recall=0.10),
        ]

        assert select(outcomes) is None

    def test_report_states_no_selection_and_the_binding_constraints(
        self, small_report
    ):
        report = no_eligible_report(small_report)
        text = format_report(report)

        assert report.selected is None
        assert report.eligible == ()
        assert len(report.rejected) == 3
        assert report.binding_constraints == {
            FSMR_ABOVE_LIMIT: 1,
            STORED_RECALL_BELOW_MINIMUM: 1,
            ESCALATION_ABOVE_LIMIT: 1,
        }
        assert "SELECTED CONFIGURATION: none." in text
        assert "No constraint is relaxed" in text
        assert "held-out set is not generated" in text

    def test_a_raised_accept_floor_does_not_remove_every_strong_claim(self):
        # Recorded because it surprised: an accept floor of 1.0 still
        # admits strong claims, since a verbatim event matches its activity
        # exactly and scores 1.0. A threshold cannot be used to simulate an
        # empty claim set.
        report = run_development_search(
            configurations=[
                dataclasses.replace(
                    get_matcher_config("planbridge-matcher-1"),
                    version="accept-floor-one",
                    accept_floor=1.0,
                    margin=0.10,
                )
            ]
        )
        only = report.outcomes[0]

        assert only.report.strong_match.claims > 0
        assert INSUFFICIENT_STRONG_CLAIMS not in only.rejections

    def test_no_constraint_is_relaxed_when_nothing_qualifies(
        self, small_report
    ):
        report = no_eligible_report(small_report)

        assert report.selected is None
        assert report.constraints == {
            "max_false_strong_match_rate": MAX_FALSE_STRONG_MATCH_RATE,
            "min_strong_claims": MIN_STRONG_CLAIMS,
            "min_stored_candidate_recall": MIN_STORED_CANDIDATE_RECALL,
            "max_escalation_rate": MAX_ESCALATION_RATE,
        }


class TestDatasetGuard:
    def test_the_development_split_is_what_the_search_reports(self):
        report = run_development_search(
            configurations=[get_matcher_config("planbridge-matcher-1")]
        )

        assert report.split == DEVELOPMENT
        assert report.seed == DEVELOPMENT_SEED
        assert report.partition == PARTITION_A
        assert report.held_out_touched is False

    def test_the_held_out_split_is_not_reachable(self):
        # The runner takes no split argument at all, so the only way to
        # reach held-out data would be to change the function.
        import inspect

        signature = inspect.signature(run_development_search)

        assert "split" not in signature.parameters
        assert "seed" not in signature.parameters

    def test_a_non_development_dataset_is_refused(self):
        from evaluation.development_search import _require_development

        imposter = dataclasses.replace(
            development_dataset(),
            split=HELD_OUT,
            seed=HELD_OUT_SEED,
            partition=PARTITION_B,
        )

        with pytest.raises(DevelopmentSearchError):
            _require_development(imposter)

    def test_a_development_split_with_the_wrong_seed_is_refused(self):
        from evaluation.development_search import _require_development

        imposter = dataclasses.replace(
            development_dataset(), seed=HELD_OUT_SEED
        )

        with pytest.raises(DevelopmentSearchError):
            _require_development(imposter)


class TestReportCompleteness:
    def test_every_configuration_is_recorded_with_its_metrics(
        self, small_report
    ):
        assert small_report.grid_size == 6
        assert len(small_report.outcomes) == 6

        for item in small_report.outcomes:
            assert item.report.matcher_version == item.config.version
            assert item.report.counts.events == 600
            assert item.fingerprint == config_fingerprint(item.config)

    def test_eligible_and_rejected_partition_the_grid(self, small_report):
        assert len(small_report.eligible) + len(small_report.rejected) == (
            small_report.grid_size
        )

    def test_denominators_are_the_dataset_counts(self, small_report):
        counts = small_report.dataset_counts

        assert counts["events"] == 600
        assert counts["positives"] == 400
        assert counts["negatives"] == 200
        assert counts["projects"] == 20
        assert counts["activities"] == 400
        assert counts["textless_negatives"] == 4

        for item in small_report.outcomes:
            metrics = item.report
            assert metrics.top1_accuracy.denominator == counts["positives"]
            assert metrics.stored_candidate_recall.denominator == (
                counts["positives"]
            )
            assert metrics.escalation_rate.denominator == counts["positives"]
            assert metrics.strong_match.rate.denominator == (
                metrics.counts.strong_claims
            )

    def test_report_records_provenance_and_the_rule(self, small_report):
        assert small_report.base_matcher_version == "planbridge-matcher-1"
        assert small_report.base_fingerprint == config_fingerprint(
            get_matcher_config("planbridge-matcher-1")
        )
        assert small_report.selection_rule == SELECTION_RULE

    def test_timings_are_recorded(self, small_report):
        timings = small_report.timings

        assert timings.pairs > 0
        assert timings.configurations == 6
        assert timings.total_seconds > 0
        assert timings.seconds_per_configuration is not None

    def test_formatted_report_states_every_required_element(
        self, small_report
    ):
        text = format_report(small_report)

        assert DEVELOPMENT in text
        assert str(DEVELOPMENT_SEED) in text
        assert small_report.base_fingerprint in text
        assert "Constraints applied, unrelaxed" in text
        assert "Selection rule" in text
        assert "Every configuration" in text
        assert "Runtime" in text
        assert "Held-out data was neither generated nor read." in text

        # Every configuration appears as its own line.
        for item in small_report.outcomes:
            assert f"a={item.config.accept_floor:.2f}" in text

    def test_timings_do_not_affect_equality(self, small_report):
        slower = dataclasses.replace(
            small_report,
            timings=dataclasses.replace(
                small_report.timings, evaluation_seconds=999.0
            ),
        )

        assert slower == small_report

    def test_rejection_summary_counts_each_failed_constraint(
        self, small_report
    ):
        summary = small_report.rejection_summary

        for reason, count in summary.items():
            assert reason in REJECTION_ORDER
            assert count == sum(
                1
                for item in small_report.rejected
                if reason in item.rejections
            )


class TestDeterminism:
    def test_a_rerun_produces_identical_metrics_and_selection(self):
        grid = grid_configurations()[:12]
        first = run_development_search(configurations=grid)
        second = run_development_search(configurations=grid)

        # Equality covers every outcome and every metric; timings are
        # excluded from the comparison by the dataclass itself.
        assert first == second

        assert (first.selected is None) == (second.selected is None)

        if first.selected is not None:
            assert (
                first.selected.config.version
                == second.selected.config.version
            )


@pytest.mark.slow
class TestFullGrid:
    def test_the_whole_grid_runs_and_reruns_identically(self):
        first = run_development_search()
        second = run_development_search()

        assert first.grid_size == GRID_SIZE
        assert len(first.outcomes) == GRID_SIZE
        assert first == second

        if first.selected is not None:
            assert first.selected.rejections == ()
            assert first.selected.config.fuzzy_weight in FUZZY_WEIGHTS
            assert first.selected.config.accept_floor in ACCEPT_FLOORS
            assert first.selected.config.margin in MARGINS
            assert first.selected.config.candidate_floor in CANDIDATE_FLOORS
            assert (
                first.selected.config.version
                == second.selected.config.version
            )

        # The selection rule must agree with an independent minimum over
        # the eligible set, computed here rather than taken from `select`.
        if first.eligible:
            expected = min(first.eligible, key=selection_key)
            assert first.selected is not None
            assert first.selected.config.version == expected.config.version

        text = format_report(first)
        assert text.count("ELIGIBLE") == len(first.eligible)
