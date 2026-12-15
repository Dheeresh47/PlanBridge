"""
Tests for the synthetic evaluation metrics.

Metrics are pure accounting, so almost everything here is built from
hand-assembled scoring results and routing decisions: no dataset, no
evidence cache, no database. Each metric's numerator and denominator is
exercised on its own, because a metric that is right only in aggregate
hides which of the two was wrong.

One test runs the real development cache end to end, to confirm that the
denominators agree with the dataset's own counts.
"""

from uuid import UUID

import pytest

from app.matching import (
    IDENTIFIER_ABSENT,
    CandidateActivity,
    ScoredCandidate,
    ScoringResult,
)
from app.matching_config import get_matcher_config
from app.matching_routing import (
    AMBIGUOUS,
    INSUFFICIENT_TEXT,
    LOW_CONFIDENCE,
    NO_CANDIDATES,
    SINGLE_STRONG_CANDIDATE,
    RoutingDecision,
    route,
)
from evaluation.evidence import development_cache, result_for
from evaluation.clustering import compute_clustering
from evaluation.metrics import (
    MIN_STRONG_CLAIMS,
    PRUNING_DEPTH,
    TARGET_STRONG_CLAIMS,
    WILSON_Z_95,
    EventObservation,
    MetricsError,
    Rate,
    compute_metrics,
    outcome_distribution,
    reason_distribution,
    strong_claim_clusters,
    wilson_interval,
)

CONFIG = get_matcher_config("planbridge-matcher-1")

TRUTH = UUID(int=1)
OTHER = UUID(int=2)
#: The project every hand-built observation belongs to. One project, so
#: the clustering diagnostic over these observations has a single cluster.
PROJECT = UUID(int=500)


def activity(activity_id):
    return CandidateActivity(
        activity_id=activity_id,
        external_id=f"A-{activity_id.int}",
        name="install roof membrane",
    )


def candidate(activity_id, score=0.90, position=1):
    return ScoredCandidate(
        activity=activity(activity_id),
        fuzzy_score=score,
        tfidf_score=score,
        combined_score=score,
        scored_position=position,
        identifier_match=False,
    )


def scoring_result(scored_ids=(TRUTH,), stored_ids=None):
    """
    A ScoringResult with chosen scored and stored membership.

    The two lists are set independently so that a metric reading the wrong
    one fails, rather than agreeing by accident.
    """
    scored = tuple(
        candidate(activity_id, score=0.90 - 0.01 * index, position=index + 1)
        for index, activity_id in enumerate(scored_ids)
    )

    if stored_ids is None:
        stored = scored[:1]
    else:
        by_id = {item.activity.activity_id: item for item in scored}
        stored = tuple(by_id[activity_id] for activity_id in stored_ids)

    top = scored[0].combined_score if scored else None
    margin = top if len(scored) == 1 else None

    if len(scored) > 1:
        margin = round(top - scored[1].combined_score, 5)

    return ScoringResult(
        scored=scored,
        stored=stored,
        top_score=top,
        margin=margin,
        identifier_state=IDENTIFIER_ABSENT,
        text_usable=True,
        matching_text="install roof membrane",
        eligible_count=max(len(scored), 1),
    )


def decision(outcome=SINGLE_STRONG_CANDIDATE, reasons=None):
    return RoutingDecision(
        outcome=outcome,
        reasons=tuple(reasons or (IDENTIFIER_ABSENT,)),
        escalated=outcome != SINGLE_STRONG_CANDIDATE,
        top_score=0.90,
        margin=0.70,
        matcher_version=CONFIG.version,
    )


def observation(
    positive=True,
    truth=TRUTH,
    textless=False,
    scored_ids=(TRUTH,),
    stored_ids=None,
    outcome=SINGLE_STRONG_CANDIDATE,
    reasons=None,
    result=None,
    index=0,
    project=PROJECT,
):
    return EventObservation(
        event_id=UUID(int=1000 + index),
        project_id=project,
        positive=positive,
        truth_activity_id=truth if positive else None,
        textless=textless,
        result=(
            result
            if result is not None
            else scoring_result(scored_ids, stored_ids)
        ),
        decision=decision(outcome, reasons),
    )


def empty_result():
    """A result with nothing scored: a retrieval failure, not an absence."""
    return ScoringResult(
        scored=(),
        stored=(),
        top_score=None,
        margin=None,
        identifier_state=IDENTIFIER_ABSENT,
        text_usable=True,
        matching_text="install roof membrane",
        eligible_count=0,
    )


class TestRate:
    def test_value_is_the_quotient(self):
        assert Rate(numerator=3, denominator=4).value == 0.75

    def test_empty_denominator_is_unavailable_not_zero(self):
        rate = Rate(numerator=0, denominator=0)

        assert rate.value is None
        assert rate.value != 0.0

    def test_numerator_cannot_exceed_denominator(self):
        with pytest.raises(MetricsError):
            Rate(numerator=2, denominator=1)

    def test_counts_cannot_be_negative(self):
        with pytest.raises(MetricsError):
            Rate(numerator=-1, denominator=1)


class TestEventObservation:
    def test_positive_requires_a_true_activity(self):
        with pytest.raises(MetricsError):
            EventObservation(
                event_id=UUID(int=9),
                project_id=PROJECT,
                positive=True,
                truth_activity_id=None,
                textless=False,
                result=scoring_result(),
                decision=decision(),
            )

    def test_negative_must_not_name_a_true_activity(self):
        with pytest.raises(MetricsError):
            EventObservation(
                event_id=UUID(int=9),
                project_id=PROJECT,
                positive=False,
                truth_activity_id=TRUTH,
                textless=False,
                result=scoring_result(),
                decision=decision(),
            )

    def test_leader_read_from_scored_not_stored(self):
        # The truth leads the scored set but was pruned from storage. Top-1
        # must still count it, because pruning cannot change which
        # candidate led.
        item = observation(scored_ids=(TRUTH, OTHER), stored_ids=(OTHER,))

        assert item.leading_activity_id == TRUTH
        assert item.leader_is_truth is True
        assert item.truth_in_stored is False

    def test_negative_leader_is_never_truth(self):
        item = observation(positive=False, scored_ids=(TRUTH,))

        assert item.leader_is_truth is False

    def test_no_computable_leader(self):
        item = observation(result=empty_result())

        assert item.leading_activity_id is None
        assert item.leader_is_truth is False
        assert item.truth_in_scored(5) is False
        assert item.truth_in_stored is False


class TestTopOneAccuracy:
    def test_counts_only_positives_whose_leader_is_truth(self):
        report = compute_metrics(
            [
                observation(index=0, scored_ids=(TRUTH, OTHER)),
                observation(index=1, scored_ids=(OTHER, TRUTH)),
                # A negative never contributes to the positive denominator.
                observation(index=2, positive=False, scored_ids=(OTHER,)),
            ]
        )

        assert report.top1_accuracy == Rate(numerator=1, denominator=2)
        assert report.top1_accuracy.value == 0.5

    def test_unaffected_by_storage_pruning(self):
        pruned = compute_metrics(
            [observation(scored_ids=(TRUTH, OTHER), stored_ids=(OTHER,))]
        )

        assert pruned.top1_accuracy == Rate(numerator=1, denominator=1)
        assert pruned.stored_candidate_recall == Rate(
            numerator=0, denominator=1
        )

    def test_missing_leader_counts_as_a_failure_in_the_denominator(self):
        report = compute_metrics([observation(result=empty_result())])

        assert report.top1_accuracy == Rate(numerator=0, denominator=1)
        assert report.counts.positives == 1


class TestStoredCandidateRecall:
    def test_inspects_the_stored_list_independently(self):
        # Truth is only third in the scored set but was retained, so recall
        # counts it while top-1 does not.
        report = compute_metrics(
            [
                observation(
                    scored_ids=(OTHER, UUID(int=3), TRUTH),
                    stored_ids=(OTHER, TRUTH),
                )
            ]
        )

        assert report.stored_candidate_recall == Rate(
            numerator=1, denominator=1
        )
        assert report.top1_accuracy == Rate(numerator=0, denominator=1)

    def test_identifier_only_row_counts_as_retained(self):
        # An identifier row carries zero scores and no scored position, so
        # it is absent from the scored set and present in storage.
        identifier_row = ScoredCandidate(
            activity=activity(TRUTH),
            fuzzy_score=0.0,
            tfidf_score=0.0,
            combined_score=0.0,
            scored_position=None,
            identifier_match=True,
        )
        result = ScoringResult(
            scored=(),
            stored=(identifier_row,),
            top_score=None,
            margin=None,
            identifier_state=IDENTIFIER_ABSENT,
            text_usable=False,
            matching_text="",
            eligible_count=1,
        )
        report = compute_metrics(
            [observation(result=result, outcome=INSUFFICIENT_TEXT)]
        )

        assert report.stored_candidate_recall == Rate(
            numerator=1, denominator=1
        )
        assert report.top1_accuracy == Rate(numerator=0, denominator=1)


class TestScoredRecall:
    def test_depth_five_and_three_differ(self):
        deep = (OTHER, UUID(int=3), UUID(int=4), UUID(int=5), TRUTH)
        report = compute_metrics([observation(scored_ids=deep)])

        assert report.scored_recall_at_5 == Rate(numerator=1, denominator=1)
        assert report.scored_recall_at_3 == Rate(numerator=0, denominator=1)

    def test_truth_beyond_depth_five_is_not_recalled(self):
        deeper = (
            OTHER,
            UUID(int=3),
            UUID(int=4),
            UUID(int=5),
            UUID(int=6),
            TRUTH,
        )
        report = compute_metrics([observation(scored_ids=deeper)])

        assert report.scored_recall_at_5 == Rate(numerator=0, denominator=1)


class TestPruningLoss:
    def test_denominator_is_positives_with_truth_within_depth(self):
        beyond = (
            OTHER,
            UUID(int=3),
            UUID(int=4),
            UUID(int=5),
            UUID(int=6),
            TRUTH,
        )
        report = compute_metrics(
            [
                # Within depth and pruned: the numerator.
                observation(
                    index=0, scored_ids=(TRUTH, OTHER), stored_ids=(OTHER,)
                ),
                # Within depth and retained.
                observation(index=1, scored_ids=(TRUTH, OTHER)),
                # Beyond depth, so outside the denominator entirely.
                observation(index=2, scored_ids=beyond),
            ]
        )

        assert report.pruning_loss == Rate(numerator=1, denominator=2)

    def test_empty_denominator_is_unavailable_not_success(self):
        report = compute_metrics(
            [observation(positive=False, scored_ids=(OTHER,))]
        )

        assert report.pruning_loss.denominator == 0
        assert report.pruning_loss.value is None

    def test_depth_matches_the_contract(self):
        assert PRUNING_DEPTH == 5


class TestFalseStrongMatchRate:
    def test_denominator_is_exactly_the_strong_claims(self):
        report = compute_metrics(
            [
                # A correct strong claim.
                observation(index=0, scored_ids=(TRUTH,)),
                # A strong claim whose leader is not the truth.
                observation(index=1, scored_ids=(OTHER, TRUTH)),
                # Escalated, so not a claim at all.
                observation(index=2, scored_ids=(OTHER,), outcome=AMBIGUOUS),
                observation(
                    index=3, scored_ids=(OTHER,), outcome=LOW_CONFIDENCE
                ),
            ]
        )

        assert report.counts.strong_claims == 2
        assert report.strong_match.claims == 2
        assert report.strong_match.rate == Rate(numerator=1, denominator=2)

    def test_every_negative_strong_claim_is_false(self):
        report = compute_metrics(
            [
                observation(index=0, scored_ids=(TRUTH,)),
                observation(index=1, positive=False, scored_ids=(OTHER,)),
                # Even a negative whose leader happens to be the activity a
                # positive was derived from is a false claim: a negative has
                # no true activity.
                observation(index=2, positive=False, scored_ids=(TRUTH,)),
            ]
        )

        assert report.strong_match.rate == Rate(numerator=2, denominator=3)

    def test_no_claims_is_unavailable_not_zero(self):
        report = compute_metrics(
            [observation(scored_ids=(OTHER,), outcome=LOW_CONFIDENCE)]
        )

        assert report.strong_match.claims == 0
        assert report.strong_match.rate.value is None
        assert report.strong_match.interval is None
        assert report.strong_match.assessable is False

    def test_claim_volume_guard_boundaries(self):
        just_under = compute_metrics(
            [
                observation(index=index)
                for index in range(MIN_STRONG_CLAIMS - 1)
            ]
        )
        at_minimum = compute_metrics(
            [observation(index=index) for index in range(MIN_STRONG_CLAIMS)]
        )

        assert just_under.strong_match.claims == MIN_STRONG_CLAIMS - 1
        assert just_under.strong_match.assessable is False
        assert at_minimum.strong_match.assessable is True
        assert at_minimum.strong_match.meets_target is False

    def test_target_claim_volume(self):
        report = compute_metrics(
            [
                observation(index=index)
                for index in range(TARGET_STRONG_CLAIMS)
            ]
        )

        assert report.strong_match.assessable is True
        assert report.strong_match.meets_target is True


class TestWilsonInterval:
    def test_empty_denominator_has_no_interval(self):
        assert wilson_interval(0, 0) is None

    def test_quantile_is_the_ninety_five_per_cent_value(self):
        assert WILSON_Z_95 == pytest.approx(1.959963984540054, abs=1e-15)

    @pytest.mark.parametrize(
        "successes, trials, low, high",
        [
            # Computed independently of this module, from the closed-form
            # Wilson expression evaluated in 40-digit decimal arithmetic.
            (5, 100, 0.021543679, 0.111750469),
            (0, 100, 0.0, 0.036993498),
            (50, 100, 0.403831530, 0.596168470),
            (5, 200, 0.010724720, 0.057178340),
        ],
    )
    def test_matches_hand_computed_bounds(self, successes, trials, low, high):
        interval = wilson_interval(successes, trials)

        assert interval is not None
        assert interval[0] == pytest.approx(low, abs=1e-6)
        assert interval[1] == pytest.approx(high, abs=1e-6)

    def test_interval_contains_the_point_estimate(self):
        low, high = wilson_interval(5, 200)

        assert low <= 5 / 200 <= high

    def test_bounds_stay_within_zero_and_one(self):
        low, high = wilson_interval(0, 5)

        assert low == 0.0
        assert high <= 1.0

        low, high = wilson_interval(5, 5)

        assert low >= 0.0
        assert high == 1.0

    def test_more_successes_than_trials_is_an_error(self):
        with pytest.raises(MetricsError):
            wilson_interval(2, 1)


class TestEscalation:
    def test_positive_escalation_and_the_all_event_diagnostic(self):
        report = compute_metrics(
            [
                observation(index=0, outcome=AMBIGUOUS),
                observation(index=1),
                # A negative that escalates is behaving correctly, so it
                # belongs only in the all-event diagnostic.
                observation(
                    index=2,
                    positive=False,
                    scored_ids=(OTHER,),
                    outcome=LOW_CONFIDENCE,
                ),
            ]
        )

        assert report.escalation_rate == Rate(numerator=1, denominator=2)
        assert report.escalation_rate_all_events == Rate(
            numerator=2, denominator=3
        )

    def test_negative_strong_claim_rate(self):
        report = compute_metrics(
            [
                observation(index=0, positive=False, scored_ids=(OTHER,)),
                observation(
                    index=1,
                    positive=False,
                    scored_ids=(OTHER,),
                    outcome=AMBIGUOUS,
                ),
                observation(index=2),
            ]
        )

        assert report.negative_strong_claim_rate == Rate(
            numerator=1, denominator=2
        )

    def test_no_negatives_makes_the_negative_rate_unavailable(self):
        report = compute_metrics([observation()])

        assert report.negative_strong_claim_rate.value is None


class TestTextlessSubgroup:
    def test_counted_in_the_denominators_and_reported_separately(self):
        report = compute_metrics(
            [
                observation(index=0, positive=False, scored_ids=(OTHER,)),
                observation(
                    index=1,
                    positive=False,
                    textless=True,
                    result=empty_result(),
                    outcome=INSUFFICIENT_TEXT,
                ),
            ]
        )

        # Still a negative, and still escalating.
        assert report.counts.negatives == 2
        assert report.counts.textless == 1
        assert report.escalation_rate_all_events == Rate(
            numerator=1, denominator=2
        )

        subgroup = report.textless_subgroup
        assert subgroup.events == 1
        assert subgroup.escalated == 1
        assert subgroup.strong_claims == 0
        assert subgroup.outcome_counts == {INSUFFICIENT_TEXT: 1}

    def test_no_textless_events_gives_an_empty_subgroup(self):
        report = compute_metrics([observation()])

        assert report.textless_subgroup.events == 0
        assert report.textless_subgroup.outcome_counts == {}


class TestCountsAndVersion:
    def test_counts_partition_the_observations(self):
        report = compute_metrics(
            [
                observation(index=0),
                observation(index=1, positive=False, scored_ids=(OTHER,)),
                observation(index=2, positive=False, scored_ids=(OTHER,)),
            ]
        )

        assert report.counts.events == 3
        assert report.counts.positives + report.counts.negatives == 3
        assert report.matcher_version == CONFIG.version

    def test_mixed_matcher_versions_are_refused(self):
        other = EventObservation(
            event_id=UUID(int=77),
            project_id=PROJECT,
            positive=True,
            truth_activity_id=TRUTH,
            textless=False,
            result=scoring_result(),
            decision=RoutingDecision(
                outcome=SINGLE_STRONG_CANDIDATE,
                reasons=(IDENTIFIER_ABSENT,),
                escalated=False,
                top_score=0.9,
                margin=0.7,
                matcher_version="planbridge-matcher-does-not-exist",
            ),
        )

        with pytest.raises(MetricsError):
            compute_metrics([observation(), other])

    def test_an_empty_run_is_an_error(self):
        with pytest.raises(MetricsError):
            compute_metrics([])


class TestDistributions:
    def test_outcome_distribution_counts_each_event_once(self):
        observations = [
            observation(index=0),
            observation(index=1, outcome=AMBIGUOUS),
            observation(index=2, outcome=AMBIGUOUS),
        ]

        assert outcome_distribution(observations) == {
            SINGLE_STRONG_CANDIDATE: 1,
            AMBIGUOUS: 2,
        }

    def test_reason_distribution_counts_every_reason(self):
        observations = [
            observation(
                index=0,
                outcome=NO_CANDIDATES,
                reasons=(NO_CANDIDATES, IDENTIFIER_ABSENT),
            ),
            observation(index=1, reasons=(IDENTIFIER_ABSENT,)),
        ]

        assert reason_distribution(observations) == {
            NO_CANDIDATES: 1,
            IDENTIFIER_ABSENT: 2,
        }


class TestDevelopmentDataset:
    """One end-to-end run, to tie the denominators to the dataset counts."""

    def test_denominators_agree_with_the_dataset(self):
        dataset, cache = development_cache()

        observations = []

        for index, event in enumerate(dataset.events):
            result = result_for(cache, event.event_id, CONFIG)
            observations.append(
                EventObservation(
                    event_id=event.event_id,
                    # The event's own project, not the single-project
                    # constant: this observation set comes from a real
                    # dataset, and collapsing it to one project would
                    # misreport the clustering diagnostic over it.
                    project_id=event.project_id,
                    positive=event.truth_activity_id is not None,
                    truth_activity_id=event.truth_activity_id,
                    textless=event.textless,
                    result=result,
                    decision=route(result, CONFIG),
                )
            )

        report = compute_metrics(observations)
        counts = dataset.counts

        assert report.counts.events == counts.events
        assert report.counts.positives == counts.positives
        assert report.counts.negatives == counts.negatives
        assert report.counts.textless == counts.textless_negatives
        assert report.textless_subgroup.events == counts.textless_negatives

        # Every retrieval metric is measured over the positives, and the
        # claim denominator is the strong claims over all events.
        assert report.top1_accuracy.denominator == counts.positives
        assert report.stored_candidate_recall.denominator == counts.positives
        assert report.escalation_rate.denominator == counts.positives
        assert report.escalation_rate_all_events.denominator == counts.events
        assert report.negative_strong_claim_rate.denominator == (
            counts.negatives
        )
        assert report.strong_match.rate.denominator == (
            report.counts.strong_claims
        )

        # Ordering relationships that must hold for any configuration.
        assert report.scored_recall_at_5.numerator >= (
            report.scored_recall_at_3.numerator
        )
        assert report.scored_recall_at_3.numerator >= (
            report.top1_accuracy.numerator
        )
        assert report.counts.strong_claims == sum(
            1
            for item in observations
            if item.decision.outcome == SINGLE_STRONG_CANDIDATE
        )


class TestStrongClaimClusters:
    """
    The bridge from observations to the clustering diagnostic.

    It decides which claims belong to which cluster, so a mistake here
    would misreport the design effect without the estimator ever being
    wrong.
    """

    def test_it_counts_claims_and_false_claims_per_project(self):
        first, second = UUID(int=700), UUID(int=701)
        observations = [
            # Two claims in the first project, one of them false.
            observation(index=1, project=first),
            observation(
                index=2,
                project=first,
                positive=False,
                truth=None,
                scored_ids=(OTHER,),
            ),
            # One correct claim in the second.
            observation(index=3, project=second),
        ]

        clusters = {
            cluster.project_id: cluster
            for cluster in strong_claim_clusters(observations)
        }

        assert clusters[first].claims == 2
        assert clusters[first].false_claims == 1
        assert clusters[second].claims == 1
        assert clusters[second].false_claims == 0

    def test_only_strong_claims_are_counted(self):
        # An escalated event is not a claim about anything, so it belongs
        # to no cluster even though its project does.
        observations = [
            observation(index=1),
            observation(index=2, outcome=LOW_CONFIDENCE),
            observation(index=3, outcome=AMBIGUOUS),
        ]

        clusters = strong_claim_clusters(observations)

        assert len(clusters) == 1
        assert clusters[0].claims == 1

    def test_a_project_with_no_claims_is_still_reported(self):
        # It contributes nothing to the correlation but stays in the
        # bootstrap's resampling universe.
        quiet = UUID(int=702)
        observations = [
            observation(index=1),
            observation(index=2, project=quiet, outcome=LOW_CONFIDENCE),
        ]

        clusters = {
            cluster.project_id: cluster
            for cluster in strong_claim_clusters(observations)
        }

        assert clusters[quiet].claims == 0
        assert clusters[quiet].false_claims == 0

    def test_a_negative_presented_as_strong_is_a_false_claim(self):
        # A negative has no true activity, so a strong claim about it is
        # false by definition. The clustering must agree with the
        # false-strong-match rate on which claims are false.
        observations = [
            observation(
                index=1, positive=False, truth=None, scored_ids=(OTHER,)
            )
        ]

        clusters = strong_claim_clusters(observations)

        assert clusters[0].claims == 1
        assert clusters[0].false_claims == 1

    def test_it_agrees_with_the_false_strong_match_rate(self):
        # The two must never disagree about how many claims were false.
        observations = [
            observation(index=1),
            observation(index=2, project=UUID(int=703)),
            observation(
                index=3,
                project=UUID(int=703),
                positive=False,
                truth=None,
                scored_ids=(OTHER,),
            ),
        ]
        report = compute_metrics(observations)
        clusters = strong_claim_clusters(observations)

        assert sum(cluster.claims for cluster in clusters) == (
            report.strong_match.rate.denominator
        )
        assert sum(cluster.false_claims for cluster in clusters) == (
            report.strong_match.rate.numerator
        )

    def test_the_diagnostic_over_one_project_is_unavailable(self):
        # Every hand-built observation here shares one project, so k = 1
        # and the correlation is unavailable rather than zero.
        diagnostic = compute_clustering(
            strong_claim_clusters([observation(index=1), observation(index=2)])
        )

        assert diagnostic.clusters == 1
        assert diagnostic.intraclass_correlation is None
        assert diagnostic.exceeds_trigger is None

    def test_the_split_project_list_widens_the_resampling_universe(self):
        # The trap this parameter exists for. A project whose every report
        # the gate held contributes no observation, so it is invisible to
        # the tallies — 6 of the 30 projects on the first gated
        # development split. The bootstrap resamples the full project
        # count, so a caller computing one must pass the split's list.
        quiet = [UUID(int=900), UUID(int=901)]
        observations = [observation(index=1)]

        without = strong_claim_clusters(observations)
        with_list = strong_claim_clusters(
            observations, [PROJECT, *quiet]
        )

        assert len(without) == 1
        assert len(with_list) == 3
        assert all(
            cluster.claims == 0
            for cluster in with_list
            if cluster.project_id in quiet
        )

    def test_the_project_list_does_not_change_the_correlation(self):
        # Claim-free projects are excluded from k and N either way, so the
        # estimate is identical; only the resampling universe grows.
        observations = [
            observation(index=1),
            observation(index=2, project=UUID(int=902)),
            observation(
                index=3,
                project=UUID(int=902),
                positive=False,
                truth=None,
                scored_ids=(OTHER,),
            ),
        ]

        without = compute_clustering(strong_claim_clusters(observations))
        with_list = compute_clustering(
            strong_claim_clusters(
                observations, [PROJECT, UUID(int=902), UUID(int=903)]
            )
        )

        assert without.clusters == with_list.clusters
        assert without.claims == with_list.claims
        assert without.intraclass_correlation == (
            with_list.intraclass_correlation
        )
        assert with_list.projects == without.projects + 1
